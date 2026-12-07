# Lemma Plan 2: Role enforcement, model discovery, LiveBench scores, lineup, skills and packaging

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Make Lemma usable and safe from a user's session: goldfish are confined to their role's contract and never see the user's secrets; the lead discovers the models each CLI offers, ranks them by LiveBench scores (refreshed automatically), proposes the lineup, runs preflight and plan review; three skills (`lemma-plan`, `lemma-build`, `lemma-review`) drive the whole flow; the repo installs as a plugin in Claude Code, Codex and `agy`.

**Architecture:** New stdlib modules beside Plan 1's runner: `envpolicy.py` (goldfish environment), `discovery.py` (models per CLI), `scores.py` (LiveBench snapshot + auto-refresh + role scoring), `config.py` (user/repo config), `lineup.py` (proposer), `preflight.py`, `planreview.py`, `codereview.py`. Adapters gain `capabilities()`, `models()`, `detect()` with sign-in state, an env allowlist and enforced sandboxes. New CLI subcommands expose each piece to the skills. Skills are Markdown that call `bin/lemma`.

**Tech Stack:** Python ≥ 3.9 stdlib (runtime, incl. `urllib.request` for the score fetch only), git, the three CLIs; pytest + Docker for tests.

**Spec:** `docs/superpowers/specs/2026-12-06-lemma-design.md` (sections 3, 7, 8, 9, 11, 12 are the core of this plan). Carried items: `docs/superpowers/plans/2026-12-07-plan-1-followups.md` (Plan 2 list).

**Later plans:** Plan 3: remote mode (push, PRs, CI gate, provider merges, remote fallback), owned-CI task 0, lead goldfish, final-gate fix tasks. Plan 4: parallelism, step-level resume, polish.

## Global Constraints

- Everything from Plan 1's Global Constraints still holds (stdlib only, Python 3.9, name in `NAME`, never touch the user's tree, no force-push, no bypass flags, no orphans, family independence, Docker tests, commit trailer).
- Commit trailer (exact two lines):
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`
  `Claude-Session: https://claude.ai/code/session_01MWWs9CJ1hwEsUtvBga6chQ`
- **Goldfish never receive the user's secrets:** every goldfish process gets an environment built from an allowlist (`data/env_allow.json`); a CLI's own credential variables reach only that CLI.
- **Role contracts are enforced, not requested:** read-only roles cannot write; edit roles can write only inside their worktree; network off wherever the CLI supports it. A slot whose CLI cannot enforce its role's contract is unavailable (lineup never uses it; preflight fails on it).
- **The runner never touches the network.** Only the LiveBench refresh (`scores.py`) does, only at planning time, only to `https://livebench.ai/`, sending nothing about the user or repo (fixed `User-Agent: lemma/<VERSION>`), 10 s timeout.
- **No model names or rankings in code.** Names, aliases, families, tiers, effort lists, scores and role weights live in `data/*.json` (editable) or come from the CLIs.
- Risk values: `trivial | routine | high`. Efforts by risk (defaults, config-overridable): trivial → `low`, routine → `medium`, high → `high`.
- Score snapshots: shipped fallback `data/livebench.json`; per-user cache `$XDG_CACHE_HOME/lemma/livebench.json` (default `~/.cache/lemma/livebench.json`); max age 7 days.
- Config files: user `$XDG_CONFIG_HOME/lemma/config.json` (default `~/.config/lemma/config.json`); repo `<repo>/.lemma/config.json`. Precedence: run approval > repo > user > defaults.

## Review Focus

1. **A secret in the user's environment** (`GITHUB_TOKEN`, `AWS_SECRET_ACCESS_KEY`, `OPENAI_API_KEY` for a Claude goldfish) must not reach any goldfish. Task 2 adds `test_goldfish_env_drops_secrets_and_scopes_cli_keys`.
2. **A Claude builder running a shell command that writes outside its worktree** must fail. Task 3 adds a unit test on the generated settings and Task 15's smoke proves it on the host.
3. **LiveBench unreachable or its site layout changed** must not block planning: the last snapshot (cache, else shipped) is used and its date reported. Task 5 adds `test_refresh_failure_falls_back_to_cache_then_shipped`.
4. **A model the CLI offers but LiveBench doesn't list** (brand-new release) must still be usable, ranked by pattern tier and flagged. Task 7 adds `test_unscored_model_uses_pattern_tier_and_is_flagged`.
5. **Only one family available** must produce a degraded lineup that every report and the approval summary flag, never a lineup that claims independence. Task 7 adds `test_single_family_is_degraded_and_flagged`.

---

## File Structure

```
runner/lemma/envpolicy.py      goldfish_env(): allowlisted environment per CLI
runner/lemma/discovery.py      ModelInfo, discover(): models per installed CLI
runner/lemma/scores.py         LiveBench: normalize, latest_release, fetch, load (auto-refresh), role_score
runner/lemma/config.py         load_config(repo): defaults < user < repo, validated
runner/lemma/lineup.py         propose(): lineup + fallbacks + panels, degraded flag
runner/lemma/preflight.py      preflight(manifest): problems before approval
runner/lemma/planreview.py     review_plan(): plan personas from other families
runner/lemma/codereview.py     review_branch(): standalone cross-family review
runner/lemma/adapters/*.py     + capabilities(), models(), detect() → DetectInfo, env, sandboxes
runner/lemma/cli.py            + discover, scores, lineup, preflight, review-plan, review, status
bin/lemma                      POSIX sh wrapper → python3 -m lemma with PYTHONPATH set
data/env_allow.json, data/cli_models.json, data/livebench.json, data/role_weights.json, data/roles.md
prompts/*.md, prompts/personas/*.md, prompts/plan_personas/*.md
skills/lemma-plan/SKILL.md, skills/lemma-build/SKILL.md, skills/lemma-review/SKILL.md
.claude-plugin/{plugin,marketplace}.json, .codex-plugin/plugin.json, plugin.json
README.md, INSTALL.md, AGENTS.md, LICENSE, NOTICE
tests/fixtures/discovery/*     recorded CLI discovery output
```

---

### Task 1: Families data and auth-status fixes (carried)

**Files:** Modify `data/families.json`, `runner/lemma/families.py`, `runner/lemma/adapters/base.py`; Test `tests/test_families.py`, `tests/test_adapters.py`

**Interfaces:**
- Produces: `class FamiliesError(ValueError)`; `load_families(path=None)` reads UTF-8 and raises `FamiliesError("row <i>: missing <key>")` for a row lacking `pattern`, `family` or `tier`, or a tier outside `strong|mid|fast`.

- [ ] **Step 1: Failing tests:** `test_fable_alias_and_ids_are_claude_strong` (`classify("fable")` and `classify("claude-fable-5-2")` → `("claude","strong")`); `test_argon_is_gemini_strong` (`gemini-4-argon`, `gemini-pro-orchestrator-argon`); `test_malformed_row_raises_families_error`; `test_auth_regex_ignores_ordinary_login_text` (exit 1 with stdout `"implemented the login page"` → `ERROR`, not `AUTH_ERROR`); `test_auth_regex_matches_known_messages` (each of `"Please sign in"`, `"Not logged in"`, `"Invalid API key"`, `"401 Unauthorized"`, `"authentication failed"` → `AUTH_ERROR`).
- [ ] **Step 2:** `docker compose run --rm test tests/test_families.py tests/test_adapters.py -q` → FAIL.
- [ ] **Step 3: Implement.** Add rows `fable`, `claude-fable-*` (claude, strong) before generic claude rows; `gemini-*-argon*`, `gemini-pro-orchestrator-argon` (gemini, strong) before `gemini-*`. Replace `_AUTH` with `please sign in|not logged in|invalid api key|401 unauthorized|authentication (failed|required)|unauthori[sz]ed` (case-insensitive).
- [ ] **Step 4:** run → pass. **Step 5: Commit** `fix(runner): families for fable/argon, utf-8 and row errors, precise auth detection`.

### Task 2: Goldfish environment allowlist

**Files:** Create `runner/lemma/envpolicy.py`, `data/env_allow.json`, `tests/test_envpolicy.py`; Modify `runner/lemma/proc.py`, `runner/lemma/adapters/{base,claude,codex,agy}.py`, `tests/fakes/fakecli.py`

**Interfaces:**
- Produces: `goldfish_env(cli: str, base: Mapping[str,str] | None = None, table: dict | None = None) -> dict[str,str]`; `Supervisor.run(..., env=None, replace_env: bool = False)` (when `replace_env`, `env` is the whole environment, not merged); `Adapter.run` always passes `env=goldfish_env(self.cli), replace_env=True`.
- `data/env_allow.json`: `{"common": ["PATH","HOME","USER","LOGNAME","SHELL","TERM","LANG","LC_*","TZ","TMPDIR","XDG_CONFIG_HOME","XDG_CACHE_HOME","XDG_DATA_HOME","XDG_STATE_HOME"], "claude": ["CLAUDE_CONFIG_DIR","ANTHROPIC_API_KEY","ANTHROPIC_BASE_URL"], "codex": ["CODEX_HOME","OPENAI_API_KEY","OPENAI_BASE_URL"], "agy": ["GEMINI_API_KEY","GOOGLE_API_KEY","GOOGLE_CLOUD_PROJECT","GOOGLE_APPLICATION_CREDENTIALS"]}` (`*` = prefix match). Only `common` + the CLI's own list pass.

- [ ] **Step 1: Failing tests:** `test_goldfish_env_drops_secrets_and_scopes_cli_keys` (base has `GITHUB_TOKEN`, `AWS_SECRET_ACCESS_KEY`, `OPENAI_API_KEY`, `ANTHROPIC_API_KEY`, `PATH`, `LC_ALL` → for `claude`: has `PATH`, `LC_ALL`, `ANTHROPIC_API_KEY`; lacks the other three); `test_replace_env_is_exact` (child sees only given vars); `test_adapter_run_passes_allowlisted_env` (fake CLI step `dump_env: <path>` writes its env as JSON; run claude adapter with `GITHUB_TOKEN` set in `os.environ` via monkeypatch → absent in dump).
- [ ] **Step 2:** run → FAIL. **Step 3: Implement** (fakecli gains the `dump_env` step key). **Step 4:** run → pass, full suite green.
- [ ] **Step 5: Commit** `feat(runner): goldfish get an allowlisted environment, CLI keys scoped to their CLI`.

### Task 3: Role-contract enforcement and capabilities

**Files:** Modify `runner/lemma/adapters/{base,claude,codex,agy}.py`; Test `tests/test_adapters.py`

**Interfaces:**
- Produces: `Adapter.capabilities() -> dict` with bool keys `read_only`, `worktree_edits`, `network_off`, `per_run_grants`; `Adapter.can_enforce(role: str) -> bool` (read-only roles need `read_only`; edit roles need `worktree_edits`); `ROLE_READ_ONLY` gains `"plan_reviewer"`.
- Claude edit roles: `--settings <json>` enabling Claude Code's sandbox for Bash with filesystem writes limited to the worktree and network denied, plus `--permission-mode acceptEdits --allowedTools Read,Grep,Glob,Edit,Write,Bash` and `--disallowedTools` for `Bash(git push:*)`, `Bash(git remote:*)`, `WebFetch`, `WebSearch`. Read-only roles keep `--tools Read,Grep,Glob` and add `--disallowedTools WebFetch,WebSearch`. Verify the sandbox settings keys against the installed `claude` (`claude --help`, its settings docs) and record the version in the adapter comment; if the installed CLI has no sandbox setting, `capabilities()["worktree_edits"]` is `False` for claude.
- Codex: read-only → `-s read-only`; edit → `-s workspace-write -c sandbox_workspace_write.network_access=false`. Capabilities all `True`.
- agy: read-only → `--mode plan` with `allow: []`; edit → `--mode accept-edits --sandbox`. `network_off` is `False` (agy has no network switch); the others `True`.

- [ ] **Step 1: Failing tests:** `test_claude_edit_role_sandbox_settings` (parse the `--settings` JSON: sandbox enabled, network denied; disallowed tools include `Bash(git push:*)`); `test_codex_edit_role_network_off`; `test_can_enforce_per_role` (all three adapters, every role in `ROLE_READ_ONLY | ROLE_EDIT`); `test_no_bypass_flags_ever` still passes for every role including `plan_reviewer`.
- [ ] **Step 2:** run → FAIL. **Step 3: Implement.** **Step 4:** run → pass.
- [ ] **Step 5: Commit** `feat(adapters): enforce role contracts per CLI and report capabilities`.

### Task 4: Model discovery and sign-in detection

**Files:** Create `runner/lemma/discovery.py`, `data/cli_models.json`, `tests/test_discovery.py`, `tests/fixtures/discovery/{agy_models.txt,codex_models.json,claude_auth_status.json,codex_login_status.txt}`; Modify adapters (`models()`, `detect()`)

**Interfaces:**
- Produces: `@dataclass ModelInfo(id: str, cli: str, family: str | None, tier: str | None, base: str, efforts: list[str], display: str = "", description: str = "")`; `@dataclass DetectInfo(installed: bool, version: str, signed_in: bool)`; `Adapter.detect(sup) -> DetectInfo`; `Adapter.models(sup) -> list[ModelInfo]`; `discover(sup, clis=("claude","codex","agy")) -> dict[str, tuple[DetectInfo, list[ModelInfo]]]` (skips CLIs not installed or not signed in; never raises on one CLI's failure).
- agy: `agy models` lines `<id>\t<display>`; group ids by stripping the effort suffix `-(low|medium|high|xhigh|max)` → one `ModelInfo` per base with the collected efforts (ids without a suffix keep `efforts=[]`). Signed in = `agy models` exit 0 and no "sign in" text.
- codex: `codex debug models` JSON (`models` list or top-level list) → `slug`, `display_name`, `description`, `supported_reasoning_levels[].effort`. Signed in = `codex login status` exit 0.
- claude: no list command. Candidates and efforts from `data/cli_models.json` (`{"claude": {"aliases": ["fable","opus","sonnet","haiku"], "efforts": ["low","medium","high","xhigh","max"]}}`). Signed in = `claude auth status` JSON `loggedIn == true`.
- family/tier from `families.classify(base)`; unknown → `None` (flagged later).

- [ ] **Step 1: Record fixtures** from the host CLIs (`agy models`, `codex debug models`, `claude auth status`, `codex login status`) into `tests/fixtures/discovery/`. Then failing tests: `test_agy_models_grouped_by_base_with_efforts` (from the fixture: `gemini-4-neon` has `["low","medium","high","xhigh"]`; `claude-opus-5-5` from agy has family `claude`); `test_codex_models_parsed_with_efforts_and_description`; `test_claude_models_from_data_aliases`; `test_not_signed_in_cli_is_skipped` (fake agy prints "Please sign in", exit 1); `test_discover_survives_one_cli_crashing`. Fake CLIs serve the fixtures through scenario steps.
- [ ] **Step 2:** run → FAIL. **Step 3: Implement.** **Step 4:** run → pass.
- [ ] **Step 5: Commit** `feat(runner): discover models and sign-in state per CLI`.

### Task 5: LiveBench scores with automatic refresh

**Files:** Create `runner/lemma/scores.py`, `data/livebench.json`, `data/role_weights.json`, `tests/test_scores.py`, `tests/fixtures/livebench/{index.html,main.js,table.csv,categories.json}`

**Interfaces:**
- Produces: `normalize(model_id: str) -> str` (lowercase; strip a trailing effort suffix `-(low|medium|high|xhigh|max|ultra)`; turn a trailing `-<d>-<d>` version into `-<d>.<d>`: `claude-opus-5-5-high` → `claude-opus-5.5`, `gpt-6.2-sol` unchanged, `gemini-4-neon-low` → `gemini-4-neon`); `latest_release(fetch) -> str` (GET `https://livebench.ai/`, find `static/js/main.*.js`, GET it, take the largest 8-digit date in the release array assigned next to the `./data/${…}` loader; regex on quoted `"\d{8}"` lists); `fetch_snapshot(release, fetch) -> dict` (GET `/data/<release>/table.csv` and `categories.json`; returns `{"release": "YYYYMMDD", "fetched": ISO, "source": "https://livebench.ai/", "license": "CC BY 4.0", "columns": [...], "models": {name: {col: float}}}`); `load_scores(need: set[str] = frozenset(), now=None, cache: Path | None = None, fetch=None, max_age_days=7) -> dict` (adds `"origin": "fresh"|"cache"|"shipped"`); `resolve(scores, model: ModelInfo | str) -> str | None` (normalized name; a claude alias like `fable` resolves to the highest-version `claude-fable-*` in the snapshot); `role_score(scores, name, role) -> float | None` using `data/role_weights.json`: `{"builder": {"long_agentic": 0.6, "coding": 0.4}, "fixer": same as builder, "test_writer": {"coding": 0.5, "reasoning": 0.5}, "reviewer": {"reasoning": 0.6, "coding": 0.4}, "blind_reviewer": same as reviewer, "plan_reviewer": {"reasoning": 0.7, "coding": 0.3}, "lead": {"reasoning": 1.0}}`.
- Refresh rule: refresh when the cache is missing, older than `max_age_days`, or any name in `need` is absent from it. `fetch` defaults to `urllib.request` with a 10 s timeout and `User-Agent: lemma/<VERSION>`. On any fetch/parse failure: cache if present, else `data/livebench.json`; never raise.
- `data/livebench.json`: the 20261106 snapshot (all 45 models, all columns) built with `fetch_snapshot`.

- [ ] **Step 1: Failing tests:** `test_normalize_examples` (the three above plus `claude-fable-5-2` → `claude-fable-5.2`); `test_latest_release_from_bundle_fixture` (→ `"20261106"`); `test_snapshot_parses_fixture`; `test_fresh_cache_is_used_without_fetch` (fetch raises if called); `test_stale_cache_refreshes`; `test_missing_needed_model_triggers_refresh`; `test_refresh_failure_falls_back_to_cache_then_shipped`; `test_alias_resolves_to_newest_version`; `test_role_score_weights` (builder score for a row `{long_agentic: 80, coding: 90}` = 84.0).
- [ ] **Step 2:** run → FAIL. **Step 3: Implement**, then build `data/livebench.json` with a one-off live fetch on the host (`PYTHONPATH=runner python3 -c ...`), committing the file. **Step 4:** run → pass.
- [ ] **Step 5: Commit** `feat(runner): LiveBench scores with automatic refresh and role weights`.

### Task 6: User and repo config

**Files:** Create `runner/lemma/config.py`, `tests/test_config.py`

**Interfaces:**
- Produces: `DEFAULTS = {"merge": "auto", "ponytail": True, "limits": {...Plan 1 defaults}, "efforts": {"trivial": "low", "routine": "medium", "high": "high"}, "pin": {}, "ban_models": [], "ban_families": [], "score_max_age_days": 7}`; `load_config(repo: Path | None, user_path: Path | None = None) -> tuple[dict, list[str]]` (deep merge defaults < user < repo; returns problems for unknown keys, wrong types, `merge` outside `auto|manual`, efforts outside the known set, `pin` roles outside the role names).

- [ ] **Step 1: Failing tests:** `test_defaults_when_no_files`; `test_repo_overrides_user_overrides_defaults` (nested `limits` merge keeps untouched keys); `test_invalid_values_reported_not_raised`; `test_xdg_config_home_respected`.
- [ ] **Steps 2–4** run/implement/pass. **Step 5: Commit** `feat(runner): user and repo config with precedence`.

### Task 7: Lineup proposer

**Files:** Create `runner/lemma/lineup.py`, `tests/test_lineup.py`

**Interfaces:**
- Consumes: `ModelInfo` (Task 4), `role_score`/`resolve` (Task 5), config (Task 6), `Adapter.can_enforce` (Task 3).
- Produces: `PANELS = {"trivial": ["requirements_logic"], "routine": ["requirements_logic", "tests_ci"], "high": ["requirements_logic", "regression", "robustness_blind", "security", "tests_ci"]}` (plus `"performance"` when a task has `"performance": true`); `propose(tasks: list[dict], lead: dict, available: list[ModelInfo], scores: dict, config: dict, can_enforce: Callable[[str, str], bool]) -> dict` returning `{"lineup": {...run.json lineup incl. "_final"}, "panels": {task_id: [personas]}, "degraded": bool, "notes": [str]}`.
- Algorithm (spec §9 picking order): candidates per role = available models whose CLI can enforce the role, not banned, family known (unknown-family models are excluded and noted). Effort = `config.efforts[risk]` clamped to the model's supported efforts (nearest lower, else nearest higher). Rank by `role_score` (unscored → pattern tier mapped strong 70 / mid 55 / fast 40, noted as "unscored"). Builder = best builder-score model; test-writer = best model with family ≠ builder's; each reviewer persona = best model with family ≠ builder's, reviewers one effort step above the builder's effort when the model supports it; ties broken by fewest slots already assigned to that CLI in this proposal, then by CLI name. Each slot list = primary + up to 2 fallbacks, all keeping the same independence rule. `_final.test_writer`: family ≠ lead's. `pin` from config puts pinned models first where they satisfy independence (otherwise noted and ignored). If only one family is available: `degraded = True`, independence rules relaxed, note "single family: no cross-family check".

- [ ] **Step 1: Failing tests:** `test_reviewers_and_test_writer_differ_from_builder_family`; `test_effort_follows_risk_and_reviewers_one_step_up`; `test_ties_balance_across_clis`; `test_fallbacks_keep_independence`; `test_unscored_model_uses_pattern_tier_and_is_flagged`; `test_single_family_is_degraded_and_flagged`; `test_banned_and_unenforceable_models_never_used`; `test_high_risk_gets_full_panel`; `test_result_validates_as_manifest` (plug the result into `make_manifest` → `manifest.validate == []`).
- [ ] **Steps 2–4.** **Step 5: Commit** `feat(runner): lineup proposer following the picking order`.

### Task 8: Preflight

**Files:** Create `runner/lemma/preflight.py`, `tests/test_preflight.py`

**Interfaces:**
- Produces: `preflight(manifest: dict, sup, discovered: dict | None = None) -> list[str]` (empty = ready). Problems for: a slot's CLI missing or not signed in; a slot's model not offered by its CLI (from discovery); a slot whose CLI cannot enforce its role; a check command whose first word is neither on `PATH` (via `shutil.which` with the goldfish env `PATH`) nor an existing repo-relative file; the base branch missing; `repo` not a git repo. Degraded lineups add the line `"warning: degraded (single family)"` (warnings start with `warning:` and don't block).

- [ ] **Step 1: Failing tests:** one per problem class plus `test_clean_preflight_is_empty` and `test_degraded_is_warning_only`. **Steps 2–4.** **Step 5: Commit** `feat(runner): preflight before approval`.

### Task 9: Persona and role prompts (final wording)

**Files:** Create `prompts/personas/{requirements_logic,regression,robustness_blind,security,tests_ci,design,performance}.md`, `prompts/plan_personas/{zoom_out,comprehension,readiness}.md`, `prompts/plan_reviewer.md`, `prompts/lead_goldfish.md`, `data/roles.md`; Modify `prompts/{builder,fixer,test_writer,integration_test_writer,reviewer,reviewer_blind}.md`, `runner/lemma/prompts.py`; Test `tests/test_prompts.py`

**Interfaces:**
- Produces: `persona_text(name: str, kind: str = "code") -> str` loads `prompts/personas/<name>.md` or `prompts/plan_personas/<name>.md` (the in-code `PERSONAS` dict is removed; `PERSONAS` names move to a tuple in `manifest.py` only).
- Content requirements (spec §5, §7, §8): each code persona states its lane and "ignore findings outside your lane"; robustness lists edge cases, silent-drop filters, exact-match logic on external strings, size/type assumptions, unenforced invariants; regression says to grep every caller; the builder prompt defines the work submission sections exactly: `## Built`, `## Requirements → tests` (table `Requirement | Test | Result`), `## Check output`, `## Coverage` (before/after + reason for any drop), `## CI stages touched`, `## New lint suppressions`, `## Not done`; builder and fixer forbid weakening or deleting acceptance tests; every reviewer template ends with the verdict instruction; plan personas are adapted from EGM (zoom-out: is this the right thing to build; comprehension: could a fresh builder follow it; readiness: interfaces, tests per requirement, risk ratings) with an `Adapted from google/elephant-goldfish-model (Apache 2.0)` line; code personas carry `Adapted from yeameen/claude-code-review-council (MIT)` where they derive from it. `data/roles.md` describes what each role needs (used by the lead when reviewing the proposed lineup).

- [ ] **Step 1: Failing tests:** `test_every_persona_has_a_file`; `test_reviewer_templates_end_with_verdict_instruction`; `test_builder_prompt_defines_submission_sections`; `test_plan_personas_credit_egm`; `test_render_uses_persona_file`.
- [ ] **Steps 2–4** (pipeline tests must stay green). **Step 5: Commit** `feat(prompts): final role and persona prompts`.

### Task 10: Plan review and standalone code review

**Files:** Create `runner/lemma/planreview.py`, `runner/lemma/codereview.py`, `tests/test_planreview.py`, `tests/test_codereview.py`

**Interfaces:**
- Produces: `review_plan(plan_path: Path, repo: Path, lead_family: str, slots: dict[str, list[dict]], sup, out_dir: Path, timeout_s: int = 1800) -> dict` (persona → `{"slot": slot, "verdict": "APPROVE"|"CHANGES"|None, "report": path}`; the plan text is inlined in the prompt; role `plan_reviewer`; any slot of the lead's family is skipped with a note; writes `out_dir/<persona>.md` and `out_dir/summary.md`); `review_branch(repo: Path, base: str, head: str, panel: list[str], author_family: str, slots: dict[str, list[dict]], sup, out_dir: Path, timeout_s: int = 1800) -> dict` (same shape; blind persona runs in a temp dir with only the diff; others run read-only in a temporary detached worktree of `head` under `<repo>/.lemma/worktrees/review-<stamp>/`, removed afterwards).
- Both use the Plan 1 `call_slot` fallback semantics (move a reusable `call_with_fallback(...)` out of `pipeline.py` into `runner/lemma/slots.py` and use it from all three).

- [ ] **Step 1: Failing tests:** `test_plan_review_skips_lead_family`; `test_plan_review_collects_verdicts_and_summary`; `test_review_branch_blind_sees_only_diff`; `test_review_branch_worktree_removed_and_user_tree_untouched`. **Steps 2–4.** **Step 5: Commit** `feat(runner): plan review and standalone cross-family code review`.

### Task 11: CLI subcommands, parent PID auto-detection, status, carried runner fixes

**Files:** Modify `runner/lemma/cli.py`, `runner/lemma/scheduler.py`, `runner/lemma/report.py`, `runner/lemma/pipeline.py`; Create `bin/lemma`; Test `tests/test_cli.py`, `tests/test_scheduler.py`, `tests/test_report.py`

**Interfaces:**
- New subcommands (all print JSON to stdout unless noted; exit 0 ok, 1 problems, 2 bad input):
  - `discover` → `{cli: {"installed","version","signed_in","models":[ModelInfo…]}}`.
  - `scores [--need NAME…]` → `{"release","origin","fetched"}` (triggers the auto-refresh rule).
  - `lineup --draft PATH` (a run.json without `lineup`; tasks carry `risk`) → writes the completed run.json to `--out PATH` and prints `{"degraded","notes"}`.
  - `preflight --manifest PATH` → problems list; exit 1 if any non-warning.
  - `review-plan --plan PATH --repo PATH --lead-family F --slots PATH --out DIR [--parent-pid …]`.
  - `review --repo PATH --base B --head H --panel trivial|routine|high --author-family F --slots PATH --out DIR [--parent-pid …]`.
  - `status --run-dir PATH` → `{"result","tasks":{id:{"state","rounds"}},"final":{...}}`.
- `--parent-pid auto` (new default for `run`, `resume`, `review-plan`, `review`): walk ancestors with `ps -o ppid=,comm= -p <pid>` from `os.getppid()` upward; the first whose command basename is `claude`, `codex` or `agy` is the session; else `os.getppid()`. Explicit numbers still work.
- `bin/lemma`: POSIX sh; resolves its own directory (following symlinks), sets `PYTHONPATH=<root>/runner`, `exec python3 -m lemma "$@"`.
- Carried: final-gate test-writer attempts in the run worktree reset to the pre-call commit on error before retry/fallback (same as task worktrees); the report gains a `## Swaps` section listing every fallback swap (role, from slot, to slot, reason) recorded by `call_with_fallback`, and a `## Degraded` line when `run.json` has `"degraded": true` (manifest accepts optional `degraded: bool`).

- [ ] **Step 1: Failing tests:** one CLI test per subcommand with fakes; `test_parent_pid_auto_finds_session_ancestor` (run under `sh -c` from a fake executable named `claude` → detected pid is that process); `test_bin_lemma_runs_from_any_cwd`; `test_final_gate_writer_error_resets_run_worktree`; `test_report_lists_swaps_and_degraded`.
- [ ] **Steps 2–4.** **Step 5: Commit** `feat(cli): discovery, scores, lineup, preflight, reviews, status, parent auto-detect`.

### Task 12: Skills

**Files:** Create `skills/lemma-plan/SKILL.md`, `skills/lemma-build/SKILL.md`, `skills/lemma-review/SKILL.md`; Test `tests/test_skills.py`

**Interfaces:**
- Each SKILL.md: YAML frontmatter `name`, `description` (when to use), `license: Apache-2.0`; body is host-agnostic (no tool names specific to one CLI; "run this shell command"). Commands are invoked as `<skill dir>/../../bin/lemma <subcommand>`.
- `lemma-plan`: brief with the user → `brief.md`; plan section by section with user approval per section (requirements R-ids; tasks with scope, files, deps, requirement ids, `risk`, test spec with interfaces; integration test spec; checks; CI section per spec §6 rules: owns CI on a new/CI-less repo, else suggests and owns only if the user accepts — Plan 3 builds the CI task; in this plan the skill records the repo's existing check commands); a requirement without a test blocks; `bin/lemma discover` + `bin/lemma scores` (automatic refresh) + `bin/lemma lineup` → show the lineup with scores and notes; `bin/lemma review-plan` with plan personas from other families; resolve findings with the user; `bin/lemma preflight`; the approval gate shows plan, lineup (CLI + model + effort + fallbacks, degraded flag, score snapshot date) and preflight, and the user approves once; write `run.json` under `.lemma/runs/<run_id>/` via the runner; hand off to `lemma-build`.
- `lemma-build`: start `bin/lemma run --manifest …` (the host's background/long-running mode; never detached with `nohup`/`&`/`setsid`), poll `bin/lemma status` and relay progress in one line per change, on finish show `report.md` highlights; `resume` and `clean` usage; never edits product code.
- `lemma-review`: standalone cross-family review of the current branch or a given base..head via `bin/lemma review`, summarising verdicts and findings.

- [ ] **Step 1: Failing tests:** `test_skill_frontmatter_valid` (name matches folder, description non-empty); `test_skills_reference_only_real_subcommands` (every `bin/lemma <word>` in a SKILL.md is a subcommand in the cli parser); `test_skills_never_suggest_detaching` (no `nohup`, `setsid`, `disown`, trailing ` &`).
- [ ] **Steps 2–4.** **Step 5: Commit** `feat(skills): lemma-plan, lemma-build, lemma-review`.

### Task 13: Packaging manifests

**Files:** Create `.claude-plugin/plugin.json`, `.claude-plugin/marketplace.json`, `.codex-plugin/plugin.json`, `plugin.json`; Test `tests/test_packaging.py`

**Interfaces:** shaped like ponytail's (name, version, description, author `{"name": "allwinlucious", "url": "https://github.com/allwinlucious"}`, homepage/repository `https://github.com/allwinlucious/lemma`, license `Apache-2.0`, `skills: "./skills/"`); no hooks. `plugin.json` (agy) = `{"name": "lemma"}`.

- [ ] **Step 1: Failing tests:** `test_manifest_names_match_NAME`; `test_manifest_versions_match_VERSION`; `test_manifests_point_at_skills_dir`. **Steps 2–4.** **Step 5: Commit** `feat: plugin manifests for Claude Code, Codex and agy`.

### Task 14: Docs and license

**Files:** Create `README.md`, `INSTALL.md`, `AGENTS.md`, `LICENSE` (full Apache License 2.0 text), `NOTICE`; Test `tests/test_docs.py`

**Interfaces:**
- `NOTICE`: Lemma copyright line; credits: google/elephant-goldfish-model (Apache 2.0) — pattern and plan personas adapted; yeameen/claude-code-review-council (MIT) — code personas adapted; DietrichGebert/ponytail (MIT) — builder style principle; addyosmani/agent-skills — CI ideas; LiveBench (CC BY 4.0, https://livebench.ai/) — benchmark scores in `data/livebench.json`. States Lemma is not affiliated with Google, Anthropic or OpenAI.
- `README.md`: what it is, the philosophy line, requirements (Python 3, git, two signed-in supported CLIs), install per host (pointing to INSTALL.md), the three skills, how model choice works (discovery + LiveBench + picking order + auto-refresh), safety guarantees (contracts, env allowlist, no orphans, never touches your tree), status of remote mode (Plan 3).
- `INSTALL.md`: Claude Code (`/plugin marketplace add allwinlucious/lemma` then install), Codex (copy or link `skills/*` into `~/.agents/skills/`), agy (`agy plugin install https://github.com/allwinlucious/lemma`), plus the manual path (`git clone` + `bin/lemma`).
- `AGENTS.md`: contributor notes (Docker tests, stdlib only, name constant, where data lives).

- [ ] **Step 1: Failing tests:** `test_license_is_apache_2`; `test_notice_credits_all_sources` (each of the five names present); `test_readme_mentions_livebench_and_requirements`. **Steps 2–4.** **Step 5: Commit** `docs: README, INSTALL, AGENTS, LICENSE and NOTICE`.

### Task 15: Host smoke for enforcement and discovery (manual, not in CI)

**Files:** Modify `tests/smoke/README.md`; Create `tests/smoke/enforce.sh`, `tests/smoke/discover.sh`

- [ ] **Step 1:** `enforce.sh` (throwaway repo in `$TMPDIR`, trap cleanup): (a) claude builder role asked to `touch "$OUTSIDE/escaped"` via Bash and write `inside.txt` → `inside.txt` exists, `escaped` does not; (b) claude builder asked to `curl -sI https://example.com` → fails/denied; (c) codex builder same two checks; (d) agy builder with a >100 KB prompt reads `.lemma-prompt.md` and writes `inside.txt`; (e) agy reviewer reads a diff file outside its cwd given by absolute path. Each prints PASS/FAIL; exit non-zero on any FAIL (network check for agy is informational, matching `network_off: False`).
- [ ] **Step 2:** `discover.sh` runs `bin/lemma discover` and `bin/lemma scores` on the host and prints model counts per CLI and the score release/origin.
- [ ] **Step 3: Run both on the host** (from a normal terminal environment; the agent may need to run them outside its own sandbox). Fix any adapter whose enforcement fails, with a unit test; if a CLI cannot enforce a contract on the installed version, set its capability to `False` (slots become unavailable) and document it in `tests/smoke/README.md` with CLI versions.
- [ ] **Step 4: Commit** `test: host smoke for role enforcement and discovery`.
