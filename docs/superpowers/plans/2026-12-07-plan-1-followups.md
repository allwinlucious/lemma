# Plan 1 follow-ups (carry into Plans 2–4)

From the Plan 1 final review and task reviews. Plan 1 must not be published until the Plan 2 items marked **blocker** land.

## Plan 2
- **blocker** Role-contract enforcement per adapter: `capabilities()`, sandbox / restricted Bash for claude edit roles, network off where the CLI allows, env-var allowlist so goldfish never inherit the user's secrets (spec §3, §8).
- The skill passes the session PID as `--parent-pid` (meaning: die when that PID dies).
- Run-worktree reset when the final-gate test-writer errors (stray new files are otherwise committed).
- Smoke: verify agy edit role with a >100 KB prompt can read `.lemma-prompt.md`; agy in plan mode reading the diff path outside cwd.
- families.py: read with utf-8; clear error for malformed rows.
- `_AUTH` regex is broad (`log ?in|401`); anchor to known CLI messages.

## Plan 3
- Rebase rewrites the task branch: remote mode must merge or use a fresh branch, never force-push.
- A resumed final gate doesn't re-check a gate commit made before a crash.
- Final-gate fix tasks use `limits.run_repairs`.

## Plan 4
- Step-level resume (Plan 1 restarts an interrupted task from scratch).
- `remove_worktree` on a non-worktree dir inside `.lemma/worktrees` should rmtree instead of aborting reconcile.
- Watched parent PID that is an unreaped zombie counts as alive.
- Warn on unknown `limits` keys; minor test hygiene (rename `test_e2e_budget_exhausted_partial`, richer wait_for messages).
