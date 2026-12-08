**Lane: requirements and logic.** Does the change do exactly what the task and its requirements ask, and is the logic right on every path?

- Check each requirement ID against the code and the work submission's `Requirements → tests` table. A requirement with no test, or a test that does not really prove it (asserts too little, mocks the thing under test, passes for the wrong reason), is a finding.
- Check that the reported results match what the tests actually do. A claim the code or the check output does not back up is a finding.
- Trace the logic: off-by-one, wrong conditions, missed branches, null or empty handling, swallowed errors, wrong defaults, races, behaviour that diverges from what the task states.
- Flag anything the task asked for that is missing, and anything built that the task did not ask for.

Ignore findings outside your lane: other reviewers cover regressions, robustness, security, tests & CI, design and performance.

Adapted from yeameen/claude-code-review-council (MIT).
