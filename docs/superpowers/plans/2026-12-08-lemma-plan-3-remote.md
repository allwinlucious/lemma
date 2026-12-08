# Lemma Plan 3: remote mode, CI gate, lead goldfish

**Spec:** docs/superpowers/specs/2026-12-06-lemma-design.md (§5 phases 5-6, §6 CI policy, §10 runner: crash-safe side effects, merge rules, remote fallback).
**Built by:** Lemma itself (local mode), base branch `plan-3-remote`.

## Global constraints
- Python ≥ 3.9 stdlib only; tests via `docker compose run --rm test -q --ignore=tests/smoke`.
- Never force-push, never rewrite a pushed branch, never arm provider-side auto-merge.
- Provider access only through the user's own `gh` / `glab` CLI (their auth); the runner never reads tokens itself. Goldfish never get provider access (their env allowlist stays as is).
- Every push, PR creation and merge records an intent first (`StateStore.record_intent`) and is reconciled on resume; no completed action is ever repeated.
- The user's working tree is never touched.
- Tests never touch the network: a fake `gh` (tests/fakegh.py, installed on PATH by a fixture) keeps PR/check state in a JSON file and pushes go to a local bare repo set as `origin`.

## Requirements
- R1 `runner/lemma/provider.py` gives one interface for GitHub (`gh`) and GitLab (`glab`): detect from the remote URL; push a branch (no force); open a PR/MR or return the existing open one for that head; read PR state, head SHA and CI status (`pending | green | red | none`) with the failing jobs' log text; merge a PR only if its head equals an expected SHA; close a PR; read the user's permission (push/admin) on the repo.
- R2 `mode: "remote"` is a valid manifest mode with `remote: {"name": str, "provider": "github"|"gitlab"}` and optional `ci: {"wait_timeout_s": int ≥ 60, "poll_s": int ≥ 5, "owned": bool, "stages": [str]}`; preflight for remote checks: provider CLI installed and signed in, the remote exists, push permission, and (when `ci.owned`) admin permission or a note that the required check won't be enforced.
- R3 Remote task flow: after local checks pass, the runner pushes the task branch and opens a PR against the run branch (pushed by the scheduler at start) with the work submission as the body; the panel reviews; the PR merges only when every reviewer approved the same revision AND CI is green (or `none` when the repo has no CI and the local checks passed); a red CI gives the fixer the failing logs verbatim and draws on the task's round budget; a CI wait past `wait_timeout_s` counts as red with the reason "CI timed out".
- R4 Target moved: before merging, the runner compares the run branch's remote SHA with the SHA the task was reviewed against; if it moved, it merges the run branch into the task branch (a merge commit, never a rebase), pushes, re-runs local checks and the whole panel re-reviews; local mode also uses merge instead of rebase from now on.
- R5 The scheduler, in remote mode: pushes the run branch at start; after all tasks merge, runs the final gate on the run branch and requires CI green on it; then opens a PR run branch → base and merges it via the provider on green CI when `merge: auto` (and leaves the PR open with its URL in the report when `merge: manual`); deletes the remote run branch after a merged final PR.
- R6 Remote fallback: a failed push, PR creation or CI read is retried once after backoff; a second failure switches the run to local mode for the remaining work (`state.effective_mode = "local"`, logged), and the report lists every branch and PR left on the remote with URLs.
- R7 Resume reconciles remote intents: `push` (remote branch at the recorded SHA → done), `open_pr` (open PR for that head → record its number), `merge_pr` (PR merged → task merged; open with the same head → retry the merge), `merge_final` remote likewise; a resumed final gate whose gate commit was made before a crash re-runs the checks on it instead of trusting a stale "passed".
- R8 `runner/lemma/leadgf.py` asks the lead goldfish: `ask(pipe, manifest, state_summary, question, options, safe) -> (decision, reason)`; it runs the lead's own slot read-only with `prompts/lead_goldfish.md`, parses `DECISION:` (must equal one of `options`), retries once on a missing/invalid answer, and returns `safe` with reason "no valid answer" after that; every call and answer is logged to the run state.
- R9 CI-config changes: when `ci.owned` is true, a task diff touching `.github/workflows/**`, `.gitlab-ci.yml` or `ci/**` asks the lead goldfish `approve|reject`; `reject` becomes a Critical finding for the fixer ("CI change rejected by the CI owner: <reason>"); tasks can never delete a `ci/` stage script (always a red flag).
- R10 Build cop: if the run branch's checks (and CI in remote mode) go red after a task merge, before the next task starts the lead goldfish chooses `fix|revert`; `revert` reverts that task's merge commit on the run branch (a new commit, pushed in remote mode) and marks the task failed with the reason; `fix` adds a fix task (R11).
- R11 Fix tasks: final-gate failures and build-cop `fix` decisions ask the lead goldfish to write a fix task in a fixed format (`TITLE:`, `REQUIREMENTS:` ids, `BRIEF:` lines, `TEST_SPEC:` lines); the scheduler appends it (`F1`, `F2`, … with the lineup of the task it fixes, or of the first task for final-gate fixes) and runs it through the same pipeline; at most `limits.run_repairs` fix tasks per run, after which the run ends `failed` with the reason.
- R12 Owned CI (spec §6): when `ci.owned`, the plan's task 0 creates `ci/<stage>.sh` scripts and a workflow that calls them (actions pinned to SHAs, least-privilege permissions); after task 0 merges and the user has admin rights, the runner makes the CI check required on the base branch via the provider; otherwise the report says CI is not enforced remotely. `data/ci/` holds the GitHub Actions and GitLab CI templates the lead fills in.
- R13 Skills and docs: lemma-plan offers remote mode when the repo has a GitHub/GitLab remote and the provider CLI is signed in, writes the `remote`/`ci` sections, generates task 0 when CI is owned, and shows PR/CI settings at the gate; lemma-build relays PR URLs and CI states; README says remote mode works and how merging is guarded.

## Checks
- unit: `docker compose run --rm test -q --ignore=tests/smoke`

## Tasks
### T1 Provider layer (R1) — risk routine
Files: create runner/lemma/provider.py, tests/fakegh.py, tests/test_provider.py; modify tests/conftest.py (fixture `fake_remote(repo)` → (bare_path, gh_state_path) with fake gh on PATH).
Interfaces: `detect(repo: Path, remote: str = "origin") -> Optional[str]` ("github"|"gitlab"|None from the URL host); `get(provider: str, repo: Path, remote: str, sup) -> Provider`; `class Provider`: `push(branch: str) -> str` (pushed SHA; raises ProviderError), `remote_sha(branch) -> Optional[str]`, `open_pr(head, base, title, body) -> dict {"number","url","head_sha","state"}` (returns the existing open PR for head if any), `pr(number) -> dict` (+ "merged": bool), `ci(number_or_ref) -> (status: str, logs: str)`, `merge(number, expected_head: str, message: str) -> str` (merge SHA; raises ProviderError("head moved") if the head differs), `close(number)`, `permissions() -> {"push": bool, "admin": bool}`, `require_check(branch: str, check: str) -> None`, `delete_branch(branch)`. GitHub via `gh pr create/view/merge --match-head-commit`, `gh pr checks`, `gh run view --log-failed`, `gh api`; GitLab via `glab mr …` / `glab ci …` / `glab api`. All provider commands run through `Supervisor` with the user's environment (not goldfish env) and a timeout.
Test spec: test_detect_github_ssh_and_https; test_detect_gitlab; test_detect_unknown_none [R1]; with fake gh: test_push_no_force (diverged remote → ProviderError, remote unchanged); test_open_pr_idempotent (second call returns the same number); test_ci_states_and_failed_logs; test_merge_requires_expected_head (moved head → ProviderError("head moved"), PR still open); test_permissions; test_require_check_calls_branch_protection_api [R1].

### T2 Remote manifest and preflight (R2) — risk routine. depends T1
Files: runner/lemma/manifest.py, runner/lemma/preflight.py, tests.
Test spec: test_remote_mode_valid; test_remote_requires_remote_block; test_ci_limits_validated [R2]; test_preflight_remote_gh_missing / not_signed_in / no_push_permission each give a problem; test_preflight_owned_ci_without_admin_warns [R2].

### T3 Remote task flow and merge-not-rebase (R3, R4) — risk high. depends T1, T2
Files: runner/lemma/pipeline.py (split `_merge` into local and remote paths; replace rebase with merge), runner/lemma/scheduler.py (pass provider), tests/test_pipeline_remote.py.
Test spec (fake gh + bare remote): test_task_pushed_and_pr_opened_with_submission_body; test_merge_waits_for_green_ci; test_red_ci_logs_reach_fixer_verbatim (fixer prompt contains the fake failing log line) and uses a round; test_ci_timeout_counts_red; test_target_moved_merges_run_branch_into_task_and_rereviews (no rebase: task branch history keeps the original commits; panel called twice); test_local_mode_target_moved_uses_merge_not_rebase; test_never_force_push (fake gh/bare remote rejects non-fast-forward; no `--force` in any recorded git push argv) [R3, R4].

### T4 Scheduler remote run, final PR, fallback (R5, R6) — risk high. depends T3
Files: runner/lemma/scheduler.py, runner/lemma/report.py, tests/test_scheduler_remote.py.
Test spec: test_run_branch_pushed_at_start; test_final_gate_needs_green_ci; test_final_pr_merged_on_green_auto; test_final_pr_left_open_manual (report has the URL); test_remote_branch_deleted_after_final_merge [R5]; test_push_fails_twice_switches_to_local (state effective_mode local; later tasks merge locally; report lists remote leftovers) ; test_single_push_failure_retried [R6].

### T5 Resume for remote intents and gate re-check (R7) — risk high. depends T4
Files: runner/lemma/resume.py, runner/lemma/scheduler.py, tests/test_resume_remote.py.
Test spec: test_resume_push_done_not_repeated; test_resume_open_pr_found_recorded; test_resume_merge_pr_already_merged_marks_task; test_resume_merge_pr_open_retries_with_same_head; test_resume_final_pr_merged; test_resumed_final_gate_rechecks_gate_commit [R7].

### T6 Lead goldfish, CI-config approval, build cop, fix tasks (R8, R9, R10, R11) — risk high. depends T3
Files: create runner/lemma/leadgf.py; modify pipeline.py (CI-config check), scheduler.py (build cop, fix tasks, run_repairs), prompts/lead_goldfish.md (fix-task answer format), tests/test_leadgf.py, tests/test_scheduler.py.
Test spec: test_ask_parses_decision; test_ask_invalid_then_valid_retry; test_ask_falls_back_to_safe [R8]; test_ci_change_rejected_becomes_finding; test_ci_change_approved_passes; test_ci_script_deletion_is_red_flag; test_ci_check_skipped_when_not_owned [R9]; test_build_cop_revert (run branch red after merge → revert commit, task failed); test_build_cop_fix_adds_fix_task [R10]; test_final_gate_failure_creates_fix_task_and_reruns; test_run_repairs_limit_ends_failed [R11].

### T7 Owned CI templates and required check (R12) — risk routine. depends T4
Files: create data/ci/github-actions.yml, data/ci/gitlab-ci.yml (templates with `$STAGES` placeholders, pinned action SHAs, `permissions: contents: read`), runner/lemma/ci.py (`render_workflow(provider, stages) -> str`, `stage_script_path(stage) -> str`); scheduler: after the task with `ci_task: true` merges and permissions().admin → provider.require_check(base, "lemma-ci"); report line about enforcement; tests.
Test spec: test_render_github_workflow_calls_stage_scripts_and_pins_actions; test_render_gitlab; test_required_check_set_with_admin; test_report_says_not_enforced_without_admin [R12].

### T8 Skills and docs for remote mode (R13) — risk routine. depends T5, T6, T7
Files: skills/lemma-plan/SKILL.md, skills/lemma-build/SKILL.md, README.md, INSTALL.md, data/roles.md, tests/test_skills.py, tests/test_docs.py.
Test spec: test_skills_reference_only_real_subcommands still passes; test_plan_skill_mentions_remote_and_task_0; test_build_skill_relays_pr_urls; test_readme_remote_mode_works_and_never_force_pushes [R13].

## Integration test spec
After all tasks merge: an end-to-end test with fake CLIs, fake gh and a bare remote runs a two-task remote manifest to completion: both task PRs merged after green CI, one red CI fixed in a round, the final PR merged into base, the remote run branch deleted, report lists the PRs; a second run killed after a push and resumed does not push or open a PR twice.
