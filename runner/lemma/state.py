"""Crash-safe run state: atomic state.json, intents, event log, PID lock."""
from __future__ import annotations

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


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


class StateStore:
    def __init__(self, run_dir: Path):
        self.run_dir = Path(run_dir)
        self.path = self.run_dir / "state.json"
        self.lock_path = self.run_dir / "lock"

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
        st = self.load()
        st["events"].append({"ts": _now(), "task": task_id, "message": message})
        self.save(st)

    def acquire_lock(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        try:
            pid = int(self.lock_path.read_text().strip())
        except (OSError, ValueError):
            pid = None
        if pid is not None and pid != os.getpid() and _alive(pid):
            raise LockHeld("run is locked by live pid %d" % pid)
        if pid == os.getpid():
            raise LockHeld("run is already locked by this process")
        self.lock_path.write_text(str(os.getpid()))

    def release_lock(self) -> None:
        try:
            if int(self.lock_path.read_text().strip()) == os.getpid():
                self.lock_path.unlink()
        except (OSError, ValueError):
            pass
