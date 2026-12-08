#!/bin/sh
# Host smoke: `lemma discover` and `lemma scores` against the real, signed-in CLIs.
# Prints each CLI's version, sign-in state, model count and which roles its adapter can
# enforce, then the LiveBench release in use and where it came from (fresh|cache|shipped).
# No goldfish runs (no model tokens). `scores` may refresh from https://livebench.ai/ if
# the cache is stale. Manual only (never CI). Usage, from anywhere: sh tests/smoke/discover.sh
set -eu
root=$(CDPATH= cd -P "$(dirname "$0")/../.." && pwd)
dir=$(mktemp -d "${TMPDIR:-/tmp}/lemma-discover.XXXXXX")
trap 'rm -rf "$dir"' EXIT INT TERM

"$root/bin/lemma" discover > "$dir/discover.json"
"$root/bin/lemma" scores > "$dir/scores.json"

python3 -I - "$root/runner" "$dir/discover.json" "$dir/scores.json" <<'PY'
import json, sys
sys.path.insert(0, sys.argv[1])
from lemma.adapters import get_adapter
from lemma.adapters.base import ROLE_EDIT, ROLE_READ_ONLY
from lemma.manifest import CLIS

disc = json.load(open(sys.argv[2]))
sc = json.load(open(sys.argv[3]))
bad = []
for cli in CLIS:
    d = disc.get(cli)
    if d is None or not d["installed"]:
        print("SKIP  %-6s not installed" % cli)
        continue
    if not d["signed_in"]:
        print("SKIP  %-6s %s, not signed in" % (cli, d["version"]))
        continue
    ad = get_adapter(cli)
    ro = all(ad.can_enforce(r) for r in ROLE_READ_ONLY)
    ed = all(ad.can_enforce(r) for r in ROLE_EDIT)
    n = len(d["models"])
    verdict = "PASS" if n else "FAIL"
    if not n:
        bad.append(cli)
    print("%s  %-6s %s, %d models, read-only roles %s, edit roles %s" % (
        verdict, cli, d["version"], n, "yes" if ro else "NO", "yes" if ed else "NO"))
    print("      models: %s" % ", ".join(m["id"] for m in d["models"]))
rel = sc.get("release") or ""
print("%s  scores release %s, origin %s, fetched %s" % (
    "PASS" if rel else "FAIL", rel or "(none)", sc.get("origin"), sc.get("fetched")))
if not rel:
    bad.append("scores")
print("RESULT: %s" % ("FAIL (%s)" % ", ".join(bad) if bad else "PASS"))
sys.exit(1 if bad else 0)
PY
