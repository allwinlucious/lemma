"""Crash-safe run state: atomic state.json, intents, event log, and run lock."""
from __future__ import annotations

import fcntl
import json
import os
from datetime import datetime, timezone
from pathlib import Path

TASK_STATES = ("pending", "ready", "testing", "building", "checking", "in_review",
               "fixing", "merged", "failed", "blocked")
TERMINAL = {"merged", "failed", "blocked"}


class LockHeld(Exception):
    pass


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class StateStore:
    def __init__(self, run_dir: Path):
        self.run_dir = Path(run_dir)
        self.path = self.run_dir / "state.json"
        self.lock_path = self.run_dir / "lock"
        self._lock = None

    def init(self, manifest: dict, manifest_hash: str) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        self.save({
            "run_id": manifest["run_id"],
            "manifest_hash": manifest_hash,
            "tasks": {t["id"]: {"state": "pending", "rounds": 0, "slots": {},
                                "base_sha": None, "head_sha": None, "notes": []}
                      for t in manifest["tasks"]},
            "final": {"state": "pending", "repairs": 0},
            "intent": None,
            "events": [],
        })

    def load(self) -> dict:
        return json.loads(self.path.read_text())

    def save(self, state: dict) -> None:
        tmp = self.run_dir / ("state.json.tmp.%d" % os.getpid())
        try:
            with open(tmp, "w") as f:
                json.dump(state, f, indent=2)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def set_task(self, task_id: str, **fields) -> dict:
        if "state" in fields and fields["state"] not in TASK_STATES:
            raise ValueError("unknown task state: %r" % (fields["state"],))
        st = self.load()
        st["tasks"][task_id].update(fields)
        self.save(st)
        return st["tasks"][task_id]

    def record_intent(self, action: str, **detail) -> None:
        st = self.load()
        st["intent"] = dict(action=action, **detail)
        self.save(st)

    def clear_intent(self) -> None:
        st = self.load()
        st["intent"] = None
        self.save(st)

    def intent(self):
        return self.load()["intent"]

    def log(self, task_id, message: str) -> None:
        self._save_event(self.load(), task_id, message)

    def note(self, task_id: str, message: str) -> None:
        st = self.load()
        task = st["tasks"][task_id]
        task["notes"] = (task.get("notes") or []) + [message]
        self._save_event(st, task_id, message)

    def _save_event(self, st, task_id, message):
        st["events"].append({"ts": _now(), "task": task_id, "message": message})
        self.save(st)

    def acquire_lock(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        lock = self.lock_path.open("a")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            lock.close()
            raise LockHeld("run is locked") from None
        except BaseException:
            lock.close()
            raise
        self._lock = lock

    def release_lock(self) -> None:
        if self._lock is not None:
            self._lock.close()
            self._lock = None
