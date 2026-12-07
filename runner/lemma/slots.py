"""Slot fallback: run the first usable slot of a list, retrying and moving on as Plan 1 does."""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Collection, List, Optional, Sequence, Tuple

from .adapters import get_adapter
from .adapters.base import RunResult, RunStatus, diagnostic_stdout, write_failure_log
from .families import independent

RETRY_SAME = (RunStatus.RATE_LIMITED, RunStatus.TIMEOUT)  # retried after backoff_s


class SlotsExhausted(Exception):
    def __init__(self, role: str, reason: Optional[str] = None):
        super().__init__(role)
        self.role = role
        self.reason = reason


def distant_reset(text: str, timeout_s: int, now: datetime) -> bool:
    match = re.search(r"try again at (1[0-2]|0?[1-9]):([0-5]\d) (AM|PM)\b", text, re.I)
    if not match:
        return False
    hour = int(match[1]) % 12 + (12 if match[3].upper() == "PM" else 0)
    reset = now.replace(hour=hour, minute=int(match[2]), second=0, microsecond=0)
    if reset < now.replace(second=0, microsecond=0):
        reset += timedelta(days=1)
    return (reset - now).total_seconds() > timeout_s


def slot_name(slot: dict) -> str:
    return "%s/%s" % (slot["cli"], slot["model"])


def call_with_fallback(sup, role: str, persona: Optional[str], slots: List[dict], cwd: Path,
                       prompt: str, timeout_s: int, excluded_families: Collection[str],
                       backoff_s: float, record: Optional[Callable[[dict], None]] = None,
                       log: Optional[Callable[[str], None]] = None,
                       before_retry: Optional[Callable[[], None]] = None,
                       skip: Optional[Callable[[dict, str], None]] = None,
                       read_dirs: Sequence[Path] = (), unavailable: Optional[set] = None,
                       log_dir: Optional[Path] = None) -> Tuple[RunResult, dict]:
    """Run the first slot not of an excluded family; returns only OK results.

    RATE_LIMITED/TIMEOUT retry the same slot once after backoff_s, ERROR retries it once
    at once. Credit refusals exclude the model, and distant resets exclude the CLI.
    record(event) gets the role, persona, from/to slots, reason and available failure logs;
    log(message) gets progress lines;
    before_retry() runs before every attempt but the first; skip(slot, family) is called for
    every slot passed over because its family is excluded. read_dirs: directories outside cwd
    a read-only role may read (adapter.run). Raises SlotsExhausted.
    """
    key = role if persona is None else "%s:%s" % (role, persona)
    say = log or (lambda m: None)
    tried = False
    failed = None
    unavailable = set() if unavailable is None else unavailable
    skipped_unavailable = False
    for slot in slots:
        bad = [f for f in excluded_families if not independent(slot, {"family": f})]
        if bad:
            say("%s: skipped %s (family %s excluded)" % (key, slot_name(slot), bad[0]))
            if skip is not None:
                skip(slot, bad[0])
            continue
        model = (slot["cli"], slot["model"])
        cli = (slot["cli"], None)
        if model in unavailable or cli in unavailable:
            say("%s: skipped %s (unavailable for this run)" % (key, slot_name(slot)))
            skipped_unavailable = True
            continue
        if failed is not None and record is not None:
            record(dict(failed, to=slot))
        adapter = get_adapter(slot["cli"])
        logs = []
        for attempt in (0, 1):
            if tried and before_retry is not None:
                before_retry()
            tried = True
            try:
                res = adapter.run(sup, role, slot, Path(cwd), prompt, timeout_s,
                                  read_dirs=read_dirs)
            except OSError as e:  # CLI missing or not executable: try the next slot
                reason, stdout, stderr = "not started", "", str(e)
                res = None
            else:
                if res.status == RunStatus.OK:
                    return res, slot
                reason, stdout, stderr = res.status.value, res.raw.stdout or res.output, res.raw.stderr
            failed = {"role": role, "persona": persona, "from": slot, "reason": reason}
            if log_dir is not None:
                stem = role if persona is None else "%s-%s" % (role, persona)
                name = write_failure_log(log_dir, stem, stdout, stderr)
                logs.append(name)
                failed["logs"] = logs
                say("%s: %s on %s (see %s)" % (key, reason, slot_name(slot), name))
            if res is None or res.status == RunStatus.AUTH_ERROR:
                break
            if res.status == RunStatus.UNAVAILABLE:
                unavailable.add(model)
                say("%s: %s unavailable for this run" % (key, slot_name(slot)))
                break
            if res.status == RunStatus.RATE_LIMITED and distant_reset(
                    stderr + "\n" + diagnostic_stdout(res.raw.stdout, res.output),
                    timeout_s, datetime.now()):
                unavailable.add(cli)
                say("%s: %s unavailable for this run (distant reset)" % (key, slot["cli"]))
                break
            if attempt == 1:
                break
            say("%s: %s on %s, retrying once" % (key, res.status.value, slot_name(slot)))
            if res.status in RETRY_SAME:
                time.sleep(backoff_s)
        say("%s: giving up on %s (%s)" % (key, slot_name(slot), reason))
    reason = failed["reason"] if failed else ("unavailable" if skipped_unavailable else None)
    raise SlotsExhausted(key, reason)
