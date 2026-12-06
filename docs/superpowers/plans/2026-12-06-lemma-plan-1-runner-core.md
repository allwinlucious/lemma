# Lemma Plan 1: Runner Core (local mode, sequential, fake CLIs) Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** A Python runner that executes an approved `run.json` in a local git repo: per task, a test-writer goldfish, a builder goldfish, local checks, a cross-family review panel and a fix loop, then a merge into the run branch and, at the end, into the base branch. It dies with its parent session, survives crashes via resume, and is proven end to end with fake CLIs.

**Architecture:** One stdlib-only Python package `runner/lemma/`. Small modules: manifest validation, family data, an atomic state store, a process supervisor, CLI adapters, git operations, verdict parsing, the per-task pipeline, the scheduler, the report, and a CLI entry. Tests use a scenario-driven fake CLI installed as `claude`/`codex`/`agy` on `PATH`, plus temporary git repos.

**Tech Stack:** Python ≥ 3.9 stdlib (runtime), git, pytest (tests only), Docker + docker compose (test runs), GitHub Actions (one workflow).

**Spec:** `docs/superpowers/specs/2026-12-06-lemma-design.md`

**Later plans (not in this one):** Plan 2: skills, prompts, model discovery and the lineup proposer, plan-review flow, packaging manifests, README/INSTALL/NOTICE. Plan 3: remote mode (push, PRs, CI gate, provider merges, remote fallback), owned-CI task 0, lead goldfish, final-gate fix tasks. Plan 4: polish and parallelism hooks.

## Global Constraints

- Runtime code under `runner/` imports only the Python standard library and must run on Python 3.9 (`from __future__ import annotations`, no `match`, no 3.10+ APIs).
- Runtime needs nothing beyond Python 3 stdlib, `git`, and the CLIs themselves.
- The project name lives in one constant, `runner/lemma/__init__.py: NAME = "lemma"`. Paths derive from it (`.lemma/`, branch prefix `lemma/`).
- Lemma never touches the user's working tree or uncommitted changes. All work happens in worktrees under `<repo>/.lemma/worktrees/<run_id>/`.
- Never force-push, never rewrite shared history, never use CLI bypass-everything flags (`--dangerously-skip-permissions` and the like).
- Nothing runs after the parent session dies: every goldfish runs in a process group the runner owns and kills.
- A reviewer's family must differ from the author's (builder/fixer) family. The test-writer's family must differ from the builder's.
- Defaults: `task_rounds = 2`, `run_repairs = 2`, `verdict_retries = 1`, `merge = "auto"`.
- Tests run via `docker compose run --rm test` (no host installs). The image is `python:3.9-slim` + git + pytest.
- Commits end with the trailer `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.

## Review Focus

1. **Huge prompts** (a large diff in a reviewer prompt) must reach the CLI intact, not fail with "argument list too long". Task 6 adds `test_large_prompt_reaches_cli_intact` (200 KB).
2. **A goldfish that hangs or spawns grandchildren** must be killed as a whole group at timeout and at parent death. Task 5 adds `test_timeout_kills_grandchildren`.
3. **CLI output that isn't valid UTF-8** must not crash the runner. Task 5 adds `test_non_utf8_output_is_replaced_not_raised`.
4. **A builder that commits on its own, or leaves untracked files**, must still produce exactly one reviewable task commit range. Task 9 adds `test_builder_self_commit_and_untracked_files_are_captured`.
5. **A repo path containing spaces** must work through git, the adapters and the checks. Task 13's end-to-end fixture puts the repo at `.../my repo/`.

---

## File Structure

```
runner/lemma/__init__.py        NAME, VERSION
runner/lemma/manifest.py        run.json schema v1: load, validate, hash
runner/lemma/families.py        data/families.json: classify model → (family, tier)
runner/lemma/state.py           StateStore: atomic state.json, lock, intents
runner/lemma/proc.py            Supervisor: process groups, timeouts, parent watch
runner/lemma/adapters/base.py   Slot, RunStatus, RunResult, Adapter base, status mapping
runner/lemma/adapters/claude.py, codex.py, agy.py   argv per CLI and role
runner/lemma/adapters/__init__.py   get_adapter(cli) -> Adapter
runner/lemma/gitops.py          worktrees, branches, commits, merges, checks for "checked out"
runner/lemma/verdict.py         VERDICT parsing and panel decision
runner/lemma/prompts.py         render prompt templates (string.Template)
runner/lemma/pipeline.py        per-task state machine
runner/lemma/scheduler.py       ordering, blocking, final gate, final merge
runner/lemma/report.py          report.md with traceability table
runner/lemma/cli.py             `python3 -m lemma run|resume|clean`
runner/lemma/__main__.py
data/families.json              pattern → family, tier
prompts/*.md                    minimal templates (real wording in Plan 2)
tests/fakes/fakecli.py          scenario-driven fake CLI
tests/conftest.py               fixtures: tmp repo, fake PATH, manifest builder
tests/test_*.py
Dockerfile, docker-compose.yml, pyproject.toml (pytest config only), .github/workflows/test.yml, .gitignore
```

## run.json schema v1 (shared by every task)

```json
{
  "schema": 1,
  "run_id": "20261206-webhooks",
  "repo": "/abs/path/to/repo",
  "base_branch": "main",
  "mode": "local",
  "merge": "auto",
  "limits": {"task_rounds": 2, "run_repairs": 2, "verdict_retries": 1, "goldfish_timeout_s": 1800},
  "lead": {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"},
  "ponytail": true,
  "requirements": [{"id": "R1", "text": "..."}],
  "checks": [{"name": "unit", "cmd": "python3 -m pytest -q"}],
  "integration_test_spec": "...",
  "tasks": [{
    "id": "T1", "title": "...", "depends_on": [], "requirements": ["R1"],
    "risk": "routine", "brief": "task text from plan", "test_spec": "...",
    "panel": ["requirements_logic", "tests_ci"]
  }],
  "lineup": {
    "T1": {
      "test_writer": [<slot>, ...], "builder": [<slot>, ...],
      "reviewers": {"requirements_logic": [<slot>, ...], "tests_ci": [<slot>, ...]}
    },
    "_final": {"test_writer": [<slot>, ...]}
  }
}
```
`<slot>` = `{"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}`. Each list is ordered: primary first, then fallbacks. The run branch is `lemma/<run_id>`. Task branches are `lemma/<run_id>/<task_id>`. Persona keys: `requirements_logic, regression, robustness_blind, security, tests_ci, design, performance`.

---

### Task 1: Scaffold and test harness

**Files:**
- Create: `runner/lemma/__init__.py`, `runner/lemma/__main__.py`, `pyproject.toml`, `Dockerfile`, `docker-compose.yml`, `.gitignore`, `.github/workflows/test.yml`, `tests/test_scaffold.py`

**Interfaces:**
- Produces: `lemma.NAME == "lemma"`, `lemma.VERSION == "0.1.0"`; test service `docker compose run --rm test [pytest args]`, with `PYTHONPATH=runner`.

- [ ] **Step 1: Write the failing test** `tests/test_scaffold.py::test_name_constant`: `import lemma; assert lemma.NAME == "lemma" and lemma.VERSION == "0.1.0"`.
- [ ] **Step 2: Create `Dockerfile`** (`FROM python:3.9-slim`, apt install `git`, `pip install pytest==8.*`, `WORKDIR /src`, git identity `lemma-test`), and `docker-compose.yml` service `test` (build `.`, mount `.:/src`, `environment: PYTHONPATH=/src/runner`, `entrypoint: ["python", "-m", "pytest"]`). `pyproject.toml` holds only `[tool.pytest.ini_options] testpaths=["tests"]`.
- [ ] **Step 3: Run** `docker compose run --rm test -q`. Expected: FAIL, `ModuleNotFoundError: lemma`.
- [ ] **Step 4: Create `runner/lemma/__init__.py`** with `NAME` and `VERSION`. `__main__.py` calls `lemma.cli.main()` (the module arrives in Task 12; guard the import inside a function).
- [ ] **Step 5: Run** `docker compose run --rm test -q`. Expected: `1 passed`.
- [ ] **Step 6: Add `.github/workflows/test.yml`:** on `push` to main and `pull_request`; `permissions: contents: read`; `actions/checkout` and `actions/setup-python` pinned to full commit SHAs (look up the current SHAs with `gh api repos/actions/checkout/commits/v4 --jq .sha` or similar, and put the version tag in a trailing comment); python-version `3.9`; `pip install pytest==8.*`; `PYTHONPATH=runner python -m pytest -q`. `.gitignore`: `__pycache__/`, `.pytest_cache/`, `.lemma/`.
- [ ] **Step 7: Commit** `chore: scaffold runner package and docker test harness`.

### Task 2: Manifest (run.json v1)

**Files:**
- Create: `runner/lemma/manifest.py`, `tests/test_manifest.py`, `tests/conftest.py` (fixture `make_manifest(**overrides) -> dict` returning a valid one-task local manifest)

**Interfaces:**
- Produces: `class ManifestError(Exception)`; `validate(data: dict) -> list[str]` (human-readable problems, empty = valid); `load_manifest(path: Path) -> dict` (raises `ManifestError` listing all problems); `manifest_hash(path: Path) -> str` (sha256 hex of the file bytes); `task_order(data: dict) -> list[str]` (stable topological order: among ready tasks, file order).

- [ ] **Step 1: Write failing tests:**
  - `test_valid_manifest_has_no_problems`: `validate(make_manifest()) == []`
  - `test_cycle_is_rejected`: T1 depends on T2, T2 depends on T1 → a problem containing `"cycle"`
  - `test_unknown_requirement_is_rejected`: task requires `"R9"` → a problem containing `"R9"`
  - `test_requirement_without_task_is_rejected`: `R2` covered by no task → a problem containing `"R2"`
  - `test_empty_checks_rejected`: `checks: []` → a problem containing `"checks"`
  - `test_missing_lineup_slot_rejected`: delete `lineup.T1.builder` → a problem containing `"T1"` and `"builder"`
  - `test_panel_persona_without_lineup_rejected`: panel lists `security` with no `lineup.T1.reviewers.security`
  - `test_reviewer_same_family_as_builder_rejected`: a reviewer slot family equal to the builder's primary family → a problem containing `"independence"`
  - `test_test_writer_same_family_as_builder_rejected`
  - `test_remote_mode_not_supported_yet`: `mode: "remote"` → a problem containing `"remote"`
  - `test_task_order_is_topological_and_stable`: T3 has no deps, T2 depends on T1 → `["T1","T2","T3"]`, with tasks listed in the file as T1, T2, T3
  - `test_hash_changes_when_file_changes`
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_manifest.py -q`. Expected: FAIL (import error).
- [ ] **Step 3: Implement** the four functions in `manifest.py`. Unknown persona keys and `schema != 1` are problems too.
- [ ] **Step 4: Run** the same command. Expected: all pass.
- [ ] **Step 5: Commit** `feat(runner): run.json v1 validation and task order`.

### Task 3: Families data

**Files:**
- Create: `data/families.json`, `runner/lemma/families.py`, `tests/test_families.py`

**Interfaces:**
- Produces: `load_families(path: Path | None = None) -> list[dict]` (default `<repo root>/data/families.json`); `classify(model_id: str, table: list[dict]) -> tuple[str, str] | None` returning `(family, tier)` from the first matching `fnmatch` pattern; `independent(a: dict, b: dict) -> bool` (the slots' `family` values differ).
- `data/families.json` is an array of `{"pattern","family","tier"}`, initial rows: `claude-opus-*`→claude/strong, `opus`→claude/strong, `claude-sonnet-*`→claude/mid, `sonnet`→claude/mid, `haiku`/`claude-haiku-*`→claude/fast, `gemini-*-neon-*`→gemini/strong, `gemini-*-carbon-*`→gemini/strong, `gemini-*-hydrogen-*`→gemini/mid, `gemini-*`→gemini/mid, `gpt-*-astra`→gpt/strong, `gpt-*-sol`→gpt/mid, `gpt-*-luna`→gpt/fast, `gpt-*`→gpt/mid.

- [ ] **Step 1: Write failing tests:** `test_classify_examples` (`"claude-opus-5-5-high"`→`("claude","strong")`, `"gemini-4-neon-high"`→`("gemini","strong")`, `"gpt-6.2-sol"`→`("gpt","mid")`, `"sonnet"`→`("claude","mid")`); `test_unknown_model_returns_none` (`"llama-9"`→`None`); `test_first_match_wins` (specific row before generic); `test_independent`.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_families.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `families.py` and the data file.
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): editable model family/tier table`.

### Task 4: State store

**Files:**
- Create: `runner/lemma/state.py`, `tests/test_state.py`

**Interfaces:**
- Produces: `TASK_STATES = ("pending","ready","testing","building","checking","in_review","fixing","merged","failed","blocked")`; `TERMINAL = {"merged","failed","blocked"}`; `class LockHeld(Exception)`; `class StateStore(run_dir: Path)` with `init(manifest: dict, manifest_hash: str) -> None` (all tasks `pending`, `rounds: 0`, `events: []`), `load() -> dict`, `save(state: dict) -> None` (temp file + `os.replace`), `set_task(task_id: str, **fields) -> dict` (load, update, save, return the task dict), `record_intent(action: str, **detail) -> None`, `clear_intent() -> None`, `intent() -> dict | None`, `log(task_id: str | None, message: str) -> None` (appends to `events` with a UTC ISO timestamp), `acquire_lock() -> None` / `release_lock() -> None` (lock file holding our PID; a lock whose PID is dead is taken over; a live PID raises `LockHeld`).
- State layout: `{"run_id", "manifest_hash", "tasks": {id: {"state","rounds","slots":{},"base_sha":null,"head_sha":null,"notes":[]}}, "final": {"state":"pending","repairs":0}, "intent": null, "events": []}`.

- [ ] **Step 1: Write failing tests:** `test_init_and_load_roundtrip`; `test_save_is_atomic` (monkeypatch `os.replace` to raise → the previous `state.json` is intact and parses); `test_set_task_rejects_unknown_state` (`ValueError`); `test_intent_roundtrip`; `test_lock_blocks_second_holder` (lock file with `os.getpid()` → `LockHeld`); `test_stale_lock_is_taken_over` (lock file with a PID that doesn't exist, e.g. from a finished `subprocess`).
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_state.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `state.py`.
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): atomic state store with lock and intents`.

### Task 5: Process supervisor (no orphans)

**Files:**
- Create: `runner/lemma/proc.py`, `tests/test_proc.py`

**Interfaces:**
- Produces: `@dataclass Result(exit_code: int, stdout: str, stderr: str, timed_out: bool, duration_s: float)`; `class Supervisor(parent_pid: int | None = None, poll_s: float = 1.0)` with `run(argv: list[str], cwd: Path, timeout_s: float, stdin: str | None = None, env: dict | None = None) -> Result` (`start_new_session=True`; on timeout SIGTERM the group, SIGKILL after 5 s; decode with `errors="replace"`), `kill_all() -> None` (every live group: SIGTERM, then SIGKILL after 5 s), `install() -> None` (SIGTERM/SIGHUP/SIGINT handlers call `kill_all()` then `sys.exit(143)`, plus a daemon thread that calls the same when `os.getppid() != parent_pid`), `shell(cmd: str, cwd: Path, timeout_s: float) -> Result` (`/bin/sh -c cmd`).

- [ ] **Step 1: Write failing tests:**
  - `test_run_captures_output_and_exit`
  - `test_timeout_kills_grandchildren`: the command starts `sleep 300 & echo $! > pidfile; wait`. With `timeout_s=1`, `timed_out` is True, and within 7 s the PID in `pidfile` no longer exists (`os.kill(pid, 0)` raises `ProcessLookupError`).
  - `test_non_utf8_output_is_replaced_not_raised`: `printf '\xff\xfe ok'` → `"ok" in result.stdout`
  - `test_parent_death_kills_children`: a helper script (written into `tmp_path`) creates a `Supervisor(parent_pid=os.getppid())`, calls `install()`, and runs `sleep 300 & echo $! > pidfile; wait`. Launch it via an intermediate `sh -c 'python3 helper.py & echo $! > hpid; wait'`, kill the intermediate `sh`, then assert within 10 s that both the helper and the `sleep` PIDs are gone.
  - `test_sigterm_kills_children`: same helper, send it SIGTERM, assert `sleep` is gone and the exit code is 143.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_proc.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `proc.py`. Track live process groups in a set guarded by a lock.
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): process supervisor that never leaves orphans`.

### Task 6: Adapters and fake CLI

**Files:**
- Create: `runner/lemma/adapters/__init__.py`, `base.py`, `claude.py`, `codex.py`, `agy.py`, `tests/fakes/fakecli.py`, `tests/test_adapters.py`
- Modify: `tests/conftest.py` (fixture `fake_path(tmp_path, scenario: list[dict]) -> dict` env with `PATH` shims `claude`, `codex`, `agy` → `fakecli.py`, `LEMMA_FAKE_SCENARIO`, `LEMMA_FAKE_LOG`)

**Interfaces:**
- Produces: `class RunStatus(str, Enum): OK, AUTH_ERROR, RATE_LIMITED, TIMEOUT, ERROR`; `@dataclass RunResult(status: RunStatus, output: str, raw: Result)`; `ROLE_READ_ONLY = {"reviewer","blind_reviewer","lead"}`, `ROLE_EDIT = {"test_writer","builder","fixer"}`; `class Adapter` with `cli: str`, `argv(role: str, slot: dict, cwd: Path, prompt: str, out_file: Path, timeout_s: int) -> tuple[list[str], str | None]` (argv plus the stdin payload), `run(sup: Supervisor, role: str, slot: dict, cwd: Path, prompt: str, timeout_s: int) -> RunResult`, `detect(sup: Supervisor) -> bool` (`<cli> --version` exits 0); `classify_status(result: Result) -> RunStatus` in `base.py` (timed_out → TIMEOUT; exit 0 with non-empty output → OK; text matching `rate.?limit|429|quota` → RATE_LIMITED; matching `not logged in|log ?in|unauthori[sz]ed|401` → AUTH_ERROR; otherwise ERROR); `get_adapter(cli: str) -> Adapter`.
- argv decisions (verify each against `<cli> --help` on the installed version while implementing; record the CLI version in a comment):
  - claude: `["claude","-p","--model",m,"--effort",e,"--output-format","text"]` + read-only roles `["--tools","Read,Grep,Glob"]` / edit roles `["--permission-mode","acceptEdits","--allowedTools","Read,Grep,Glob,Edit,Write,Bash"]`. The prompt goes on stdin.
  - codex: `["codex","exec","--skip-git-repo-check","--ephemeral","-C",str(cwd),"-m",m,"-c",f"model_reasoning_effort={e}","-s","read-only"|"workspace-write","-o",str(out_file),"-"]`. The prompt goes on stdin. Output is read from `out_file`.
  - agy: `["agy","-p",prompt,"--model",model_with_effort,"--print-timeout",f"{timeout_s}s","--mode","plan"|"accept-edits","--settings",json]`. If the model id ends in `-low|-medium|-high|-xhigh`, the suffix is replaced with the slot's effort. Settings: read-only `{"permissions":{"allow":[]}}`; edit `{"permissions":{"allow":["command(*)"]}}` plus `--sandbox`. A prompt over 100 KB is written to `cwd/.lemma-prompt.md` and replaced with the instruction `Read and follow ./.lemma-prompt.md`; read-only settings then allow `read(./.lemma-prompt.md)`.
- Fake CLI: reads the JSON list from `LEMMA_FAKE_SCENARIO`. Each call consumes the next step whose `cli` matches `argv[0]`'s basename (a counter in `<scenario>.idx`). A step is `{"cli","write":{relpath:content},"delete":[relpath],"stdout":str,"stderr":str,"exit":int,"sleep":float,"commit":bool,"pidfile":relpath}`. It appends `{"cli","argv","stdin_len","cwd"}` to `LEMMA_FAKE_LOG`. Codex steps write `stdout` to the `-o` file.

- [ ] **Step 1: Write failing tests:** `test_claude_argv_read_only_vs_edit`; `test_codex_argv_uses_sandbox_and_out_file`; `test_agy_effort_suffix_replaced` (`gemini-4-neon-high` + effort `low` → `gemini-4-neon-low`); `test_no_bypass_flags_ever` (no argv for any role/CLI contains `dangerously`); `test_status_mapping` (cases for each `RunStatus`); `test_run_with_fake_cli_ok` (fake writes `stdout: "hi"` → OK, `output == "hi"`); `test_large_prompt_reaches_cli_intact` (200 KB prompt: claude/codex → fake logs `stdin_len == 200*1024`; agy → `.lemma-prompt.md` exists with that size).
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_adapters.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the adapters and `tests/fakes/fakecli.py`.
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): claude/codex/agy adapters and scenario fake CLI`.

### Task 7: Git operations

**Files:**
- Create: `runner/lemma/gitops.py`, `tests/test_gitops.py`
- Modify: `tests/conftest.py` (fixture `repo(tmp_path) -> Path`: a git repo at `tmp_path/"my repo"` on `main` with one commit)

**Interfaces:**
- Produces: `git(repo: Path, *args: str, check: bool = True) -> str`; `head(repo: Path, ref: str) -> str`; `ensure_excluded(repo: Path) -> None` (adds `.lemma/` to `<git-common-dir>/info/exclude` once); `add_worktree(repo: Path, path: Path, branch: str, start: str) -> None` (creates `branch` at `start`); `remove_worktree(repo: Path, path: Path, delete_branch: str | None = None) -> None`; `commit_all(wt: Path, message: str, exclude: list[str]) -> str | None` (stages everything except `exclude`, commits if anything is staged, returns the new HEAD or None); `diff(repo: Path, base: str, head: str) -> str`; `changed_files(repo: Path, base: str, head: str) -> list[str]`; `merge_into(wt: Path, branch: str, message: str) -> str` (`git merge --no-ff`; on conflict `git merge --abort` and raise `MergeConflict`); `is_ancestor(repo: Path, a: str, b: str) -> bool`; `checked_out_branches(repo: Path) -> set[str]` (from `git worktree list --porcelain`); `prune_lemma_worktrees(repo: Path, run_id: str | None) -> list[Path]` (removes only paths under `<repo>/.lemma/worktrees/`).

- [ ] **Step 1: Write failing tests:** `test_worktree_add_and_remove_with_branch`; `test_commit_all_respects_exclude` (`.lemma-submission.md` is not committed); `test_commit_all_returns_none_when_clean`; `test_merge_into_creates_merge_commit`; `test_merge_conflict_aborts_cleanly` (`MergeConflict`, worktree clean afterwards); `test_checked_out_branches_includes_main`; `test_ensure_excluded_idempotent`; `test_prune_never_touches_user_worktree` (a user worktree at `tmp_path/"other"` survives).
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_gitops.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `gitops.py` (all calls via `subprocess.run` with list argv, so paths with spaces are safe).
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): git worktree, commit and merge operations`.

### Task 8: Verdicts and panel decision

**Files:**
- Create: `runner/lemma/verdict.py`, `tests/test_verdict.py`

**Interfaces:**
- Produces: `parse_verdict(text: str) -> str | None` (the **last** line matching `^\s*VERDICT:\s*(APPROVE|CHANGES)\s*$`, case-sensitive; anything else → None); `panel_decision(verdicts: dict[str, str | None]) -> str` returning `"approve"` (all APPROVE), `"changes"` (any CHANGES and no None), or `"incomplete"` (any None).

- [ ] **Step 1: Write failing tests:** `test_parses_last_verdict_line`; `test_lowercase_or_inline_mentions_are_ignored` (`"say VERDICT: APPROVE if ok"` mid-line → None); `test_panel_unanimous_approve`; `test_panel_any_changes`; `test_panel_missing_is_incomplete`.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_verdict.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): verdict parsing and unanimous panel decision`.

### Task 9: Task pipeline

**Files:**
- Create: `runner/lemma/prompts.py`, `prompts/test_writer.md`, `prompts/builder.md`, `prompts/fixer.md`, `prompts/reviewer.md`, `prompts/reviewer_blind.md`, `prompts/ponytail.md`, `runner/lemma/pipeline.py`, `tests/test_pipeline.py`

**Interfaces:**
- Consumes: `StateStore` (Task 4), `Supervisor` (5), `get_adapter`/`RunStatus` (6), gitops (7), `parse_verdict`/`panel_decision` (8), `independent` (3).
- Produces: `render(name: str, **fields) -> str` (`string.Template.safe_substitute` over `prompts/<name>.md`; for builder/fixer, when `ponytail` is set, appends `prompts/ponytail.md`); `class TaskPipeline(manifest: dict, store: StateStore, sup: Supervisor, run_dir: Path)` with `execute(task_id: str) -> str` returning the terminal state `"merged" | "failed"`; `call_slot(task_id: str, role: str, persona: str | None, slots: list[dict], cwd: Path, prompt: str, author_family: str | None) -> tuple[RunResult, dict]` (tries slots in order, skipping any whose family equals `author_family`; RATE_LIMITED/TIMEOUT retry the same slot once after `backoff_s` (default 30, 0 in tests) and then move to the next slot; AUTH_ERROR moves on at once; records the slot used in state; if all slots are exhausted raises `SlotsExhausted`).
- Template fields: test_writer `{task_brief, test_spec, requirements}`; builder `{task_brief, requirements, acceptance_files, submission_path}`; fixer adds `{findings}`; reviewer `{persona, task_brief, requirements, submission, diff_path, red_flags}`; reviewer_blind `{diff_path}`. Every reviewer template ends with: `End your answer with exactly one line: VERDICT: APPROVE or VERDICT: CHANGES`.
- Pipeline per task (states from Task 4):
  1. `testing`: add the worktree `<repo>/.lemma/worktrees/<run>/<task>` on branch `lemma/<run>/<task>` from the run-branch head (store `base_sha`). Call the test-writer (author_family = the builder primary's family). `commit_all` → record `acceptance_files = changed_files(base_sha, HEAD)`. Run checks. They must **fail** (if all pass, log a note "acceptance tests passed before implementation" and continue).
  2. `building`: call the builder. Move `.lemma-submission.md` from the worktree to `<run_dir>/tasks/<task>/submission-<round>.md`. `commit_all(exclude=[".lemma-submission.md", ".lemma-prompt.md"])`.
  3. `checking`: run every `checks[].cmd` via `sup.shell` in the worktree. Any failure → the findings are the verbatim outputs → go to step 5.
  4. `in_review`: write `diff(base_sha, HEAD)` to `<run_dir>/tasks/<task>/diff-<round>.patch`. `red_flags` lists any `acceptance_files` that the builder/fixer modified or deleted. For each persona in `panel`: `robustness_blind` runs with cwd = a fresh dir `<run_dir>/tasks/<task>/blind-<round>/` containing only `diff.patch`; the others run read-only in the worktree. author_family = the family of the slot that last built or fixed. Retry a None verdict up to `verdict_retries`. Decision `approve` → step 6. `changes` or `incomplete` → step 5 with the findings = the concatenated reports.
  5. `fixing`: if `rounds >= task_rounds` → `failed`. Otherwise `rounds += 1`, call the fixer with the same slot that built, move the submission, `commit_all`, back to step 3.
  6. Merge: `record_intent("merge_task", task=..., expected=run_head)`. If the run-branch head ≠ `base_sha`, rebase onto it (on conflict → failed) and go back to step 3 without consuming a round. `merge_into(run_wt, task_branch)`. `set_task(state="merged", head_sha=...)`. `clear_intent()`. Remove the worktree and delete the task branch.
  - `SlotsExhausted` anywhere → `failed` with the note `"no independent model available for <role>"`.

- [ ] **Step 1: Write failing tests** (each builds a fake scenario and a one-task manifest; checks use `sh -c 'test -f feature.txt && grep -q ok feature.txt'` style commands):
  - `test_happy_path_merges_into_run_branch`: test-writer writes `tests/acc.sh`, builder writes `feature.txt`, the reviewer prints `VERDICT: APPROVE` → `"merged"`, `feature.txt` is on `lemma/<run>`, the task worktree and branch are gone.
  - `test_changes_then_fix_then_approve`: reviewer CHANGES, fixer fixes, reviewer APPROVE → merged, `rounds == 1`.
  - `test_budget_exhausted_fails_and_keeps_branch`: reviewer always CHANGES → `"failed"` after 2 rounds, branch and worktree kept.
  - `test_red_checks_send_verbatim_output_to_fixer`: the fixer's stdin (from `LEMMA_FAKE_LOG`) contains the failing check's output.
  - `test_malformed_verdict_retried_once_then_counts_as_round`.
  - `test_reviewer_never_same_family_as_builder`: a reviewer slot list whose first slot matches the builder's family → the log shows the second slot used.
  - `test_rate_limited_falls_back_to_next_slot`.
  - `test_acceptance_test_modification_is_red_flagged`: the builder edits `tests/acc.sh` → the reviewer prompt contains `tests/acc.sh` under red flags.
  - `test_blind_reviewer_sees_only_diff`: the blind reviewer's cwd (from the log) contains exactly `diff.patch`.
  - `test_builder_self_commit_and_untracked_files_are_captured`: the builder step has `commit: true` and writes an untracked file → both are in the merged result, the submission file is not.
  - `test_submission_never_committed`.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_pipeline.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** `prompts.py`, the minimal templates and `pipeline.py`.
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): per-task test/build/check/review/fix/merge pipeline`.

### Task 10: Scheduler, final gate, final merge

**Files:**
- Create: `runner/lemma/scheduler.py`, `prompts/integration_test_writer.md`, `tests/test_scheduler.py`

**Interfaces:**
- Consumes: `task_order` (2), `TaskPipeline` (9), gitops (7).
- Produces: `class Scheduler(manifest, store, sup, run_dir)` with `run() -> str` returning `"complete" | "partial" | "failed"`: creates the run branch `lemma/<run>` from `base_branch` (once) with a worktree `<repo>/.lemma/worktrees/<run>/_run`; for each task in `task_order`, if any dependency isn't `merged` → `blocked` (note: which dependency), else `pipeline.execute`; afterwards `final_gate()` if every task merged; then `final_merge()`.
- `final_gate() -> bool`: the integration test-writer (`lineup._final.test_writer`, family ≠ the lead's) writes tests in the run worktree and they get committed; all checks run there. Pass → True. Fail → `final.state = "failed"` with the output saved (fix tasks arrive in Plan 3).
- `final_merge() -> str`: `merge == "manual"` → `"left"`. If `base_branch` is in `checked_out_branches` → `"left"` and the report shows `git merge --no-ff lemma/<run>`. Otherwise `record_intent("merge_final")`, add a temp worktree on `base_branch`, `merge_into`, remove the temp worktree, `clear_intent()` → `"merged"`; then remove the run worktree and run branch.

- [ ] **Step 1: Write failing tests:** `test_dependent_of_failed_task_is_blocked_and_independent_runs` (T1 fails, T2 depends on T1 → blocked, T3 independent → merged, result `"partial"`); `test_final_gate_failure_prevents_final_merge`; `test_final_merge_when_base_not_checked_out` (the user repo is on another branch → `main` contains the feature); `test_final_merge_left_when_base_checked_out` (the user's checkout is on `main` with an uncommitted change → `main` is unchanged, the uncommitted change is intact, the result is `"left"`); `test_manual_merge_mode_leaves_run_branch`.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_scheduler.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): sequential scheduler, final gate and safe final merge`.

### Task 11: Resume, intents reconciliation, clean

**Files:**
- Create: `runner/lemma/resume.py`, `tests/test_resume.py`

**Interfaces:**
- Produces: `reconcile(manifest, store) -> None`: if `intent` is `merge_task` and the task branch head `is_ancestor` of the run branch → mark merged and clear; if `merge_final` and the run branch is an ancestor of the base → mark merged and clear; otherwise clear (the action is redone). Every non-terminal task goes back to `pending`, and its worktree is reset to the last recorded commit (`head_sha`, else `base_sha`). `clean(repo: Path, run_id: str, everything: bool) -> list[Path]`: removes the run's worktrees (when `everything` is false, only those of `merged` tasks), and the run branch when the run is complete.

- [ ] **Step 1: Write failing tests:** `test_crash_after_merge_before_state_write_does_not_merge_twice` (simulate: merge done, intent kept, state still `in_review` → after reconcile + run, the run branch has exactly one merge commit for T1, and T2 depending on T1 starts exactly once per the fake log); `test_resume_resets_unfinished_worktree`; `test_clean_keeps_failed_by_default`; `test_clean_everything_removes_all_lemma_worktrees_only`.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_resume.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): crash-safe resume and clean`.

### Task 12: Report and CLI entry

**Files:**
- Create: `runner/lemma/report.py`, `runner/lemma/cli.py`, `tests/test_report.py`, `tests/test_cli.py`

**Interfaces:**
- Produces: `write_report(manifest, state, run_dir: Path) -> Path` → `<run_dir>/report.md` with sections: Summary (result, merge outcome or the manual merge command), Tasks table (`Task | State | Test-writer | Builder | Reviewers | Rounds | Notes`, slots shown as `cli model (effort)`), **Traceability** (`Requirement | Task | Tests | Status`, where status is `proven` only if the task is merged and the final gate passed), Degraded (any review where independence couldn't be met; empty in v1 since this fails instead), Left behind (paths of kept worktrees and branches). `main(argv: list[str] | None = None) -> int`: `run --manifest PATH [--parent-pid N]` (validates, `acquire_lock`, init or refuse when `state.json` exists, `Supervisor(parent_pid).install()`, `Scheduler.run()`, write the report, print its path; exit 0 complete / 1 partial or failed / 2 invalid manifest), `resume --run-dir PATH [--parent-pid N]` (checks `manifest_hash` matches `state.json` else exits 2; `reconcile`; continues), `clean --run-dir PATH [--all]`. Run dir = `<repo>/.lemma/runs/<run_id>/`. `run` copies the manifest there.

- [ ] **Step 1: Write failing tests:** `test_report_traceability_marks_unmerged_as_unproven`; `test_report_shows_manual_merge_command_when_left`; `test_cli_invalid_manifest_exits_2_with_problems_on_stderr`; `test_cli_refuses_second_run_while_locked`; `test_cli_resume_rejects_changed_manifest`.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_report.py tests/test_cli.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement.**
- [ ] **Step 4: Run.** Expected: pass.
- [ ] **Step 5: Commit** `feat(runner): run report with traceability and CLI entry`.

### Task 13: End-to-end scenarios

**Files:**
- Create: `tests/test_e2e.py`, `tests/scenarios/*.json` (one per test)

**Interfaces:**
- Consumes: `python3 -m lemma` (Task 12), the fake CLI (Task 6), the `repo` fixture (Task 7) at a path with a space.

- [ ] **Step 1: Write the tests** (each runs `python -m lemma run --manifest ...` as a subprocess with the fake `PATH`, then asserts refs, `state.json` and `report.md`):
  - `test_e2e_two_tasks_success_auto_merged`: base `main` gets both features; the report says `complete`; traceability shows `proven` for R1 and R2; no `.lemma/worktrees/<run>` dirs remain.
  - `test_e2e_session_killed_leaves_no_processes`: the fake builder step sleeps 300 s with `pidfile`; start the runner under an intermediate `sh`, kill the `sh`, assert the fake's PID is gone within 10 s and `state.json` shows T1 non-terminal; then `resume` with a fresh scenario finishes the run.
  - `test_e2e_user_checkout_untouched`: the user is on `main` with an uncommitted edit → after the run, the edit is intact, `main` is unchanged, and the report contains `git merge --no-ff lemma/<run>`.
  - `test_e2e_budget_exhausted_partial`: T1 fails, T2 (dependent) blocked → exit code 1; the report lists the kept worktree path.
- [ ] **Step 2: Run** `docker compose run --rm test tests/test_e2e.py -q`. Expected: pass. Fix anything that fails in the module that owns it, with a unit test there.
- [ ] **Step 3: Run the whole suite** `docker compose run --rm test -q`. Expected: all pass.
- [ ] **Step 4: Commit** `test: end-to-end runner scenarios with fake CLIs`.

### Task 14: Real-CLI smoke check (manual, not in CI)

**Files:**
- Create: `tests/smoke/README.md`, `tests/smoke/smoke.sh` (needs real signed-in CLIs on the host; never run in CI)

- [ ] **Step 1:** `smoke.sh` creates a throwaway repo in `$TMPDIR`, writes a one-task manifest (add `hello.py` printing `hi`; check `python3 hello.py | grep -q hi`) with a lineup of one real slot per role (builder codex, test-writer agy, reviewer claude, all at low effort), runs `python3 -m lemma run`, and prints the report path.
- [ ] **Step 2: Run** `PYTHONPATH=runner sh tests/smoke/smoke.sh` on the host. Expected: report shows `complete`. If any adapter's flags are wrong for the installed CLI version, fix them in that adapter with a unit test, and note the CLI version in `tests/smoke/README.md`.
- [ ] **Step 3: Commit** `test: real-CLI smoke script for adapters`.
