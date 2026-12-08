"""Shared pieces of plan review and standalone code review."""
from __future__ import annotations

import contextlib
import datetime
import os
from pathlib import Path
from typing import Dict, Iterator, List, Optional, Sequence

from . import NAME, gitops
from .slots import SlotsExhausted, call_with_fallback, slot_name
from .verdict import parse_verdict


@contextlib.contextmanager
def temp_worktree(repo: Path, prefix: str, ref: str) -> Iterator[Path]:
    """A detached worktree of ref under <repo>/.lemma/worktrees/<prefix>-<stamp>/, always
    removed afterwards. The user's working tree is never touched."""
    repo = Path(repo)
    gitops.ensure_excluded(repo)
    stamp = "%s-%d" % (datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f"), os.getpid())
    wt = repo / ("." + NAME) / "worktrees" / ("%s-%s" % (prefix, stamp))
    wt.parent.mkdir(parents=True, exist_ok=True)
    try:
        gitops.git(repo, "worktree", "add", "-q", "--detach", str(wt), ref)
        yield wt
    finally:
        gitops.remove_worktree(repo, wt)


def run_persona(sup, role: str, persona: str, slots: List[dict], cwd: Path, prompt: str,
                timeout_s: int, excluded: List[str], out_dir: Path, notes: List[str],
                backoff_s: float = 30.0, verdict_retries: int = 1,
                read_dirs: Sequence[Path] = (), unavailable: Optional[set] = None) -> dict:
    """One reviewer through the slot fallback; an answer without a verdict line is asked
    again up to verdict_retries times. Writes out_dir/<persona>.md from the last attempt."""
    def record(ev: dict) -> None:
        notes.append("%s: %s -> %s (%s)" % (persona, slot_name(ev["from"]),
                                            slot_name(ev["to"]), ev["reason"]))

    def note(message: str) -> None:
        if message not in notes:
            notes.append(message)

    report = Path(out_dir) / ("%s.md" % persona)
    slot, verdict, output = None, None, ""
    outcome = None
    try:
        for _ in range(1 + int(verdict_retries)):
            res, slot = call_with_fallback(sup, role, persona, slots, cwd, prompt, timeout_s,
                                           excluded, backoff_s, record=record, log=note,
                                           read_dirs=read_dirs, unavailable=unavailable,
                                           log_dir=out_dir)
            output = res.output
            verdict = parse_verdict(output)
            if verdict is not None:
                break
    except SlotsExhausted as exc:
        outcome = "failed: " + exc.reason if exc.reason else "skipped: every slot excluded"
        if slot is None:
            output = outcome + "\n"
    report.write_text(output, encoding="utf-8")
    return {"slot": slot, "verdict": verdict, "report": report, "outcome": outcome}


def write_summary(out_dir: Path, title: str, results: Dict[str, dict], notes: List[str]) -> Path:
    lines = ["# %s" % title, "", "| Persona | CLI | Model | Effort | Verdict |",
             "|---|---|---|---|---|"]
    for persona, r in results.items():
        s = r["slot"] or {}
        lines.append("| %s | %s | %s | %s | %s |" % (
            persona, s.get("cli", "-"), s.get("model", "-"), s.get("effort", "-"),
            r["verdict"] or r.get("outcome") or "none"))
    if notes:
        lines += ["", "## Notes", ""] + ["- %s" % n for n in notes]
    path = Path(out_dir) / "summary.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path
