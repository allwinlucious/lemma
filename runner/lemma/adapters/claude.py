from __future__ import annotations

# Verified against claude 2.1.337 (Claude Code): -p, --model, --effort, --output-format,
# --tools, --permission-mode, --allowedTools, --disallowedTools, --settings all exist.
#
# Edit roles: Bash runs in Claude Code's sandbox, set per run through --settings. Keys checked
# against the settings schema compiled into the 2.1.337 binary and the official docs
# (https://code.claude.com/docs/en/sandboxing):
#   sandbox.enabled                    run Bash commands inside the sandbox
#   sandbox.failIfUnavailable          exit at startup instead of running Bash unsandboxed
#   sandbox.allowUnsandboxedCommands   false: the dangerouslyDisableSandbox escape is ignored
#   sandbox.autoAllowBashIfSandboxed   sandboxed Bash needs no prompt (headless run)
#   sandbox.network.allowedDomains     [] : no host is allowed
#   sandbox.network.strictAllowlist    deny hosts outside allowedDomains instead of prompting
# No sandbox.filesystem keys: the default sandbox write scope is the working directory (the
# worktree) plus a per-user temp dir. Edit/Write tools run outside the sandbox, and the host
# smoke (tests/smoke/enforce.sh, 2.1.337) showed acceptEdits + --permission-prompts none
# still let Write create a file outside the worktree. So edit roles also pass --restricted,
# which confines the file tools to the working directory and drops Bash unless --tools
# names it (hence --tools with the full edit set). Read-only roles also pass --restricted,
# with --add-dir for each read_dirs entry (the dir holding the diff, which Lemma writes
# outside the worktree): the smoke showed Read outside the working directories is a prompt,
# denied under prompts none. A blind reviewer gets no --add-dir: it sees only its own cwd.
# Edit roles run with TMPDIR=<worktree>/.lemma-tmp (base.Adapter.run).
#
# Every role (flags checked in `claude --help` 2.1.337 and the binary):
#   --setting-sources ""     load no user/project/local settings files (the parser maps "" to
#                            no sources; --settings and managed policy still apply), so
#                            ~/.claude or <worktree>/.claude cannot widen permissions, add
#                            hooks or allowWrite paths. Auth (OAuth/keychain) is not a settings
#                            source; only an apiKeyHelper/env set in user settings is dropped.
#   --strict-mcp-config      no MCP servers (none given via --mcp-config)
#   --permission-prompts none  anything that would prompt is denied
import json
from pathlib import Path

from lemma.adapters.base import ROLE_READ_ONLY, Adapter

NO_WEB = ["WebFetch", "WebSearch"]
READ_TOOLS = "Read,Grep,Glob"
EDIT_TOOLS = READ_TOOLS + ",Edit,Write,Bash"
EDIT_DENY = ["Bash(git push:*)", "Bash(git remote:*)"] + NO_WEB
SANDBOX = {"sandbox": {
    "enabled": True,
    "failIfUnavailable": True,
    "allowUnsandboxedCommands": False,
    "autoAllowBashIfSandboxed": True,
    "network": {"allowedDomains": [], "strictAllowlist": True},
}}

MODELS_PATH = Path(__file__).resolve().parents[3] / "data" / "cli_models.json"


class ClaudeAdapter(Adapter):
    cli = "claude"

    def capabilities(self):
        return {"read_only": True, "worktree_edits": True,
                "network_off": True, "per_run_grants": True}

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s, read_dirs=()):
        a = ["claude", "-p", "--model", slot["model"], "--effort", slot["effort"],
             "--output-format", "text", "--setting-sources", "", "--strict-mcp-config",
             "--permission-prompts", "none"]
        if role in ROLE_READ_ONLY:
            # --restricted: Read/Grep/Glob see only cwd plus the --add-dir directories
            # (read without a prompt); a blind reviewer gets no extra directory.
            a += ["--restricted", "--tools", READ_TOOLS, "--disallowedTools", ",".join(NO_WEB)]
            if role != "blind_reviewer":
                for d in read_dirs:
                    a += ["--add-dir", str(d)]
        else:
            a += ["--restricted", "--tools", EDIT_TOOLS,
                  "--settings", json.dumps(SANDBOX),
                  "--permission-mode", "acceptEdits",
                  "--allowedTools", EDIT_TOOLS,
                  "--disallowedTools", ",".join(EDIT_DENY)]
        return a, prompt

    def signed_in(self, sup):
        r = self.probe(sup, ["claude", "auth", "status"])
        try:
            return json.loads(r.stdout).get("loggedIn") is True
        except ValueError:
            return False

    def models(self, sup):
        cfg = json.loads(MODELS_PATH.read_text(encoding="utf-8"))["claude"]
        return [self.make_model(a, a, list(cfg["efforts"])) for a in cfg["aliases"]]
