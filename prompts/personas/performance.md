**Lane: performance.** Does the changed path spend excessive time or memory at the workload this project actually handles?

### Investigation
1. Locate growing inputs and hot paths from callers, documented limits and deployment settings; state the size and frequency being assessed.
2. Count iterations, queries, allocations and I/O along that path, including work hidden inside helpers and loops.
3. Check resource lifetimes and bounds under repeated calls and concurrent users; inspect cache eviction and queue consumption.
4. Support each finding with an operation count or existing measurement at a concrete load, and explain the latency or memory consequence.

### Checklist
- Complexity that grows quadratically or worse, repeated scans, and N+1 queries or remote calls.
- Needless I/O, redundant computation, repeated serialization and copying large values.
- Unbounded memory in caches, queues, lists or buffers, and retained resources after completion.
- Blocking work on a latency-sensitive path, serialized independent requests and exhausted connection pools.

### Do not flag
Do not flag micro-optimisations without meaningful cost, invent traffic levels, or recommend caching or concurrency without showing the bottleneck. Leave incorrect results, exploitability and structural preferences to their lanes.
Ignore findings outside your lane for the verdict; use the shared reporting rule for confirmed problems in other lanes.

Adapted from yeameen/claude-code-review-council (MIT).
