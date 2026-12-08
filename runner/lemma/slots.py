"""Slot fallback: run the first usable slot of a list, retrying and moving on as Plan 1 does."""
from __future__ import annotations

import re
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Callable, Collection, List, Optional, Sequence, Tuple

from .adapters import get_adapter
from .adapters.base import (RunResult, RunStatus, diagnostic_stdout, rate_limit_lines,
                           write_failure_log)
from .families import independent

RETRY_SAME = (RunStatus.RATE_LIMITED, RunStatus.TIMEOUT)  # retried after backoff_s
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
UnavailableKey = Tuple[str, Optional[str]]


class SlotsExhausted(Exception):
    def __init__(self, role: str, reason: Optional[str] = None):
        super().__init__("failed to run %s: %s" % (role, reason) if reason else
                         "no independent model available for %s" % role)
        self.role = role
        self.reason = reason


def distant_reset(text: str, timeout_s: int, now: datetime) -> bool:
    match = re.search(r"try again at (?:([a-z]{3}) (\d{1,2})(?:st|nd|rd|th)?, (\d{4}) )?"
                      r"(1[0-2]|0?[1-9]):([0-5]\d) (AM|PM)\b", text, re.I)
    if not match:
        return False
    month, day, year, hour, minute, period = match.groups()
    hour = int(hour) % 12 + (12 if period.upper() == "PM" else 0)
    reset = now.replace(hour=hour, minute=int(minute), second=0, microsecond=0)
    if month:
        try:
            reset = reset.replace(year=int(year), month=_MONTHS.index(month.lower()) + 1,
                                  day=int(day))
        except ValueError:
            return False
    elif reset < now.replace(second=0, microsecond=0):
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
                       log_dir: Optional[Path] = None,
                       on_unavailable: Optional[Callable[[UnavailableKey], None]] = None,
                       ) -> Tuple[RunResult, dict]:
    """Run the first slot not of an excluded family; returns only OK results.

    RATE_LIMITED/TIMEOUT retry the same slot once after backoff_s, ERROR retries it once
    at once. Credit refusals exclude the model, and distant resets exclude the CLI.
    on_unavailable(key) is called when either exclusion is added.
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
            if failed is None:
                failed = {"role": role, "persona": persona, "from": slot,
                          "reason": RunStatus.UNAVAILABLE.value}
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
                reason, stderr = res.status.value, res.raw.stderr
                stdout = diagnostic_stdout(res.raw.stdout, res.output)
            failed = {"role": role, "persona": persona, "from": slot, "reason": reason}
            if log_dir is not None:
                stem = role if persona is None else "%s-%s" % (role, persona)
                name = write_failure_log(log_dir, stem, stdout, stderr)
                logs.append(name)
                failed["logs"] = logs
                say("%s: %s on %s (see %s)" % (key, reason, slot_name(slot), name))
            if res is None or res.status == RunStatus.AUTH_ERROR:
                break
            if res.status == RunStatus.RATE_LIMITED:
                now = datetime.now()
                if any(distant_reset(line, timeout_s, now)
                       for line in rate_limit_lines(stderr + "\n" + stdout)):
                    unavailable.add(cli)
                    if on_unavailable is not None:
                        on_unavailable(cli)
                    say("%s: %s unavailable for this run (distant reset)" % (key, slot["cli"]))
                    break
            if res.status == RunStatus.UNAVAILABLE:
                unavailable.add(model)
                if on_unavailable is not None:
                    on_unavailable(model)
                say("%s: %s unavailable for this run" % (key, slot_name(slot)))
                break
            if attempt == 1:
                break
            say("%s: %s on %s, retrying once" % (key, res.status.value, slot_name(slot)))
            if res.status in RETRY_SAME:
                time.sleep(backoff_s)
        say("%s: giving up on %s (%s)" % (key, slot_name(slot), reason))
    raise SlotsExhausted(key, failed["reason"] if failed else None)
