---
name: lemma-plan
description: Use when the user wants to plan a feature or change that goldfish from other model families will test, build and review hands-off. Writes the brief and plan with the user section by section, proposes the model lineup, gets the plan reviewed cross-family, runs preflight and takes the single approval, then hands off to lemma-build.
license: Apache-2.0
---

# Lemma: plan

You are the **lead**. You hold the conversation, write the brief and the plan with the user, and prepare `run.json`. You never write product code. Goldfish (fresh CLI processes from other model families) do all building, testing and reviewing after approval.

Run every command below as a plain shell command and read its output. Planning subcommands print JSON on stdout and human messages on stderr. Exit codes: 0 ok, 1 problems found, 2 bad input.

## 0. Setup

1. Resolve the runner once and reuse it: `LEMMA="<this skill's directory>/../../bin/lemma"` (absolute path). Every command below is `"$LEMMA" <subcommand>`.
2. `REPO=$(git rev-parse --show-toplevel)` (absolute). If this is not a git repo, stop and tell the user Lemma needs one.
3. Base branch: the current branch (`git branch --show-current`) unless the user names another. It must exist.
4. If the repo has no commits (`git rev-parse --verify -q HEAD` fails), tell the user a build needs a base commit. Offer to make an initial commit, and make it only after they say OK. Planning may continue meanwhile.
5. Pick `RUN_ID` = `YYYYMMDD-HHMMSS-<slug>` (local time, slug = 2-4 lowercase words from the feature, letters/digits/dashes, never `--`). `RUN="$REPO/.lemma/runs/$RUN_ID"`; `mkdir -p "$RUN"`.
6. Keep `.lemma/` out of the user's status: if `.git/info/exclude` (from `git rev-parse --git-path info/exclude`) has no `.lemma/` line, append one. Never edit `.gitignore` or other tracked files for this.

## 1. Brief (interactive)

Explore the idea with the user: the problem, who it is for, what success looks like, constraints, what is out of scope. Ask one question at a time. Read the relevant code yourself. When the user agrees, write `$RUN/brief.md`.

## 2. Plan (interactive, one section at a time)

Write `$RUN/plan.md` section by section. Show each section and get the user's OK before the next; revise until they agree.

1. **Requirements**: numbered `R1`, `R2`, … each one testable sentence.
2. **CI** (spec §6):
   - No CI in the repo (or a new repo): Lemma owns CI. Write the stages as exact commands with their tool prerequisites. Lemma does not yet generate a CI task, so say so in the section; the local checks below are the gate.
   - CI exists: suggest improvements. If the user accepts, Lemma owns CI from then on; if they decline, Lemma does not touch CI.
   - Either way, record the repo's existing check commands (lint, tests, build) for local runs.
3. **Checks**: give at least one named shell command that must pass in each finished task worktree. Fill `needs` for each check with the program names it needs on PATH and its repo-relative input paths. Use `[]` for no prerequisites; omitting the field leaves prerequisites unverified.
4. **Tasks**, in dependency order. Each task has: `id` (e.g. `T1`; letters, digits, `.`, `_`, `-`, no `--`), title, scope, files touched, `depends_on`, the requirement IDs it covers, `risk` (`trivial | routine | high`, with one line why), whether it is performance-sensitive (`performance: true` adds a Performance reviewer to its panel), and a **test spec**: unit and acceptance tests, each mapped to requirement IDs, with the exact interfaces (module paths, function signatures, CLI flags) the tests call, so tests written before the code compile. Panel size follows risk: trivial one reviewer, routine requirements & logic + tests & CI, high the full panel. Tell the user that high risk costs more usage.
5. **Integration test spec**: run-level tests that exercise the requirements end to end after every task merges.

**A requirement with no test blocks approval.** Check that every R-id appears in some task's requirements and in some test, before moving on.

## 3. Lineup

1. `"$LEMMA" discover > "$RUN/discovered.json"`. Show which CLIs are installed and signed in. If none besides yours is signed in, tell the user Lemma needs at least one other CLI (otherwise the run is degraded: one family does all writing, tests and code).
2. Identify yourself (the lead) in that output: your CLI, the model you are running as, its family; pick your effort (normally `high`). Lead slot: `{"cli", "model", "effort", "family"}`.
3. `"$LEMMA" scores --need <model base names from discover>`. It refreshes the LiveBench snapshot by itself when it is stale or a model is unscored, and prints only `release`, `origin` and `fetched`: note them for the approval. Ranking is done by `lineup`, not by you.
4. Write `$RUN/draft.json`:
   ```json
   {"schema": 1, "run_id": "<RUN_ID>", "repo": "<REPO absolute>", "base_branch": "<branch>",
    "mode": "local", "lead": {"cli": "...", "model": "...", "effort": "...", "family": "..."},
    "requirements": [{"id": "R1", "text": "..."}],
    "checks": [{"name": "unit", "cmd": "sh scripts/test.sh", "needs": ["sh", "scripts/test.sh"]}],
    "integration_test_spec": "...",
    "tasks": [{"id": "T1", "title": "...", "depends_on": [], "requirements": ["R1"],
               "risk": "routine", "performance": false,
               "brief": "<scope, files touched, notes from the plan>",
               "test_spec": "<the task's test spec with interfaces>"}]}
   ```
   Add `ponytail`, `merge` or `limits` only when the user overrides them; otherwise the user/repo config fills them.
5. `"$LEMMA" lineup --draft "$RUN/draft.json" --out "$RUN/run.json" --discovered "$RUN/discovered.json"`
   - Lineup checks each available CLI's quota and reports the readings in its notes. The Claude check makes one small Haiku call. Use `--quota FILE` for saved readings or `--no-quota` to skip the probes.
   - Exit 0: stdout has `degraded`, `notes` and `scores`. Read `$RUN/run.json` for `lineup`, the panels, `ponytail`, `merge`, `limits`.
   - Exit 1: stdout `{"error": ...}`: no lineup is possible (e.g. no usable model). Tell the user what is missing.
   - Exit 2: stderr lists what is wrong with the draft. Fix the draft and run again.
6. Show the lineup: for each task, test writer, builder and each reviewer persona as `cli / model / effort` with the ordered fallbacks, plus `_final` (integration test writer). Show `degraded` (if true: one family does all writing, tests and code; reviewers come from another family when one is available) and every note (unscored or unknown models, bans). Check it against `<this skill's directory>/../../data/roles.md`.

## 4. Plan review (goldfish)

1. Write `$RUN/plan-review-slots.json` from the ranked reviewer slots `lineup` wrote into `$RUN/run.json`: gather every task's `lineup.<task>.reviewers.<persona>` lists in order, drop slots of your family and duplicates (same cli + model), and give each plan persona `zoom_out`, `comprehension`, `readiness` that ordered list, starting each persona at a different family where possible. If nothing is left, use `lineup._final.test_writer` (never your family). Do not rank models yourself.
2. `"$LEMMA" review-plan --plan "$RUN/plan.md" --repo "$REPO" --lead-family <your family> --slots "$RUN/plan-review-slots.json" --out "$RUN/plan-review"`
   - stdout: `personas` maps each persona to `slot`, `verdict` (`APPROVE`, `CHANGES` or null) and `report` (path); `summary` is the path of `summary.md`. Exit 1 means at least one persona gave no verdict; exit 2 bad input.
   - A persona with `slot` null had no independent model (every slot was your family or failed): its review is **skipped**, not passed. The `summary.md` notes say why. Tell the user which personas were skipped, and list them again at the approval gate.
3. Read every report. Also check the plan yourself against `brief.md` and this conversation (only you hold both).
4. Present findings grouped by persona, with your recommendation for each. The user decides. Apply the agreed changes to `plan.md` and `draft.json`, then re-run `lineup`. Offer another review round if the changes were substantial.

## 5. Preflight

`"$LEMMA" preflight --manifest "$RUN/run.json"`

stdout is a JSON list of problems; empty means ready. Entries starting `warning:` do not block. Exit 1 means something blocks (CLI not signed in, model not offered, role contract not enforceable, invalid shell syntax, missing declared prerequisite, base branch missing). Fix with the user (sign in, change the draft and re-run `lineup`), then run preflight again.

## 6. Approval gate (the last stop)

Show, in one message:
- **Plan**: requirements, tasks (id, title, risk, deps, requirement IDs), checks, integration test spec, CI section. Point to `$RUN/plan.md`.
- **Lineup**: every slot's CLI + model + effort with ordered fallbacks; `degraded`; notes; the score snapshot (`release`, `origin`, `fetched` date).
- **Plan review**: each persona's verdict, and any persona that was skipped (no independent model), marked as skipped.
- **Preflight** result.
- **What runs as the user**: the checks run code the goldfish wrote, as the user, with the user's file access and network (secret-looking environment variables are withheld, nothing else is sandboxed). Name the check commands and say this plainly.
- **Run settings**: local mode (nothing is pushed), base branch, `merge` (`auto` merges the run branch into the base only if the base is not checked out in any working tree; otherwise the report gives the merge command), and the limits `task_rounds`, `verdict_retries` and `goldfish_timeout_s`. **Ponytail style is on by default** for builders and fixers (smallest change that fully solves the task); the user can turn it off now.

Ask for a single explicit "yes". Nothing runs before it. Anything other than yes is a change request: update the draft, re-run `lineup` and `preflight`, show the gate again, and ask again.

On "yes":
1. Record the approved hash: `python3 -c 'import hashlib,sys;print(hashlib.sha256(open(sys.argv[1],"rb").read()).hexdigest())' "$RUN/run.json" > "$RUN/approved.sha256"`
2. Do not edit `run.json` after this. Any later edit means re-running `lineup` and `preflight` and asking again.
3. Hand off to the **lemma-build** skill with `RUN=$RUN`.
