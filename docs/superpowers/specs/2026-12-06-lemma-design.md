# Lemma: cross-model plan → build → review → merge for any CLI coding agent

Date: 2026-12-06 · Status: approved by the user ("build it") · Name: **Lemma** (in maths, a step that must be proven before the larger theorem stands)

## 1. Intent and why

Developers increasingly have several CLI coding agents installed (Claude Code, Codex CLI, Antigravity CLI `agy`). Used alone, a model writes and checks its own work, so its blind spots go unnoticed.

Google's Elephant-Goldfish Model (EGM, https://github.com/google/elephant-goldfish-model, Apache 2.0) showed a good pattern for design: an "elephant" session holds the project context and drafts a spec with the user, then "goldfish" reviewers, fresh contexts with no memory of the chat, review it. EGM has two limits Lemma removes:

1. EGM's goldfish are subagents of the same tool, so the same model family reviews its own family's work.
2. EGM stops at an approved spec. Implementation is left to the user.

Lemma is a public, open-source skill pack. The session the user invokes it from becomes the **lead** (the elephant). Every model available through the installed CLIs is a potential **goldfish**. The lead writes the plan with the user the way EGM does. Goldfish from other model families review the plan. After one approval, goldfish write tests, build each task, and review each other's work, and proven work is merged, with no further stops.

Philosophy: one mind holds the plan, many independent hands do the work. Nobody grades their own work. Proof over trust.

Success: a user installs Lemma in whichever CLI they prefer, plans a feature with it, approves the plan and the model lineup once, leaves the session running, and comes back to merged, reviewed, tested code plus a report of who built and checked what.

## 2. Goals, non-goals, anti-goals

**Goals**
- Any supported CLI can be the lead. Any model reachable through any installed supported CLI can be a goldfish, e.g. `agy` as lead with Claude Code goldfish.
- Requirement: at least one supported coding CLI besides the lead's, installed and signed in.
- The plan phase is interactive like EGM: lead and user write the brief and plan together, section by section.
- Cross-family review of the plan, and of every task.
- After approval it runs to completion with no stops: test → build → check → review → fix → merge per task, then a final integration gate.
- Model choice per slot is deliberate, discovered at runtime, and never hardcoded (section 9).
- Every requirement is proven by a test, and every task hands in evidence. Nothing merges on "trust me".
- Works with a remote (PRs/MRs, CI as the gate) and fully locally.
- The run report records, per task, the builder, test-writer and reviewers (CLI + model + effort), rounds and outcome, plus a requirement traceability table.

**Non-goals (v1)**
- Reproducing all of EGM's planning machinery. Lemma adapts a few ideas and prompts, with credit.
- Parallel task execution. v1 runs tasks one at a time in dependency order. The design keeps parallelism possible later.
- Running goldfish inside CI. CI verifies. It never builds, because it has no access to the user's subscription logins.
- A GUI, hosting, telemetry, accounts.
- Supporting CLIs beyond Claude Code, Codex CLI and `agy` on day one. Adding one is a contained change: one adapter plus docs.

**Anti-goals (failure even if it "works")**
- Presenting a same-family review as independent.
- Model names or a fixed model ranking baked into code.
- The lead writing product code. (It writes the plan, and CI config only when it owns CI, section 6.)
- Anything running after the session closes (section 10).
- Silent destruction: force-pushes, touching the user's working tree or uncommitted changes, merging failing code.
- Requiring any runtime beyond Python 3 stdlib, `git`, and (for remotes) `gh`/`glab`.

## 3. Constraints

- **Runtime:** skills are Markdown executed by the host agent. The runner and adapters are **Python 3 stdlib only** (no pip installs). Python 3 ships with macOS and Linux. The zoom-out review showed plain POSIX `sh` is too fragile for a resumable state machine.
- **Host agent:** must run shell commands, read/write files, and start a child process. No native subagent tool is assumed.
- **Goldfish invocation:** each goldfish is a fresh non-interactive CLI process (`claude -p`, `codex exec`, `agy -p`) with an explicit model and effort.
- **Per-run permissions, never global (decided by the user).** Adapters pass exactly the permissions a role needs, for that run only, and never edit the user's CLI settings. Reviewers get read-only access. Builders can edit only inside their worktree. Examples: `agy --settings '<json allow-rules>'`, `codex exec -s read-only|workspace-write -C <dir>`, Claude Code's per-run allowed-tools flags. Bypass-everything flags are never used. Observed in a live test: headless `agy` silently denies any tool it isn't pre-approved for, so adapters must grant up front or put inputs in the prompt.
- **Platforms:** macOS and Linux. Windows via WSL.
- **License:** Apache 2.0. NOTICE credits EGM (Apache 2.0), yeameen/claude-code-review-council (MIT), DietrichGebert/ponytail (MIT) and addyosmani/agent-skills for adapted ideas and prompts, and LiveBench (CC BY 4.0) for benchmark scores. Nothing may suggest Lemma is a Google project.

## 4. Approaches considered

| | Approach | Trade-off |
|---|---|---|
| A | Fork EGM and extend it | Most complete on day one, but EGM assumes same-tool subagents throughout. Heavy rewrite, hard to track upstream. |
| B | Companion that requires EGM | Least to write, but breaks when EGM changes, and runs EGM's same-model review alongside. |
| **C** | **Standalone pack borrowing ideas (chosen)** | One install, full control, cross-family dispatch designed in from the start. More to write. |

## 5. Roles and workflow

**Lead:** the user's session. Holds the conversation, writes the brief and plan with the user, owns CI when section 6 says so, launches and watches the runner, reports. Never writes product code.

**Goldfish:** a fresh CLI process with a chosen model and effort. It sees only the inputs its role contract gives it (section 8), never the conversation.

**Lead goldfish:** when the hands-off phase needs a judgement the runner can't make (approving a CI-config change, choosing between fixing and reverting a red run branch, writing a fix task), the runner starts a fresh goldfish on the lead's own CLI and model. It gets the approved plan, the run state and a narrow question, and must answer in a fixed format.

### Phases

1. **Brief (interactive).** The lead and the user explore the idea, and the lead writes `brief.md`.
2. **Plan (interactive, section by section with user approval per section, as in EGM).** `plan.md` contains:
   - requirements with IDs (R1, R2, …);
   - tasks, each with scope, files touched, dependencies, the requirement IDs it covers, a **difficulty/risk rating**, its **reviewer panel**, and a **test spec**: unit tests plus acceptance tests, each mapped to requirement IDs, with the exact interfaces (module/function signatures) the tests rely on, so tests written before the code compile;
   - a run-level integration test spec;
   - the **CI section** (section 6).
   A requirement with no test blocks approval.
3. **Plan review (goldfish).** Personas adapted from EGM (zoom-out, comprehension, implementation readiness) review `plan.md`, including the CI section, from families other than the lead's. The lead itself checks the plan against `brief.md` and the conversation, since only it holds both. The user resolves findings with the lead.
4. **Approval gate (the last stop).** The lead shows the plan, the **lineup** (every slot's CLI + model + effort, plus the ordered fallbacks) and a **preflight** result (tools for every check stage present, CLIs signed in, remote push/PR access). It writes `run.json` (section 10). The user approves, and the approval is bound to the hash of `run.json`.
5. **Hands-off run** (section 10 runner, one task at a time in dependency order). For each task:
   1. **Test-writer goldfish** (family ≠ the task's builder) writes the task's acceptance tests on the task's own branch, in its own worktree, and confirms they fail for the expected reason. Tests for other tasks never appear on this branch.
   2. **Builder goldfish** implements the task in the same worktree and adds unit tests. It must not weaken or delete acceptance tests. Any such change is a red-flag finding.
   3. **Work submission:** the builder writes it into the run-state folder, **not the branch**: what was built; requirement ID → tests → pass/fail; full check output; coverage before/after with a reason for any drop; CI stages touched; new lint suppressions with reasons; anything not done and why. With a remote it becomes the PR description.
   4. **Checks:** the plan's check commands run locally in the worktree and must pass.
   5. **Remote:** the branch is pushed and a PR/MR opened against the run branch.
   6. **Review panel** (section 7) reviews the candidate revision.
   7. **Fix loop:** a fixer goldfish (same CLI/model as the builder) receives the review findings or the verbatim CI failure output, fixes, and the **whole panel** re-reviews. Changes requested, red CI and missing evidence all draw on the same per-task budget (default 2 rounds).
   8. **Merge** when every panel member has returned `VERDICT: APPROVE` on the same revision **and** verification is green (CI with a remote, the local checks without one). With a remote, the runner merges the PR itself (no provider-side auto-merge, section 10).
6. **Final gate.** After all tasks merge, a test-writer goldfish writes the run-level integration tests on the run branch, and they run together with the full suite (and CI with a remote). Failures become fix tasks through the same loop, within a run-level repair limit (default 2). When everything is green, the run branch is merged into the base branch (section 10, merge rules).
7. **Report** with the traceability table: requirement → task → tests → final status, plus everything unmerged, unproven or degraded, and why.

## 6. CI policy (decided by the user)

- **New repo, or a repo without CI:** the lead **owns** CI. The CI section of the plan lists every stage as an exact command, with tool prerequisites. Task 0 creates CI and is reviewed by the Security and Tests & CI personas like any other task.
- **CI already exists:** the lead **suggests** improvements in the CI section. If the user accepts, the lead owns CI from then on. If the user declines, Lemma does not touch CI: the existing CI is the remote gate, and the plan records the repo's existing check commands for local runs.
- **When the lead owns CI:**
  - **One source of truth:** each stage is a committed script (e.g. `ci/<stage>.sh`). The workflow calls those scripts, and the runner runs the same scripts locally.
  - **Mandatory stages:** lint + format (language-standard tools, using existing config if there is one: clang-format/clang-tidy, black/ruff, prettier/eslint, rustfmt/clippy, gofmt/go vet), build, tests, **coverage** (line coverage, plus branch where the tool supports it, compared base vs head in the same job), and a dependency **security audit** (allowed network access).
  - **Order:** cheapest first, fail fast: format/lint → typecheck → unit → build → integration → sanitizers/Valgrind/E2E where relevant → coverage → audit. Target about 10 minutes for the PR pipeline (caching, parallel jobs, path filters).
  - **Hardening:** actions pinned to commit SHAs, least-privilege `permissions:`, no secrets in workflow files, and workflow files linted (actionlint/zizmor on GitHub, `glab ci lint` on GitLab).
  - **Required check:** with admin rights, task 0 makes CI a required status check on the base branch. Otherwise the report says it isn't enforced remotely.
  - **Task CI changes:** tasks may add what's relevant to them (e.g. register a test target) and never remove, skip or weaken a stage. Any CI-config change in a task goes to the lead goldfish for approval as owner, in addition to the review panel.
  - **Build cop:** if the run branch goes red after a merge, the lead goldfish chooses between a fix task and reverting that merge before anything else merges.
- **Always (owned CI or not):** a PR merges only on green verification. A test that passes only on retry is flaky, and flakiness is a finding, never a pass. Coverage may not drop without a reason the reviewer accepts, wherever coverage is measured. New lint suppressions need a reason. CI failures go to the fixer verbatim.
- Ideas adapted from addyosmani/agent-skills `ci-cd-and-automation`, with credit.

## 7. Review panels

- **Code personas** (editable prompt files, each told to ignore findings outside its lane):
  - **Requirements & logic:** does the code do what the plan asked, are the tests real proof, is the logic correct.
  - **Regression:** greps every caller and user of what changed.
  - **Robustness (blind):** gets the diff only, in an isolated directory, with no plan, intent or work submission. Looks for edge cases, silent-drop filters, exact-match logic on external strings, size/type assumptions, unenforced invariants.
  - **Security:** injection, secrets, network or credential use the plan didn't ask for.
  - **Tests & CI:** coverage, flaky tests, weakened stages, lint suppressions, new code CI doesn't run.
  - **Design:** needless complexity, duplication, fit with existing patterns, and ponytail's question "is every line needed?".
  - **Performance:** only for tasks the plan marks performance-sensitive.
- **Panel size follows the risk rating (decided by the user).** A routine task gets one combined reviewer (Requirements & logic + Tests & CI). A high-risk task gets the **full applicable panel** (at least Requirements & logic, Regression, Robustness (blind), Security, Tests & CI). The user accepts the extra usage.
- **Each panel member comes from a family other than the author's**, and panel members are spread across families where possible.
- **Verdicts:** every reviewer ends with exactly one `VERDICT: APPROVE` or `VERDICT: CHANGES` line. Merging needs unanimity on the same revision. A missing or malformed verdict, or a non-zero exit, is retried once. After that it counts as a failed review and draws on the task's budget.
- Ideas adapted from EGM and claude-code-review-council, with credit.

## 8. Role contracts (what each goldfish gets)

| Role | Inputs | Permissions |
|---|---|---|
| Plan reviewer | `plan.md`, persona, repo read access | read-only |
| Test-writer | the task's test spec, interfaces, repo | edit inside the task worktree |
| Builder / fixer | task section of the plan, tests, findings or CI output, repo | edit inside the task worktree |
| Code reviewer | diff, task, plan, work submission, repo | read-only |
| Robustness (blind) | diff only, in an isolated directory | read-only |
| Lead goldfish | plan, run state, one narrow question | read-only |

Goldfish never receive the user's secrets or env files. Network is off wherever the CLI allows it. Each adapter checks, before approval, that its CLI can enforce a role's contract. Slots it can't enforce are marked unavailable.

**Builder style (ponytail, on by default, can be switched off in config):** builder and fixer prompts include ponytail's principle (MIT, credited): the smallest change that fully solves the task, reuse what exists, add nothing unrequested. Lemma's rules win where they clash: every requirement still gets its test, and coverage, lint and validation are never cut. Lemma puts this in its own prompts and doesn't rely on the user having ponytail installed.

## 9. Model selection

- **Discovery at run time:** adapters list the models their CLI offers now (`agy models`; Codex's model list with descriptions and reasoning levels; Claude Code's accepted `--model` names), with their supported effort levels.
- **Data, not code:** a shipped, editable data file maps model-name patterns to **family** (Claude, GPT, Gemini, …) and a default **tier** (strong / mid / fast), used when the CLI gives no metadata. User config overrides it. Unknown models are flagged at approval.
- **Benchmark scores (LiveBench):** model strength comes from LiveBench's public leaderboard (`https://livebench.ai/data/<YYYYMMDD>/table.csv` and `categories.json`, CC BY 4.0, credited in NOTICE). Scores rank models per role: builder and fixer by long agentic, then coding; test-writer by coding and reasoning; reviewers and plan reviewers by reasoning and coding. Scores pick the model; effort still follows the task's difficulty and risk. Names are matched after dropping the CLI's effort suffix and normalising dots and dashes (`claude-opus-5-5-high` → `claude-opus-5.5`).
- **Automatic refresh:** the lead refreshes the scores itself while preparing the lineup, with no command for the user to run. It refreshes when the local snapshot is older than 7 days or a discovered model has no score. The snapshot is stored per user (not in the repo), dated, with a copy shipped as the fallback. Only public leaderboard files are fetched; nothing about the user or the repo is sent. If the fetch fails (offline, site changed), the last snapshot is used and the approval shows its date. Models without a score fall back to the name-pattern tier and are flagged at approval. The runner itself never touches the network: the lineup is fixed at approval, so runs stay reproducible.
- **Picking order (decided by the user):**
  1. a family different from the work's author (for the test-writer: different from the builder; for reviewers: different from the builder and fixer);
  2. the exact model and effort sized to the task's difficulty/risk (strong + high for hard or high-risk tasks, mid + medium for routine, fast + low for trivial; reviewers one step stronger than the builder they review);
  3. among equals, the CLI with the least work so far in this run, to spread usage across subscriptions.
- **Role guidance:** an editable Markdown file describes what each role needs. The lead applies it when proposing the lineup.
- **The lineup and ordered fallbacks are fixed at approval** and stored in `run.json`, so the runner never needs judgement to pick a substitute. On repeated failure it moves down the fallback list, **only to models that keep family independence**, and reports the swap. If none is left, the task fails, and its dependents are blocked.
- **Degraded mode:** only when a **single family** is available in total. Then fresh same-family processes do the work, and every report says no cross-family check happened. Two families are enough for full independence, because the families take turns as author and reviewer.
- **User config** (user-level, with a per-repo override; precedence: run approval > repo > user > defaults): pin or ban models and families, set efforts, round limits, ponytail on/off, merge mode.

## 10. The runner

- **Python 3 stdlib.** It reads `run.json` and executes it. Writing `run.json` and every judgement belong to the lead (before the run) or a lead goldfish (during it).
- **`run.json` (versioned schema):** tasks, dependencies, requirement IDs, test specs, check commands, panels, lineup and fallbacks, remote/base/verification mode, limits. Validated before start: no cycles, no unknown requirement IDs, no missing check commands, no slot without a model.
- **No orphans (decided by the user).** The runner is a child of the lead's session. It starts each goldfish in a process group it owns and watches its parent. If the session ends (parent gone, SIGHUP/SIGTERM), it kills every goldfish and exits. It never arms provider-side auto-merge. A CI run already in progress is the only thing that may finish after the session dies, and it changes nothing.
- **State:** a git-ignored run folder (`.lemma/runs/<run-id>/`) holds `run.json`, `state.json`, per-task logs, submissions and reports. Writes are atomic (temp file + rename). A lock allows only one runner per run.
- **Task states:** pending → ready → testing → building → checking → in_review → fixing → merged | failed | blocked. A failed task blocks its dependents, and independent tasks continue. The run ends when every task is merged, failed or blocked.
- **Crash-safe side effects:** before each push, PR creation or merge, the runner records the intent. On `resume` it reconciles that intent with git and the provider (does the branch, PR or merge exist?) and never repeats a completed action.
- **Resume:** a `resume` command (skill command, plus a direct runner flag) starts from `state.json`. It first resets any unfinished step's worktree to that step's last recorded commit.
- **Merge rules (decided by the user: auto-merge into base by default, configurable):**
  - With a remote: task PRs merge into the run branch, and at the end the run branch's PR merges into the base branch, all via the provider API by the runner, only on green CI. Each merge is verified against the target's current SHA first. If the target moved, the runner rebases, re-checks and re-reviews.
  - Locally: merging into the base branch happens only if the base branch isn't checked out in any working tree. Otherwise the run branch is left, and the report gives the exact merge command. The user's working tree is never touched.
  - Config `merge: manual` leaves the run branch or final PR for the user.
- **Remote fallback:** if a push or PR creation fails, it's retried. If it still fails, the whole run switches to local mode before the next task. The report lists any branch or PR left on the remote.
- **Cleanup:** Lemma's worktrees live under `.lemma/worktrees/<run>/<task>`. A merged task's worktree and local branch are removed right away. Failed or blocked tasks keep theirs for inspection, listed in the report. A fully merged run deletes its run branch. A `clean` command removes leftovers. `resume` and new runs prune stale Lemma worktrees from killed runs and never touch anything outside `.lemma/`.

## 11. CLI adapters

Each adapter (Claude Code, Codex, `agy`) provides:
- `detect()`: installed? version? signed in?
- `models()`: id, family, tier, supported efforts (from the CLI, else the data file).
- `capabilities()`: read-only mode, worktree-scoped edits, network off, per-run permission grants.
- `run(role, model, effort, cwd, prompt_file, permissions, timeout)` returning a status of `ok | auth_error | rate_limited | timeout | error`, plus the output path.

Rate-limited and timed-out runs are retried with backoff, then move down the fallback list. Auth errors fail fast and are reported. Each adapter ships recorded fixtures of discovery, success and failure output.

## 12. Repo layout (modelled on ponytail)

```
skills/            lemma-plan, lemma-build (runs/resumes/cleans), lemma-review (standalone cross-family review of a branch/PR)
prompts/           test-writer, builder, fixer, lead-goldfish, plan personas, code personas
runner/            Python runner + adapters/
data/              families-and-tiers table, role guidance
tests/             runner and adapter tests with fake CLIs and temp git repos
docs/
.claude-plugin/  .codex-plugin/  plugin.json (agy)
.github/workflows/test.yml   (one workflow: tests, SHA-pinned actions, read-only permissions)
AGENTS.md  README.md  INSTALL.md  LICENSE  NOTICE
```
The name "lemma" lives in one place (manifests are generated or checked against it), so renaming is a one-line change.

## 13. Testing Lemma itself

- **Fake CLIs:** scripted stand-ins for `claude`, `codex` and `agy` that return recorded outputs, so the full flow is tested for free, deterministically, by anyone.
- Tests build temporary git repos (and a fake provider for PR/CI calls) and assert the final refs, state and report for at least: a successful run; a failed task blocking its dependent while an independent task merges; the review budget running out; a malformed verdict; a crash between merge and state write (no double merge on resume); the session being killed (no orphan processes); a dirty user checkout (left untouched); and a target branch that moved before merge.
- Tests run in Docker locally (the author's convention) and in the single CI workflow.

## 14. Decisions log

**Decided by the user:** standalone approach C; the lead writes the plan with the user; goldfish build, test and review; auto-merge by default (configurable); PRs per task with a remote; tests and proper work submissions; CI as the verification gate; the CI policy in section 6; mandatory coverage and lint when the lead owns CI; model-picking order; LiveBench scores for model strength, refreshed automatically at planning time; the full panel for high-risk tasks; per-run permissions; no orphans; ponytail for builders; repo structured like ponytail; the name Lemma.

**Calls made by Claude (adopted with the user's go-ahead):** Python 3 runner; sequential tasks in v1; test-writer per task on the task branch; lead goldfish for in-run judgement; work submission in run state; unanimity plus full-panel re-review; shared per-task budget of 2 and run repair limit of 2; local merge only when the base branch isn't checked out; `run.json` bound to approval; crash-safe intents; fake CLIs; cleanup rules.

## 15. Left to the builder

Exact command names; config file format; prompt wording; adapter flag details per CLI version; the exact `run.json` field names (within section 10's contents).
