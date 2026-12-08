# Lemma Plan 4: parallel tasks, step-level resume, polish

**Spec:** docs/superpowers/specs/2026-12-06-lemma-design.md (§2 non-goal "parallel execution in v1" now lifted by the user's "build the whole thing"; §10 resume: "resets any unfinished step's worktree to that step's last recorded commit"; §13 testing list).
**Built by:** Lemma itself, base branch `plan-4-parallel`.

## Global constraints
- Python ≥ 3.9 stdlib only; tests via `docker compose run --rm test -q --ignore=tests/smoke`.
- Default behaviour stays sequential (`limits.parallel` default 1); parallelism never changes what merges, only when.
- Merges into the run branch stay serialized (one at a time, under a lock) and each merge still checks the target SHA (merge-not-rebase on move, from Plan 3).
- No orphans: every goldfish of every concurrent task belongs to the runner's process group and dies with the session.
- State writes stay atomic and safe under concurrency (one writer lock in-process).

## Requirements
- R1 `limits.parallel` (int 1..8, default 1) runs up to N ready tasks at once (a task is ready when all its dependencies merged); a failed task still blocks only its dependents.
- R2 Concurrent tasks never merge at the same time: merges go through one in-process lock; a task whose target moved while it waited follows the target-moved path (merge run branch into task, re-check, re-review).
- R3 Usage spreading under parallelism: concurrent tasks prefer different CLIs among equal slots (the lineup's fallbacks are tried in order, skipping a slot whose CLI already has `limits.per_cli` (default 2) goldfish running); a slot is never skipped if it is the last one.
- R4 `StateStore` is safe for concurrent writers in one process (a threading lock around load-modify-save) and the run-state event log keeps per-task order.
- R5 Step-level resume: the pipeline records each finished step (`tested`, `built`, `checked`, `reviewed:<round>`, `fixed:<round>`) with the worktree commit after it; `resume` resets an unfinished task's worktree to its last recorded step commit and continues from the next step instead of restarting the task.
- R6 Reconcile robustness: `remove_worktree` on a directory inside `.lemma/worktrees` that is not a registered worktree removes it with rmtree (still never outside `.lemma/`); a watched parent PID that is an unreaped zombie counts as dead.
- R7 Config hygiene: unknown `limits` keys produce a warning (config and manifest); test names and `wait_for` failure messages say what was being waited on.
- R8 The report shows, per task, wall time, rounds, and which CLI/model did each role, and a run summary of goldfish calls per CLI.
- R9 Skills/docs: lemma-plan offers `parallel` at the gate when tasks are independent (says it uses more quota at once); README documents parallelism and resume.

## Checks
- unit: `docker compose run --rm test -q --ignore=tests/smoke`

## Tasks
### T1 Concurrency-safe state (R4) — risk routine
Files: runner/lemma/state.py, tests/test_state.py.
Test spec: test_concurrent_set_task_no_lost_update (20 threads × 50 updates on different tasks → all present); test_log_order_per_task [R4].

### T2 Step-level resume (R5) — risk high. depends T1
Files: runner/lemma/pipeline.py, runner/lemma/resume.py, runner/lemma/state.py (steps field), tests/test_resume_steps.py.
Interfaces: `StateStore.set_step(task_id, step: str, commit: str)`; task state gains `steps: [{"step","commit","at"}]`; `TaskPipeline.execute(task_id)` skips steps already recorded.
Test spec: test_resume_after_build_skips_test_and_build (fake CLIs count invocations: test writer 1, builder 1 across the crash); test_resume_resets_worktree_to_last_step_commit (stray file after the crash is gone); test_resume_mid_review_round_restarts_that_round_only [R5].

### T3 Parallel scheduler with serialized merges (R1, R2, R3) — risk high. depends T1, T2
Files: runner/lemma/scheduler.py, runner/lemma/pipeline.py, runner/lemma/manifest.py and config.py (`parallel`, `per_cli` limits), tests/test_scheduler_parallel.py, tests/test_e2e.py.
Test spec: test_parallel_two_independent_tasks_overlap (fake CLIs sleep; wall time < sum; both merged); test_dependent_waits_for_dependency; test_failed_task_blocks_only_dependents_in_parallel; test_merges_serialized (fake merge hook records overlapping merges → none); test_target_moved_while_waiting_rereviews; test_per_cli_limit_spreads_slots (two concurrent tasks, equal slots on claude and agy reviewers → different CLIs); test_last_slot_never_skipped; test_session_kill_with_parallel_tasks_leaves_no_orphans [R1, R2, R3].

### T4 Reconcile robustness and config hygiene (R6, R7) — risk routine
Files: runner/lemma/gitops.py, runner/lemma/proc.py, runner/lemma/state.py, runner/lemma/config.py, runner/lemma/manifest.py, tests.
Test spec: test_remove_worktree_unregistered_dir_inside_lemma_rmtree; test_remove_worktree_never_outside_lemma; test_zombie_parent_counts_dead (fork a child that exits unreaped; watcher treats it as gone); test_unknown_limits_key_warns (config and manifest) [R6, R7]; rename test_e2e_budget_exhausted_partial to say what it proves; wait_for messages name the condition [R7].

### T5 Report detail (R8) — risk trivial. depends T3
Files: runner/lemma/report.py, tests/test_report.py.
Test spec: test_report_per_task_time_rounds_roles; test_report_calls_per_cli [R8].

### T6 Skills and docs (R9) — risk trivial. depends T3, T5
Files: skills/lemma-plan/SKILL.md, skills/lemma-build/SKILL.md, README.md, tests/test_skills.py, tests/test_docs.py.
Test spec: test_plan_skill_offers_parallel; test_readme_documents_parallel_and_resume [R9].

## Integration test spec
After all tasks merge: an end-to-end run with fake CLIs and `parallel: 2` over four tasks (two independent chains) merges all four with no overlapping merges; killing the runner mid-build and resuming finishes without re-running finished steps.

## Added 2026-12-07: quota-aware runs (what the lead did by hand in run 3)
- R10 Quota floor at planning: lineup avoids a slot whose CLI quota group has less than `limits.quota_floor` (default 25%) left in its tighter window when another candidate for that role scores within `limits.quota_score_margin` (default 10 points); the note says which slot moved and why. Builder-family choice is included (e.g. claude at 18% → codex builds), test-writer and reviewer families follow from it as usual.
- R11 Usage estimate: lineup estimates goldfish calls per CLI for the run (per task: 1 test writer, 1 builder, panel size × (1 + task_rounds/2) reviews, plus fixes and the final gate) and the approval gate shows, per CLI, estimated calls vs quota left, warning when an account is likely to run out.
- R12 Wait instead of fail: when every slot of a role is RATE_LIMITED and the soonest known reset (from the error text or a fresh quota read) is within `limits.max_quota_wait_s` (default 3600), the runner pauses that task (state `waiting`, logged with the reset time), sleeps until then (still tied to the session, still killable) and retries; beyond that it stops the run cleanly with result `paused` so `resume` continues it later. Never marks the task failed for quota alone.
- R13 Re-rank on pause/resume: after a quota wait or on `resume`, the runner re-reads quotas and reorders each remaining slot list by the same rules (family rules unchanged; only the order among allowed slots moves), recording the change in Swaps.
- R14 Reset credits only with consent: `lemma quota` lists codex free reset credits; the approval gate shows them; `limits.allow_reset_credits` (default false, set only by the user at approval) lets the runner redeem one (`account/rateLimitResetCredit/consume`, earliest-expiring credit, idempotency key recorded in state) when codex is the blocking CLI in R12; the report lists any credit used.

### T7 Quota-aware planning and runtime (R10, R11, R12, R13, R14) — risk high. depends T3
Files: runner/lemma/quota.py (from Plan 2's review-fix run), runner/lemma/lineup.py, runner/lemma/slots.py, runner/lemma/scheduler.py, runner/lemma/state.py (`waiting`, `paused`), runner/lemma/resume.py, runner/lemma/report.py, runner/lemma/config.py (new limits), skills/lemma-plan (gate shows estimate and credits), tests.
Test spec: test_quota_floor_moves_builder_family (claude 18% left, codex 100%, scores within margin → codex builds; outside margin → claude kept with a warning) [R10]; test_usage_estimate_per_cli [R11]; test_all_rate_limited_waits_until_reset (fake clock + fake CLI rate limited with "try again at HH:MM" → task waits then succeeds; never failed) ; test_long_reset_pauses_run_and_resume_continues [R12]; test_resume_rereads_quota_and_reorders_slots (swap recorded; family rules intact) [R13]; test_reset_credit_used_only_when_allowed (allowed=false → never consumed; allowed=true and codex blocking → consumed once with a recorded idempotency key) [R14].
- R15 Protect the lead (orchestrator) first: the lead's own account (lead.cli) keeps at least `limits.lead_reserve` (default 30%) of its tighter quota window; lineup ranks every slot on the lead's CLI after every acceptable slot on another account (same model via another CLI first, e.g. Claude via agy), uses the lead's CLI only when no other account can fill the role within the family rules, and the gate shows the lead account's estimated share; during the run, before each goldfish call on the lead's CLI the runner checks the lead quota (at most every 10 minutes) and, below the reserve, moves to the next allowed slot on another account or pauses the run (`paused`, resumable) — it never spends the reserve. Added to T7 with tests: test_lead_cli_ranked_last_among_acceptable; test_lead_reserve_blocks_call_and_moves_slot; test_lead_reserve_pauses_when_no_alternative.
- R16 Acceptance-test conflicts go back to the test writer: when a check fails only in an acceptance file's pre-existing test (one that exists at the task's base commit) and the task's requirements change the behaviour it asserts, the fixer may not edit it, so the runner asks the test writer (same slot) to update that test with the requirement id in the commit message; reviewers see the test diff flagged as "acceptance test updated by the test writer for R<n>". A fixer that changes nothing in a round ends the round early with the reason recorded instead of burning the budget silently. Task T8, risk routine, depends T2: test_preexisting_acceptance_test_conflict_routed_to_test_writer; test_fixer_no_change_recorded; test_reviewer_sees_test_update_flag.
- R17 Slot probe: preflight (and `lemma quota --probe`) gives each distinct reviewer cli+model of the lineup a tiny read-only review (a 3-line diff with one planted bug, in a temp repo) and requires a parseable VERDICT within 120 s; a model that returns no verdict (seen: agy running claude-opus-5-5 headless stops after its first sentence) is marked unusable for review roles in discovered.json with the reason, and lineup drops it with a note. Probe results are cached per cli+model+cli version for 24 h. Added to T7: test_probe_marks_no_verdict_model_unusable; test_probe_cache_by_version.
