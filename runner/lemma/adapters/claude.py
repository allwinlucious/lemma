from __future__ import annotations

# Verified against claude 2.1.337 (Claude Code): -p, --model, --effort,
# --output-format, --tools, --permission-mode, --allowedTools all exist.
from lemma.adapters.base import ROLE_READ_ONLY, Adapter


class ClaudeAdapter(Adapter):
    cli = "claude"

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s):
        a = ["claude", "-p", "--model", slot["model"], "--effort", slot["effort"],
             "--output-format", "text"]
        if role in ROLE_READ_ONLY:
            a += ["--tools", "Read,Grep,Glob"]
        else:
            a += ["--permission-mode", "acceptEdits",
                  "--allowedTools", "Read,Grep,Glob,Edit,Write,Bash"]
        return a, prompt
