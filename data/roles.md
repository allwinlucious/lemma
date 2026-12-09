# What each role needs

The lead reads this when it reviews the proposed lineup before approval. For each slot, check that the chosen CLI, model and effort fit what the role needs, and that the family rules hold.

| Role | Does | Needs from the model | Permissions | Family rule |
|---|---|---|---|---|
| Plan reviewer | Reviews `plan.md` through one plan persona (zoom-out, comprehension, readiness) | Careful reading, judgement about scope and testability | read-only | Not the lead's family |
| Test writer | Writes a task's acceptance tests from its test spec, before the code exists; confirms they fail for the expected reason | Precise use of the exact interfaces in the spec; knows the project's test framework | edit inside the task worktree | Not the builder's family |
| Builder | Implements the task, adds unit tests, writes the work submission | Strongest coding ability available for the task's risk; follows existing patterns; ponytail style unless switched off | edit inside the task worktree | Not the test writer's family |
| Fixer | Fixes review findings or verbatim CI failures, updates the work submission | Same CLI and model as the builder (it continues the builder's work) | edit inside the task worktree | Same as the builder |
| Code reviewer | Reviews the diff in one code persona lane (requirements & logic, regression, security, tests & CI, design, performance) with task, plan and work submission | Strong reasoning and code reading; grep across the repo | read-only | Not any builder/fixer family of the task; spread across families where possible |
| Robustness reviewer (blind) | Reviews the diff alone in an isolated directory, no plan or intent | Adversarial thinking about inputs and edge cases | read-only, no repo | Not any builder/fixer family of the task |
| Integration test writer | Writes the run-level integration tests after all tasks merge | Understanding of the whole plan and end-to-end flows | edit inside the run worktree | Not the lead's family |
| Lead goldfish | Answers one narrow question in a fixed format (CI-config approval, fix or revert a red run branch, write a fix task) | The lead's own CLI and model, for consistent judgement | read-only | Same as the lead |

An eligible pin wins among models that keep the family rules. For an unpinned reviewer slot, a family unused by earlier reviewers in the panel is preferred over a higher score. Otherwise the highest role score wins (LiveBench, or the name-pattern tier when unscored). Break ties by the most quota left for that model (50% if unknown), then the fewest slots assigned to that CLI so far, then CLI name and model ID. Effort scales with the task's risk (trivial → low, routine → medium, high → high, with config overrides). Reviewers run one effort step above the builder where the model offers it.

Panel size follows risk: trivial gets 1 reviewer (requirements & logic); routine 2 (requirements & logic, tests & CI); high 5 (requirements & logic, regression, robustness (blind), security, tests & CI). A task marked performance-sensitive also gets a performance reviewer.

Code, blind and plan reviewers (including fallbacks) exclude the lead's CLI, reserved for the orchestrator; set `"lead_reviews": true` in config to opt in (default false). Lead goldfish are unchanged.

Writers reserve the lead's CLI too: builders (and their fixers), test writers and the final test writer use it only if no other CLI can fill the slot under the family rules. This applies to fallbacks, wins over pins and last-resort ordering, and adds the note `lead CLI used as writer: no other CLI can write`. Set `"lead_writes": true` in user or repo config to restore normal ordering (default false).

Every reviewer and blind-reviewer effort is capped by `limits.max_reviewer_effort` (default `high`, valid values: `low`, `medium`, `high`, `xhigh`, `max`, `ultra`), including the step above the builder and fallbacks. Reviewer pins may request an effort via `model-xhigh`; pins and risk-effort overrides above the cap are lowered with a note. Models with no supported effort at or below the cap are unavailable for review.

A slot whose CLI cannot enforce its role's permissions is unavailable. Read-only roles may read their cwd plus the directory holding the diff; the blind reviewer gets only its own directory with the diff copy. Codex's read-only sandbox can read the whole disk (it blocks writes and network), so a blind codex reviewer is blind by its prompt only. agy goldfish run with the user's own agy configuration (settings, MCP servers, plugins): agy 1.5.25 has no flag to ignore it.

Claude Code edit roles can also write to Claude's own per-user temporary directory through Bash.

Lemma runs Cursor reviewers in Ask mode (read-only). Cursor edit roles (test writer,
builder and fixer) use `--sandbox enabled`, which blocks network access and writes to
the home folder; Lemma never passes `--force`. Known limits: writes under the system temp folders
(even in Ask mode) and reads elsewhere on disk are not blocked, so Cursor stays a last resort.

Goldfish inherit the shared variables in `data/env_allow.json`, including proxy settings without credentials and CA settings, plus their CLI's own entries. Claude Code gets `ANTHROPIC_API_KEY`, `ANTHROPIC_BASE_URL` and `CLAUDE_CONFIG_DIR`. Codex gets `OPENAI_API_KEY`, `OPENAI_BASE_URL` and `CODEX_HOME`. agy gets `GEMINI_API_KEY`, `GOOGLE_API_KEY` and `GOOGLE_CLOUD_PROJECT`. Cursor gets `CURSOR_API_KEY` and `GROK_BUILD_API_KEY`. Lemma filters out other credential and provider variables, including Bedrock and Vertex switches and cloud credential file paths.
