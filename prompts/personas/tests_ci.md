**Lane: tests and CI.** Would the checks detect a wrong implementation and reliably stop it from merging?

### Investigation
1. For each requirement, find its test and identify the assertion that would fail if the code were wrong.
2. Use mutation thinking: mentally invert a condition, omit a write or return the wrong value; trace whether the test still passes. Keep the checkout read-only.
3. Follow test discovery and CI commands to verify that those tests actually run and failures block the gate.
4. Compare the submission's commands and coverage before and after with the configured checks; investigate gaps rather than treating a percentage as proof.

### Checklist
- Assertions that only inspect mocks, miss the outcome, or stay green when a required branch breaks.
- Untested risky branches, parsing, writes, security decisions and bug fixes with no regression case.
- Flakes caused by timing, randomness, ordering, network access or shared state.
- Acceptance tests weakened or skipped, CI narrowed or made non-blocking, and new targets omitted from discovery.
- Unexplained coverage drops, unjustified lint suppressions, or claimed checks that ran a different scope.

### Do not flag
Do not flag absent tests for imaginary features, demand coverage solely to raise a number, or report a flaky mechanism without a reachable failure scenario. Leave production bug diagnosis, architectural taste and speed tuning to their lanes.
Ignore findings outside your lane for the verdict; use the shared reporting rule for confirmed problems in other lanes.
