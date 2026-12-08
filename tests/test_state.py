import fcntl
import json
import os
import subprocess
import sys
import threading
from pathlib import Path

import pytest

from lemma import cli
from lemma.pipeline import TaskPipeline
from lemma.scheduler import Scheduler
from lemma.state import LockHeld, StateStore

_RUNNER = Path(cli.__file__).resolve().parents[1]


def test_init_and_load_roundtrip(tmp_path, make_manifest):
    s = StateStore(tmp_path / "run")
    s.init(make_manifest(), "abc123")
    st = s.load()
    assert st["run_id"] == "20261206-demo"
    assert st["manifest_hash"] == "abc123"
    assert st["tasks"]["T1"] == {"state": "pending", "rounds": 0, "slots": {},
                                 "base_sha": None, "head_sha": None, "notes": []}
    assert st["final"] == {"state": "pending", "repairs": 0}
    assert st["intent"] is None and st["events"] == []


def test_save_is_atomic(tmp_path, make_manifest, monkeypatch):
    s = StateStore(tmp_path)
    s.init(make_manifest(), "h")
    st = s.load()
    st["tasks"]["T1"]["state"] = "ready"

    def boom(*a, **k):
        raise OSError("boom")
    monkeypatch.setattr(os, "replace", boom)
    with pytest.raises(OSError):
        s.save(st)
    monkeypatch.undo()
    assert json.loads((tmp_path / "state.json").read_text())["tasks"]["T1"]["state"] == "pending"


def test_set_task_updates_and_rejects_unknown_state(tmp_path, make_manifest):
    s = StateStore(tmp_path)
    s.init(make_manifest(), "h")
    assert s.set_task("T1", state="ready", rounds=1)["state"] == "ready"
    assert s.load()["tasks"]["T1"]["rounds"] == 1
    with pytest.raises(ValueError):
        s.set_task("T1", state="bogus")


def test_intent_roundtrip(tmp_path, make_manifest):
    s = StateStore(tmp_path)
    s.init(make_manifest(), "h")
    assert s.intent() is None
    s.record_intent("merge", task="T1")
    assert s.intent() == {"action": "merge", "task": "T1"}
    s.clear_intent()
    assert s.intent() is None


def test_log_appends_event(tmp_path, make_manifest):
    s = StateStore(tmp_path)
    s.init(make_manifest(), "h")
    s.log("T1", "hello")
    ev = s.load()["events"][0]
    assert ev["task"] == "T1" and ev["message"] == "hello" and "ts" in ev


def test_second_store_instance_is_blocked(tmp_path):
    """R2: A held flock blocks another StateStore, and non-holder release_lock leaves it held."""
    first = StateStore(tmp_path)
    first.acquire_lock()
    try:
        other = StateStore(tmp_path)
        with pytest.raises(LockHeld):
            other.acquire_lock()
        other.release_lock()
        with pytest.raises(LockHeld):
            StateStore(tmp_path).acquire_lock()
    finally:
        first.release_lock()
    assert (tmp_path / "lock").exists()


_CLAIMANT_SCRIPT = """
import sys
from pathlib import Path
from lemma.state import LockHeld, StateStore

store = StateStore(Path(sys.argv[1]))
sys.stdout.write("ready\\n")
sys.stdout.flush()
sys.stdin.readline()
try:
    store.acquire_lock()
except LockHeld:
    sys.stdout.write("lost\\n")
    sys.stdout.flush()
    sys.exit(3)
sys.stdout.write("won\\n")
sys.stdout.flush()
sys.stdin.readline()
store.release_lock()
sys.exit(0)
"""


def _readline(proc, timeout=10.0):
    out = []
    t = threading.Thread(target=lambda: out.append(proc.stdout.readline().strip()), daemon=True)
    t.start()
    t.join(timeout)
    assert not t.is_alive(), "claimant hung (acquire_lock must be non-blocking)"
    return out[0]


def test_flock_two_claimants_one_wins(tmp_path, make_manifest, capsys):
    """R2: Two claimants race on non-blocking fcntl.flock; one wins, contention exits 3, file stays."""
    run_dir = tmp_path / ".lemma" / "runs" / "20261206-demo"
    StateStore(run_dir).init(make_manifest(repo=str(tmp_path)), "hash")
    env = dict(os.environ, PYTHONPATH=str(_RUNNER))
    claimants = [
        subprocess.Popen([sys.executable, "-c", _CLAIMANT_SCRIPT, str(run_dir)],
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE, text=True, env=env)
        for _ in range(2)
    ]
    try:
        for proc in claimants:
            assert _readline(proc) == "ready"
        for proc in claimants:
            proc.stdin.write("go\n")
            proc.stdin.flush()

        outcomes = [(proc, _readline(proc)) for proc in claimants]
        assert sorted(label for _, label in outcomes) == ["lost", "won"], outcomes
        winner = next(proc for proc, label in outcomes if label == "won")
        loser = next(proc for proc, label in outcomes if label == "lost")
        assert loser.wait(timeout=10) == 3

        assert cli.main(["clean", "--run-dir", str(run_dir)]) == 3
        capsys.readouterr()

        with open(run_dir / "lock", "rb") as probe:
            with pytest.raises(BlockingIOError):
                fcntl.flock(probe.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)

        winner.stdin.write("release\n")
        winner.stdin.flush()
        assert winner.wait(timeout=10) == 0
    finally:
        for proc in claimants:
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
            if proc.poll() is None:
                proc.kill()
            proc.wait()

    assert (run_dir / "lock").exists()
    after = StateStore(run_dir)
    after.acquire_lock()
    after.release_lock()
    assert (run_dir / "lock").exists()


def test_lock_released_when_holder_exits(tmp_path):
    """R2: Kernel flock ignores stale PID bytes, releases when holder exits, and leaves lock file."""
    lock_file = tmp_path / "lock"
    lock_file.write_text(str(os.getpid()))
    holder_script = (
        "import os, sys\n"
        "from pathlib import Path\n"
        "from lemma.state import StateStore\n"
        "store = StateStore(Path(sys.argv[1]))\n"
        "store.acquire_lock()\n"
        "sys.stdout.write('locked\\n')\n"
        "sys.stdout.flush()\n"
        "sys.stdin.readline()\n"
        "os._exit(0)\n"
    )
    env = dict(os.environ, PYTHONPATH=str(_RUNNER))
    proc = subprocess.Popen([sys.executable, "-c", holder_script, str(tmp_path)],
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True, env=env)
    try:
        assert _readline(proc) == "locked", proc.stderr.read()
        with pytest.raises(LockHeld):
            StateStore(tmp_path).acquire_lock()
        proc.stdin.close()
        assert proc.wait(timeout=10) == 0
    finally:
        if proc.stdin and not proc.stdin.closed:
            proc.stdin.close()
        if proc.poll() is None:
            proc.kill()
        proc.wait()

    reclaimed = StateStore(tmp_path)
    reclaimed.acquire_lock()
    reclaimed.release_lock()
    assert lock_file.exists()


def test_note_and_event_saved_together(make_manifest, repo, monkeypatch):
    """R3: StateStore.note records a task note plus its event in one save, used by pipeline and scheduler."""
    m = make_manifest(
        repo=str(repo),
        tasks=[
            {"id": "T1", "title": "T1", "depends_on": [], "requirements": ["R1"],
             "risk": "routine", "brief": "b", "test_spec": "s", "panel": []},
            {"id": "T2", "title": "T2", "depends_on": ["T1"], "requirements": ["R1"],
             "risk": "routine", "brief": "b", "test_spec": "s",
             "panel": ["requirements_logic"]},
        ],
    )
    m["lineup"]["T2"] = json.loads(json.dumps(m["lineup"]["T1"]))
    run_dir = repo / ".lemma" / "runs" / m["run_id"]
    store = StateStore(run_dir)
    store.init(m, "hash")

    saves = []
    real_save = store.save

    def counting_save(state):
        saves.append(1)
        return real_save(state)

    monkeypatch.setattr(store, "save", counting_save)

    store.note("T1", "first note")
    assert len(saves) == 1
    st = store.load()
    assert st["tasks"]["T1"]["notes"] == ["first note"]
    assert len(st["events"]) == 1
    assert st["events"][0]["task"] == "T1"
    assert st["events"][0]["message"] == "first note"
    assert "ts" in st["events"][0]

    store.note("T1", "second note")
    assert len(saves) == 2
    st = store.load()
    assert st["tasks"]["T1"]["notes"] == ["first note", "second note"]
    assert [e["message"] for e in st["events"]] == ["first note", "second note"]

    noted = []
    real_note = store.note

    def spy_note(task_id, message, *args, **kwargs):
        before = len(saves)
        res = real_note(task_id, message, *args, **kwargs)
        assert len(saves) - before == 1
        noted.append((task_id, message))
        return res

    monkeypatch.setattr(store, "note", spy_note)

    assert TaskPipeline(m, store, None, run_dir, backoff_s=0).execute("T1") == "failed"
    assert Scheduler(m, store, None, run_dir, backoff_s=0).run() == "failed"

    assert any(tid == "T1" and "no reviewers in panel" in msg for tid, msg in noted)
    assert any(tid == "T2" and "T1" in msg for tid, msg in noted)
    st = store.load()
    assert "no reviewers in panel" in st["tasks"]["T1"]["notes"]
    assert any("T1" in n for n in st["tasks"]["T2"]["notes"])
