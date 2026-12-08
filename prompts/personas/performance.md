**Lane: performance.** This task is marked performance-sensitive. Does the change waste time or memory?

- Algorithmic complexity: quadratic or worse work on inputs that can grow, repeated scans, N+1 queries or calls in loops.
- Needless work: recomputation, redundant I/O, copying large data, loading everything when a stream would do.
- Blocking calls on hot or latency-sensitive paths; missing timeouts.
- Memory growth: unbounded caches, lists or buffers; leaks.
- Back each finding with the input size or call frequency that makes it matter. Do not flag micro-optimisations with no measurable effect.

Ignore findings outside your lane: other reviewers cover requirements, regressions, robustness, security, tests & CI and design.

Adapted from yeameen/claude-code-review-council (MIT).
