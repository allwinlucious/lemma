import json
import os
import shlex
import sys
from pathlib import Path

import pytest

from lemma import gitops
from lemma.pipeline import TaskPipeline, paths, task_branch, task_wt
from lemma.proc import Supervisor
from lemma.state import StateStore

ACC = 'grep -q ok feature.txt 2>/dev/null || { echo "ACC-FAIL: feature.txt lacks ok"; exit 1; }\n'
CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}


def tw():
    return {"cli": "claude", "write": {"tests/acc.sh": ACC}, "stdout": "wrote tests"}


def build(content="ok\n", cli="codex", **extra):
    step = {"cli": cli, "write": {"feature.txt": content, ".lemma-submission.md": "built it\n"},
            "stdout": "done"}
    step.update(extra)
    return step


def review(verdict, text="looks fine"):
    return {"cli": "claude", "stdout": "%s\nVERDICT: %s\n" % (text, verdict)}


class Run:
    def __init__(self, make_manifest, repo, fake_path, monkeypatch, scenario,
                 panel=("requirements_logic",), lineup=None, extra=None):
        task = {"id": "T1", "title": "first", "depends_on": [], "requirements": ["R1"],
                "risk": "routine", "brief": "make feature.txt say ok", "test_spec": "spec",
                "panel": list(panel)}
        lu = {"test_writer": [CLAUDE], "builder": [CODEX],
              "reviewers": {p: [CLAUDE] for p in panel}}
        lu.update(lineup or {})
        self.m = make_manifest(repo=str(repo), checks=[{"name": "acc", "cmd": "sh tests/acc.sh"}],
                               tasks=[task], lineup={"T1": lu, "_final": {"test_writer": [CODEX]}},
                               **(extra or {}))
        env = fake_path(scenario)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        self.log_path = env["LEMMA_FAKE_LOG"]
        self.repo = repo
        p = paths(self.m)
        gitops.add_worktree(repo, p["run_wt"], p["run_branch"], "main")
        self.run_branch = p["run_branch"]
        self.run_dir = repo / ".lemma" / "runs" / self.m["run_id"]
        self.store = StateStore(self.run_dir)
        self.store.init(self.m, "hash")
        self.pipe = TaskPipeline(self.m, self.store, Supervisor(), self.run_dir, backoff_s=0)

    def execute(self):
        return self.pipe.execute("T1")

    def log(self, cli=None):
        with open(self.log_path) as f:
            rows = [json.loads(l) for l in f if l.strip()]
        return [r for r in rows if cli is None or r["cli"] == cli]

    def reviews(self):
        return [r for r in self.log("claude") if "--permission-mode" not in r["argv"]]

    def task(self):
        return self.store.load()["tasks"]["T1"]

    def show(self, path, ref=None):
        return gitops.git(self.repo, "show", "%s:%s" % (ref or self.run_branch, path), check=False)

    def run_files(self):
        return gitops.git(self.repo, "ls-tree", "-r", "--name-only", self.run_branch).splitlines()


def test_happy_path_merges_into_run_branch(make_manifest, repo, fake_path, monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build(), review("APPROVE")])
    assert r.execute() == "merged"
    assert r.show("feature.txt") == "ok"
    assert "tests/acc.sh" in r.run_files()
    assert not task_wt(r.m, "T1").exists()
    assert gitops.git(repo, "branch", "--list", task_branch(r.m, "T1")) == ""
    t = r.task()
    assert t["state"] == "merged" and t["rounds"] == 0
    assert t["head_sha"] == gitops.head(repo, r.run_branch)
    assert t["slots"]["builder"]["cli"] == "codex"
    assert t["slots"]["test_writer"]["cli"] == "claude"
    assert r.store.intent() is None


def test_changes_then_fix_then_approve(make_manifest, repo, fake_path, monkeypatch):
    fix = {"cli": "codex", "write": {"docs.txt": "documented\n"}, "stdout": "fixed"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), review("CHANGES", "please add docs"), fix, review("APPROVE")])
    assert r.execute() == "merged"
    assert r.task()["rounds"] == 1
    assert "please add docs" in r.log("codex")[1]["stdin"]
    assert r.show("docs.txt") == "documented"


def test_budget_exhausted_fails_and_keeps_branch(make_manifest, repo, fake_path, monkeypatch):
    fix = {"cli": "codex", "write": {"x.txt": "x\n"}, "stdout": "fixed"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), review("CHANGES"), fix, review("CHANGES"), fix, review("CHANGES")])
    assert r.execute() == "failed"
    t = r.task()
    assert t["state"] == "failed" and t["rounds"] == 2
    assert task_wt(r.m, "T1").exists()
    assert gitops.git(repo, "branch", "--list", task_branch(r.m, "T1")) != ""
    assert len(r.reviews()) == 3
    assert "feature.txt" not in r.run_files()


def test_red_checks_send_verbatim_output_to_fixer(make_manifest, repo, fake_path, monkeypatch):
    fix = {"cli": "codex", "write": {"feature.txt": "ok\n"}, "stdout": "fixed"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build("bad\n"), fix, review("APPROVE")])
    assert r.execute() == "merged"
    stdin = r.log("codex")[1]["stdin"]
    assert "$ sh tests/acc.sh\nACC-FAIL: feature.txt lacks ok\n" in stdin
    assert r.task()["rounds"] == 1
    assert len(r.reviews()) == 1  # review only ran once checks were green


def test_malformed_verdict_retried_once_then_counts_as_round(make_manifest, repo, fake_path,
                                                             monkeypatch):
    junk = {"cli": "claude", "stdout": "I think it is fine"}
    fix = {"cli": "codex", "write": {"x.txt": "x\n"}, "stdout": "fixed"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), junk, junk, fix, review("APPROVE")])
    assert r.execute() == "merged"
    assert len(r.reviews()) == 3
    assert r.task()["rounds"] == 1


def test_reviewer_never_same_family_as_builder(make_manifest, repo, fake_path, monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build(), review("APPROVE")],
            lineup={"reviewers": {"requirements_logic": [CODEX, CLAUDE]}})
    assert r.execute() == "merged"
    assert len(r.log("codex")) == 1  # the builder only; the gpt reviewer slot was skipped
    assert len(r.reviews()) == 1
    assert r.task()["slots"]["reviewer:requirements_logic"]["family"] == "claude"


def test_rate_limited_falls_back_to_next_slot(make_manifest, repo, fake_path, monkeypatch):
    a = dict(CODEX, model="gpt-a")
    b = dict(CODEX, model="gpt-b")
    limited = {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), limited, limited, build(), review("APPROVE")], lineup={"builder": [a, b]})
    assert r.execute() == "merged"
    models = [row["argv"][row["argv"].index("-m") + 1] for row in r.log("codex")]
    assert models == ["gpt-a", "gpt-a", "gpt-b"]
    assert r.task()["slots"]["builder"]["model"] == "gpt-b"
    assert r.task()["rounds"] == 0


def test_acceptance_test_modification_is_red_flagged(make_manifest, repo, fake_path, monkeypatch):
    cheat = build(write={"feature.txt": "ok\n", "tests/acc.sh": "exit 0\n",
                         ".lemma-submission.md": "done\n"})
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), cheat, review("APPROVE")])
    assert r.execute() == "merged"
    prompt = r.reviews()[0]["stdin"]
    flags = prompt.split("## RED FLAGS", 1)[1].split("\n## ", 1)[0]
    assert "- tests/acc.sh" in flags


def test_no_red_flags_when_tests_untouched(make_manifest, repo, fake_path, monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build(), review("APPROVE")])
    assert r.execute() == "merged"
    assert "- tests/acc.sh" not in r.reviews()[0]["stdin"]


def test_blind_reviewer_sees_only_diff(make_manifest, repo, fake_path, monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build(), review("APPROVE")],
            panel=("robustness_blind",))
    assert r.execute() == "merged"
    row = r.reviews()[0]
    assert row["cwd_files"] == ["diff.patch"]
    cwd = os.path.realpath(row["cwd"])
    assert not cwd.startswith(os.path.realpath(str(repo)) + os.sep)
    assert not os.path.exists(cwd)  # removed afterwards
    assert "built it" not in row["stdin"]  # no submission, no brief: only the diff
    assert "make feature.txt say ok" not in row["stdin"]
    assert "feature.txt" in (r.run_dir / "tasks" / "T1" / "diff-0.patch").read_text()


def test_builder_self_commit_and_untracked_files_are_captured(make_manifest, repo, fake_path,
                                                              monkeypatch):
    step = build(commit=True, write_after={"extra.txt": "extra\n"})
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), step, review("APPROVE")])
    assert r.execute() == "merged"
    files = r.run_files()
    assert "feature.txt" in files and "extra.txt" in files
    assert ".lemma-submission.md" not in files
    assert (r.run_dir / "tasks" / "T1" / "submission-0.md").read_text() == "built it\n"


def test_builder_self_committed_submission_stays_out_of_history(make_manifest, repo, fake_path,
                                                                monkeypatch):
    step = build(commit=True)
    # Override info/exclude so the fake builder's git add -A includes its submission.
    step["write"][".gitignore"] = "!.lemma-submission.md\n"
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), step, review("APPROVE")])
    assert r.execute() == "merged"
    assert r.show("feature.txt") == "ok"
    assert gitops.git(repo, "log", "--full-history", "--format=%H", r.run_branch,
                      "--", ".lemma-submission.md") == ""


def test_submission_never_committed(make_manifest, repo, fake_path, monkeypatch):
    fix = {"cli": "codex", "commit": True,
           "write": {"x.txt": "x\n", ".lemma-submission.md": "fixed it\n"}, "stdout": "fixed"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), review("CHANGES"), fix, review("APPROVE")])
    assert r.execute() == "merged"
    names = gitops.git(repo, "log", "--all", "--name-only", "--format=").splitlines()
    assert ".lemma-submission.md" not in names and ".lemma-prompt.md" not in names
    tdir = r.run_dir / "tasks" / "T1"
    assert (tdir / "submission-0.md").read_text() == "built it\n"
    assert (tdir / "submission-1.md").read_text() == "fixed it\n"
    assert "fixed it" in r.reviews()[1]["stdin"]


def test_run_branch_moved_rebases_without_consuming_round(make_manifest, repo, fake_path,
                                                         monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), review("APPROVE"), review("APPROVE")])
    run_wt = paths(r.m)["run_wt"]
    real_review = r.pipe._review

    def review_then_move_run_branch(*a, **kw):
        out = real_review(*a, **kw)
        if len(r.reviews()) == 1:  # another task merged meanwhile
            (run_wt / "other.txt").write_text("other\n")
            gitops.commit_all(run_wt, "other task", [])
        return out

    r.pipe._review = review_then_move_run_branch
    assert r.execute() == "merged"
    assert r.task()["rounds"] == 0
    assert len(r.reviews()) == 2  # re-reviewed on the rebased revision
    assert r.show("other.txt") == "other" and r.show("feature.txt") == "ok"


def test_reviewer_skips_every_author_family(make_manifest, repo, fake_path, monkeypatch):
    agy = {"cli": "agy", "model": "gemini-3", "effort": "high", "family": "gemini"}
    limited = {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded"}
    claude_fix = {"cli": "claude", "write": {"feature.txt": "ok\n"}, "stdout": "fixed"}
    agy_review = {"cli": "agy", "stdout": "fine\nVERDICT: APPROVE\n"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build("bad\n"), limited, limited, claude_fix, agy_review],
            lineup={"test_writer": [dict(CLAUDE, model="custom-writer", family="local")],
                    "builder": [CODEX, CLAUDE],
                    "reviewers": {"requirements_logic": [CODEX, agy]}})
    assert r.execute() == "merged"
    t = r.task()
    assert t["slots"]["fixer"]["family"] == "claude"
    assert t["slots"]["reviewer:requirements_logic"]["family"] == "gemini"
    assert len(r.log("codex")) == 3  # build + 2 rate-limited fix attempts; never as reviewer


def test_repeated_error_moves_builder_to_next_slot(make_manifest, repo, fake_path, monkeypatch):
    boom = {"cli": "codex", "exit": 1, "stderr": "boom"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), boom, boom, build(), review("APPROVE")],
            lineup={"builder": [dict(CODEX, model="gpt-a"), dict(CODEX, model="gpt-b")]})
    assert r.execute() == "merged"
    models = [row["argv"][row["argv"].index("-m") + 1] for row in r.log("codex")]
    assert models == ["gpt-a", "gpt-a", "gpt-b"]
    assert r.task()["rounds"] == 0


def test_repeated_error_moves_reviewer_to_next_slot(make_manifest, repo, fake_path, monkeypatch):
    boom = {"cli": "claude", "exit": 1, "stderr": "boom", "stdout": "VERDICT: APPROVE\n"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), boom, boom, review("APPROVE")],
            lineup={"reviewers": {"requirements_logic": [CLAUDE, dict(CLAUDE, model="sonnet")]}})
    assert r.execute() == "merged"
    models = [row["argv"][row["argv"].index("--model") + 1] for row in r.reviews()]
    assert models == ["opus", "opus", "sonnet"]
    assert r.task()["rounds"] == 0


def test_failed_goldfish_logs_kept(make_manifest, repo, fake_path, monkeypatch):
    # R16: both failed attempts survive the successful fallback with separate stream tails.
    size = 64 * 1024
    failures = []
    tails = []
    for attempt in ("first", "retry"):
        stdout = "x" * (size - len(attempt)) + attempt
        stderr = "y" * (size - len(attempt) - 4) + "boom" + attempt
        failures.append({"cli": "claude", "exit": 1, "stdout": "old-stdout" + stdout,
                         "stderr": "old-stderr" + stderr})
        tails.append((stdout, stderr))
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), *failures, review("APPROVE")],
            lineup={"reviewers": {"requirements_logic": [CLAUDE, dict(CLAUDE, model="sonnet")]}})
    assert r.execute() == "merged"
    folder = r.run_dir / "tasks" / "T1"
    logs = {p.name: p.read_text() for p in folder.glob("reviewer-requirements_logic-*.log")
            if p.stem.rsplit("-", 1)[-1].isdigit()}
    assert len(logs) == 2
    events = [ev for ev in r.store.load()["events"] if ev["task"] == "T1"]
    attempt_logs = []
    for stdout, stderr in tails:
        names = [name for name, body in logs.items() if stdout in body and stderr in body]
        assert len(names) == 1
        assert "old-stdout" not in logs[names[0]] and "old-stderr" not in logs[names[0]]
        assert any(names[0] in json.dumps(event) for event in events)
        attempt_logs.append(names[0])
    # The swap follows the second failed attempt.
    assert attempt_logs[-1] in json.dumps(r.task()["swaps"])


def test_verdict_only_counts_from_ok_run(make_manifest, repo, fake_path, monkeypatch):
    boom = {"cli": "claude", "exit": 1, "stderr": "boom", "stdout": "VERDICT: APPROVE\n"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), boom, boom],
            lineup={"reviewers": {"requirements_logic": [CLAUDE]}})
    assert r.execute() == "failed"  # an errored run's VERDICT line is not an approval
    assert "feature.txt" not in r.run_files()


def test_no_acceptance_tests_fails(make_manifest, repo, fake_path, monkeypatch):
    lazy = {"cli": "claude", "stdout": "nothing to do"}
    r = Run(make_manifest, repo, fake_path, monkeypatch, [lazy, build(), review("APPROVE")])
    assert r.execute() == "failed"
    assert "test-writer produced no acceptance tests" in r.task()["notes"]
    assert r.log("codex") == []


def test_empty_panel_fails(make_manifest, repo, fake_path, monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build()], panel=())
    assert r.execute() == "failed"
    assert "no reviewers in panel" in r.task()["notes"]
    assert "feature.txt" not in r.run_files()


def test_review_reports_saved_and_artifacts_unique_across_rebase(make_manifest, repo, fake_path,
                                                                 monkeypatch):
    junk = {"cli": "claude", "stdout": "hmm"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), junk, review("APPROVE"), review("APPROVE")])
    run_wt = paths(r.m)["run_wt"]
    real_review = r.pipe._review

    def review_then_move_run_branch(*a, **kw):
        out = real_review(*a, **kw)
        if len(r.reviews()) == 2:
            (run_wt / "other.txt").write_text("other\n")
            gitops.commit_all(run_wt, "other task", [])
        return out

    r.pipe._review = review_then_move_run_branch
    assert r.execute() == "merged"
    names = sorted(os.listdir(str(r.run_dir / "tasks" / "T1")))
    reviews = [n for n in names if n.startswith("review-")]
    diffs = [n for n in names if n.startswith("diff-")]
    assert len(reviews) == 3 and len(set(reviews)) == 3
    assert "review-0-0-requirements_logic.md" in reviews
    assert "review-0-1-requirements_logic.md" in reviews
    assert len(diffs) == 2
    assert "hmm" in (r.run_dir / "tasks" / "T1" / "review-0-0-requirements_logic.md").read_text()


def test_slots_exhausted_fails_with_note(make_manifest, repo, fake_path, monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build()],
            lineup={"reviewers": {"requirements_logic": [CODEX]}})
    assert r.execute() == "failed"
    assert "no independent model available for reviewer:requirements_logic" in r.task()["notes"]


def test_paths_and_branch_names(make_manifest):
    m = make_manifest(repo="/r")
    p = paths(m)
    assert p["run_branch"] == "lemma/20261206-demo"
    assert str(p["run_wt"]) == "/r/.lemma/worktrees/20261206-demo/_run"
    assert str(task_wt(m, "T1")) == "/r/.lemma/worktrees/20261206-demo/T1"
    assert task_branch(m, "T1").startswith("lemma/20261206-demo")


def test_render_ponytail_and_verdict_line():
    from lemma.prompts import render
    b = render("builder", task_brief="B", requirements="R", acceptance_files="A",
               submission_path=".lemma-submission.md", ponytail=True)
    assert "Keep it small" in b and "$" not in b
    assert "Keep it small" not in render("builder", ponytail=False)
    assert "Keep it small" not in render("test_writer", ponytail=True)
    for name in ("reviewer", "reviewer_blind"):
        assert render(name).rstrip("\n").splitlines()[-1] == \
            "End your answer with exactly one line: VERDICT: APPROVE or VERDICT: CHANGES"


def test_errored_builder_attempts_leave_no_edits(make_manifest, repo, fake_path, monkeypatch):
    """Each retry/fallback starts from the tree as it was before the call."""
    partial1 = {"cli": "codex", "exit": 1, "stderr": "boom",
                "write": {"junk1.txt": "half\n", "a.txt": "clobbered\n"}, "commit": True}
    partial2 = {"cli": "codex", "exit": 1, "stderr": "boom", "write": {"junk2.txt": "half\n"}}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), partial1, partial2, build(), review("APPROVE")],
            lineup={"builder": [dict(CODEX, model="gpt-a"), dict(CODEX, model="gpt-b")]})
    assert r.execute() == "merged"
    files = r.run_files()
    assert "junk1.txt" not in files and "junk2.txt" not in files
    assert r.show("a.txt") == "one"
    assert r.show("feature.txt") == "ok"
    # the retry and the fallback each saw a clean tree
    assert [("junk1.txt" in row["cwd_files"]) for row in r.log("codex")] == [False] * 3


def test_errored_fixer_attempts_leave_no_edits(make_manifest, repo, fake_path, monkeypatch):
    partial = {"cli": "codex", "exit": 1, "stderr": "boom", "write": {"junk.txt": "half\n"}}
    fix = {"cli": "codex", "write": {"docs.txt": "documented\n"}, "stdout": "fixed"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), review("CHANGES", "add docs"), partial, partial, fix,
             review("APPROVE")],
            lineup={"builder": [dict(CODEX, model="gpt-a"), dict(CODEX, model="gpt-b")]})
    assert r.execute() == "merged"
    assert "junk.txt" not in r.run_files()
    assert r.show("docs.txt") == "documented"
    assert r.show("feature.txt") == "ok"


def test_acceptance_tests_passing_early_is_recorded(make_manifest, repo, fake_path, monkeypatch):
    early = {"cli": "claude", "write": {"tests/acc.sh": "exit 0\n"}, "stdout": "wrote tests"}
    r = Run(make_manifest, repo, fake_path, monkeypatch, [early, build(), review("APPROVE")])
    assert r.execute() == "merged"
    assert r.task()["acc_passed_early"] is True


def test_acceptance_tests_failing_first_is_not_flagged(make_manifest, repo, fake_path,
                                                       monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build(), review("APPROVE")])
    assert r.execute() == "merged"
    assert r.task()["acc_passed_early"] is False


def test_ponytail_yields_to_lemma_rules():
    from lemma.prompts import render
    b = render("builder", ponytail=True)
    tail = b.split("Keep it small", 1)[1]
    assert "Lemma's rules win" in tail
    for word in ("test", "coverage", "lint", "validation"):
        assert word in tail


def test_pipeline_fills_default_limits(make_manifest, tmp_path):
    m = make_manifest()
    del m["limits"]
    pipe = TaskPipeline(m, None, None, tmp_path)
    assert pipe.timeout == 1800
    assert pipe.limits["task_rounds"] == 2 and pipe.limits["verdict_retries"] == 1


def test_degraded_single_family_runs_to_merged(make_manifest, repo, fake_path, monkeypatch):
    claude_tw = {"cli": "claude", "write": {"tests/acc.sh": ACC}, "stdout": "wrote tests"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [claude_tw, build(cli="claude"), review("APPROVE")],
            lineup={"test_writer": [CLAUDE], "builder": [CLAUDE]}, extra={"degraded": True})
    assert r.execute() == "merged"
    assert "degraded: one family does all writing (tests and code)" in r.task()["notes"]


def test_fallback_swaps_recorded_in_task_state(make_manifest, repo, fake_path, monkeypatch):
    a = dict(CODEX, model="gpt-a")
    b = dict(CODEX, model="gpt-b")
    limited = {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), limited, limited, build(), review("APPROVE")], lineup={"builder": [a, b]})
    assert r.execute() == "merged"
    assert r.task()["swaps"] == [{"role": "builder", "persona": None, "from": a, "to": b,
                                  "reason": "rate_limited",
                                  "logs": ["builder-1.log", "builder-2.log"]}]


def test_reviewer_may_read_only_the_task_dir_holding_the_diff(make_manifest, repo, fake_path,
                                                              monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build(), review("APPROVE")])
    assert r.execute() == "merged"
    argv = r.reviews()[0]["argv"]
    add = [argv[i + 1] for i, x in enumerate(argv) if x == "--add-dir"]
    assert len(add) == 1 and os.path.isfile(os.path.join(add[0], "diff.patch"))
    assert not add[0].startswith(str(task_wt(r.m, "T1")))


def test_cli_scratch_files_never_committed(make_manifest, repo, fake_path, monkeypatch):
    from lemma.pipeline import EXCLUDE
    assert ".claude/.cc-writes" in EXCLUDE and ".lemma-tmp/" in EXCLUDE
    junk = build()
    junk["write"] = dict(junk["write"], **{".claude/.cc-writes": "x\n",
                                          ".lemma-tmp/pytest-of-x/f": "x\n"})
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), junk, review("APPROVE")])
    assert r.execute() == "merged"
    files = r.run_files()
    assert ".claude/.cc-writes" not in files
    assert not any(f.startswith(".lemma-tmp/") for f in files)


AGY_REV = {"cli": "agy", "model": "gemini-3", "effort": "high", "family": "gemini"}
CLAUDE_TW = {"cli": "claude", "write": {"tests/acc.sh": ACC}, "stdout": "wrote tests"}


def test_degraded_never_lets_builder_family_review_when_another_exists(
        make_manifest, repo, fake_path, monkeypatch):
    # claude + agy: claude writes tests and code; the agy reviewer fails, the claude
    # fallback must not review claude's own work
    bad = {"cli": "agy", "exit": 1, "stderr": "boom"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [CLAUDE_TW, build(cli="claude"), bad, bad, review("APPROVE")],
            lineup={"test_writer": [CLAUDE], "builder": [CLAUDE],
                    "reviewers": {"requirements_logic": [AGY_REV, CLAUDE]}},
            extra={"degraded": True})
    r.execute()
    assert len(r.log("claude")) == 2  # test writer and builder only, no claude review


def test_degraded_true_single_family_reviews_itself(make_manifest, repo, fake_path, monkeypatch):
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [CLAUDE_TW, build(cli="claude"), review("APPROVE")],
            lineup={"test_writer": [CLAUDE], "builder": [CLAUDE],
                    "reviewers": {"requirements_logic": [CLAUDE]}},
            extra={"degraded": True})
    assert r.execute() == "merged"
    assert len(r.log("claude")) == 3


def test_reviewer_read_dir_holds_only_diff_and_submission(make_manifest, repo, fake_path,
                                                          monkeypatch):
    fix = {"cli": "codex", "write": {".lemma-submission.md": "fixed\n"}, "stdout": "fixed"}
    r = Run(make_manifest, repo, fake_path, monkeypatch,
            [tw(), build(), review("CHANGES", "fix it"), fix, review("APPROVE")])
    assert r.execute() == "merged"
    for row in r.reviews():
        argv = row["argv"]
        add = [argv[i + 1] for i, x in enumerate(argv) if x == "--add-dir"]
        assert len(add) == 1
        assert sorted(os.listdir(add[0])) == ["diff.patch", "submission.md"]
        assert os.path.join(add[0], "diff.patch") in row["stdin"]


def test_checks_get_env_without_secrets_and_worktree_tmpdir(make_manifest, repo, fake_path,
                                                            monkeypatch, tmp_path):
    monkeypatch.setenv("GITHUB_TOKEN", "secret-gh")
    monkeypatch.setenv("MY_API_KEY", "secret-key")
    monkeypatch.setenv("LEMMA_PLAIN_VAR", "kept")
    dump = tmp_path / "check-env.json"
    r = Run(make_manifest, repo, fake_path, monkeypatch, [tw(), build(), review("APPROVE")])
    r.m["checks"] = [{"name": "env", "cmd": "python3 -c 'import json,os,sys;"
                      "json.dump(dict(os.environ),open(sys.argv[1],\"w\"))' %s"
                      " && test -d \"$TMPDIR\" && sh tests/acc.sh" % dump}]
    assert r.execute() == "merged"
    env = json.loads(dump.read_text())
    assert "GITHUB_TOKEN" not in env and "MY_API_KEY" not in env
    assert env["LEMMA_PLAIN_VAR"] == "kept"
    assert Path(env["TMPDIR"]).parent == task_wt(r.m, "T1") / ".lemma-tmp"
    assert ".lemma-tmp/" not in "\n".join(r.run_files())


@pytest.fixture
def check_pipeline(make_manifest, repo, tmp_path):
    manifest = make_manifest(repo=str(repo))
    store = StateStore(tmp_path / "run")
    store.init(manifest, "hash")
    return TaskPipeline(manifest, store, Supervisor(), store.run_dir)


def test_checks_fresh_tmpdir_removed(check_pipeline, repo):
    """R3: Checks in a batch share a private directory, including on a failed batch."""
    mode_check = ('import os, stat; path = os.environ["TMPDIR"]; '
                  'assert stat.S_IMODE(os.stat(path).st_mode) == 0o700')
    root = repo / ".lemma-tmp"
    root.mkdir()
    keep = root / "existing"
    keep.touch()
    dirs = []
    for status in (0, 1):
        check_pipeline.m["checks"] = [
            {"name": "create", "cmd": '%s -E -c %s && touch "$TMPDIR/first"'
             % (shlex.quote(sys.executable), shlex.quote(mode_check))},
            {"name": "observe", "cmd": 'test -f "$TMPDIR/first" && echo "$TMPDIR" > observed'},
            {"name": "result", "cmd": "exit %d" % status},
        ]
        ok, message = check_pipeline._checks(repo)
        assert ok == (status == 0), message
        batch = Path((repo / "observed").read_text().strip())
        assert batch.parent == root and batch.name.startswith("check-")
        assert not batch.exists()
        assert keep.is_file()
        dirs.append(batch)
        (repo / "observed").unlink()
    assert dirs[0] != dirs[1]


def test_checks_refuse_symlinked_lemma_tmp(check_pipeline, repo, tmp_path):
    """R3: Reject a symlink before starting a check."""
    outside = tmp_path / "outside"
    outside.mkdir()
    (repo / ".lemma-tmp").symlink_to(outside, target_is_directory=True)
    check_pipeline.m["checks"] = [{"name": "probe", "cmd": "touch check-ran"}]
    ok, message = check_pipeline._checks(repo)
    assert not ok and ".lemma-tmp" in message
    assert not (repo / "check-ran").exists()
    assert list(outside.iterdir()) == []


def test_checks_refuse_regular_file_lemma_tmp(check_pipeline, repo):
    """R3: A regular file cannot serve as the temporary directory root."""
    (repo / ".lemma-tmp").touch()
    check_pipeline.m["checks"] = [{"name": "probe", "cmd": "touch check-ran"}]
    ok, message = check_pipeline._checks(repo)
    assert not ok and ".lemma-tmp" in message
    assert not (repo / "check-ran").exists()


def test_checks_log_cleanup_failure(check_pipeline, repo, monkeypatch, caplog, capsys):
    """R3: A failed directory removal leaves a log identifying the batch."""
    caplog.set_level("DEBUG")
    check_pipeline.m["checks"] = [{"name": "observe", "cmd": 'echo "$TMPDIR" > observed'}]
    real_rmdir = os.rmdir

    def fail_batch_removal(path, *args, **kwargs):
        if Path(path).name.startswith("check-"):
            raise PermissionError("simulated cleanup failure")
        return real_rmdir(path, *args, **kwargs)

    monkeypatch.setattr(os, "rmdir", fail_batch_removal)
    check_pipeline._checks(repo)
    batch = (repo / "observed").read_text().strip()
    events = [event["message"] for event in check_pipeline.store.load()["events"]]
    out, err = capsys.readouterr()
    assert batch in "\n".join(events + [caplog.text, out, err])


def test_check_env_sets_compose_project_name(make_manifest, repo, fake_path, monkeypatch,
                                             tmp_path):
    """R4: Every check runs with sanitized lowercase COMPOSE_PROJECT_NAME=lemma-<run_id>-<task_id>."""
    from lemma.scheduler import Scheduler

    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)

    def run_for(run_id, seen_file):
        tid = "T1.Sub_2"
        task = {"id": tid, "title": "first", "depends_on": [], "requirements": ["R1"],
                "risk": "routine", "brief": "make feature.txt say ok", "test_spec": "spec",
                "panel": ["requirements_logic"]}
        lu = {"test_writer": [CODEX], "builder": [CODEX],
              "reviewers": {"requirements_logic": [AGY_REV]}}
        cmd = ("%s -c 'import os,sys; open(sys.argv[1],\"a\").write("
               "os.environ.get(\"COMPOSE_PROJECT_NAME\",\"<missing>\")+\"\\n\")' '%s'"
               " && sh tests/acc.sh" % (shlex.quote(sys.executable), seen_file))
        manifest = make_manifest(
            repo=str(repo), run_id=run_id, checks=[{"name": "acc", "cmd": cmd}],
            degraded=True, merge="manual",  # keep the base unchanged for the second run
            tasks=[task], lineup={tid: lu, "_final": {"test_writer": [CODEX]}},
        )
        final_step = {"cli": "codex", "write": {"tests/test_final_%s.py" % run_id[:8]: "x = 1\n"},
                      "stdout": "integration"}
        env = fake_path([dict(tw(), cli="codex"), build(), dict(review("APPROVE"), cli="agy"),
                         final_step])
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        run_dir = tmp_path / ("rd-" + run_id)
        store = StateStore(run_dir)
        store.init(manifest, "hash")
        assert Scheduler(manifest, store, Supervisor(), run_dir, backoff_s=0).run() == "complete"
        return seen_file.read_text(encoding="utf-8").splitlines()

    seen_a = run_for("20261208-Plan.4_Final", tmp_path / "seen-a.txt")
    assert seen_a == [
        "lemma-20261208-plan-4_final-t1-sub_2",
        "lemma-20261208-plan-4_final-t1-sub_2",
        "lemma-20261208-plan-4_final-_final",
    ]

    seen_b = run_for("20261208-Other.Run", tmp_path / "seen-b.txt")
    assert seen_b == [
        "lemma-20261208-other-run-t1-sub_2",
        "lemma-20261208-other-run-t1-sub_2",
        "lemma-20261208-other-run-_final",
    ]
    assert set(seen_a).isdisjoint(seen_b)


def test_user_compose_project_name_kept(make_manifest, repo, fake_path, monkeypatch, tmp_path):
    """R4: An existing COMPOSE_PROJECT_NAME in the user's environment is preserved verbatim."""
    seen = tmp_path / "seen-user.txt"
    cmd = ("%s -c 'import os,sys; open(sys.argv[1],\"a\").write("
           "os.environ.get(\"COMPOSE_PROJECT_NAME\",\"<missing>\")+\"\\n\")' '%s'"
           " && sh tests/acc.sh" % (shlex.quote(sys.executable), seen))

    def run_for(run_id):
        run = Run(make_manifest, repo, fake_path, monkeypatch,
                  [dict(tw(), cli="codex"), build(), dict(review("APPROVE"), cli="agy")],
                  lineup={"test_writer": [CODEX], "builder": [CODEX],
                          "reviewers": {"requirements_logic": [AGY_REV]}},
                  extra={"run_id": run_id, "degraded": True})
        run.m["checks"] = [{"name": "acc", "cmd": cmd}]
        assert run.execute() == "merged"

    monkeypatch.setenv("COMPOSE_PROJECT_NAME", "Custom_User.Project")
    run_for("20261208-UserKeep")
    assert seen.read_text(encoding="utf-8").splitlines() == [
        "Custom_User.Project",
        "Custom_User.Project",
    ]

    seen.unlink()
    monkeypatch.delenv("COMPOSE_PROJECT_NAME", raising=False)
    run_for("20261208-DefaultName")
    assert seen.read_text(encoding="utf-8").splitlines() == [
        "lemma-20261208-defaultname-t1",
        "lemma-20261208-defaultname-t1",
    ]


def test_lemma_notes_never_committed_and_removed_after_role(make_manifest, repo, fake_path,
                                                            monkeypatch, tmp_path):
    """[R2] .lemma-notes.md is excluded from commits and deleted after each edit role finishes, on success or failure."""
    from lemma.pipeline import EXCLUDE
    from lemma.scheduler import Scheduler

    assert ".lemma-notes.md" in EXCLUDE

    # Direct commit_all check: even if .lemma-notes.md is on disk, EXCLUDE keeps it out of commits.
    probe_wt = repo / ".lemma" / "worktrees" / "probe" / "T1"
    gitops.add_worktree(repo, probe_wt, "lemma/probe--T1", "main")
    (probe_wt / "kept.txt").write_text("kept\n", encoding="utf-8")
    (probe_wt / ".lemma-notes.md").write_text("do not commit\n", encoding="utf-8")
    probe_sha = gitops.commit_all(probe_wt, "probe commit", EXCLUDE)
    assert gitops.changed_files(repo, "main", probe_sha) == ["kept.txt"]
    gitops.remove_worktree(repo, probe_wt, delete_branch="lemma/probe--T1")

    # Full run across test_writer, builder (with 429 handoff), fixer, and final test_writer:
    # .lemma-notes.md survives mid-chain handoff, is removed when each role finishes, and never commits.
    gpt_a = dict(CODEX, model="gpt-a")
    gpt_b = dict(CODEX, model="gpt-b")
    task = {"id": "T1", "title": "first", "depends_on": [], "requirements": ["R1"],
            "risk": "routine", "brief": "make feature.txt say ok", "test_spec": "spec",
            "panel": ["requirements_logic"]}
    lu = {"test_writer": [CLAUDE], "builder": [gpt_a, gpt_b],
          "reviewers": {"requirements_logic": [AGY_REV]}}
    manifest = make_manifest(
        repo=str(repo), run_id="20261209-notes-ok", merge="manual",
        checks=[{"name": "acc", "cmd": "sh tests/acc.sh"}],
        tasks=[task], lineup={"T1": lu, "_final": {"test_writer": [gpt_b]}},
    )
    scenario = [
        {"cli": "claude", "write": {"tests/acc.sh": ACC, ".lemma-notes.md": "tw notes\n"},
         "stdout": "wrote tests"},
        {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded",
         "write": {"part.txt": "p1\n", ".lemma-notes.md": "builder progress\n"}},
        {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded"},
        {"cli": "codex", "write": {"feature.txt": "ok\n", ".lemma-submission.md": "built\n",
                                   ".lemma-notes.md": "builder done\n"}, "stdout": "built"},
        {"cli": "agy", "stdout": "add docs\nVERDICT: CHANGES\n"},
        {"cli": "codex", "write": {"docs.txt": "doc\n", ".lemma-submission.md": "fixed\n",
                                   ".lemma-notes.md": "fixer done\n"}, "stdout": "fixed"},
        {"cli": "agy", "stdout": "good\nVERDICT: APPROVE\n"},
        {"cli": "codex", "write": {"tests/test_final_notes.py": "x = 1\n",
                                   ".lemma-notes.md": "final notes\n"}, "stdout": "integration"},
    ]
    env = fake_path(scenario)
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    run_dir = tmp_path / "rd-notes-ok"
    store = StateStore(run_dir)
    store.init(manifest, "hash")
    sched = Scheduler(manifest, store, Supervisor(), run_dir, backoff_s=0)
    assert sched.run() == "complete"

    rows = [json.loads(line) for line in Path(env["LEMMA_FAKE_LOG"]).read_text().splitlines()]
    codex_rows = [r for r in rows if r["cli"] == "codex"]
    agy_rows = [r for r in rows if r["cli"] == "agy"]

    # test_writer's .lemma-notes.md was deleted before builder started:
    assert ".lemma-notes.md" not in codex_rows[0]["cwd_files"]
    # builder's .lemma-notes.md survived across 429 retry and fallback within builder's chain:
    assert ".lemma-notes.md" in codex_rows[1]["cwd_files"]
    assert ".lemma-notes.md" in codex_rows[2]["cwd_files"]
    # builder's and fixer's .lemma-notes.md were deleted once each role finished:
    assert ".lemma-notes.md" not in agy_rows[0]["cwd_files"]
    assert ".lemma-notes.md" not in codex_rows[3]["cwd_files"]
    assert ".lemma-notes.md" not in agy_rows[1]["cwd_files"]
    # final test_writer's .lemma-notes.md was deleted once final_gate's role call finished:
    assert sched.run_wt.exists()
    assert not (sched.run_wt / ".lemma-notes.md").exists()

    committed = gitops.git(repo, "log", "--all", "--name-only", "--format=").splitlines()
    assert ".lemma-notes.md" not in committed

    # Failure path: when an edit role's attempt chain exhausts all slots, .lemma-notes.md is still removed.
    fail_run = Run(
        make_manifest, repo, fake_path, monkeypatch,
        [
            tw(),
            {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded",
             "write": {".lemma-notes.md": "unfinished notes\n"}},
            {"cli": "codex", "exit": 1, "stderr": "429 rate limit exceeded"},
        ],
        lineup={"builder": [gpt_a]},
        extra={"run_id": "20261209-notes-fail"},
    )
    assert fail_run.execute() == "failed"
    failed_wt = task_wt(fail_run.m, "T1")
    assert failed_wt.exists()
    assert ".lemma-notes.md" in fail_run.log("codex")[1]["cwd_files"]
    assert not (failed_wt / ".lemma-notes.md").exists()
