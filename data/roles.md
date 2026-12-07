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

Model: the top score for the role among models that keep the family rules (LiveBench, or the name-pattern tier when unscored). Effort scales with the task's risk: trivial → low, routine → medium, high → high (config can override); reviewers run one effort step above the builder where the model offers it.

Panel size follows risk: trivial gets 1 reviewer (requirements & logic); routine 2 (requirements & logic, tests & CI); high 5 (requirements & logic, regression, robustness (blind), security, tests & CI). A task marked performance-sensitive also gets a performance reviewer.

A slot whose CLI cannot enforce its role's permissions is unavailable. Read-only roles may read their cwd plus the directory holding the diff; the blind reviewer gets only its own directory with the diff copy. Codex's read-only sandbox can read the whole disk (it blocks writes and network), so a blind codex reviewer is blind by its prompt only. agy goldfish run with the user's own agy configuration (settings, MCP servers, plugins): agy 1.5.25 has no flag to ignore it.
