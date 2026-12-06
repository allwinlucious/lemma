import json
import os
import subprocess
import sys

import pytest

from lemma import state as state_mod
from lemma.state import LockHeld, StateStore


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


def test_lock_blocks_second_holder(tmp_path):
    (tmp_path / "lock").write_text(str(os.getpid()))
    with pytest.raises(LockHeld):
        StateStore(tmp_path).acquire_lock()


def test_stale_lock_is_taken_over(tmp_path):
    p = subprocess.Popen([sys.executable, "-c", "pass"])
    p.wait()
    (tmp_path / "lock").write_text(str(p.pid))
    s = StateStore(tmp_path)
    s.acquire_lock()
    assert (tmp_path / "lock").read_text().strip() == str(os.getpid())
    s.release_lock()
    assert not (tmp_path / "lock").exists()


def test_release_lock_leaves_foreign_pid_alone(tmp_path):
    (tmp_path / "lock").write_text(str(os.getpid() + 1))
    StateStore(tmp_path).release_lock()
    assert (tmp_path / "lock").read_text() == str(os.getpid() + 1)


def test_corrupt_lock_is_taken_over(tmp_path):
    (tmp_path / "lock").write_text("not-a-pid")
    s = StateStore(tmp_path)
    s.acquire_lock()
    assert (tmp_path / "lock").read_text().strip() == str(os.getpid())


def test_second_store_instance_is_blocked(tmp_path):
    StateStore(tmp_path).acquire_lock()
    with pytest.raises(LockHeld):
        StateStore(tmp_path).acquire_lock()


def test_acquire_uses_exclusive_create(tmp_path, monkeypatch):
    flags = []
    real = os.open

    def spy(path, fl, *a, **k):
        flags.append(fl)
        return real(path, fl, *a, **k)
    monkeypatch.setattr(os, "open", spy)
    StateStore(tmp_path).acquire_lock()
    assert any(f & os.O_EXCL for f in flags)
