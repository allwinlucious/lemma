"""Crash-safe run state: atomic state.json, intents, event log, PID lock."""
from __future__ import annotations

import json
import os
import time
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

    def _read_lock_pid(self):
        try:
            return int(self.lock_path.read_text().strip())
        except (OSError, ValueError):
            return None

    def acquire_lock(self) -> None:
        self.run_dir.mkdir(parents=True, exist_ok=True)
        for attempt in (0, 1):
            try:
                fd = os.open(str(self.lock_path), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            except FileExistsError:
                pid = self._read_lock_pid()
                if pid is None:
                    # may be a creator mid-write: re-read once before calling it stale
                    time.sleep(0.05)
                    pid = self._read_lock_pid()
                if pid is not None and (pid == os.getpid() or _alive(pid)):
                    raise LockHeld("run is locked by pid %d" % pid)
                if attempt == 1:
                    raise LockHeld("could not take over stale lock")
                try:
                    os.unlink(str(self.lock_path))
                except FileNotFoundError:
                    pass
                continue
            with os.fdopen(fd, "w") as f:
                f.write(str(os.getpid()))
            return

    def release_lock(self) -> None:
        try:
            if int(self.lock_path.read_text().strip()) == os.getpid():
                self.lock_path.unlink()
        except (OSError, ValueError):
            pass
