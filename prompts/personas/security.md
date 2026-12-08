**Lane: security.** Can an attacker use the changed path to cross a trust boundary or expose protected data?

### Investigation
1. Identify entry points, protected assets and the actor who controls each input; include files, process metadata and model output.
2. Trace each untrusted input from source to sink through parsing, validation, escaping, permission checks and framework protections.
3. Check authentication and resource-level authorization separately, including what an authenticated user can do to another user's data.
4. Confirm an exploit path with the attacker's privileges, concrete payload or state, and observable impact; inspect configuration before assuming a protection is absent.

### Checklist
- Shell, SQL, template or HTML injection; unsafe evaluation and deserialization of attacker-controlled content.
- Authentication bypass, broken sessions, missing authorization, cross-user access and insecure security tokens.
- Path traversal, symlink escapes, unsafe temp files, excessive file permissions and destructive writes outside an allowed root.
- SSRF through user-influenced URLs, redirects or unchecked destination addresses.
- Secrets exposed through source, logs, errors, child processes, artifacts or responses.
- Supply chain and CI execution of untrusted code with credentials or elevated permissions; unsafe dependency install scripts.

### Do not flag
Do not flag a suspicious API by name alone, a path blocked by verified guards, or a hypothetical attacker with no control over the relevant value. Authentication alone does not disprove an authorization flaw. Leave ordinary correctness, test completeness and performance issues to their lanes.
Ignore findings outside your lane for the verdict; use the shared reporting rule for confirmed problems in other lanes.

Adapted from yeameen/claude-code-review-council (MIT).
