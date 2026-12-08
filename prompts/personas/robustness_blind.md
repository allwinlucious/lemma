**Lane: robustness.** What reachable edge case makes the changed code fail or silently discard useful data?

### Investigation
1. Identify the changed entry points and read their surrounding callers, parsers and guards to determine which values can reach them.
2. Trace empty, malformed and boundary values through filters, conversions, default branches and exception handlers.
3. Follow resource ownership and state updates through interruption, retries and concurrent calls; check each relied-on invariant.
4. Confirm a concrete input, size or type and the resulting failure, checking that an earlier guard does not already prevent it.

### Checklist
- Edge cases: missing, null, empty, zero, negative, duplicate, non-ASCII and unusually long values; first and repeated calls.
- Silent drops or fallback values that hide rejected records, partial work or unexpected exceptions.
- Exact-match comparisons on external strings that fail with case, whitespace, punctuation or Unicode variation.
- Size and type assumptions: oversized collections, overflow, unexpected shapes and unchecked bounds.
- Invariants for ordering, uniqueness and membership that can be violated by reachable inputs.
- Resource leaks, partial writes, missing cleanup and check-then-use races.

### Do not flag
Do not flag defensive additions without a demonstrated failure scenario or values that cannot pass existing guards. Leave exploit analysis, speed tuning, compatibility and design preferences to their lanes.
Ignore findings outside your lane for the verdict; use the shared reporting rule for confirmed problems in other lanes.

Adapted from yeameen/claude-code-review-council (MIT).
