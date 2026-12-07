"""Git operations. Never touches the user's working tree; Lemma work lives in worktrees."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import List, Optional, Set

from . import NAME


class GitError(Exception):
    pass


class MergeConflict(Exception):
    pass


def git(repo: Path, *args: str, check: bool = True) -> str:
    p = subprocess.run(["git", "-C", str(repo)] + list(args),
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       encoding="utf-8", errors="replace")
    if check and p.returncode != 0:
        raise GitError("git %s failed (%d): %s" % (" ".join(args), p.returncode, p.stderr.strip()))
    return p.stdout.rstrip("\n")


def head(repo: Path, ref: str) -> str:
    return git(repo, "rev-parse", ref)


def ensure_excluded(repo: Path) -> None:
    common = Path(git(repo, "rev-parse", "--git-common-dir"))
    if not common.is_absolute():
        common = Path(repo) / common
    f = common / "info" / "exclude"
    f.parent.mkdir(parents=True, exist_ok=True)
    text = f.read_text() if f.exists() else ""
    have = set(text.splitlines())
    want = [".%s/" % NAME, ".%s-submission.md" % NAME, ".%s-prompt.md" % NAME,
            ".%s-tmp/" % NAME, ".claude/.cc-writes"]  # goldfish TMPDIR, Claude Code write log
    add = [w for w in want if w not in have]
    if add:
        if text and not text.endswith("\n"):
            text += "\n"
        f.write_text(text + "\n".join(add) + "\n")


def add_worktree(repo: Path, path: Path, branch: str, start: str) -> None:
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    git(repo, "worktree", "add", "-q", "-b", branch, str(path), start)


def remove_worktree(repo: Path, path: Path, delete_branch: Optional[str] = None) -> None:
    """Remove a worktree; an already-missing one is fine (stale entry is pruned)."""
    if Path(path).exists():
        git(repo, "worktree", "remove", "--force", str(path))
    git(repo, "worktree", "prune")
    if delete_branch and git(repo, "branch", "--list", delete_branch):
        git(repo, "branch", "-D", delete_branch)


def commit_all(wt: Path, message: str, exclude: List[str]) -> Optional[str]:
    git(wt, "add", "-A")
    for e in exclude:
        git(wt, "reset", "-q", "--", e, check=False)
    if git(wt, "diff", "--cached", "--name-only") == "":
        return None
    git(wt, "commit", "-q", "-m", message)
    return head(wt, "HEAD")


def diff(repo: Path, base: str, head_ref: str) -> str:
    return git(repo, "diff", "%s...%s" % (base, head_ref))


def changed_files(repo: Path, base: str, head_ref: str) -> List[str]:
    out = git(repo, "diff", "--name-only", "-z", "%s...%s" % (base, head_ref))
    return [f for f in out.split("\0") if f]


def merge_into(wt: Path, branch: str, message: str) -> str:
    p = subprocess.run(["git", "-C", str(wt), "merge", "--no-ff", "-m", message, branch],
                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                       encoding="utf-8", errors="replace")
    if p.returncode != 0:
        git(wt, "merge", "--abort", check=False)
        raise MergeConflict("merge of %s failed: %s" % (branch, (p.stdout + p.stderr).strip()))
    return head(wt, "HEAD")


def is_ancestor(repo: Path, a: str, b: str) -> bool:
    return subprocess.run(["git", "-C", str(repo), "merge-base", "--is-ancestor", a, b],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0


def _worktrees(repo: Path):
    paths, branches = [], set()
    for line in git(repo, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            paths.append(Path(line[len("worktree "):]))
        elif line.startswith("branch refs/heads/"):
            branches.add(line[len("branch refs/heads/"):])
    return paths, branches


def checked_out_branches(repo: Path) -> Set[str]:
    return _worktrees(repo)[1]


def prune_lemma_worktrees(repo: Path, run_id: Optional[str]) -> List[Path]:
    root = (Path(repo).resolve() / ("." + NAME) / "worktrees")
    if run_id:
        root = root / run_id
    removed = []
    for p in _worktrees(repo)[0]:
        rp = p.resolve()
        if rp != root and root in rp.parents:
            git(repo, "worktree", "remove", "--force", str(p))
            removed.append(p)
    git(repo, "worktree", "prune")
    return removed
