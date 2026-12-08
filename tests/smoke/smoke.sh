#!/bin/sh
# Real-CLI smoke run: one tiny task through real signed-in claude, codex and agy.
# Manual only (never CI). Usage, from the repo root:
#   PYTHONPATH=runner sh tests/smoke/smoke.sh
# Override models with SMOKE_CODEX_MODEL / SMOKE_AGY_MODEL / SMOKE_CLAUDE_MODEL.
# Set SMOKE_KEEP=1 to keep the throwaway repo for inspection.
set -eu

CODEX_MODEL="${SMOKE_CODEX_MODEL:-gpt-6.2-sol}"
AGY_MODEL="${SMOKE_AGY_MODEL:-gemini-4-neon-low}"
CLAUDE_MODEL="${SMOKE_CLAUDE_MODEL:-claude-sonnet-5-5}"

for c in claude codex agy git python3; do
  command -v "$c" >/dev/null || { echo "smoke: $c not on PATH" >&2; exit 2; }
done

dir=$(mktemp -d "${TMPDIR:-/tmp}/lemma-smoke.XXXXXX")
repo="$dir/repo"
[ "${SMOKE_KEEP:-0}" = 1 ] || trap 'rm -rf "$dir"' EXIT

mkdir "$repo"
git -C "$repo" init -q -b main
git -C "$repo" config user.name "Lemma Smoke"
git -C "$repo" config user.email "smoke@example.invalid"
echo "# smoke" > "$repo/README.md"
git -C "$repo" add -A
git -C "$repo" commit -q -m init

run_id="smoke-$(date +%Y%m%d%H%M%S)"
mkdir -p "$repo/.lemma/runs/$run_id"
manifest="$repo/.lemma/runs/$run_id/run.json"
python3 - "$manifest" "$repo" "$run_id" "$CODEX_MODEL" "$AGY_MODEL" "$CLAUDE_MODEL" <<'PY'
import hashlib, json, sys
from pathlib import Path
path, repo, run_id, codex, agy, claude = sys.argv[1:]

def slot(cli, model, family):
    return {"cli": cli, "model": model, "effort": "low", "family": family}

shell_tests = 'set -e; for f in tests/test_*.sh; do [ -e "$f" ] || continue; sh "$f"; done'
m = {
    "schema": 1, "run_id": run_id, "repo": repo, "base_branch": "main",
    "mode": "local", "merge": "auto",
    "limits": {"task_rounds": 2, "verdict_retries": 1,
               "goldfish_timeout_s": 900},
    "lead": slot("claude", claude, "claude"),
    "ponytail": True,
    "requirements": [{"id": "R1", "text": "Running `python3 hello.py` prints `hi`."}],
    "checks": [{"name": "hello", "cmd": "python3 hello.py | grep -q hi"},
               {"name": "shell-tests", "cmd": shell_tests}],
    "integration_test_spec": ("Add tests/test_integration.sh: a POSIX sh script that runs "
                              "`python3 hello.py` from the repo root and exits non-zero unless "
                              "the output is exactly `hi`."),
    "tasks": [{
        "id": "T1", "title": "hello script", "depends_on": [], "requirements": ["R1"],
        "risk": "routine",
        "brief": "Add hello.py at the repo root that prints `hi` (stdlib only, no other changes).",
        "test_spec": ("Add tests/test_hello.sh: a POSIX sh script that runs `python3 hello.py` "
                      "from the repo root and exits non-zero unless the output contains `hi`."),
        "panel": ["requirements_logic"],
    }],
    "lineup": {
        "T1": {
            "builder": [slot("codex", codex, "gpt")],
            # agy cannot enforce edit roles (worktree_edits False, see README): it reviews
            "test_writer": [slot("claude", claude, "claude")],
            "reviewers": {"requirements_logic": [slot("agy", agy, "gemini")]},
        },
        "_final": {"test_writer": [slot("codex", codex, "gpt")]},
    },
}
raw = json.dumps(m, indent=2).encode("utf-8")
Path(path).write_bytes(raw)
Path(path).with_name("approved.sha256").write_text(hashlib.sha256(raw).hexdigest() + "\n")
PY

echo "smoke: repo $repo, run $run_id"
set +e
python3 -m lemma run --manifest "$manifest" --parent-pid $$
code=$?
set -e
report="$repo/.lemma/runs/$run_id/report.md"
echo "smoke: lemma exit code $code"
echo "smoke: report $report"
[ -f "$report" ] && cat "$report"
exit $code
