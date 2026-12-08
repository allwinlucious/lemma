---
name: lemma-build
description: Use after lemma-plan approval to run an approved Lemma run.json hands-off (goldfish test, build, review, fix and merge each task), watch progress and report; also to resume a stopped run or clean up a finished one.
license: Apache-2.0
---

# Lemma: build

You are the **lead**. The runner does the work with goldfish; you start it, watch it and report. You never edit product code, never edit `run.json` during a run, never push while the runner is running (runs are local) and never merge a task by hand. Publishing the finished run branch through a pull request (section 4) is yours.

## 0. Setup

1. Resolve the runner once: `LEMMA="<this skill's directory>/../../bin/lemma"` (absolute path). Every command below is `"$LEMMA" <subcommand>`.
2. `RUN` is the run directory `<repo>/.lemma/runs/<run_id>` from lemma-plan (or the one the user names). It holds `run.json`.
3. Check the approval still holds: the output of `python3 -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$RUN/run.json"` must equal the contents of `$RUN/approved.sha256`. If it is missing or differs, stop and go back to lemma-plan's approval gate.

## 1. Start the run

`"$LEMMA" run --manifest "$RUN/run.json"`

Start it with your host's **background / long-running command mode**, the one whose process the host tracks and ends with this session. The runner must die with the session: never detach it from the session in any way, and never wrap it to outlive the session. `--parent-pid` defaults to `auto` (the nearest claude/codex/agy session above it); leave it.

Tell the user the run has started and that the session must stay open until it finishes.

## 2. Watch

Every minute or so, while the runner is alive:

`"$LEMMA" status --run-dir "$RUN"`

Right after the start it may exit 2 because `state.json` does not exist yet: wait a few seconds and retry. stdout: `{"result": null|"complete"|"partial"|"failed", "tasks": {"T1": {"state", "rounds"}}, "final": {...}}`. States go pending → ready → testing → building → checking → in_review → fixing → merged | failed | blocked.

Relay only changes, one line each, e.g. `T2: in_review → fixing (round 1)` or `T1: merged`. Say nothing when nothing changed. If the user asks for detail, read the task's logs and reports under `$RUN`.

## 3. When the runner exits

On exit 0 and 1 it prints the path of `$RUN/report.md` on stdout. Exit codes:

| Exit | Meaning | What to do |
|---|---|---|
| 0 | complete: every task merged and the final gate passed | show report highlights |
| 1 | partial or failed: some tasks failed or were blocked, or the final gate failed | show report highlights, focus on what is unmerged and why |
| 2 | invalid or changed manifest, run already exists, or bad run dir (stderr says which) | existing run: offer `resume` or `clean`; invalid/changed manifest: back to lemma-plan |
| 3 | another runner holds this run's lock | do not start another; keep watching `status` |

Report highlights from `report.md`: per task the outcome, builder, test writer and reviewers (CLI + model + effort) and rounds; the requirement traceability table, calling out any requirement not proven; anything degraded (no cross-family check); worktrees and branches left for inspection; and whether the run branch was merged into the base. If it was not (base checked out, or `merge: manual`), show the exact merge command from the report and let the user run it.

## 4. Publish through a pull request (when the user works with PRs)

Do this only when the user asked for PRs, and only after the runner exits with a run branch worth publishing. Goldfish never push or touch the forge; you do it with the user's own `gh` (or `glab`) login.

1. Push the run branch: `git push -u origin <run branch>`. Never force-push.
2. Open the PR into the base branch with the report as its description: `gh pr create --base <base> --head <run branch> --title "<plan title>" --body-file "$RUN/report.md"`.
3. Let CI run the heavy checks; do not re-run the full suite locally. Wait with `gh pr checks <pr> --watch`.
4. CI red: fetch the failing job's log (`gh run view <run id> --log-failed`), save it under `$RUN`, and hand it to a fixer goldfish the same way as a review finding, through a new Lemma run or a fix task. Never fix it yourself. Push the fix and wait again.
5. CI green and the user's merge rule allows it: `gh pr merge <pr> --merge --match-head-commit <sha you saw pass>`. Otherwise leave the PR for the user and say so.

## Resume

After a crash, a stop or a closed session:

`"$LEMMA" resume --run-dir "$RUN"`

Start it the same way as `run` (host background mode, tied to the session) and watch it the same way. It continues from `state.json` and never repeats a completed step. Exit 2 with "manifest changed" means `run.json` was edited after the run started: start a new run through lemma-plan instead.

## Clean

`"$LEMMA" clean --run-dir "$RUN"` removes the run's leftover worktrees and branches. Add `--all` to also remove failed or blocked tasks' worktrees, which are kept for inspection; ask the user before using `--all`. Exit 3 means the run is still active: do not clean it.
