from __future__ import annotations

# Verified against agy 1.5.25: -p, --model, --print-timeout, --mode (plan|accept-edits),
# --settings, --sandbox. (agy also has --dangerously-skip-permissions; never used.)
# Read-only: --mode plan with allow []. Edit: --mode accept-edits --sandbox. agy has no
# network switch, so network_off is False.
import json
import re

from lemma.adapters.base import ROLE_READ_ONLY, Adapter

BIG_PROMPT = 100 * 1024
PROMPT_FILE = ".lemma-prompt.md"
_SUFFIX = re.compile(r"-(low|medium|high|xhigh)$")


class AgyAdapter(Adapter):
    cli = "agy"

    def capabilities(self):
        return {"read_only": True, "worktree_edits": True,
                "network_off": False, "per_run_grants": True}

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s):
        model = slot["model"]
        if _SUFFIX.search(model):
            model = _SUFFIX.sub("-" + slot["effort"], model)
        read_only = role in ROLE_READ_ONLY
        allow = [] if read_only else ["command(*)"]
        if len(prompt.encode("utf-8")) > BIG_PROMPT:
            (cwd / PROMPT_FILE).write_text(prompt)
            prompt = "Read and follow ./%s" % PROMPT_FILE
            if read_only:
                allow.append("read(./%s)" % PROMPT_FILE)
        a = ["agy", "-p", prompt, "--model", model, "--print-timeout", "%ds" % timeout_s,
             "--mode", "plan" if read_only else "accept-edits",
             "--settings", json.dumps({"permissions": {"allow": allow}})]
        if not read_only:
            a.append("--sandbox")
        return a, None

    def cleanup(self, cwd):
        try:
            (cwd / PROMPT_FILE).unlink()
        except OSError:
            pass
