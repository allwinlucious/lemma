"""Sequential scheduler: tasks in dependency order, final integration gate, safe final merge.

run() is idempotent so a resumed run can call it again: terminal tasks are skipped, a
passed gate and a done final merge are not repeated, existing worktrees are reused.
"""
from __future__ import annotations

import re
from fnmatch import fnmatchcase
from pathlib import Path, PurePosixPath

from . import NAME, gitops
from .manifest import task_order
from .pipeline import (FINAL, SUBMISSION, SlotsExhausted, TaskPipeline, _bullets, commit_writer,
                       paths)
from .prompts import render

_OBJECT_ID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})", re.I)


def _test_path(path: str) -> bool:
    rel = PurePosixPath(path)
    if not rel.parts or rel.is_absolute() or ".." in rel.parts:
        return False
    return (len(rel.parts) > 1 and rel.parts[0] in ("test", "tests")) or any(
        fnmatchcase(rel.name, pat) for pat in ("test_*.py", "*_test.*", "*.test.*", "*.spec.*"))


def _name_status(status: str) -> list:
    fields = status.split("\0")
    if fields.pop():
        raise gitops.GitError("unterminated git diff --name-status output")
    fields_iter = iter(fields)
    records = []
    for kind in fields_iter:
        record = [kind, next(fields_iter, "")]
        if kind.startswith(("R", "C")):
            record.append(next(fields_iter, ""))
        if not all(record):
            raise gitops.GitError("incomplete git diff --name-status record")
        records.append(record)
    return records


class Scheduler:
    def __init__(self, manifest: dict, store, sup, run_dir: Path, backoff_s: float = 30.0):
        self.m = manifest
        self.store = store
        self.run_dir = Path(run_dir)
        self.pipe = TaskPipeline(manifest, store, sup, run_dir, backoff_s=backoff_s)
        p = paths(manifest)
        self.repo, self.run_branch, self.run_wt = p["repo"], p["run_branch"], p["run_wt"]
        self.base_wt = self.run_wt.parent / "_base"

    # --- state helpers -----------------------------------------------------------

    def _set_final(self, **fields) -> None:
        st = self.store.load()
        st["final"].update(fields)
        self.store.save(st)

    def _finish(self, result: str) -> str:
        st = self.store.load()
        st["result"] = result
        self.store.save(st)
        return result

    # --- run -----------------------------------------------------------------------

    def _ensure_run_branch(self) -> None:
        gitops.ensure_excluded(self.repo)
        if self.run_wt.exists():
            return
        gitops.git(self.repo, "worktree", "prune")
        if gitops.git(self.repo, "branch", "--list", self.run_branch):
            self.run_wt.parent.mkdir(parents=True, exist_ok=True)
            gitops.git(self.repo, "worktree", "add", "-q", str(self.run_wt), self.run_branch)
        else:
            gitops.add_worktree(self.repo, self.run_wt, self.run_branch, self.m["base_branch"])

    def run(self) -> str:
        if self.store.load()["final"].get("merge") == "merged":
            # done; finish cleanup in case a crash came between the merge and the cleanup
            gitops.remove_worktree(self.repo, self.run_wt, delete_branch=self.run_branch)
            if self.store.intent() is not None:
                self.store.clear_intent()
            return self._finish("complete")
        self._ensure_run_branch()
        for tid in task_order(self.m):
            self._run_task(tid)
        states = [t["state"] for t in self.store.load()["tasks"].values()]
        merged = states.count("merged")
        if merged < len(states):
            return self._finish("partial" if merged else "failed")
        if self.store.load()["final"].get("state") != "passed" and not self.final_gate():
            return self._finish("failed")
        self.final_merge()
        return self._finish("complete")

    def _run_task(self, tid: str) -> None:
        tasks = self.store.load()["tasks"]
        state = tasks[tid]["state"]
        if state in ("merged", "failed"):
            return
        task = next(t for t in self.m["tasks"] if t["id"] == tid)
        waiting = [d for d in task.get("depends_on") or [] if tasks[d]["state"] != "merged"]
        if waiting:
            if state != "blocked":
                self.store.set_task(tid, state="blocked")
                self.store.note(tid, "blocked: dependency %s not merged" % ", ".join(waiting))
            return
        try:
            self.pipe.execute(tid)
        except gitops.GitError as e:
            self.store.set_task(tid, state="failed")
            self.store.note(tid, "git error: %s" % e)

    # --- final gate ------------------------------------------------------------------

    def final_gate(self) -> bool:
        report = self.run_dir / "final-gate.txt"
        tasks = _bullets(["%s: %s" % (t["id"], t.get("title", "")) for t in self.m["tasks"]])
        reqs = _bullets(["%s: %s" % (r["id"], r.get("text", ""))
                         for r in self.m.get("requirements", [])])
        prompt = render("integration_test_writer",
                        integration_test_spec=self.m.get("integration_test_spec", ""),
                        requirements=reqs, tasks=tasks)
        try:
            # A retry must not treat a previous writer's rejected files as reviewed code.
            final = self.store.load()["final"]
            writer_head = gitops.head(self.run_wt, "HEAD")
            before = final.get("base_sha", writer_head)
            if not isinstance(before, str) or not _OBJECT_ID.fullmatch(before):
                raise gitops.GitError("invalid final gate base_sha: %r" % before)
            self._set_final(state="running", base_sha=before)
            self.pipe.call_slot(FINAL, "test_writer", None, self.m["lineup"][FINAL]["test_writer"],
                                self.run_wt, prompt, self.m["lead"]["family"])
            if (self.run_wt / SUBMISSION).exists():
                (self.run_wt / SUBMISSION).unlink()
            commit_writer(self.run_wt, writer_head, "%s(final): integration tests" % NAME)
            changes = _name_status(gitops.git(self.run_wt, "diff", "--no-renames", "--name-status",
                                              "-z", "%s..HEAD" % before))
        except (gitops.GitError, SlotsExhausted) as e:
            report.write_text(str(e) + "\n", encoding="utf-8")
            self._set_final(state="failed")
            return False
        if not changes and self.m.get("integration_test_spec"):
            report.write_text("no integration tests written\n", encoding="utf-8")
            self._set_final(state="failed")
            self.store.log(FINAL, "final gate failed: no integration tests written")
            return False
        listing = "\n".join("\t".join(record) for record in changes)
        changed = "files changed by the integration test-writer:\n%s\n\n" % (listing or "(none)")
        if any(record[0] != "A" or not _test_path(record[1]) for record in changes):
            report.write_text(changed + "only additions to test paths are allowed\n", encoding="utf-8")
            self._set_final(state="failed")
            self.store.log(FINAL, "final gate failed: test-writer changed files outside its scope")
            return False
        green, output = self.pipe._checks(self.run_wt)
        report.write_text(changed + (output if not green else "all checks passed") + "\n",
                          encoding="utf-8")
        self._set_final(state="passed" if green else "failed")
        self.store.log(FINAL, "final gate %s" % ("passed" if green else "failed"))
        return green

    # --- final merge -----------------------------------------------------------------

    def final_merge(self) -> str:
        if self.store.load()["final"].get("merge") == "merged":
            return "merged"
        base = self.m["base_branch"]
        command = "git merge --no-ff %s" % self.run_branch
        if self.m.get("merge") == "manual":
            return self._leave(command, "manual")
        gitops.remove_worktree(self.repo, self.base_wt)  # our own leftover holds base otherwise
        if base in gitops.checked_out_branches(self.repo):
            return self._leave(command, "base checked out")
        if not gitops.is_ancestor(self.repo, gitops.head(self.repo, base), self.run_branch):
            return self._leave(command, "base moved; re-verify")  # the gate never saw it
        self.store.record_intent("merge_final", base=base,
                                 expected=gitops.head(self.repo, base),
                                 run_head=gitops.head(self.repo, self.run_branch))
        self.base_wt.parent.mkdir(parents=True, exist_ok=True)
        try:
            gitops.git(self.repo, "worktree", "add", "-q", str(self.base_wt), base)
            gitops.merge_into(self.base_wt, self.run_branch,
                              "%s: merge %s" % (NAME, self.run_branch))
        except (gitops.GitError, gitops.MergeConflict) as e:
            gitops.remove_worktree(self.repo, self.base_wt)
            self.store.clear_intent()
            reason = ("merge conflict" if isinstance(e, gitops.MergeConflict)
                      else "worktree add failed")
            return self._leave(command, reason, str(e))
        gitops.remove_worktree(self.repo, self.base_wt)
        self._set_final(merge="merged")
        self.store.clear_intent()
        gitops.remove_worktree(self.repo, self.run_wt, delete_branch=self.run_branch)
        self.store.log(FINAL, "merged %s into %s" % (self.run_branch, base))
        return "merged"

    def _leave(self, command: str, reason: str, detail: str = "") -> str:
        self._set_final(merge="left", merge_command=command, merge_reason=reason)
        self.store.log(FINAL, "run branch left for you (%s%s): %s"
                       % (reason, ": " + detail if detail else "", command))
        return "left"
