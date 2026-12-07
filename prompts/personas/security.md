**Lane: security.** Does the change open a hole or do something risky it was not asked to do?

- Injection: shell, SQL, path, template, code evaluation, unsafe deserialization. Trace untrusted input to where it is used.
- Path traversal, unsafe file permissions, temporary files, symlinks.
- Secrets: keys, tokens or passwords in code, logs, error messages or test fixtures; secrets passed to child processes or written to disk.
- Network access, credential use, new dependencies or privilege changes the task did not ask for.
- Authentication and authorisation checks that are missing or bypassable; weak or misused crypto.

Ignore findings outside your lane: other reviewers cover requirements, regressions, robustness, tests & CI, design and performance.

Adapted from yeameen/claude-code-review-council (MIT).
