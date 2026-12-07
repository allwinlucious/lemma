"""Human-facing run report: summary, tasks, requirement traceability, leftovers."""
from __future__ import annotations

from pathlib import Path
from typing import List

from . import gitops
from .pipeline import paths, task_branch, task_wt
from .slots import slot_name


def _cell(value) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ") or "-"


def _slot(s) -> str:
    return "%s %s (%s)" % (s.get("cli"), s.get("model"), s.get("effort")) if s else "-"


def _branch_exists(repo: Path, branch: str) -> bool:
    return Path(repo).is_dir() and bool(gitops.git(repo, "branch", "--list", branch, check=False))


def _merge_line(manifest: dict, final: dict) -> str:
    merge = final.get("merge")
    if merge == "merged":
        return "merged into `%s`" % manifest["base_branch"]
    if merge == "left":
        return ("not merged (%s); merge it yourself from a checkout of `%s`: `%s`"
                % (final.get("merge_reason", "left"), manifest["base_branch"],
                   final.get("merge_command", "")))
    return "not attempted (final gate: %s)" % final.get("state", "pending")


def write_report(manifest: dict, state: dict, run_dir: Path) -> Path:
    run_dir = Path(run_dir)
    tasks, final = state.get("tasks") or {}, state.get("final") or {}
    gate_passed = final.get("state") == "passed"
    out: List[str] = ["# Lemma run %s" % state.get("run_id", manifest["run_id"]), ""]

    out += ["## Summary", "",
            "- Result: %s" % state.get("result", "unfinished"),
            "- Final gate: %s" % final.get("state", "pending"),
            "- Merge: %s" % _merge_line(manifest, final), ""]

    out += ["## Tasks", "",
            "| Task | State | Test-writer | Builder | Reviewers | Rounds | Notes |",
            "|---|---|---|---|---|---|---|"]
    for t in manifest["tasks"]:
        st = tasks.get(t["id"]) or {}
        slots = st.get("slots") or {}
        builder = _slot(slots.get("builder"))
        if slots.get("fixer") and slots["fixer"] != slots.get("builder"):
            builder += "<br>fixer: " + _slot(slots["fixer"])
        reviewers = "<br>".join("%s: %s" % (k.split(":", 1)[1], _slot(v))
                                for k, v in sorted(slots.items()) if ":" in k)
        out.append("| %s |" % " | ".join(_cell(c) for c in (
            t["id"], st.get("state", "pending"), _slot(slots.get("test_writer")), builder,
            reviewers, st.get("rounds", 0), "; ".join(st.get("notes") or []))))
    out.append("")

    out += ["## Traceability", "",
            "| Requirement | Task | Tests | Status |", "|---|---|---|---|"]
    for r in manifest.get("requirements", []):
        for t in manifest["tasks"]:
            if r["id"] not in (t.get("requirements") or []):
                continue
            st = tasks.get(t["id"]) or {}
            if st.get("acc_passed_early"):
                status = "unproven (tests passed before implementation)"
            else:
                status = "proven" if st.get("state") == "merged" and gate_passed else "unproven"
            out.append("| %s |" % " | ".join(_cell(c) for c in (
                r["id"], t["id"], ", ".join(st.get("acceptance_files") or []), status)))
    out.append("")

    out += ["## Swaps", ""]
    entries = [(t["id"], tasks.get(t["id"]) or {}) for t in manifest["tasks"]]
    entries.append(("final", final))
    swaps = [(tid, ev) for tid, entry in entries for ev in entry.get("swaps") or []]
    if swaps:
        out += ["| Task | Role | From | To | Reason |", "|---|---|---|---|---|"]
        for tid, ev in swaps:
            role = ev.get("role", "")
            if ev.get("persona"):
                role = "%s:%s" % (role, ev["persona"])
            out.append("| %s |" % " | ".join(_cell(c) for c in (
                tid, role, slot_name(ev["from"]), slot_name(ev["to"]), ev.get("reason", ""))))
    else:
        out.append("None.")
    out.append("")

    out += ["## Degraded", "",
            ("Degraded: one family does all writing (tests and code); reviewers come from "
             "another family when the lineup has one."
             if manifest.get("degraded") is True else "None."), ""]

    p = paths(manifest)
    left = []
    for tid, st in tasks.items():
        wt = task_wt(manifest, tid)
        if st.get("state") in ("failed", "blocked") and wt.exists():
            left.append("- task %s worktree: `%s` (branch `%s`)"
                        % (tid, wt, task_branch(manifest, tid)))
    if _branch_exists(p["repo"], p["run_branch"]):
        where = " (worktree `%s`)" % p["run_wt"] if p["run_wt"].exists() else ""
        left.append("- run branch `%s`%s" % (p["run_branch"], where))
    if final.get("merge") == "left":
        left.append("- manual merge (%s): `%s`" % (final.get("merge_reason", "left"),
                                                  final.get("merge_command", "")))
    out += ["## Left behind", ""] + (left or ["Nothing."]) + [""]

    path = run_dir / "report.md"
    path.write_text("\n".join(out), encoding="utf-8")
    return path
