"""Standalone cross-family code review of base..head (the review skill)."""
from __future__ import annotations

import datetime
import os
import shutil
import tempfile
from pathlib import Path
from typing import Dict, List, Union

from . import NAME, gitops
from .lineup import PANELS
from .planreview import run_persona, write_summary
from .prompts import persona_text, render

BLIND = "robustness_blind"
NO_PLAN = "No plan or work submission is available for a standalone review."


def review_branch(repo: Path, base: str, head: str, panel: Union[str, List[str]],
                  author_family: str, slots: Dict[str, List[dict]], sup, out_dir: Path,
                  timeout_s: int = 1800, backoff_s: float = 30.0) -> Dict[str, dict]:
    """Review base..head with the panel's personas (a list, or trivial|routine|high), never on
    a slot of author_family. The blind persona gets only the diff in a temp dir; the others
    read a temporary detached worktree of head. The user's working tree is never touched.
    Returns persona -> {"slot", "verdict", "report"}."""
    repo = Path(repo)
    personas = list(PANELS[panel]) if isinstance(panel, str) else list(panel)
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    head_sha = gitops.head(repo, head)
    diff_path = out_dir / "diff.patch"
    diff_path.write_text(gitops.diff(repo, base, head_sha) + "\n", encoding="utf-8")
    commits = gitops.git(repo, "log", "--format=%h %s", "%s..%s" % (base, head_sha))
    task = "Standalone review of `%s..%s` (%s). Commits:\n%s" % (
        base, head, head_sha[:12], commits or "(none)")
    gitops.ensure_excluded(repo)
    stamp = "%s-%d" % (datetime.datetime.now().strftime("%Y%m%d-%H%M%S-%f"), os.getpid())
    wt = repo / ("." + NAME) / "worktrees" / ("review-%s" % stamp)
    wt.parent.mkdir(parents=True, exist_ok=True)
    results, notes = {}, []  # type: Dict[str, dict], List[str]
    try:
        gitops.git(repo, "worktree", "add", "-q", "--detach", str(wt), head_sha)
        for persona in personas:
            blind_dir = None
            if persona == BLIND:  # outside the repo, nothing but the diff
                blind_dir = Path(tempfile.mkdtemp(prefix="%s-blind-" % NAME))
                shutil.copyfile(str(diff_path), str(blind_dir / "diff.patch"))
                cwd, role = blind_dir, "blind_reviewer"
                prompt = render("reviewer_blind", diff_path="diff.patch",
                                persona=persona_text(BLIND))
            else:
                cwd, role = wt, "reviewer"
                prompt = render("reviewer", persona=persona_text(persona), task_brief=task,
                                requirements=NO_PLAN, submission=NO_PLAN,
                                red_flags="none (no acceptance tests in a standalone review)",
                                diff_path=str(diff_path))
            try:
                results[persona] = run_persona(sup, role, persona, slots.get(persona, []), cwd,
                                               prompt, timeout_s, [author_family], out_dir,
                                               notes, backoff_s)
            finally:
                if blind_dir is not None:
                    shutil.rmtree(str(blind_dir), ignore_errors=True)
    finally:
        gitops.remove_worktree(repo, wt)
    write_summary(out_dir, "Code review of %s..%s" % (base, head), results, notes)
    return results
