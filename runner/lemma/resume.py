"""Resume after a crash: reconcile recorded intents with git, reset unfinished tasks; clean up.

Nothing here touches the user's working tree: resets run only inside Lemma task worktrees,
and only Lemma worktrees/branches of the given run are ever removed.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import List, Optional

from . import NAME, gitops
from .pipeline import paths, task_branch, task_wt
from .state import TERMINAL


def _branch_head(repo: Path, branch: str) -> Optional[str]:
    return gitops.git(repo, "rev-parse", "-q", "--verify", "refs/heads/" + branch,
                      check=False) or None


def _is_own_worktree(wt: Path) -> bool:
    """True only when wt is itself a worktree root (never a plain dir inside the user's repo)."""
    if not wt.is_dir():
        return False
    top = gitops.git(wt, "rev-parse", "--show-toplevel", check=False)
    return bool(top) and Path(top).resolve() == wt.resolve()


def _merge_commit(repo: Path, task_head: str, run_branch: str) -> str:
    """The merge commit that brought task_head into the run branch (task_head if not found)."""
    out = gitops.git(repo, "rev-list", "--reverse", "--merges", "--ancestry-path",
                     "%s..%s" % (task_head, run_branch), check=False)
    return out.splitlines()[0] if out else task_head


def _reconcile_merge_task(manifest: dict, store, intent: dict) -> None:
    p = paths(manifest)
    repo, run_branch = p["repo"], p["run_branch"]
    tid = intent.get("task")
    if tid not in store.load()["tasks"]:
        return
    branch = task_branch(manifest, tid)
    sha = intent.get("head") or _branch_head(repo, branch)
    if sha and _branch_head(repo, run_branch) and gitops.is_ancestor(repo, sha, run_branch):
        if store.load()["tasks"][tid]["state"] != "merged":
            store.set_task(tid, state="merged", head_sha=_merge_commit(repo, sha, run_branch))
            store.log(tid, "resume: merge found on the run branch; marked merged")
        gitops.remove_worktree(repo, task_wt(manifest, tid), delete_branch=branch)


def _reconcile_merge_final(manifest: dict, store, intent: dict) -> None:
    p = paths(manifest)
    repo = p["repo"]
    base = intent.get("base") or manifest["base_branch"]
    sha = intent.get("run_head") or _branch_head(repo, p["run_branch"])
    if sha and _branch_head(repo, base) and gitops.is_ancestor(repo, sha, base):
        st = store.load()
        st["final"]["merge"] = "merged"
        store.save(st)
        store.log("_final", "resume: run branch found in %s; final merge done" % base)


def reconcile(manifest: dict, store) -> None:
    p = paths(manifest)
    repo = p["repo"]
    gitops.git(repo, "worktree", "prune")  # only drops admin entries whose dir is gone
    gitops.remove_worktree(repo, p["run_wt"].parent / "_base")  # transient final-merge tree

    intent = store.intent()
    if intent is not None:
        action = intent.get("action")
        if action == "merge_task":
            _reconcile_merge_task(manifest, store, intent)
        elif action == "merge_final":
            _reconcile_merge_final(manifest, store, intent)
        store.clear_intent()  # anything not confirmed above is redone by the next run

    for tid, t in store.load()["tasks"].items():
        if t["state"] in TERMINAL:
            continue
        wt = task_wt(manifest, tid)
        sha = t.get("head_sha") or t.get("base_sha")
        if sha and _is_own_worktree(wt):
            gitops.git(wt, "reset", "-q", "--hard", sha)
            gitops.git(wt, "clean", "-fdq")
        store.set_task(tid, state="pending")


def clean(repo: Path, run_id: str, everything: bool) -> List[Path]:
    repo = Path(repo)
    m = {"repo": str(repo), "run_id": run_id}
    p = paths(m)
    state_path = repo / ("." + NAME) / "runs" / run_id / "state.json"
    st = json.loads(state_path.read_text()) if state_path.exists() else {}
    tasks = st.get("tasks") or {}
    removed: List[Path] = []

    def drop(wt: Path, branch: Optional[str] = None) -> None:
        existed = wt.exists()
        gitops.remove_worktree(repo, wt, delete_branch=branch)
        if existed:
            removed.append(wt)

    if everything:
        removed.extend(gitops.prune_lemma_worktrees(repo, run_id))
        pattern = "refs/heads/%s/%s--*" % (NAME, run_id)
        for b in gitops.git(repo, "for-each-ref", "--format=%(refname:short)",
                            pattern).splitlines():
            gitops.git(repo, "branch", "-D", b)
    else:
        for tid, t in tasks.items():
            if t.get("state") == "merged":
                drop(task_wt(m, tid), task_branch(m, tid))
        drop(p["run_wt"].parent / "_base")

    if st.get("result") == "complete" and (st.get("final") or {}).get("merge") == "merged":
        drop(p["run_wt"], p["run_branch"])
    return removed
