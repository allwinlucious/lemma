"""Plan review: plan personas read plan.md, read-only, before the plan is approved."""
from __future__ import annotations

from pathlib import Path
from typing import Dict, List

from .prompts import persona_text, render
from .reviewkit import run_persona, temp_worktree, write_summary

PLAN_PERSONAS = ("zoom_out", "comprehension", "readiness")


def review_plan(plan_path: Path, repo: Path, lead_family: str, slots: Dict[str, List[dict]],
                sup, out_dir: Path, timeout_s: int = 1800, backoff_s: float = 30.0,
                verdict_retries: int = 1) -> Dict[str, dict]:
    """Each plan persona reviews the inlined plan, read-only in a temporary detached worktree
    of HEAD, never on a slot of the lead's family. Returns persona -> {"slot", "verdict",
    "report"}."""
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    plan = Path(plan_path).read_text(encoding="utf-8")
    results, notes = {}, []  # type: Dict[str, dict], List[str]
    with temp_worktree(Path(repo), "planreview", "HEAD") as wt:
        for persona in PLAN_PERSONAS:
            prompt = render("plan_reviewer", persona=persona_text(persona, "plan"), plan=plan)
            results[persona] = run_persona(sup, "plan_reviewer", persona,
                                           slots.get(persona, []), wt, prompt, timeout_s,
                                           [lead_family], out_dir, notes, backoff_s,
                                           verdict_retries)
    write_summary(out_dir, "Plan review", results, notes)
    return results
