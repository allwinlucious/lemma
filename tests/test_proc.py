import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

from lemma import proc as proc_mod
from lemma.proc import Result, Supervisor

RUNNER_DIR = str(Path(__file__).resolve().parent.parent / "runner")

HELPER = """\
import os, sys
sys.path.insert(0, {runner!r})
from pathlib import Path
from lemma.proc import Supervisor
sup = Supervisor(parent_pid=os.getppid(), poll_s=0.2)
sup.install()
here = Path(__file__).resolve().parent
sup.shell("sleep 300 & echo $! > " + str(here / "pidfile") + "; wait", here, 600)
"""


def _alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    try:  # an unreaped zombie still answers kill(0); count it as gone
        status = Path("/proc/%d/status" % pid).read_text()
    except OSError:
        return True
    return "\nState:\tZ" not in status


def _wait_gone(pids, deadline_s):
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        if not any(_alive(p) for p in pids):
            return True
        time.sleep(0.05)
    return not any(_alive(p) for p in pids)


def _wait_pid_in(path, deadline_s=10):
    end = time.monotonic() + deadline_s
    while time.monotonic() < end:
        if path.exists():
            text = path.read_text().strip()
            if text:
                return int(text)
        time.sleep(0.05)
    raise AssertionError("no pid written to %s" % path)


def _write_helper(tmp_path):
    helper = tmp_path / "helper.py"
    helper.write_text(HELPER.format(runner=RUNNER_DIR))
    return helper


def test_run_captures_output_and_exit(tmp_path):
    r = Supervisor().run(["sh", "-c", "echo out; echo err >&2; exit 3"], tmp_path, 10)
    assert isinstance(r, Result)
    assert r.exit_code == 3
    assert r.stdout == "out\n"
    assert r.stderr == "err\n"
    assert r.timed_out is False
    assert r.duration_s >= 0


def test_run_passes_stdin_env_and_cwd(tmp_path):
    r = Supervisor().run(["sh", "-c", "cat; echo $LEMMA_X; pwd"], tmp_path, 10,
                         stdin="hi\n", env={"LEMMA_X": "yes"})
    assert r.stdout.splitlines() == ["hi", "yes", str(tmp_path.resolve())]


def test_timeout_kills_grandchildren(tmp_path):
    pidfile = tmp_path / "pidfile"
    r = Supervisor().shell("sleep 300 & echo $! > pidfile; wait", tmp_path, 1)
    assert r.timed_out is True
    pid = int(pidfile.read_text())
    assert _wait_gone([pid], 7)


def test_non_utf8_output_is_replaced_not_raised(tmp_path):
    r = Supervisor().shell(r"printf '\377\376 ok'", tmp_path, 10)
    assert "ok" in r.stdout
    assert r.exit_code == 0


def test_kill_all_is_idempotent_with_nothing_running():
    sup = Supervisor()
    sup.kill_all()
    sup.kill_all()


def test_parent_death_kills_children(tmp_path):
    helper = _write_helper(tmp_path)
    inter = subprocess.Popen(
        ["sh", "-c", "%s %s & echo $! > hpid; wait" % (sys.executable, helper)],
        cwd=str(tmp_path))
    try:
        hpid = _wait_pid_in(tmp_path / "hpid")
        spid = _wait_pid_in(tmp_path / "pidfile")
        inter.kill()
        inter.wait()
        assert _wait_gone([hpid, spid], 10)
    finally:
        if inter.poll() is None:
            inter.kill()


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP, signal.SIGINT])
def test_signal_kills_children(tmp_path, sig):
    helper = _write_helper(tmp_path)
    h = subprocess.Popen([sys.executable, str(helper)], cwd=str(tmp_path))
    try:
        spid = _wait_pid_in(tmp_path / "pidfile")
        h.send_signal(sig)
        assert h.wait(timeout=10) == 143
        assert _wait_gone([spid], 10)
    finally:
        if h.poll() is None:
            h.kill()


def test_run_refused_after_kill_all(tmp_path):
    sup = Supervisor()
    sup.kill_all()
    with pytest.raises(RuntimeError):
        sup.shell("true", tmp_path, 10)


def test_piped_kills_grandchildren_on_context_exit(tmp_path):
    sup = Supervisor()
    with sup.piped(["sh", "-c", "sleep 300 & echo $! > pidfile; wait"], tmp_path, {}) as child:
        pid = _wait_pid_in(tmp_path / "pidfile")
        assert _alive(pid)
    assert child.poll() is not None
    assert _wait_gone([pid], 7)


def test_piped_refused_after_kill_all(tmp_path):
    sup = Supervisor()
    sup.kill_all()
    with pytest.raises(RuntimeError, match="supervisor is shutting down"):
        with sup.piped(["true"], tmp_path, {}):
            pytest.fail("piped spawned a process after shutdown")


def test_signal_during_spawn_is_deferred_and_child_killed(tmp_path, monkeypatch):
    """A signal after fork but before registration must not orphan the child."""
    sup = Supervisor()
    real_popen = subprocess.Popen
    spawned = []

    def popen_then_signal(*a, **k):
        p = real_popen(*a, **k)
        spawned.append(p)
        sup._on_signal(signal.SIGTERM, None)  # handler fires mid-spawn
        return p

    monkeypatch.setattr(proc_mod.subprocess, "Popen", popen_then_signal)
    with pytest.raises(SystemExit) as exc:
        sup.run(["sleep", "300"], tmp_path, 600)
    assert exc.value.code == 143
    assert _wait_gone([spawned[0].pid], 7)


def test_run_does_not_return_a_result_once_shut_down(tmp_path):
    """After kill_all() from another thread (parent died), the caller must not act on the
    killed child's result (e.g. mark a task failed): run() exits instead of returning."""
    import threading
    sup = Supervisor()
    outcome = {}

    def call():
        try:
            outcome["result"] = sup.shell("echo $$ > pid; exec sleep 300", tmp_path, 600)
        except SystemExit as e:
            outcome["exit"] = e.code

    t = threading.Thread(target=call)
    t.start()
    spid = _wait_pid_in(tmp_path / "pid")
    sup.kill_all()
    t.join(10)
    assert not t.is_alive()
    assert outcome == {"exit": 143}
    assert _wait_gone([spid], 7)


WATCH_HELPER = """\
import sys
sys.path.insert(0, {runner!r})
from pathlib import Path
from lemma.proc import Supervisor
sup = Supervisor(parent_pid=int(sys.argv[1]), poll_s=0.2)
sup.install()
here = Path(__file__).resolve().parent
sup.shell("sleep 300 & echo $! > " + str(here / "pidfile") + "; wait", here, 600)
"""


def test_parent_pid_is_any_ancestor_not_just_the_direct_parent(tmp_path):
    """--parent-pid means "die when this PID dies": an intermediate shell between the watched
    process and the runner must not kill the run; the watched process dying must."""
    helper = tmp_path / "watch_helper.py"
    helper.write_text(WATCH_HELPER.format(runner=RUNNER_DIR))
    # watched (outer sh) -> intermediate sh (does not exec) -> runner
    watched = subprocess.Popen(
        ["sh", "-c", 'sh -c "%s %s \\$0 & echo \\$! > hpid; wait; :" $$ & wait'
         % (sys.executable, helper)], cwd=str(tmp_path))
    try:
        hpid = _wait_pid_in(tmp_path / "hpid")
        spid = _wait_pid_in(tmp_path / "pidfile")
        time.sleep(1.0)  # several watcher polls
        assert _alive(hpid) and _alive(spid)
        watched.kill()
        watched.wait()
        assert _wait_gone([hpid, spid], 10)
    finally:
        if watched.poll() is None:
            watched.kill()
