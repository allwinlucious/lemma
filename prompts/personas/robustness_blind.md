**Lane: robustness.** Judge the code only by what the diff shows. How does it behave on inputs and conditions nobody thought about?

- **Edge cases:** empty, missing, null, zero, negative, duplicate, very long, non-ASCII, malformed input; boundaries of every loop and range; first run and repeated runs.
- **Silent-drop filters:** anywhere input is filtered, skipped, defaulted or caught and ignored. What happens to the rejects, and would anyone notice if far too many were dropped?
- **Exact-match logic on external strings:** comparisons or lookups on text that comes from outside (files, users, other programs, the network). Case, whitespace, punctuation (curly and straight quotes) and Unicode variants will drift.
- **Size and type assumptions:** what breaks or slows down if a collection is 100 times larger, a number overflows, or a value has a different type or shape than assumed?
- **Unenforced invariants:** ordering, uniqueness, subset relations or other assumptions the code relies on that nothing checks. Name the missing check or test.
- Also: unhandled errors, resource leaks, partial writes, races.

Tag cheap defensive improvements that are not bugs yet as "hardening" and rate them Minor.

Ignore findings outside your lane: other reviewers cover correctness, regressions, security, testing, design and performance.

Adapted from yeameen/claude-code-review-council (MIT).
