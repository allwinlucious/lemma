import json
import subprocess

from lemma import gitops
from lemma.pipeline import paths
from lemma.proc import Supervisor
from lemma.scheduler import Scheduler
from lemma.state import StateStore

CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}
AGY = {"cli": "agy", "model": "gemini-3", "effort": "high", "family": "gemini"}
CHECK = 'for f in tests/*.sh; do [ -f "$f" ] || continue; sh "$f" || exit 1; done'


def acc(tid):
    return ('grep -q ok f%s.txt 2>/dev/null || { echo "ACC-FAIL %s"; exit 1; }\n' % (tid, tid))


def ok_task(tid):
    """Scenario steps for a task that gets merged."""
    return [{"cli": "claude", "write": {"tests/acc_%s.sh" % tid: acc(tid)}, "stdout": "tests"},
            {"cli": "codex", "write": {"f%s.txt" % tid: "ok\n"}, "stdout": "built"},
            {"cli": "agy", "stdout": "fine\nVERDICT: APPROVE\n"}]


def no_tests_task():
    """Scenario steps for a task whose test-writer writes nothing: the task fails."""
    return [{"cli": "claude", "stdout": "nothing"}]


def final_tw(passing=True):
    body = "exit 0\n" if passing else 'echo "INT-FAIL"; exit 1\n'
    return {"cli": "codex", "write": {"tests/integration.sh": body}, "stdout": "integration"}


class Sched:
    def __init__(self, make_manifest, repo, fake_path, monkeypatch, scenario, deps=None,
                 final_slots=None, **overrides):
        deps = deps or {}
        ids = overrides.pop("ids", ["T1"])
        tasks, lineup = [], {}
        for tid in ids:
            tasks.append({"id": tid, "title": tid, "depends_on": deps.get(tid, []),
                          "requirements": ["R1"], "risk": "routine", "brief": "make it ok",
                          "test_spec": "spec", "panel": ["requirements_logic"]})
            lineup[tid] = {"test_writer": [CLAUDE], "builder": [CODEX],
                           "reviewers": {"requirements_logic": [AGY]}}
        lineup["_final"] = {"test_writer": final_slots or [CODEX]}
        self.m = make_manifest(repo=str(repo), checks=[{"name": "acc", "cmd": CHECK}],
                               tasks=tasks, lineup=lineup, **overrides)
        env = fake_path(scenario)
        for k, v in env.items():
            monkeypatch.setenv(k, v)
        self.log_path = env["LEMMA_FAKE_LOG"]
        self.repo = repo
        p = paths(self.m)
        self.run_branch, self.run_wt = p["run_branch"], p["run_wt"]
        self.run_dir = repo / ".lemma" / "runs" / self.m["run_id"]
        self.store = StateStore(self.run_dir)
        self.store.init(self.m, "hash")
        self.sched = Scheduler(self.m, self.store, Supervisor(), self.run_dir, backoff_s=0)

    def log(self, cli=None):
        try:
            with open(self.log_path) as f:
                rows = [json.loads(l) for l in f if l.strip()]
        except FileNotFoundError:
            return []
        return [r for r in rows if cli is None or r["cli"] == cli]

    def state(self):
        return self.store.load()

    def branch_exists(self, b):
        return gitops.git(self.repo, "branch", "--list", b) != ""

    def show(self, ref, path):
        return gitops.git(self.repo, "show", "%s:%s" % (ref, path), check=False)


def git(repo, *a):
    return subprocess.run(["git", "-C", str(repo), *a], check=True, capture_output=True,
                          text=True).stdout.strip()


def test_dependent_of_failed_task_is_blocked_and_independent_runs(make_manifest, repo, fake_path,
                                                                 monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, no_tests_task() + ok_task("T3"),
              ids=["T1", "T2", "T3"], deps={"T2": ["T1"]})
    main_before = gitops.head(repo, "main")
    assert s.sched.run() == "partial"
    st = s.state()
    assert st["tasks"]["T1"]["state"] == "failed"
    assert st["tasks"]["T2"]["state"] == "blocked"
    assert any("T1" in n for n in st["tasks"]["T2"]["notes"])
    assert st["tasks"]["T3"]["state"] == "merged"
    assert st["result"] == "partial"
    assert s.show(s.run_branch, "fT3.txt") == "ok"
    assert gitops.head(repo, "main") == main_before  # no gate, no final merge
    assert len(s.log("claude")) == 2  # T2 never started


def test_final_gate_failure_prevents_final_merge(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw(False)])
    main_before = gitops.head(repo, "main")
    assert s.sched.run() == "failed"
    st = s.state()
    assert st["final"]["state"] == "failed"
    assert st["result"] == "failed"
    assert "INT-FAIL" in (s.run_dir / "final-gate.txt").read_text()
    assert gitops.head(repo, "main") == main_before
    assert s.branch_exists(s.run_branch)
    assert "tests/integration.sh" in gitops.git(repo, "ls-tree", "-r", "--name-only",
                                                s.run_branch)
    assert gitops.git(repo, "log", "-1", "--format=%s", s.run_branch) == \
        "lemma(final): integration tests"


def test_final_merge_when_base_not_checked_out(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    # the lead is claude: the claude slot is skipped for the integration test-writer
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()],
              final_slots=[CLAUDE, CODEX])
    assert s.sched.run() == "complete"
    st = s.state()
    assert st["final"]["state"] == "passed"
    assert st["final"]["merge"] == "merged"
    assert st["result"] == "complete"
    assert st["intent"] is None
    assert s.show("main", "fT1.txt") == "ok"
    assert s.show("main", "tests/integration.sh") == "exit 0"
    assert len(s.log("claude")) == 1  # the review only
    assert not s.run_wt.exists()
    assert not s.branch_exists(s.run_branch)
    assert not (repo / ".lemma" / "worktrees" / s.m["run_id"] / "_base").exists()
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "other"


def test_final_merge_left_when_base_checked_out(make_manifest, repo, fake_path, monkeypatch):
    (repo / "a.txt").write_text("uncommitted\n")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    main_before = gitops.head(repo, "main")
    assert s.sched.run() == "complete"
    st = s.state()
    assert st["final"]["merge"] == "left"
    assert st["final"]["merge_command"] == "git merge --no-ff %s" % s.run_branch
    assert gitops.head(repo, "main") == main_before
    assert (repo / "a.txt").read_text() == "uncommitted\n"
    assert git(repo, "status", "--porcelain") == "M a.txt"
    assert s.branch_exists(s.run_branch)
    assert s.show(s.run_branch, "fT1.txt") == "ok"


def test_manual_merge_mode_leaves_run_branch(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()],
              merge="manual")
    main_before = gitops.head(repo, "main")
    assert s.sched.run() == "complete"
    assert s.state()["final"]["merge"] == "left"
    assert gitops.head(repo, "main") == main_before
    assert s.branch_exists(s.run_branch)
    assert s.run_wt.exists()


def test_run_twice_on_completed_run_does_nothing_new(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    assert s.sched.run() == "complete"
    main_after, calls, events = gitops.head(repo, "main"), len(s.log()), len(s.state()["events"])
    assert s.sched.run() == "complete"
    assert gitops.head(repo, "main") == main_after
    assert len(s.log()) == calls
    assert len(s.state()["events"]) == events
    assert not s.branch_exists(s.run_branch)
    assert not s.run_wt.exists()


def test_rerun_after_partial_skips_terminal_tasks(make_manifest, repo, fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, no_tests_task() + ok_task("T3"),
              ids=["T1", "T2", "T3"], deps={"T2": ["T1"]})
    assert s.sched.run() == "partial"
    calls, run_head = len(s.log()), gitops.head(repo, s.run_branch)
    notes = s.state()["tasks"]["T2"]["notes"]
    assert s.sched.run() == "partial"  # reuses the run worktree, re-runs nothing
    assert len(s.log()) == calls
    assert gitops.head(repo, s.run_branch) == run_head
    assert s.state()["tasks"]["T2"]["notes"] == notes


def test_final_gate_fails_when_no_integration_tests_written(make_manifest, repo, fake_path,
                                                            monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch,
              ok_task("T1") + [{"cli": "codex", "stdout": "nothing to add"}])
    main_before = gitops.head(repo, "main")
    assert s.sched.run() == "failed"
    assert s.state()["final"]["state"] == "failed"
    assert "no integration tests written" in (s.run_dir / "final-gate.txt").read_text()
    assert gitops.head(repo, "main") == main_before
    assert s.branch_exists(s.run_branch)


def test_rerun_after_merge_clears_stale_intent(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    assert s.sched.run() == "complete"
    s.store.record_intent("merge_final", base="main")  # crash before clear_intent
    assert s.sched.run() == "complete"
    assert s.store.intent() is None


def test_merge_reason_recorded_when_left(make_manifest, repo, fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    assert s.sched.run() == "complete"
    assert s.state()["final"]["merge_reason"] == "base checked out"


def test_manual_merge_reason(make_manifest, repo, fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()],
              merge="manual")
    assert s.sched.run() == "complete"
    assert s.state()["final"]["merge_reason"] == "manual"


def test_final_merge_conflict_leaves_run_branch(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    gate = s.sched.final_gate

    def gate_then_move_main():
        ok = gate()
        tmp = repo.parent / "mainwt"
        git(repo, "worktree", "add", "-q", str(tmp), "main")
        (tmp / "fT1.txt").write_text("conflict\n")
        git(tmp, "add", "-A")
        git(tmp, "commit", "-q", "-m", "user change")
        git(repo, "worktree", "remove", str(tmp))
        return ok
    s.sched.final_gate = gate_then_move_main
    # base moving is caught before merging; pretend it raced past that check
    monkeypatch.setattr(gitops, "is_ancestor", lambda *a: True)
    assert s.sched.run() == "complete"
    st = s.state()
    assert st["final"]["merge"] == "left"
    assert st["final"]["merge_reason"] == "merge conflict"
    assert st["intent"] is None
    assert s.show("main", "fT1.txt") == "conflict"
    assert s.branch_exists(s.run_branch)
    assert not (repo / ".lemma" / "worktrees" / s.m["run_id"] / "_base").exists()


def test_base_worktree_add_failure_leaves_run_branch(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    real = gitops.git

    def flaky(r, *args, **kw):
        if args[:2] == ("worktree", "add") and any(a.endswith("_base") for a in args):
            raise gitops.GitError("boom")
        return real(r, *args, **kw)
    monkeypatch.setattr(gitops, "git", flaky)
    main_before = gitops.head(repo, "main")
    assert s.sched.run() == "complete"
    st = s.state()
    assert st["final"]["merge"] == "left"
    assert st["final"]["merge_reason"] == "worktree add failed"
    assert st["intent"] is None
    assert gitops.head(repo, "main") == main_before
    assert s.branch_exists(s.run_branch)


def _commit_on_main(repo, path, text):
    tmp = repo.parent / "mainwt"
    git(repo, "worktree", "add", "-q", str(tmp), "main")
    (tmp / path).write_text(text)
    git(tmp, "add", "-A")
    git(tmp, "commit", "-q", "-m", "user change")
    git(repo, "worktree", "remove", str(tmp))


def test_base_moved_before_final_merge_is_left_for_reverify(make_manifest, repo, fake_path,
                                                            monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    gate = s.sched.final_gate

    def gate_then_move_main():
        ok = gate()
        _commit_on_main(repo, "unrelated.txt", "user\n")  # merges cleanly, but unverified
        return ok
    s.sched.final_gate = gate_then_move_main
    assert s.sched.run() == "complete"
    st = s.state()
    assert st["final"]["merge"] == "left"
    assert st["final"]["merge_reason"] == "base moved; re-verify"
    assert st["final"]["merge_command"] == "git merge --no-ff %s" % s.run_branch
    assert st["intent"] is None
    assert s.show("main", "fT1.txt") == ""  # not merged
    assert s.branch_exists(s.run_branch)


def test_final_gate_fails_when_test_writer_modifies_existing_files(make_manifest, repo,
                                                                   fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    sneaky = {"cli": "codex", "write": {"tests/integration.sh": "exit 0\n", "fT1.txt": "ok\n\n"},
              "delete": ["a.txt"], "stdout": "integration"}
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [sneaky])
    main_before = gitops.head(repo, "main")
    assert s.sched.run() == "failed"
    assert s.state()["final"]["state"] == "failed"
    report = (s.run_dir / "final-gate.txt").read_text()
    assert "M\tfT1.txt" in report and "D\ta.txt" in report
    assert "A\ttests/integration.sh" in report
    assert gitops.head(repo, "main") == main_before


def test_final_gate_report_lists_added_files(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    assert s.sched.run() == "complete"
    report = (s.run_dir / "final-gate.txt").read_text()
    assert "A\ttests/integration.sh" in report
    assert "all checks passed" in report


def test_final_gate_writer_error_resets_run_worktree(make_manifest, repo, fake_path,
                                                     monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    partial = {"cli": "codex", "exit": 1, "stderr": "boom", "write": {"junk.txt": "half\n"}}
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [partial, final_tw()])
    assert s.sched.run() == "complete"
    assert s.show("main", "tests/integration.sh") == "exit 0"
    assert s.show("main", "junk.txt") == ""  # the failed attempt's edits never committed
    report = (s.run_dir / "final-gate.txt").read_text()
    assert "junk.txt" not in report


def test_final_writer_new_non_test_file_fails_gate(make_manifest, repo, fake_path, monkeypatch):
    """R8: Final integration-test writer may only add test files and fixtures under test dirs."""
    git(repo, "checkout", "-q", "-b", "other")
    main_before = gitops.head(repo, "main")

    for run_id, bad_path in (("20261206-src", "src/sneaky.py"),
                             ("20261206-root", "helper.py")):
        sneaky = {"cli": "codex",
                  "write": {"tests/integration.sh": "exit 0\n", bad_path: "x = 1\n"},
                  "stdout": "integration"}
        s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [sneaky],
                  run_id=run_id)
        assert s.sched.run() == "failed"
        st = s.state()
        assert st["final"]["state"] == "failed"
        assert st["result"] == "failed"
        report = (s.run_dir / "final-gate.txt").read_text()
        assert bad_path in report
        assert gitops.head(repo, "main") == main_before
        assert s.show("main", bad_path) == ""

    allowed = {
        "cli": "codex",
        "write": {
            "tests/integration.sh": "exit 0\n",
            "tests/fixtures/data.json": "{}\n",
            "test/fixtures/sample.txt": "ok\n",
            "pkg/test_extra.py": "def test_ok(): pass\n",
            "pkg/extra_test.go": "package pkg\n",
            "web/app.test.js": "export {};\n",
            "web/app.spec.ts": "export {};\n",
        },
        "stdout": "integration",
    }
    s_ok = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [allowed],
                 run_id="20261206-allowed")
    assert s_ok.sched.run() == "complete"
    assert s_ok.state()["final"]["state"] == "passed"
    assert s_ok.show("main", "pkg/test_extra.py") != ""
    assert s_ok.show("main", "test/fixtures/sample.txt") == "ok"
