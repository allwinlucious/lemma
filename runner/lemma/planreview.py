"""Plan review: plan personas read plan.md, read-only, before the plan is approved."""
from __future__ import annotations

from pathlib import Path
from typing import Callable, Dict, List

from .prompts import persona_text, render
from .slots import SlotsExhausted, call_with_fallback
from .verdict import parse_verdict

PLAN_PERSONAS = ("zoom_out", "comprehension", "readiness")


def _name(slot: dict) -> str:
    return "%s/%s" % (slot["cli"], slot["model"])


def run_persona(sup, role: str, persona: str, slots: List[dict], cwd: Path, prompt: str,
                timeout_s: int, excluded: List[str], out_dir: Path, notes: List[str],
                backoff_s: float = 30.0) -> dict:
    """One reviewer through the slot fallback; writes out_dir/<persona>.md."""
    def record(ev: dict) -> None:
        notes.append("%s: %s -> %s (%s)" % (persona, _name(ev["from"]), _name(ev["to"]),
                                            ev["reason"]))

    def log(message: str) -> None:
        if ": skipped " in message:
            notes.append(message)

    report = Path(out_dir) / ("%s.md" % persona)
    try:
        res, slot = call_with_fallback(sup, role, persona, slots, cwd, prompt, timeout_s,
                                       excluded, backoff_s, record=record, log=log)
    except SlotsExhausted:
        notes.append("%s: no independent model available" % persona)
        report.write_text("(no independent model available)\n", encoding="utf-8")
        return {"slot": None, "verdict": None, "report": report}
    report.write_text(res.output, encoding="utf-8")
    return {"slot": slot, "verdict": parse_verdict(res.output), "report": report}


def write_summary(out_dir: Path, title: str, results: Dict[str, dict], notes: List[str]) -> Path:
    lines = ["# %s" % title, "", "| Persona | CLI | Model | Effort | Verdict |",
             "|---|---|---|---|---|"]
    for persona, r in results.items():
        s = r["slot"] or {}
        lines.append("| %s | %s | %s | %s | %s |" % (
            persona, s.get("cli", "-"), s.get("model", "-"), s.get("effort", "-"),
            r["verdict"] or "none"))
    if notes:
        lines += ["", "## Notes", ""] + ["- %s" % n for n in notes]
    path = Path(out_dir) / "summary.md"
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def review_plan(plan_path: Path, repo: Path, lead_family: str, slots: Dict[str, List[dict]],
                sup, out_dir: Path, timeout_s: int = 1800,
                backoff_s: float = 30.0) -> Dict[str, dict]:
    """Each plan persona reviews the inlined plan, read-only in the repo, never on a slot of
    the lead's family. Returns persona -> {"slot", "verdict", "report"}."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = Path(plan_path).read_text(encoding="utf-8")
    results, notes = {}, []  # type: Dict[str, dict], List[str]
    for persona in PLAN_PERSONAS:
        prompt = render("plan_reviewer", persona=persona_text(persona, "plan"), plan=plan)
        results[persona] = run_persona(sup, "plan_reviewer", persona, slots.get(persona, []),
                                       Path(repo), prompt, timeout_s, [lead_family], out_dir,
                                       notes, backoff_s)
    write_summary(out_dir, "Plan review", results, notes)
    return results
