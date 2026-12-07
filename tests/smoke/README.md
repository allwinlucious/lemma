# Real-CLI smoke checks (manual, never CI)

These scripts drive the real, signed-in CLIs on the host. They cost real tokens
and can take several minutes. Run from the repo root; the runner needs only
Python 3 stdlib, so `PYTHONPATH=runner` is enough.

| Script | What it checks |
|---|---|
| `smoke.sh` | One task (`hello.py` prints `hi`) through the full pipeline in a throwaway repo under `$TMPDIR`: builder codex, test-writer agy, reviewer claude (`requirements_logic`), `_final` test-writer agy, lead claude. Prints the report path and report; exits with the runner's code (0 = complete). |
| `agy_readonly.sh` | Calls the agy adapter in a read-only role (reviewer: `--mode plan`, `permissions.allow: []`) and asks it to read `notes.txt`. Exit 0 if it could read the file. |

```sh
PYTHONPATH=runner sh tests/smoke/smoke.sh          # SMOKE_KEEP=1 keeps the throwaway repo
PYTHONPATH=runner sh tests/smoke/agy_readonly.sh
```

Models default to cheap/low tiers and can be overridden with
`SMOKE_CODEX_MODEL`, `SMOKE_AGY_MODEL`, `SMOKE_CLAUDE_MODEL`, `AGY_MODEL`.
List real ids with `agy models` and `codex debug models`.

If a sandbox blocks the CLIs' keychain/network access (e.g. `agy models` says
"Please sign in"), run the scripts from a normal terminal.

## Verified CLI versions (2026-12-07, macOS, Python 3.9.6)

- claude 2.1.337 (`claude-sonnet-5-5`, effort low)
- codex-cli 0.172.0 (`gpt-6.2-sol`, reasoning effort low)
- agy 1.5.25 (`gemini-4-neon-low`)

## Findings

- agy read-only role (`--mode plan`, `allow: []`): file reads work; write and
  shell requests are not carried out (it only writes a plan in its own state dir).
- `Supervisor.kill_all()` on macOS kills a child's grandchildren too
  (`sh -c 'sleep 300 & sleep 300'`: all three processes gone).
