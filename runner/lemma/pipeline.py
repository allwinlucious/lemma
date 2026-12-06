"""Per-task pipeline: acceptance tests, build, checks, cross-family review, fix loop, merge."""
from __future__ import annotations

import shutil
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from . import NAME, gitops
from .adapters import get_adapter
from .adapters.base import RunResult, RunStatus
from .families import independent
from .prompts import persona_text, render
from .verdict import panel_decision, parse_verdict

SUBMISSION = ".%s-submission.md" % NAME
EXCLUDE = [SUBMISSION, ".%s-prompt.md" % NAME]
BLIND = "robustness_blind"
_RETRY_SAME = (RunStatus.RATE_LIMITED, RunStatus.TIMEOUT)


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
        self.limits = manifest["limits"]
        self.timeout = int(self.limits["goldfish_timeout_s"])
        p = paths(manifest)
        self.repo, self.run_branch, self.run_wt = p["repo"], p["run_branch"], p["run_wt"]

    # --- goldfish calls ----------------------------------------------------

    def call_slot(self, task_id: str, role: str, persona: Optional[str], slots: List[dict],
                  cwd: Path, prompt: str, author_family: Optional[str]) -> Tuple[RunResult, dict]:
        key = role if persona is None else "%s:%s" % (role, persona)
        for slot in slots:
            if author_family is not None and not independent(slot, {"family": author_family}):
                continue
            adapter = get_adapter(slot["cli"])
            res = None
            for attempt in (0, 1):
                try:
                    res = adapter.run(self.sup, role, slot, Path(cwd), prompt, self.timeout)
                except OSError as e:  # CLI missing or not executable: try the next slot
                    self.store.log(task_id, "%s: %s/%s cannot start: %s"
                                   % (key, slot["cli"], slot["model"], e))
                    break
                if res.status in _RETRY_SAME and attempt == 0:
                    self.store.log(task_id, "%s: %s on %s/%s, retrying once"
                                   % (key, res.status.value, slot["cli"], slot["model"]))
                    time.sleep(self.backoff_s)
                    continue
                break
            if res is not None and res.status in (RunStatus.OK, RunStatus.ERROR):
                used = dict(self.store.load()["tasks"][task_id].get("slots") or {})
                used[key] = slot
                self.store.set_task(task_id, slots=used)
                return res, slot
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
        if self._checks(wt)[0]:
            self._note(tid, "acceptance tests passed before implementation")

        # 2. building
        self.store.set_task(tid, state="building")
        coding = dict(common, acceptance_files=_bullets(acc), submission_path=SUBMISSION,
                      ponytail=bool(self.m.get("ponytail")))
        _, author = self.call_slot(tid, "builder", None, builders, wt, render("builder", **coding),
                                   writer["family"])
        submission = self._take_submission(wt, tdir, 0)
        gitops.commit_all(wt, "%s(%s): build" % (NAME, tid), EXCLUDE)

        rounds = 0
        while True:
            # 3. checking, 4. in_review
            self.store.set_task(tid, state="checking")
            green, findings = self._checks(wt)
            if green:
                self.store.set_task(tid, state="in_review")
                decision, findings = self._review(task, lineup, wt, tdir, rounds, base, acc_blobs,
                                                  submission, author["family"], common)
                if decision == "approve":
                    new_base = self._merge(tid, wt, branch, base)
                    if new_base is None:
                        return "merged"
                    base = new_base  # rebased onto a moved run branch: re-check, same round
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
            submission = self._take_submission(wt, tdir, rounds)
            gitops.commit_all(wt, "%s(%s): fix %d" % (NAME, tid, rounds), EXCLUDE)

    def _review(self, task, lineup, wt, tdir, rnd, base, acc_blobs, submission, author_family,
                common) -> Tuple[str, str]:
        tid = task["id"]
        diff_path = tdir / ("diff-%d.patch" % rnd)
        diff_path.write_text(gitops.diff(wt, base, "HEAD") + "\n", encoding="utf-8")
        red_flags = self._red_flags(wt, acc_blobs)
        verdicts, reports = {}, []
        for persona in task.get("panel") or []:
            if persona == BLIND:
                cwd = tdir / ("blind-%d" % rnd)
                shutil.rmtree(str(cwd), ignore_errors=True)
                cwd.mkdir(parents=True)
                shutil.copyfile(str(diff_path), str(cwd / "diff.patch"))
                role, prompt = "blind_reviewer", render("reviewer_blind", diff_path="diff.patch")
            else:
                cwd, role = wt, "reviewer"
                prompt = render("reviewer", persona=persona_text(persona), submission=submission,
                                diff_path=str(diff_path), red_flags=red_flags, **common)
            verdict, output = None, ""
            for _ in range(1 + int(self.limits.get("verdict_retries", 1))):
                res, _ = self.call_slot(tid, role, persona, lineup["reviewers"][persona], cwd,
                                        prompt, author_family)
                output = res.output
                verdict = parse_verdict(output)
                if verdict is not None:
                    break
            verdicts[persona] = verdict
            reports.append("## Review: %s (%s)\n%s"
                           % (persona, verdict or "no verdict", output.strip()))
        if not verdicts:  # no panel configured: green checks are the bar
            return "approve", ""
        return panel_decision(verdicts), "\n\n".join(reports)

    def _merge(self, tid: str, wt: Path, branch: str, base: str) -> Optional[str]:
        """Merge into the run branch. Returns None when merged, or the new base after a rebase."""
        run_head = gitops.head(self.repo, self.run_branch)
        self.store.record_intent("merge_task", task=tid, expected=run_head)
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
