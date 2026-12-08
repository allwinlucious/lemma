from __future__ import annotations

# Verified against codex-cli 0.172.0: exec --skip-git-repo-check --ephemeral -C -m -c -s -o.
# Edit roles: -s workspace-write (writes only in cwd) and network off through
# -c sandbox_workspace_write.network_access=false (config key [sandbox_workspace_write]
# network_access, found in the 0.172.0 binary's config schema; -c takes dotted TOML paths).
# workspace-write also allows $TMPDIR and /tmp by default; the host smoke (enforce.sh) showed
# a builder writing outside its worktree there, so exclude_tmpdir_env_var and
# exclude_slash_tmp (same config table, both in the 0.172.0 binary) are set to true; edit
# roles get TMPDIR=<worktree>/.lemma-tmp instead (base.Adapter.run).
# Every role: --ignore-user-config ("Do not load $CODEX_HOME/config.toml; auth still uses
# CODEX_HOME", codex exec --help), so user MCP servers/hooks/profiles do not load.
import json

from lemma.adapters.base import ROLE_READ_ONLY, Adapter


class CodexAdapter(Adapter):
    cli = "codex"

    def capabilities(self):
        return {"read_only": True, "worktree_edits": True,
                "network_off": True, "per_run_grants": True}

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s, read_dirs=()):
        # read_dirs is not needed: the read-only sandbox reads the whole disk (writes and
        # network are what it blocks), so a blind codex reviewer is blind by prompt only.
        a = ["codex", "exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config",
             "-C", str(cwd),
             "-m", slot["model"], "-c", "model_reasoning_effort=%s" % slot["effort"]]
        if role in ROLE_READ_ONLY:
            a += ["-s", "read-only"]
        else:
            a += ["-s", "workspace-write", "-c", "sandbox_workspace_write.network_access=false",
                  "-c", "sandbox_workspace_write.exclude_tmpdir_env_var=true",
                  "-c", "sandbox_workspace_write.exclude_slash_tmp=true"]
        a += ["-o", str(out_file), "-"]
        return a, prompt

    def read_output(self, raw, out_file):
        try:
            text = out_file.read_text(encoding="utf-8", errors="replace")
        except OSError:
            text = ""
        return text if text.strip() else raw.stdout

    def signed_in(self, sup):
        return self.probe(sup, ["codex", "login", "status"]).exit_code == 0

    def models(self, sup):
        r = self.probe(sup, ["codex", "debug", "models"])
        if r.exit_code != 0:
            return []
        data = json.loads(r.stdout)
        rows = data if isinstance(data, list) else data.get("models", [])
        return [self.make_model(
            row["slug"], row["slug"],
            [lv["effort"] for lv in row.get("supported_reasoning_levels", [])],
            row.get("display_name", ""), row.get("description", "")) for row in rows
                if row.get("visibility") != "hide"]
