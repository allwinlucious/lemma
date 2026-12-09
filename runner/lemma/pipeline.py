"""Per-task pipeline: acceptance tests, build, checks, cross-family review, fix loop, merge."""
from __future__ import annotations

import errno
import os
import re
import shutil
import tempfile
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Collection, Dict, List, Optional, Sequence, Tuple

from . import NAME, gitops
from .adapters.base import GOLDFISH_TMP, RunResult, RunStatus
from .config import load_config
from .envpolicy import check_env_with_notice
from .manifest import limits
from .prompts import persona_text, render
from .quota import read_quota, stop_note
from .slots import SlotsExhausted, UnavailableKey, call_with_fallback
from .verdict import panel_decision, parse_verdict

SUBMISSION = ".%s-submission.md" % NAME
NOTES = ".%s-notes.md" % NAME
# never committed: Lemma's own files, the edit roles' TMPDIR and Claude Code's write log
EXCLUDE = [SUBMISSION, NOTES, ".%s-prompt.md" % NAME, ".%s-tmp/" % NAME, ".claude/.cc-writes"]
BLIND = "robustness_blind"
FINAL = "_final"  # lineup key and call_slot task_id of the final integration gate
EDIT_ROLES = ("test_writer", "builder", "fixer")  # roles that change the task worktree


class _TaskFailed(Exception):
    pass


def paths(manifest: dict) -> dict:
    repo = Path(manifest["repo"])
    run_id = manifest["run_id"]
    return {"repo": repo,
            "run_branch": "%s/%s" % (NAME, run_id),
            "run_wt": repo / ("." + NAME) / "worktrees" / run_id / "_run"}


def task_branch(manifest: dict, task_id: str) -> str:
    # Not lemma/<run>/<task>: git refuses a ref under an existing ref (lemma/<run> is a branch).
    return "%s/%s--%s" % (NAME, manifest["run_id"], task_id)


def task_wt(manifest: dict, task_id: str) -> Path:
    return Path(manifest["repo"]) / ("." + NAME) / "worktrees" / manifest["run_id"] / task_id


def commit_writer(wt: Path, start_head: str, message: str) -> None:
    # Apply EXCLUDE to the writer's own commits as well as its uncommitted edits.
    if gitops.head(wt, "HEAD") != start_head:
        gitops.git(wt, "reset", "--soft", start_head)
    gitops.commit_all(wt, message, EXCLUDE)


def _bullets(items: List[str]) -> str:
    return "\n".join("- %s" % i for i in items) or "(none)"


def _remove_check_tree(tmp: Path) -> str:
    errors = []
    error_count = 0
    retried = set()

    def record_error(name, exc):
        nonlocal error_count
        error_count += 1
        if len(errors) < 5:
            errors.append("%s: %s" % (name, exc))

    def make_writable(path):
        if os.chmod in os.supports_follow_symlinks:
            os.chmod(path, 0o700, follow_symlinks=False)
        elif not path.is_symlink():
            os.chmod(path, 0o700)

    def onerror(func, name, exc_info):
        exc = exc_info[1]
        operation = (func, name)
        if isinstance(exc, PermissionError) and operation not in retried:
            retried.add(operation)
            path = Path(name)
            try:
                # Unlinking a file needs write permission on its parent.
                if path != tmp:
                    make_writable(path.parent)
                if func in (os.unlink, os.rmdir):
                    func(name)
                elif func in (os.open, os.scandir, os.lstat):
                    make_writable(path)
                    shutil.rmtree(name, onerror=onerror)
                else:
                    raise exc
                return
            except Exception as retry_exc:
                exc = retry_exc
        if not isinstance(exc, FileNotFoundError):
            record_error(name, exc)

    try:
        shutil.rmtree(str(tmp), onerror=onerror)
    except Exception as exc:
        record_error(tmp, exc)
    if error_count > len(errors):
        errors.append("%d more cleanup errors" % (error_count - len(errors)))
    return "\n".join(errors)


class TaskPipeline:
    def __init__(self, manifest: dict, store, sup, run_dir: Path, backoff_s: float = 30.0,
                 clock=datetime.now, sleep=time.sleep):
        self.m = manifest
        self.store = store
        self.sup = sup
        self.run_dir = Path(run_dir)
        self.backoff_s = backoff_s
        self.clock, self.sleep = clock, sleep
        self.limits = limits(manifest)
        self.timeout = int(self.limits["goldfish_timeout_s"])
        p = paths(manifest)
        self.repo, self.run_branch, self.run_wt = p["repo"], p["run_branch"], p["run_wt"]
        config, _ = load_config(self.repo)
        self.quota_stop = config["quota_stop"]

    # --- goldfish calls ----------------------------------------------------

    def call_slot(self, task_id: str, role: str, persona: Optional[str], slots: List[dict],
                  cwd: Path, prompt: str, author_family: Optional[Collection[str]],
                  read_dirs: Sequence[Path] = ()) -> Tuple[RunResult, dict]:
        """Run the first usable slot; returns only OK results.

        author_family: a family, or a collection of families, that must not be used.
        RATE_LIMITED/TIMEOUT retry the same slot once after backoff_s, ERROR retries it
        once at once. A second failure, AUTH_ERROR, UNAVAILABLE or a CLI that cannot
        start moves on. Model and CLI quota exclusions are saved across resumes.
        In the task worktree (or the run worktree, for the final gate) an edit role's retry
        or fallback starts from the commit seen before the call, except after a usage
        limit: the next attempt in that chain continues the partial work.
        Every move to a fallback slot is appended to the task state as `swaps`.
        """
        key = role if persona is None else "%s:%s" % (role, persona)
        if author_family is None:
            excluded = set()
        elif isinstance(author_family, str):
            excluded = {author_family}
        else:
            excluded = set(author_family)
        if self.m.get("degraded") is True and (
                role in EDIT_ROLES or all(s.get("family") in excluded for s in slots)):
            # degraded: one family does all writing, so edit roles drop the check; a reviewer
            # keeps it while its slots offer another family (never review your own work
            # just because the other family failed), else (true single family) drops it
            excluded = set()
        before_retry = None
        if role in EDIT_ROLES and Path(cwd) in (task_wt(self.m, task_id), self.run_wt):
            reset_to = gitops.head(cwd, "HEAD")

            def before_retry(failed=None):
                if failed is not None and failed["reason"] == RunStatus.RATE_LIMITED.value:
                    previous = failed["from"]
                    return prompt.rstrip("\n") + (
                        "\n\n## Handoff\n"
                        "A previous agent (%s %s) hit its usage limit mid-task. Its partial "
                        "work is in the working tree (see git status / git diff HEAD) and its "
                        "progress notes are in %s if present. Continue from that work; "
                        "redo a part only if it is wrong."
                        % (previous["cli"], previous["model"], NOTES))
                gitops.git(cwd, "reset", "-q", "--hard", reset_to)
                gitops.git(cwd, "clean", "-fdq")
                return prompt

        def entry(st: dict) -> dict:  # FINAL is not a task: its slots live under state["final"]
            return st["final"] if task_id == FINAL else st["tasks"][task_id]

        def record(event: dict) -> None:
            st = self.store.load()
            e = entry(st)
            e["swaps"] = list(e.get("swaps") or []) + [event]
            self.store.save(st)

        def persist_unavailable(key: UnavailableKey) -> None:
            st = self.store.load()
            st.setdefault("unavailable", []).append(key)
            self.store.save(st)

        def note(message):
            st = self.store.load()
            e = entry(st)
            e.setdefault("notes", []).append(message)
            self.store.save(st)
            self.store.log(task_id, message)

        def before_launch(slot):
            cli = slot["cli"]
            if cli not in self.quota_stop:
                return True
            message = stop_note(cli, read_quota(self.sup, [cli]).get(cli, {}), self.quota_stop)
            if message:
                note(message)
            return not message

        unavailable = {tuple(key) for key in self.store.load().get("unavailable", [])}
        for attempt in (0, 1):
            previously_unavailable = set(unavailable)
            try:
                res, slot = call_with_fallback(
                    self.sup, role, persona, slots, cwd, prompt, self.timeout,
                    excluded, self.backoff_s, record=record,
                    log=lambda m: self.store.log(task_id, m),
                    before_retry=before_retry, read_dirs=read_dirs,
                    unavailable=unavailable, on_unavailable=persist_unavailable,
                    log_dir=self.run_dir / "tasks" / task_id,
                    clock=self.clock, sleep=self.sleep, before_launch=before_launch)
                break
            except SlotsExhausted as exc:
                if attempt or not exc.resets:
                    raise
                reset, cli = min(exc.resets)
                until = reset + timedelta(seconds=60)
                seconds = max(0, (until - self.clock()).total_seconds())
                st = self.store.load()
                e = entry(st)
                spent = e.get("quota_wait_s", 0)
                if spent + seconds > self.limits["max_quota_wait_min"] * 60:
                    raise
                # A resume during sleep must see the reserved budget and the eligible slots.
                e["quota_wait_s"] = spent + seconds
                unavailable = previously_unavailable
                st["unavailable"] = sorted(unavailable, key=lambda k: (k[0], k[1] or ""))
                self.store.save(st)
                note("waiting for %s quota until %s" % (cli, until.strftime("%H:%M")))
                remaining = seconds
                while remaining > 0:
                    if self.sup._closed:
                        raise RuntimeError("supervisor is shutting down")
                    delay = min(1, remaining)
                    self.sleep(delay)
                    remaining -= delay
                if self.sup._closed:
                    raise RuntimeError("supervisor is shutting down")
                if before_retry is not None:
                    before_retry()
            finally:
                if role in EDIT_ROLES:
                    (Path(cwd) / NOTES).unlink(missing_ok=True)
        st = self.store.load()
        e = entry(st)
        e["slots"] = dict(e.get("slots") or {}, **{key: slot})
        self.store.save(st)
        return res, slot

    # --- helpers ---------------------------------------------------------------

    def _requirements(self, task: dict) -> str:
        text = {r["id"]: r.get("text", "") for r in self.m.get("requirements", [])}
        return _bullets(["%s: %s" % (r, text.get(r, "")) for r in task.get("requirements", [])])

    def _checks(self, wt: Path, task_id: str = FINAL) -> Tuple[bool, str]:
        """Run one batch with a filtered environment and its own private TMPDIR."""
        failures = []
        root = Path(wt) / GOLDFISH_TMP
        made = False
        tmp = None
        try:
            try:
                try:
                    root.mkdir(mode=0o700)
                    made = True
                except FileExistsError:
                    if root.is_symlink() or not root.is_dir():
                        raise OSError("temporary path must be a real directory") from None
                tmp = tempfile.mkdtemp(prefix="check-", dir=root)
            except OSError as exc:
                message = "cannot create check directory under %s: %s" % (root, exc)
                if task_id != FINAL:
                    raise _TaskFailed(message) from exc
                return False, message
            env, notice = check_env_with_notice(tmp)
            env.setdefault(
                "COMPOSE_PROJECT_NAME",
                re.sub(r"[^a-z0-9_-]", "-", "%s-%s-%s" % (
                    NAME, self.m["run_id"].lower(), task_id.lower())))
            if notice:
                self.store.log(task_id, notice)
            for c in self.m["checks"]:
                r = self.sup.shell(c["cmd"], wt, self.timeout, env=env)
                if r.exit_code != 0 or r.timed_out:
                    failures.append("$ %s\n%s\n%s" % (c["cmd"], r.stdout, r.stderr))
        finally:
            if tmp is not None:
                cleanup_error = _remove_check_tree(Path(tmp))
                if cleanup_error:
                    self.store.log(task_id, "could not remove check directory %s: %s"
                                   % (tmp, cleanup_error))
            if made:
                try:
                    root.rmdir()
                except Exception as exc:
                    if not isinstance(exc, OSError) or exc.errno not in (
                            errno.ENOENT, errno.ENOTEMPTY, errno.EEXIST):
                        self.store.log(task_id, "could not remove check root %s: %s" % (root, exc))
        if failures and notice:
            failures.insert(0, notice)
        return not failures, "\n".join(failures)

    def _take_submission(self, wt: Path, tdir: Path, n: int) -> str:
        src, dst = wt / SUBMISSION, tdir / ("submission-%d.md" % n)
        if src.exists():
            shutil.move(str(src), str(dst))
        else:
            dst.write_text("(no submission written)\n", encoding="utf-8")
        return dst.read_text(encoding="utf-8")

    @staticmethod
    def _blob(wt: Path, path: str) -> str:
        return gitops.git(wt, "rev-parse", "-q", "--verify", "HEAD:" + path, check=False)

    def _red_flags(self, wt: Path, acc_blobs: Dict[str, str]) -> str:
        flags = []
        for f, blob in sorted(acc_blobs.items()):
            now = self._blob(wt, f)
            if now != blob:
                flags.append("%s (%s after the acceptance tests were written)"
                             % (f, "deleted" if not now else "modified"))
        return _bullets(flags) if flags else "none"

    # --- pipeline --------------------------------------------------------------

    def execute(self, task_id: str) -> str:
        task = next(t for t in self.m["tasks"] if t["id"] == task_id)
        try:
            return self._run(task)
        except (SlotsExhausted, _TaskFailed) as e:
            msg = str(e)
        self.store.set_task(task_id, state="failed")
        self.store.note(task_id, msg)
        return "failed"

    def _run(self, task: dict) -> str:
        tid = task["id"]
        if not task.get("panel"):
            raise _TaskFailed("no reviewers in panel")
        lineup = self.m["lineup"][tid]
        wt, branch = task_wt(self.m, tid), task_branch(self.m, tid)
        tdir = self.run_dir / "tasks" / tid
        tdir.mkdir(parents=True, exist_ok=True)
        common = dict(task_brief=task.get("brief", ""), requirements=self._requirements(task))

        # 1. testing: acceptance tests first, on a fresh branch off the run-branch head
        gitops.ensure_excluded(self.repo)
        gitops.remove_worktree(self.repo, wt, delete_branch=branch)  # leftovers of a prior attempt
        base = gitops.head(self.repo, self.run_branch)
        gitops.add_worktree(self.repo, wt, branch, base)
        self.store.set_task(tid, state="testing", base_sha=base, head_sha=None, rounds=0)
        if self.m.get("degraded") is True:
            self.store.note(tid, "degraded: one family does all writing (tests and code)")
        builders = lineup["builder"]
        _, writer = self.call_slot(tid, "test_writer", None, lineup["test_writer"], wt,
                                   render("test_writer", test_spec=task.get("test_spec", ""),
                                          **common),
                                   builders[0]["family"])
        if (wt / SUBMISSION).exists():  # a stray report from the test writer is not the builder's
            (wt / SUBMISSION).unlink()
        commit_writer(wt, base, "%s(%s): tests" % (NAME, tid))
        acc = gitops.changed_files(wt, base, "HEAD")
        acc_blobs = {f: self._blob(wt, f) for f in acc}
        self.store.set_task(tid, acceptance_files=acc)
        if not acc:
            raise _TaskFailed("test-writer produced no acceptance tests")
        early = self._checks(wt, tid)[0]
        self.store.set_task(tid, acc_passed_early=early)  # then a pass proves nothing
        if early:
            self.store.note(tid, "acceptance tests passed before implementation")

        # 2. building
        self.store.set_task(tid, state="building")
        coding = dict(common, acceptance_files=_bullets(acc), submission_path=SUBMISSION,
                      ponytail=bool(self.m.get("ponytail")))
        writer_head = gitops.head(wt, "HEAD")
        _, author = self.call_slot(tid, "builder", None, builders, wt, render("builder", **coding),
                                   writer["family"])
        authors = {author["family"]}  # every builder/fixer family: no reviewer may share one
        submission = self._take_submission(wt, tdir, 0)
        commit_writer(wt, writer_head, "%s(%s): build" % (NAME, tid))

        rounds = rebases = 0
        while True:
            # 3. checking, 4. in_review
            self.store.set_task(tid, state="checking")
            green, findings = self._checks(wt, tid)
            if green:
                self.store.set_task(tid, state="in_review")
                tag = "%d" % rounds if not rebases else "%d.rebase%d" % (rounds, rebases)
                decision, findings = self._review(task, lineup, wt, tdir, tag, base, acc_blobs,
                                                  submission, authors, common)
                if decision == "approve":
                    new_base = self._merge(tid, wt, branch, base)
                    if new_base is None:
                        return "merged"
                    base = new_base  # rebased onto a moved run branch: re-check, same round
                    rebases += 1
                    continue
            # 5. fixing
            if rounds >= int(self.limits["task_rounds"]):
                raise _TaskFailed("round budget exhausted after %d rounds" % rounds)
            rounds += 1
            self.store.set_task(tid, state="fixing", rounds=rounds)
            fix_slots = [author] + [s for s in builders if s != author]
            writer_head = gitops.head(wt, "HEAD")
            _, author = self.call_slot(tid, "fixer", None, fix_slots, wt,
                                       render("fixer", findings=findings, **coding),
                                       writer["family"])
            authors.add(author["family"])
            submission = self._take_submission(wt, tdir, rounds)
            commit_writer(wt, writer_head, "%s(%s): fix %d" % (NAME, tid, rounds))

    def _review(self, task, lineup, wt, tdir, tag, base, acc_blobs, submission, authors,
                common) -> Tuple[str, str]:
        tid = task["id"]
        diff_path = tdir / ("diff-%s.patch" % tag)
        diff_path.write_text(gitops.diff(wt, base, "HEAD") + "\n", encoding="utf-8")
        # what a reviewer may read outside the worktree: only this round's diff and
        # submission, not the task dir with earlier reviewers' reports
        review_in = tdir / ("reviewer-input-%s" % tag)
        shutil.rmtree(str(review_in), ignore_errors=True)
        review_in.mkdir()
        shutil.copyfile(str(diff_path), str(review_in / "diff.patch"))
        (review_in / "submission.md").write_text(submission, encoding="utf-8")
        red_flags = self._red_flags(wt, acc_blobs)
        verdicts, reports = {}, []
        for persona in task["panel"]:
            blind_dir, read_dirs = None, [review_in]
            if persona == BLIND:  # outside the repo, nothing but the diff
                blind_dir = Path(tempfile.mkdtemp(prefix="%s-blind-" % NAME))
                shutil.copyfile(str(diff_path), str(blind_dir / "diff.patch"))
                cwd, role, read_dirs = blind_dir, "blind_reviewer", []
                prompt = render("reviewer_blind", diff_path="diff.patch",
                                persona=persona_text(BLIND))
            else:
                cwd, role = wt, "reviewer"
                prompt = render("reviewer", persona=persona_text(persona), submission=submission,
                                diff_path=str(review_in / "diff.patch"), red_flags=red_flags,
                                **common)
            verdict, output = None, ""
            try:
                for attempt in range(1 + int(self.limits["verdict_retries"])):
                    res, _ = self.call_slot(tid, role, persona, lineup["reviewers"][persona], cwd,
                                            prompt, authors, read_dirs=read_dirs)
                    output = res.output
                    (tdir / ("review-%s-%d-%s.md" % (tag, attempt, persona))).write_text(
                        output, encoding="utf-8")
                    verdict = parse_verdict(output) if res.status == RunStatus.OK else None
                    if verdict is not None:
                        break
            finally:
                if blind_dir is not None:
                    shutil.rmtree(str(blind_dir), ignore_errors=True)
            verdicts[persona] = verdict
            reports.append("## Review: %s (%s)\n%s"
                           % (persona, verdict or "no verdict", output.strip()))
        return panel_decision(verdicts), "\n\n".join(reports)

    def _merge(self, tid: str, wt: Path, branch: str, base: str) -> Optional[str]:
        """Merge into the run branch. Returns None when merged, or the new base after a rebase."""
        run_head = gitops.head(self.repo, self.run_branch)
        self.store.record_intent("merge_task", task=tid, expected=run_head,
                                 head=gitops.head(wt, "HEAD"))
        if run_head != base:
            self.store.clear_intent()
            try:
                gitops.git(wt, "rebase", "-q", run_head)
            except gitops.GitError as e:
                gitops.git(wt, "rebase", "--abort", check=False)
                raise _TaskFailed("rebase onto the run branch failed: %s" % e)
            self.store.set_task(tid, base_sha=run_head)
            self.store.log(tid, "run branch moved; rebased onto %s" % run_head[:12])
            return run_head
        try:
            sha = gitops.merge_into(self.run_wt, branch, "%s(%s): merge" % (NAME, tid))
        except gitops.MergeConflict as e:
            self.store.clear_intent()
            raise _TaskFailed(str(e))
        self.store.set_task(tid, state="merged", head_sha=sha)
        self.store.clear_intent()
        gitops.remove_worktree(self.repo, wt, delete_branch=branch)
        return None
