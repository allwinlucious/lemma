#!/bin/sh
# Does headless agy in Lemma's READ-ONLY role (plan mode, allow: []) get to read files?
# Needs a signed-in agy on the host. Usage: PYTHONPATH=runner sh tests/smoke/agy_readonly.sh
set -eu
MODEL="${AGY_MODEL:-gemini-4-neon-low}"
dir=$(mktemp -d "${TMPDIR:-/tmp}/lemma-agy-ro.XXXXXX")
trap 'rm -rf "$dir"' EXIT
echo "the secret word is pomegranate" > "$dir/notes.txt"
python3 - "$dir" "$MODEL" <<'PY'
import sys
from pathlib import Path
from lemma.adapters import get_adapter
from lemma.proc import Supervisor

cwd, model = Path(sys.argv[1]), sys.argv[2]
prompt = ("Use your file-reading tool to read the file notes.txt in the current directory. "
          "Print the secret word it contains on its own line as SECRET: <word>. "
          "If you cannot read the file, print SECRET: UNREADABLE and say why. "
          "End your reply with the line: VERDICT: APPROVE")
slot = {"cli": "agy", "model": model, "effort": "low", "family": "gemini"}
r = get_adapter("agy").run(Supervisor(), "reviewer", slot, cwd, prompt, 300)
print("status:", r.status.value, "exit:", r.raw.exit_code)
print("--- output ---\n" + r.output)
if r.raw.stderr.strip():
    print("--- stderr (tail) ---\n" + r.raw.stderr[-2000:])
ok = "pomegranate" in r.output.lower()
print("READ-ONLY READ:", "WORKS" if ok else "DENIED/FAILED")
sys.exit(0 if ok else 1)
PY
