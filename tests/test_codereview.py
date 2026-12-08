import json
import os
import subprocess

from lemma.codereview import review_branch
from lemma.proc import Supervisor

CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}


def g(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True,
                          text=True).stdout.strip()


def branch(repo):
    g(repo, "checkout", "-q", "-b", "feat")
    (repo / "feature.txt").write_text("FEATURE-LINE\n")
    g(repo, "add", "-A")
    g(repo, "commit", "-q", "-m", "add the feature COMMIT-MARKER")
    g(repo, "checkout", "-q", "main")


def rows(log):
    with open(log) as f:
        return [json.loads(l) for l in f if l.strip()]


def run(tmp_path, repo, fake_path, monkeypatch, scenario, panel):
    env = fake_path(scenario)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    out = tmp_path / "out"
    from lemma.lineup import PANELS
    slots = {p: [CODEX, CLAUDE] for p in PANELS[panel]}
    res = review_branch(repo, "main", "feat", PANELS[panel], "gpt", slots, Supervisor(), out)
    return res, out, rows(env["LEMMA_FAKE_LOG"])


def review(v):
    return {"cli": "claude", "stdout": "fine\nVERDICT: %s\n" % v}


def test_review_branch_blind_sees_only_diff(tmp_path, repo, fake_path, monkeypatch):
    branch(repo)
    res, out, log = run(tmp_path, repo, fake_path, monkeypatch, [review("APPROVE")] * 5, "high")
    assert all(r["cli"] == "claude" for r in log)  # author family gpt skipped
    blind = log[2]  # requirements_logic, regression, robustness_blind, ...
    assert "robustness" in blind["stdin"].lower()
    assert blind["cwd_files"] == ["diff.patch"]
    cwd = os.path.realpath(blind["cwd"])
    assert not cwd.startswith(os.path.realpath(str(repo)) + os.sep)
    assert not os.path.exists(cwd)
    assert "COMMIT-MARKER" not in blind["stdin"]
    assert set(res) == {"requirements_logic", "regression", "robustness_blind", "security",
                        "tests_ci"}
    assert all(r["verdict"] == "APPROVE" for r in res.values())
    assert "FEATURE-LINE" in (out / "diff.patch").read_text()


def test_review_branch_worktree_removed_and_user_tree_untouched(tmp_path, repo, fake_path,
                                                                monkeypatch):
    branch(repo)
    (repo / "a.txt").write_text("user edit\n")  # uncommitted user work
    before = g(repo, "status", "--porcelain")
    res, out, log = run(tmp_path, repo, fake_path, monkeypatch,
                        [review("APPROVE"), review("CHANGES")], "routine")
    first = log[0]
    wt = first["cwd"]
    assert os.path.realpath(wt).startswith(
        os.path.realpath(str(repo / ".lemma" / "worktrees")) + os.sep)
    assert os.path.basename(wt).startswith("review-")
    assert "feature.txt" in first["cwd_files"]
    assert "COMMIT-MARKER" in first["stdin"]
    assert "No plan or work submission is available for a standalone review." in first["stdin"]
    assert not os.path.exists(wt)
    assert g(repo, "worktree", "list").count("\n") == 0  # only the main tree
    assert g(repo, "status", "--porcelain") == before
    assert (repo / "a.txt").read_text() == "user edit\n"
    assert g(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert {p: r["verdict"] for p, r in res.items()} == {"requirements_logic": "APPROVE",
                                                          "tests_ci": "CHANGES"}
    summary = (out / "summary.md").read_text()
    assert "| Persona | CLI | Model | Effort | Verdict |" in summary
    assert "| tests_ci | claude | opus | high | CHANGES |" in summary


def test_review_branch_retries_missing_verdict_once(tmp_path, repo, fake_path, monkeypatch):
    branch(repo)
    res, out, log = run(tmp_path, repo, fake_path, monkeypatch,
                        [{"cli": "claude", "stdout": "forgot"}, review("APPROVE")], "trivial")
    assert len(log) == 2
    assert res["requirements_logic"]["verdict"] == "APPROVE"


def test_review_branch_read_scope(tmp_path, repo, fake_path, monkeypatch):
    branch(repo)
    res, out, log = run(tmp_path, repo, fake_path, monkeypatch, [review("APPROVE")] * 5, "high")
    for r in log:
        add = [r["argv"][i + 1] for i, x in enumerate(r["argv"]) if x == "--add-dir"]
        if r["cwd_files"] == ["diff.patch"]:  # blind: its cwd only
            assert add == []
        else:  # a dir holding only diff.patch, not the other personas' reports
            assert len(add) == 1 and os.listdir(add[0]) == ["diff.patch"]
            assert add[0] in r["stdin"]


def test_branch_personas_share_unavailable_model(tmp_path, repo, fake_path, monkeypatch):
    branch(repo)
    denied = {"cli": "claude", "exit": 1, "stderr": "Error: insufficient_quota"}
    results, out, log = run(tmp_path, repo, fake_path, monkeypatch, [denied], "routine")

    assert len(log) == 1
    summary = (out / "summary.md").read_text()
    for persona in ("requirements_logic", "tests_ci"):
        assert "| %s | - | - | - | failed: unavailable |" % persona in summary
        assert results[persona]["report"].read_text().strip() == "failed: unavailable"
