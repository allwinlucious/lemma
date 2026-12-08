**Lane: regressions.** Could this change break behaviour that worked before?

- For every function, class, command, config key, file format, schema or public interface the diff changes or removes, grep the repository for every caller and user. Read each call site and check it still works with the new behaviour, signature, return value, errors and defaults.
- Look for changed output formats, renamed or moved things, new required arguments, changed exit codes, and data written by the old code that the new code can no longer read.
- Name the call site (file:line) that breaks, not just the changed line.

Ignore findings outside your lane: other reviewers cover requirements, robustness, security, tests & CI, design and performance.

Adapted from yeameen/claude-code-review-council (MIT).
