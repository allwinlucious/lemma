from lemma import gitops
from lemma.pipeline import task_branch, task_wt
from lemma.resume import clean, reconcile

from test_scheduler import Sched, final_tw, git, no_tests_task, ok_task


class Crash(RuntimeError):
    pass


def merges(repo, ref, subject):
    out = git(repo, "log", "--merges", "--format=%s", ref)
    return [l for l in out.splitlines() if l == subject]


def test_crash_after_merge_before_state_write_does_not_merge_twice(make_manifest, repo,
                                                                   fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch,
              ok_task("T1") + ok_task("T2") + [final_tw()],
              ids=["T1", "T2"], deps={"T2": ["T1"]})
    real = s.store.set_task
    crashed = []

    def set_task(tid, **fields):
        if tid == "T1" and fields.get("state") == "merged" and not crashed:
            crashed.append(tid)
            raise Crash("killed between merge and state write")
        return real(tid, **fields)
    monkeypatch.setattr(s.store, "set_task", set_task)
    try:
        s.sched.run()
        raise AssertionError("expected the simulated crash")
    except Crash:
        pass
    st = s.state()
    assert st["tasks"]["T1"]["state"] == "in_review"
    assert st["intent"]["action"] == "merge_task"
    assert len(merges(repo, s.run_branch, "lemma(T1): merge")) == 1

    reconcile(s.m, s.store)
    st = s.state()
    assert st["intent"] is None
    assert st["tasks"]["T1"]["state"] == "merged"
    assert st["tasks"]["T1"]["head_sha"]
    assert not task_wt(s.m, "T1").exists()
    assert not s.branch_exists(task_branch(s.m, "T1"))

    assert s.sched.run() == "complete"  # main checked out: final merge left
    st = s.state()
    assert st["tasks"]["T2"]["state"] == "merged"
    assert len(merges(repo, s.run_branch, "lemma(T1): merge")) == 1
    t2 = str(task_wt(s.m, "T2"))
    assert len([r for r in s.log("codex") if r["cwd"] == t2]) == 1  # T2 builder once
    assert len([r for r in s.log("agy") if r["cwd"] == t2]) == 1


def test_crash_during_final_merge_is_not_redone(make_manifest, repo, fake_path, monkeypatch):
    git(repo, "checkout", "-q", "-b", "other")
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1") + [final_tw()])
    main_before = gitops.head(repo, "main")
    real = gitops.remove_worktree

    def remove_worktree(r, path, delete_branch=None):
        if str(path).endswith("_base") and gitops.head(repo, "main") != main_before:
            raise Crash("killed after the final merge")
        return real(r, path, delete_branch=delete_branch)
    monkeypatch.setattr(gitops, "remove_worktree", remove_worktree)
    try:
        s.sched.run()
        raise AssertionError("expected the simulated crash")
    except Crash:
        pass
    monkeypatch.setattr(gitops, "remove_worktree", real)
    base_wt = repo / ".lemma" / "worktrees" / s.m["run_id"] / "_base"
    assert base_wt.exists()
    assert s.state()["intent"]["action"] == "merge_final"

    reconcile(s.m, s.store)
    st = s.state()
    assert st["intent"] is None
    assert st["final"]["merge"] == "merged"
    assert not base_wt.exists()

    assert s.sched.run() == "complete"
    subject = "lemma: merge %s" % s.run_branch
    assert len(merges(repo, "main", subject)) == 1
    assert not s.branch_exists(s.run_branch)
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "other"


def test_resume_resets_unfinished_worktree(make_manifest, repo, fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, [])
    (repo / "a.txt").write_text("user edit\n")  # the user's tree is never touched
    (repo / "user-untracked.txt").write_text("mine\n")
    base = gitops.head(repo, "main")
    wt = task_wt(s.m, "T1")
    gitops.add_worktree(repo, wt, task_branch(s.m, "T1"), base)
    (wt / "half.txt").write_text("half\n")
    git(wt, "add", "-A")
    git(wt, "commit", "-q", "-m", "half done")
    (wt / "a.txt").write_text("dirty\n")
    (wt / "stray.txt").write_text("untracked\n")
    s.store.set_task("T1", state="building", base_sha=base)

    reconcile(s.m, s.store)
    assert s.state()["tasks"]["T1"]["state"] == "pending"
    assert gitops.head(wt, "HEAD") == base
    assert git(wt, "status", "--porcelain") == ""
    assert not (wt / "stray.txt").exists()
    assert (repo / "a.txt").read_text() == "user edit\n"
    assert (repo / "user-untracked.txt").exists()


def test_clean_keeps_failed_by_default(make_manifest, repo, fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, no_tests_task() + ok_task("T2"),
              ids=["T1", "T2"])
    assert s.sched.run() == "partial"
    # a merged task's leftover worktree (e.g. crash before its cleanup)
    gitops.add_worktree(repo, task_wt(s.m, "T2"), task_branch(s.m, "T2"), s.run_branch)
    link = repo.parent / "link-to-repo"
    link.symlink_to(repo)
    removed = clean(link, s.m["run_id"], everything=False)
    assert removed == [task_wt(s.m, "T2").resolve()]
    assert not task_wt(s.m, "T2").exists()
    assert not s.branch_exists(task_branch(s.m, "T2"))
    assert task_wt(s.m, "T1").exists()  # failed: kept for inspection
    assert s.branch_exists(task_branch(s.m, "T1"))
    assert s.branch_exists(s.run_branch)  # run not complete
    assert s.run_wt.exists()


def test_clean_everything_removes_all_lemma_worktrees_only(make_manifest, repo, fake_path,
                                                           monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, no_tests_task() + ok_task("T2"),
              ids=["T1", "T2"])
    assert s.sched.run() == "partial"
    (repo / "a.txt").write_text("user edit\n")
    git(repo, "branch", "feature")
    user_wt = repo.parent / "user-wt"
    git(repo, "worktree", "add", "-q", str(user_wt), "feature")
    other_run = repo / ".lemma" / "worktrees" / "other-run" / "T9"
    gitops.add_worktree(repo, other_run, "lemma/other-run--T9", "main")

    not_a_task = "%s--other" % s.run_branch  # not a task of this run: kept
    git(repo, "branch", not_a_task)
    link = repo.parent / "link-to-repo"
    link.symlink_to(repo)
    removed = clean(link, s.m["run_id"], everything=True)
    assert task_wt(s.m, "T1").resolve() in removed
    assert all(p == p.resolve() for p in removed)
    assert s.branch_exists(not_a_task)
    assert not task_wt(s.m, "T1").exists()
    assert not s.run_wt.exists()
    assert not s.branch_exists(task_branch(s.m, "T1"))
    assert s.branch_exists(s.run_branch)  # run not complete: its branch is kept
    assert user_wt.exists() and s.branch_exists("feature") and s.branch_exists("main")
    assert other_run.exists() and s.branch_exists("lemma/other-run--T9")
    assert (repo / "a.txt").read_text() == "user edit\n"
    assert git(repo, "rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_reconcile_refuses_paths_outside_the_run_worktree_dir(make_manifest, repo, fake_path,
                                                             monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, [], ids=["../../.."])
    old = gitops.head(repo, "main")
    (repo / "b.txt").write_text("two\n")
    git(repo, "add", "-A")
    git(repo, "commit", "-q", "-m", "user commit")
    (repo / "a.txt").write_text("user edit\n")
    (repo / "user-untracked.txt").write_text("mine\n")
    (repo / ".lemma" / "worktrees" / s.m["run_id"]).mkdir(parents=True)  # as in a real run
    assert task_wt(s.m, "../../..").is_dir()
    assert task_wt(s.m, "../../..").resolve() == repo.resolve()
    s.store.set_task("../../..", state="building", base_sha=old)
    reconcile(s.m, s.store)
    assert gitops.head(repo, "HEAD") != old
    assert (repo / "a.txt").read_text() == "user edit\n"
    assert (repo / "user-untracked.txt").exists()


def test_reconcile_cleans_run_worktree_after_crashed_gate(make_manifest, repo, fake_path,
                                                          monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, [])
    s.sched._ensure_run_branch()
    head = gitops.head(s.run_wt, "HEAD")
    (s.run_wt / "tests").mkdir()
    (s.run_wt / "tests" / "half.sh").write_text("partial\n")
    (s.run_wt / "a.txt").write_text("partial\n")
    st = s.state()
    st["final"]["state"] = "running"
    s.store.save(st)
    reconcile(s.m, s.store)
    assert git(s.run_wt, "status", "--porcelain") == ""
    assert not (s.run_wt / "tests").exists()
    assert gitops.head(s.run_wt, "HEAD") == head


def test_reconcile_removes_leftovers_of_merged_tasks(make_manifest, repo, fake_path, monkeypatch):
    s = Sched(make_manifest, repo, fake_path, monkeypatch, ok_task("T1"))
    s.sched._ensure_run_branch()
    assert s.sched.pipe.execute("T1") == "merged"
    gitops.add_worktree(repo, task_wt(s.m, "T1"), task_branch(s.m, "T1"), s.run_branch)
    reconcile(s.m, s.store)
    assert not task_wt(s.m, "T1").exists()
    assert not s.branch_exists(task_branch(s.m, "T1"))
    assert s.state()["tasks"]["T1"]["state"] == "merged"
