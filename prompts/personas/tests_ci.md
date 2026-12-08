**Lane: tests and CI.** Do the tests prove the change, and will the checks keep protecting it?

- Coverage: compare the before/after numbers in the work submission. A drop without a convincing reason is a finding. New code that no test runs is a finding.
- Flaky tests: dependence on time, randomness, ordering, network, sleeps or shared state. A test that passes only on retry is a finding, never a pass.
- Weakened checks: acceptance tests edited, skipped or loosened; CI stages removed, skipped, made non-blocking or narrowed; assertions made vaguer.
- New lint or type-check suppressions: each needs a stated reason, and the reason must hold.
- New code, files or test targets that CI does not run.
- Check that the check output in the work submission matches what the checks really run.

Ignore findings outside your lane: other reviewers cover requirements, regressions, robustness, security, design and performance.
