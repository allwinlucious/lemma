from __future__ import annotations

# Verified against agy 1.5.25: -p, --model, --print-timeout, --mode (plan|accept-edits),
# --settings, --sandbox. (agy also has --dangerously-skip-permissions; never used.)
# Read-only: --mode plan, allow [read_file(<dir>) per read_dirs entry] (rule syntax from the
# 1.5.25 binary: without it headless plan mode auto-denies reading a diff outside cwd by
# absolute path and the run ends with no output); a blind reviewer gets allow []. Edit: --mode accept-edits --sandbox, allow [] and
# toolPermission proceed-in-sandbox (shell commands auto-run inside the terminal sandbox; a
# command(...) allow rule runs the command OUTSIDE the sandbox, so none is given).
# Host smoke (tests/smoke/enforce.sh, 1.5.25): even sandboxed, shell commands could write to
# $TMPDIR and ~/Library/Caches (outside the worktree; /Users/Shared was blocked) and no
# setting was found to narrow that, so worktree_edits is False: agy edit slots are
# unavailable. The edit-role argv below is kept for re-enabling once a later agy can confine
# writes. agy has no network switch, so network_off is False.
# agy 1.5.25 has no flag to ignore the user's own agy configuration (`agy --help`: no
# --setting-sources equivalent; --settings only adds per-session keys), so agy goldfish run with the
# user's settings, MCP servers and plugins. README Safety says so.
import json
import os
import re

from lemma.adapters.base import ROLE_READ_ONLY, Adapter

BIG_PROMPT = 100 * 1024
PROMPT_FILE = ".lemma-prompt.md"
_SUFFIX = re.compile(r"-(low|medium|high|xhigh|max)$")

_ORDER = ["low", "medium", "high", "xhigh", "max"]


class AgyAdapter(Adapter):
    cli = "agy"

    def capabilities(self):
        return {"read_only": True, "worktree_edits": False,
                "network_off": False, "per_run_grants": True}

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s, read_dirs=()):
        # discovery stores bare ids (gemini-4-neon) with the listed effort suffixes in
        # efforts (the lineup slot carries them): append -<effort> when that combination was
        # listed, else run the bare id; an id that already has a suffix gets it swapped.
        model = slot["model"]
        if _SUFFIX.search(model):
            model = _SUFFIX.sub("-" + slot["effort"], model)
        elif slot["effort"] in (slot.get("efforts") or ()):
            model = "%s-%s" % (model, slot["effort"])
        read_only = role in ROLE_READ_ONLY
        # read-only: cwd plus a read_file(<dir>) grant per read_dirs entry (blind: cwd only)
        dirs = [] if role == "blind_reviewer" or not read_only else read_dirs
        # agy matches grants against the real path (macOS: /var is /private/var)
        settings = {"permissions": {"allow": ["read_file(%s)" % os.path.realpath(str(d))
                                              for d in dirs]}}
        if not read_only:
            settings["toolPermission"] = "proceed-in-sandbox"
        if len(prompt.encode("utf-8")) > BIG_PROMPT:
            (cwd / PROMPT_FILE).write_text(prompt)
            prompt = "Read and follow ./%s" % PROMPT_FILE
        a = ["agy", "-p", prompt, "--model", model, "--print-timeout", "%ds" % timeout_s,
             "--mode", "plan" if read_only else "accept-edits",
             "--settings", json.dumps(settings)]
        if not read_only:
            a.append("--sandbox")
        return a, None

    def cleanup(self, cwd):
        try:
            (cwd / PROMPT_FILE).unlink()
        except OSError:
            pass

    def _list(self, sup):
        r = self.probe(sup, ["agy", "models"])
        return r, r.exit_code == 0 and "sign in" not in (r.stdout + r.stderr).lower()

    def signed_in(self, sup):
        self._cached = self._list(sup)  # models() reuses it: one `agy models` per discovery
        return self._cached[1]

    def models(self, sup):
        cached, self._cached = getattr(self, "_cached", None), None
        r, ok = cached or self._list(sup)
        if not ok:
            return []
        groups = {}
        for line in r.stdout.splitlines():
            mid, _, disp = line.partition("\t")
            mid = mid.strip()
            if not mid:
                continue
            m = _SUFFIX.search(mid)
            base = mid[:m.start()] if m else mid
            g = groups.setdefault(base, {"efforts": [], "display": disp.strip()})
            if m:
                g["efforts"].append(m.group(1))
            if not g["display"]:
                g["display"] = disp.strip()
        out = []
        for base, g in groups.items():
            disp = re.sub(r"\s*\([^)]*\)$", "", g["display"]) if g["efforts"] else g["display"]
            efforts = sorted(g["efforts"], key=_ORDER.index)
            out.append(self.make_model(base, base, efforts, disp))
        return out
