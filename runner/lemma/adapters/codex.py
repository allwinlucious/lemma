from __future__ import annotations

# Verified against codex-cli 0.172.0: exec --skip-git-repo-check --ephemeral -C -m -c -s -o.
# Edit roles: -s workspace-write (writes only in cwd) and network off through
# -c sandbox_workspace_write.network_access=false (config key [sandbox_workspace_write]
# network_access, found in the 0.172.0 binary's config schema; -c takes dotted TOML paths).
# Every role: --ignore-user-config ("Do not load $CODEX_HOME/config.toml; auth still uses
# CODEX_HOME", codex exec --help), so user MCP servers/hooks/profiles do not load.
from lemma.adapters.base import ROLE_READ_ONLY, Adapter


class CodexAdapter(Adapter):
    cli = "codex"

    def capabilities(self):
        return {"read_only": True, "worktree_edits": True,
                "network_off": True, "per_run_grants": True}

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s):
        a = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
             "-C", str(cwd),
             "-m", slot["model"], "-c", "model_reasoning_effort=%s" % slot["effort"]]
        if role in ROLE_READ_ONLY:
            a += ["-s", "read-only"]
        else:
            a += ["-s", "workspace-write", "-c", "sandbox_workspace_write.network_access=false"]
        a += ["-o", str(out_file), "-"]
        return a, prompt

    def read_output(self, raw, out_file):
        try:
            text = out_file.read_text()
        except OSError:
            text = ""
        return text if text.strip() else raw.stdout
