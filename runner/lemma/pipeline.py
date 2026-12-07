"""Per-task pipeline: acceptance tests, build, checks, cross-family review, fix loop, merge."""
from __future__ import annotations

import shutil
import tempfile
import time
from pathlib import Path
from typing import Collection, Dict, List, Optional, Tuple

from . import NAME, gitops
from .adapters import get_adapter
from .adapters.base import RunResult, RunStatus
from .families import independent
from .manifest import limits
from .prompts import persona_text, render
from .verdict import panel_decision, parse_verdict

SUBMISSION = ".%s-submission.md" % NAME
EXCLUDE = [SUBMISSION, ".%s-prompt.md" % NAME]
BLIND = "robustness_blind"
FINAL = "_final"  # lineup key and call_slot task_id of the final integration gate
_RETRY_SAME = (RunStatus.RATE_LIMITED, RunStatus.TIMEOUT)  # retried after backoff_s
EDIT_ROLES = ("test_writer", "builder", "fixer")  # roles that change the task worktree


class SlotsExhausted(Exception):
    def __init__(self, role: str):
        super().__init__(role)
        self.role = role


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


def _bullets(items: List[str]) -> str:
    return "\n".join("- %s" % i for i in items) or "(none)"


class TaskPipeline:
    def __init__(self, manifest: dict, store, sup, run_dir: Path, backoff_s: float = 30.0):
        self.m = manifest
        self.store = store
        self.sup = sup
        self.run_dir = Path(run_dir)
        self.backoff_s = backoff_s
        self.limits = limits(manifest)
        self.timeout = int(self.limits["goldfish_timeout_s"])
        p = paths(manifest)
        self.repo, self.run_branch, self.run_wt = p["repo"], p["run_branch"], p["run_wt"]

    # --- goldfish calls ----------------------------------------------------

    def call_slot(self, task_id: str, role: str, persona: Optional[str], slots: List[dict],
                  cwd: Path, prompt: str,
                  author_family: Optional[Collection[str]]) -> Tuple[RunResult, dict]:
        """Run the first usable slot; returns only OK results.

        author_family: a family, or a collection of families, that must not be used.
        RATE_LIMITED/TIMEOUT retry the same slot once after backoff_s, ERROR retries it
        once at once; a second failure, AUTH_ERROR or a CLI that cannot start moves on.
        In the task worktree an edit role's retry or fallback starts from the commit seen
        before the call, so a failed attempt's partial edits never reach a commit.
        """
        key = role if persona is None else "%s:%s" % (role, persona)
        if author_family is None or self.m.get("degraded") is True:
            excluded = set()  # degraded: a single family, no cross-family check
        elif isinstance(author_family, str):
            excluded = {author_family}
        else:
            excluded = set(author_family)
        reset_to = None
        if role in EDIT_ROLES and Path(cwd) == task_wt(self.m, task_id):
            reset_to = gitops.head(cwd, "HEAD")
        tried = False
        for slot in slots:
            if any(not independent(slot, {"family": f}) for f in excluded):
                continue
            adapter = get_adapter(slot["cli"])
            res = None
            for attempt in (0, 1):
                if tried and reset_to is not None:
                    gitops.git(cwd, "reset", "-q", "--hard", reset_to)
                    gitops.git(cwd, "clean", "-fdq")
                tried = True
                try:
                    res = adapter.run(self.sup, role, slot, Path(cwd), prompt, self.timeout)
                except OSError as e:  # CLI missing or not executable: try the next slot
                    self.store.log(task_id, "%s: %s/%s cannot start: %s"
                                   % (key, slot["cli"], slot["model"], e))
                    break
                if res.status == RunStatus.OK:
                    st = self.store.load()
                    # FINAL is not a task: its slots live under state["final"]
                    entry = st["final"] if task_id == FINAL else st["tasks"][task_id]
                    entry["slots"] = dict(entry.get("slots") or {}, **{key: slot})
                    self.store.save(st)
                    return res, slot
                if res.status == RunStatus.AUTH_ERROR or attempt == 1:
                    break
                self.store.log(task_id, "%s: %s on %s/%s, retrying once"
                               % (key, res.status.value, slot["cli"], slot["model"]))
                if res.status in _RETRY_SAME:
                    time.sleep(self.backoff_s)
            self.store.log(task_id, "%s: giving up on %s/%s (%s)"
                           % (key, slot["cli"], slot["model"],
                              res.status.value if res else "not started"))
        raise SlotsExhausted(key)

    # --- helpers ---------------------------------------------------------------

    def _note(self, task_id: str, message: str) -> None:
        notes = list(self.store.load()["tasks"][task_id].get("notes") or [])
        self.store.set_task(task_id, notes=notes + [message])
        self.store.log(task_id, message)

    def _requirements(self, task: dict) -> str:
        text = {r["id"]: r.get("text", "") for r in self.m.get("requirements", [])}
        return _bullets(["%s: %s" % (r, text.get(r, "")) for r in task.get("requirements", [])])

    def _checks(self, wt: Path) -> Tuple[bool, str]:
        failures = []
        for c in self.m["checks"]:
            r = self.sup.shell(c["cmd"], wt, self.timeout)
            if r.exit_code != 0 or r.timed_out:
                failures.append("$ %s\n%s\n%s" % (c["cmd"], r.stdout, r.stderr))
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
        except SlotsExhausted as e:
            msg = "no independent model available for %s" % e.role
        except _TaskFailed as e:
            msg = str(e)
        self.store.set_task(task_id, state="failed")
        self._note(task_id, msg)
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
            self._note(tid, "degraded: no cross-family check")
        builders = lineup["builder"]
        _, writer = self.call_slot(tid, "test_writer", None, lineup["test_writer"], wt,
                                   render("test_writer", test_spec=task.get("test_spec", ""),
                                          **common),
                                   builders[0]["family"])
        if (wt / SUBMISSION).exists():  # a stray report from the test writer is not the builder's
            (wt / SUBMISSION).unlink()
        gitops.commit_all(wt, "%s(%s): tests" % (NAME, tid), EXCLUDE)
        acc = gitops.changed_files(wt, base, "HEAD")
        acc_blobs = {f: self._blob(wt, f) for f in acc}
        self.store.set_task(tid, acceptance_files=acc)
        if not acc:
            raise _TaskFailed("test-writer produced no acceptance tests")
        early = self._checks(wt)[0]
        self.store.set_task(tid, acc_passed_early=early)  # then a pass proves nothing
        if early:
            self._note(tid, "acceptance tests passed before implementation")

        # 2. building
        self.store.set_task(tid, state="building")
        coding = dict(common, acceptance_files=_bullets(acc), submission_path=SUBMISSION,
                      ponytail=bool(self.m.get("ponytail")))
        _, author = self.call_slot(tid, "builder", None, builders, wt, render("builder", **coding),
                                   writer["family"])
        authors = {author["family"]}  # every builder/fixer family: no reviewer may share one
        submission = self._take_submission(wt, tdir, 0)
        gitops.commit_all(wt, "%s(%s): build" % (NAME, tid), EXCLUDE)

        rounds = rebases = 0
        while True:
            # 3. checking, 4. in_review
            self.store.set_task(tid, state="checking")
            green, findings = self._checks(wt)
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
            _, author = self.call_slot(tid, "fixer", None, fix_slots, wt,
                                       render("fixer", findings=findings, **coding),
                                       writer["family"])
            authors.add(author["family"])
            submission = self._take_submission(wt, tdir, rounds)
            gitops.commit_all(wt, "%s(%s): fix %d" % (NAME, tid, rounds), EXCLUDE)

    def _review(self, task, lineup, wt, tdir, tag, base, acc_blobs, submission, authors,
                common) -> Tuple[str, str]:
        tid = task["id"]
        diff_path = tdir / ("diff-%s.patch" % tag)
        diff_path.write_text(gitops.diff(wt, base, "HEAD") + "\n", encoding="utf-8")
        red_flags = self._red_flags(wt, acc_blobs)
        verdicts, reports = {}, []
        for persona in task["panel"]:
            blind_dir = None
            if persona == BLIND:  # outside the repo, nothing but the diff
                blind_dir = Path(tempfile.mkdtemp(prefix="%s-blind-" % NAME))
                shutil.copyfile(str(diff_path), str(blind_dir / "diff.patch"))
                cwd, role = blind_dir, "blind_reviewer"
                prompt = render("reviewer_blind", diff_path="diff.patch",
                                persona=persona_text(BLIND))
            else:
                cwd, role = wt, "reviewer"
                prompt = render("reviewer", persona=persona_text(persona), submission=submission,
                                diff_path=str(diff_path), red_flags=red_flags, **common)
            verdict, output = None, ""
            try:
                for attempt in range(1 + int(self.limits["verdict_retries"])):
                    res, _ = self.call_slot(tid, role, persona, lineup["reviewers"][persona], cwd,
                                            prompt, authors)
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
