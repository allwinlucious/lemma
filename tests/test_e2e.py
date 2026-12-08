"""End-to-end: the real `python -m lemma` CLI as a subprocess, fake goldfish CLIs, real git."""
import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lemma import cli, gitops

from test_cli import assert_lock_released
from test_scheduler import AGY, CHECK, CLAUDE, CODEX, git

SCENARIOS = Path(__file__).parent / "scenarios"
RUN_ID = "20261206-e2e"
RUN_BRANCH = "lemma/" + RUN_ID


def scenario(name):
    return json.loads((SCENARIOS / ("%s.json" % name)).read_text())


def manifest(make_manifest, repo, tasks, **kw):
    """tasks: [(id, requirement, depends_on)]."""
    reqs = sorted({r for _, r, _ in tasks})
    return make_manifest(
        run_id=RUN_ID, repo=str(repo), checks=[{"name": "acc", "cmd": CHECK}],
        requirements=[{"id": r, "text": "requirement %s" % r} for r in reqs],
        tasks=[{"id": tid, "title": tid, "depends_on": deps, "requirements": [req],
                "risk": "routine", "brief": "make it ok", "test_spec": "spec",
                "panel": ["requirements_logic"]} for tid, req, deps in tasks],
        lineup=dict({tid: {"test_writer": [AGY], "builder": [CODEX],
                           "reviewers": {"requirements_logic": [CLAUDE]}}
                     for tid, _, _ in tasks}, _final={"test_writer": [CODEX]}),
        **kw)


class E2E:
    def __init__(self, tmp_path, repo, fake_path, m, steps):
        self.tmp_path, self.repo, self.m = tmp_path, repo, m
        self.fake_path = fake_path
        self.env = dict(os.environ, LEMMA_BACKOFF_S="0",
                        PYTHONPATH=str(Path(cli.__file__).resolve().parents[1]))
        self.use(steps)
        self.manifest_path = tmp_path / "run.json"
        self.manifest_path.write_text(json.dumps(m))
        self.run_dir = repo / ".lemma" / "runs" / m["run_id"]

    def use(self, steps):
        """Point the fake CLIs at a fresh scenario (step counters reset)."""
        self.env.update(self.fake_path(steps))
        idx = Path(self.env["LEMMA_FAKE_SCENARIO"] + ".idx")
        if idx.exists():
            idx.unlink()

    def argv(self, *args):
        return [sys.executable, "-m", "lemma"] + list(args)

    def run(self):
        return self._call("run", "--manifest", str(self.manifest_path))

    def resume(self):
        return self._call("resume", "--run-dir", str(self.run_dir))

    def _call(self, *args):
        return subprocess.run(self.argv(*args), env=self.env, capture_output=True, text=True,
                              timeout=120)

    def state(self):
        return json.loads((self.run_dir / "state.json").read_text())

    def report(self):
        return (self.run_dir / "report.md").read_text()


def gone(pid):
    """True once pid no longer runs (missing, or a zombie awaiting its reaper)."""
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    except PermissionError:
        return False
    try:
        with open("/proc/%d/stat" % pid) as f:
            return f.read().rsplit(")", 1)[1].split()[0] == "Z"
    except OSError:
        return False


def wait_for(cond, timeout, what):
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if cond():
            return
        time.sleep(0.05)
    raise AssertionError("timed out after %ss waiting for %s" % (timeout, what))


def children_of(ppid):
    out = []
    for d in os.listdir("/proc"):
        if not d.isdigit():
            continue
        try:
            with open("/proc/%s/stat" % d) as f:
                fields = f.read().rsplit(")", 1)[1].split()
        except OSError:
            continue
        if int(fields[1]) == ppid:
            out.append(int(d))
    return out


def test_e2e_two_tasks_success_auto_merged(make_manifest, repo, fake_path, tmp_path):
    git(repo, "checkout", "-q", "-b", "other")  # base not checked out: auto merge allowed
    m = manifest(make_manifest, repo, [("T1", "R1", []), ("T2", "R2", [])])
    e = E2E(tmp_path, repo, fake_path, m, scenario("two_tasks_success"))
    p = e.run()
    assert p.returncode == 0, p.stderr
    assert gitops.git(repo, "show", "main:fT1.txt") == "ok"
    assert gitops.git(repo, "show", "main:fT2.txt") == "ok"
    st = e.state()
    assert st["result"] == "complete" and st["final"]["merge"] == "merged"
    report = e.report()
    assert "- Result: complete" in report
    assert "| R1 | T1 | tests/acc_T1.sh | proven |" in report
    assert "| R2 | T2 | tests/acc_T2.sh | proven |" in report
    assert not (repo / ".lemma" / "worktrees" / RUN_ID).exists() or \
        not any((repo / ".lemma" / "worktrees" / RUN_ID).iterdir())
    assert git(repo, "branch", "--list", "lemma/*") == ""
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "other"


@pytest.mark.skipif(not os.path.isdir("/proc"), reason="needs /proc (runs in Docker)")
def test_e2e_session_killed_leaves_no_processes(make_manifest, repo, fake_path, tmp_path):
    pidfile = tmp_path / "builder.pid"
    m = manifest(make_manifest, repo, [("T1", "R1", [])])
    first = scenario("session_resume")
    first[1] = {"cli": "codex", "sleep": 300, "pidfile": str(pidfile)}  # builder hangs
    e = E2E(tmp_path, repo, fake_path, m, first[:2])
    cmd = " ".join("'%s'" % a.replace("'", "'\\''")
                   for a in e.argv("run", "--manifest", str(e.manifest_path)))
    errlog = open(str(tmp_path / "runner.err"), "w")
    # `; :` keeps sh from exec-ing python, so sh really is the runner's parent (the "session")
    session = subprocess.Popen(["sh", "-c", cmd + "; :"], env=e.env,
                               stdout=subprocess.DEVNULL, stderr=errlog)
    try:
        wait_for(lambda: pidfile.exists() and pidfile.read_text().strip(), 60,
                 "the builder to start")
        builder = int(pidfile.read_text())
        runners = children_of(session.pid)
        assert len(runners) == 1, runners
        runner = runners[0]
        assert not gone(builder)

        session.send_signal(signal.SIGKILL)
        session.wait()
        wait_for(lambda: gone(builder), 10, "the builder %d to die" % builder)
        wait_for(lambda: gone(runner), 10, "the runner %d to exit" % runner)
    finally:
        errlog.close()
        if session.poll() is None:
            session.kill()
            session.wait()
    assert e.state()["tasks"]["T1"]["state"] not in ("merged", "failed", "blocked")

    e.use(scenario("session_resume"))
    p = e.resume()
    assert p.returncode == 0, p.stderr + (tmp_path / "runner.err").read_text()
    st = e.state()
    assert st["result"] == "complete"
    assert st["tasks"]["T1"]["state"] == "merged"
    assert gitops.git(repo, "show", "%s:fT1.txt" % RUN_BRANCH) == "ok"
    assert_lock_released(e.run_dir)


def test_e2e_user_checkout_untouched(make_manifest, repo, fake_path, tmp_path):
    (repo / "a.txt").write_text("my uncommitted edit\n")  # the user is on main, mid-edit
    main_before = gitops.head(repo, "main")
    m = manifest(make_manifest, repo, [("T1", "R1", [])])
    e = E2E(tmp_path, repo, fake_path, m, scenario("user_checkout"))
    p = e.run()
    assert p.returncode == 0, p.stderr
    assert (repo / "a.txt").read_text() == "my uncommitted edit\n"
    assert git(repo, "status", "--porcelain") == "M a.txt"
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert gitops.head(repo, "main") == main_before
    assert e.state()["final"]["merge"] == "left"
    assert "git merge --no-ff %s" % RUN_BRANCH in e.report()
    assert gitops.git(repo, "show", "%s:fT1.txt" % RUN_BRANCH) == "ok"


def test_e2e_budget_exhausted_partial(make_manifest, repo, fake_path, tmp_path):
    main_before = gitops.head(repo, "main")
    m = manifest(make_manifest, repo, [("T1", "R1", []), ("T2", "R2", ["T1"])])
    e = E2E(tmp_path, repo, fake_path, m, scenario("budget_exhausted"))
    p = e.run()
    assert p.returncode == 1, p.stderr
    st = e.state()
    assert st["tasks"]["T1"]["state"] == "failed"
    assert any("round budget exhausted" in n for n in st["tasks"]["T1"]["notes"])
    assert st["tasks"]["T2"]["state"] == "blocked"
    assert st["result"] == "failed"  # nothing merged; exit 1 covers partial and failed
    wt = repo / ".lemma" / "worktrees" / RUN_ID / "T1"
    report = e.report()
    assert "- Result: failed" in report
    assert "- task T1 worktree: `%s`" % wt in report
    assert wt.is_dir() and (wt / "fT1.txt").read_text() == "bad\n"
    assert gitops.head(repo, "main") == main_before
