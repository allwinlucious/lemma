from __future__ import annotations

# Verified against codex-cli 0.172.0: exec --skip-git-repo-check --ephemeral -C -m -c -s -o.
from lemma.adapters.base import ROLE_READ_ONLY, Adapter


class CodexAdapter(Adapter):
    cli = "codex"

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s):
        sandbox = "read-only" if role in ROLE_READ_ONLY else "workspace-write"
        a = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "-C", str(cwd),
             "-m", slot["model"], "-c", "model_reasoning_effort=%s" % slot["effort"],
             "-s", sandbox, "-o", str(out_file), "-"]
        return a, prompt

    def read_output(self, raw, out_file):
        try:
            text = out_file.read_text()
        except OSError:
            text = ""
        return text if text.strip() else raw.stdout
