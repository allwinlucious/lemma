import json

from lemma.planreview import review_plan
from lemma.proc import Supervisor

CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}
PERSONAS = ("zoom_out", "comprehension", "readiness")


def ok(verdict, cli="codex"):
    return {"cli": cli, "stdout": "notes\nVERDICT: %s\n" % verdict}


def setup(tmp_path, repo, fake_path, monkeypatch, scenario):
    env = fake_path(scenario)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    plan = tmp_path / "plan.md"
    plan.write_text("# Plan\nBuild the PLAN-MARKER widget.\n")
    return plan, env["LEMMA_FAKE_LOG"]


def rows(log):
    with open(log) as f:
        return [json.loads(l) for l in f if l.strip()]


def test_plan_review_skips_lead_family(tmp_path, repo, fake_path, monkeypatch):
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch,
                      [ok("APPROVE"), ok("APPROVE"), ok("APPROVE")])
    slots = {p: [CLAUDE, CODEX] for p in PERSONAS}
    out = tmp_path / "out"
    res = review_plan(plan, repo, "claude", slots, Supervisor(), out)
    assert all(r["cli"] == "codex" for r in rows(log))
    assert {p: res[p]["slot"]["family"] for p in PERSONAS} == {p: "gpt" for p in PERSONAS}
    summary = (out / "summary.md").read_text()
    assert "skipped claude/opus" in summary


def test_plan_review_collects_verdicts_and_summary(tmp_path, repo, fake_path, monkeypatch):
    limited = {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded"}
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch,
                      [ok("APPROVE"), limited, limited, ok("CHANGES", "claude"),
                       {"cli": "codex", "stdout": "no verdict line"},
                       {"cli": "codex", "stdout": "still none"}, ok("APPROVE")])
    slots = {"zoom_out": [CODEX], "comprehension": [CODEX, CLAUDE], "readiness": [CODEX]}
    out = tmp_path / "out"
    res = review_plan(plan, repo, "gemini", slots, Supervisor(), out, timeout_s=60,
                      backoff_s=0)
    assert {p: res[p]["verdict"] for p in PERSONAS} == {
        "zoom_out": "APPROVE", "comprehension": "CHANGES", "readiness": None}
    assert res["comprehension"]["slot"] == CLAUDE
    for p in PERSONAS:
        assert res[p]["report"] == out / ("%s.md" % p)
        assert res[p]["report"].exists()
    first = rows(log)[0]
    assert "PLAN-MARKER" in first["stdin"]
    summary = (out / "summary.md").read_text()
    assert "| Persona | CLI | Model | Effort | Verdict |" in summary
    assert "| comprehension | claude | opus | high | CHANGES |" in summary
    assert "| readiness | codex | gpt-6.2-astra | high | none |" in summary
    assert "comprehension: codex/gpt-6.2-astra -> claude/opus (rate_limited)" in summary


def test_plan_review_retries_missing_verdict_once(tmp_path, repo, fake_path, monkeypatch):
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch,
                      [{"cli": "codex", "stdout": "forgot"}, ok("CHANGES"),
                       ok("APPROVE"), ok("APPROVE")])
    out = tmp_path / "out"
    res = review_plan(plan, repo, "claude", {p: [CODEX] for p in PERSONAS}, Supervisor(), out)
    assert len(rows(log)) == 4
    assert res["zoom_out"]["verdict"] == "CHANGES"
    assert "VERDICT: CHANGES" in res["zoom_out"]["report"].read_text()


def test_plan_review_runs_in_temp_worktree_not_user_tree(tmp_path, repo, fake_path,
                                                         monkeypatch):
    import os
    import subprocess
    (repo / "a.txt").write_text("user edit\n")
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch, [ok("APPROVE")] * 3)
    review_plan(plan, repo, "claude", {p: [CODEX] for p in PERSONAS}, Supervisor(),
                tmp_path / "out")
    for r in rows(log):
        cwd = os.path.realpath(r["cwd"])
        assert cwd != os.path.realpath(str(repo))
        assert cwd.startswith(os.path.realpath(str(repo / ".lemma" / "worktrees")) + os.sep)
        assert os.path.basename(cwd).startswith("planreview-")
        assert "a.txt" in r["cwd_files"]
        assert not os.path.exists(cwd)
    wts = subprocess.run(["git", "-C", str(repo), "worktree", "list"], capture_output=True,
                         text=True).stdout.strip()
    assert wts.count("\n") == 0
    assert (repo / "a.txt").read_text() == "user edit\n"


def test_summary_keeps_last_failure_reason(tmp_path, repo, fake_path, monkeypatch):
    # R9: the only eligible slot was attempted and failed authentication.
    denied = {"cli": "codex", "exit": 1, "stderr": "401 Unauthorized"}
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch, [denied] * len(PERSONAS))
    out = tmp_path / "out"
    review_plan(plan, repo, "claude", {p: [CODEX] for p in PERSONAS}, Supervisor(), out)
    assert len(rows(log)) == len(PERSONAS)
    assert "failed: auth" in (out / "summary.md").read_text().lower()


def test_summary_skipped_when_all_excluded(tmp_path, repo, fake_path, monkeypatch):
    # R9
    plan, _ = setup(tmp_path, repo, fake_path, monkeypatch, [])
    out = tmp_path / "out"
    review_plan(plan, repo, "claude", {p: [CLAUDE] for p in PERSONAS}, Supervisor(), out)
    assert "skipped: every slot excluded" in (out / "summary.md").read_text().lower()


def test_plan_personas_share_credit_refusal_and_keep_output_file(tmp_path, repo, fake_path,
                                                                monkeypatch):
    message = "Model requires usage credits."
    plan, log = setup(tmp_path, repo, fake_path, monkeypatch, [{"cli": "codex", "stdout": message}])
    out = tmp_path / "out"
    results = review_plan(plan, repo, "claude", {p: [CODEX] for p in PERSONAS}, Supervisor(), out)

    assert len(rows(log)) == 1
    summary = (out / "summary.md").read_text()
    for persona in PERSONAS:
        assert "| %s | - | - | - | failed: unavailable |" % persona in summary
        assert results[persona]["report"].read_text().strip() == "failed: unavailable"
    name = "plan_reviewer-zoom_out-1.log"
    assert name in summary
    assert "stdout:\n" + message in (out / name).read_text()
