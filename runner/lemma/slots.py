"""Slot fallback: run the first usable slot of a list, retrying and moving on as Plan 1 does."""
from __future__ import annotations

import time
from pathlib import Path
from typing import Callable, Collection, List, Optional, Sequence, Tuple

from .adapters import get_adapter
from .adapters.base import RunResult, RunStatus
from .families import independent

RETRY_SAME = (RunStatus.RATE_LIMITED, RunStatus.TIMEOUT)  # retried after backoff_s


class SlotsExhausted(Exception):
    def __init__(self, role: str):
        super().__init__(role)
        self.role = role


def slot_name(slot: dict) -> str:
    return "%s/%s" % (slot["cli"], slot["model"])


def call_with_fallback(sup, role: str, persona: Optional[str], slots: List[dict], cwd: Path,
                       prompt: str, timeout_s: int, excluded_families: Collection[str],
                       backoff_s: float, record: Optional[Callable[[dict], None]] = None,
                       log: Optional[Callable[[str], None]] = None,
                       before_retry: Optional[Callable[[], None]] = None,
                       skip: Optional[Callable[[dict, str], None]] = None,
                       read_dirs: Sequence[Path] = ()) -> Tuple[RunResult, dict]:
    """Run the first slot not of an excluded family; returns only OK results.

    RATE_LIMITED/TIMEOUT retry the same slot once after backoff_s, ERROR retries it once
    at once; a second failure, AUTH_ERROR or a CLI that cannot start moves on to the next
    slot. record(event) is called for every move to a fallback slot with
    {"role", "persona", "from", "to", "reason"}; log(message) gets progress lines;
    before_retry() runs before every attempt but the first; skip(slot, family) is called for
    every slot passed over because its family is excluded. read_dirs: directories outside cwd
    a read-only role may read (adapter.run). Raises SlotsExhausted.
    """
    key = role if persona is None else "%s:%s" % (role, persona)
    say = log or (lambda m: None)
    tried = False
    failed = None  # (slot, reason) of the last slot given up on
    for slot in slots:
        bad = [f for f in excluded_families if not independent(slot, {"family": f})]
        if bad:
            say("%s: skipped %s (family %s excluded)" % (key, slot_name(slot), bad[0]))
            if skip is not None:
                skip(slot, bad[0])
            continue
        if failed is not None and record is not None:
            record({"role": role, "persona": persona, "from": failed[0], "to": slot,
                    "reason": failed[1]})
        adapter = get_adapter(slot["cli"])
        res = None
        for attempt in (0, 1):
            if tried and before_retry is not None:
                before_retry()
            tried = True
            try:
                res = adapter.run(sup, role, slot, Path(cwd), prompt, timeout_s,
                                  read_dirs=read_dirs)
            except OSError as e:  # CLI missing or not executable: try the next slot
                say("%s: %s cannot start: %s" % (key, slot_name(slot), e))
                break
            if res.status == RunStatus.OK:
                return res, slot
            if res.status == RunStatus.AUTH_ERROR or attempt == 1:
                break
            say("%s: %s on %s, retrying once" % (key, res.status.value, slot_name(slot)))
            if res.status in RETRY_SAME:
                time.sleep(backoff_s)
        reason = res.status.value if res else "not started"
        say("%s: giving up on %s (%s)" % (key, slot_name(slot), reason))
        failed = (slot, reason)
    raise SlotsExhausted(key)
