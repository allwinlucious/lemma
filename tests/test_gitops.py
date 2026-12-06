import subprocess

import pytest

from lemma import gitops


def _wt(repo, name="t1"):
    path = repo / ".lemma" / "worktrees" / "run1" / name
    gitops.add_worktree(repo, path, "lemma/" + name, "main")
    return path


def test_worktree_add_and_remove_with_branch(repo):
    path = _wt(repo)
    assert (path / "a.txt").exists()
    assert "lemma/t1" in gitops.checked_out_branches(repo)
    gitops.remove_worktree(repo, path, delete_branch="lemma/t1")
    assert not path.exists()
    assert gitops.git(repo, "branch", "--list", "lemma/t1") == ""


def test_commit_all_respects_exclude(repo):
    path = _wt(repo)
    (path / "b.txt").write_text("b\n")
    (path / ".lemma-submission.md").write_text("x\n")
    sha = gitops.commit_all(path, "add b", [".lemma-submission.md"])
    assert sha == gitops.head(path, "HEAD")
    files = gitops.changed_files(repo, "main", sha)
    assert files == ["b.txt"]


def test_commit_all_returns_none_when_clean(repo):
    path = _wt(repo)
    (path / ".lemma-submission.md").write_text("x\n")
    assert gitops.commit_all(path, "nothing", [".lemma-submission.md"]) is None


def test_merge_into_creates_merge_commit(repo):
    path = _wt(repo)
    (path / "b.txt").write_text("b\n")
    gitops.commit_all(path, "add b", [])
    (repo / "c.txt").write_text("c\n")
    gitops.git(repo, "add", "c.txt")
    gitops.git(repo, "commit", "-q", "-m", "c on main")
    sha = gitops.merge_into(path, "main", "merge main")
    assert sha == gitops.head(path, "HEAD")
    assert len(gitops.git(path, "rev-list", "--parents", "-n1", "HEAD").split()) == 3
    assert gitops.is_ancestor(repo, "main", "lemma/t1")
    assert "b.txt" in gitops.diff(repo, "main", "lemma/t1")


def test_merge_conflict_aborts_cleanly(repo):
    path = _wt(repo)
    (path / "a.txt").write_text("branch\n")
    gitops.commit_all(path, "branch edit", [])
    (repo / "a.txt").write_text("main\n")
    gitops.git(repo, "commit", "-q", "-am", "main edit")
    with pytest.raises(gitops.MergeConflict):
        gitops.merge_into(path, "main", "merge")
    assert gitops.git(path, "status", "--porcelain") == ""


def test_checked_out_branches_includes_main(repo):
    assert "main" in gitops.checked_out_branches(repo)


def test_ensure_excluded_idempotent(repo):
    gitops.ensure_excluded(repo)
    gitops.ensure_excluded(repo)
    ex = (repo / ".git" / "info" / "exclude").read_text().splitlines()
    for line in (".lemma/", ".lemma-submission.md", ".lemma-prompt.md"):
        assert ex.count(line) == 1
    assert gitops.git(repo, "status", "--porcelain") == ""


def test_git_error(repo):
    with pytest.raises(gitops.GitError):
        gitops.git(repo, "rev-parse", "nope-ref")
    assert gitops.git(repo, "rev-parse", "nope-ref", check=False) is not None


def test_prune_never_touches_user_worktree(repo, tmp_path):
    other = tmp_path / "other"
    gitops.git(repo, "worktree", "add", "-q", "-b", "user", str(other))
    a = _wt(repo, "t1")
    removed = gitops.prune_lemma_worktrees(repo, None)
    assert [p.resolve() for p in removed] == [a.resolve()]
    assert other.exists() and not a.exists()


def test_prune_scoped_to_run_id(repo):
    a = _wt(repo, "t1")
    b = repo / ".lemma" / "worktrees" / "run2" / "t2"
    gitops.add_worktree(repo, b, "lemma/t2", "main")
    gitops.prune_lemma_worktrees(repo, "run1")
    assert not a.exists() and b.exists()
