from __future__ import annotations

# cursor-agent --help (2026.12.04-3564be9) identifies --mode ask as its read-only mode.
# Edit roles run with --sandbox enabled and never --force/--yolo. Verified on macOS
# (2026-12-08): edits and shell writes outside the workspace and the temp dir are refused
# (including the worktree's .git/config), and network access is blocked.
import re
from pathlib import Path

from lemma.adapters.agy import BIG_PROMPT
from lemma.adapters.base import ROLE_READ_ONLY, Adapter

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_SUFFIX = re.compile(r"-(%s)$" % "|".join(_EFFORTS))


class CursorAdapter(Adapter):
    cli = "cursor"
    binary = "cursor-agent"

    def capabilities(self):
        return {"read_only": True, "worktree_edits": True,
                "network_off": True, "per_run_grants": True}

    @staticmethod
    def model_id(slot):
        model = slot["model"]
        base = _SUFFIX.sub("", model)
        if model != slot.get("bare_model") and (base != model or slot.get("efforts")):
            return "%s-%s" % (base, slot["effort"])
        return model

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s, read_dirs=()):
        argv = [self.binary, "-p", "--output-format", "text", "--model", self.model_id(slot)]
        if role in ROLE_READ_ONLY:
            argv += ["--mode", "ask"]
        else:
            argv += ["--sandbox", "enabled"]
        argv += ["--trust", "--workspace", str(Path(cwd).resolve())]
        if role != "blind_reviewer":
            for directory in read_dirs:
                argv.extend(["--add-dir", str(Path(directory).resolve())])
        # Without a positional prompt, Cursor reads stdin, avoiding the OS argv limit.
        if len(prompt.encode("utf-8")) > BIG_PROMPT:
            return argv, prompt
        argv.extend(["--", prompt])
        return argv, None

    def _list(self, sup):
        return self.probe(sup, [self.binary, "--list-models"])

    def signed_in(self, sup):
        result = self.probe(sup, [self.binary, "status"])
        return result.exit_code == 0 and any(
            line.startswith("✓ Logged in") for line in _ANSI.sub("", result.stdout).splitlines())

    def models(self, sup):
        result = self._list(sup)
        if result.exit_code != 0:
            return []
        groups = {}
        bare_ids = set()
        for line in _ANSI.sub("", result.stdout).splitlines():
            model, separator, display = line.strip().partition(" - ")
            if not separator or not model or model == "auto" or model.endswith("-fast"):
                continue
            suffix = _SUFFIX.search(model)
            if suffix:
                base = model[:suffix.start()]
                effort = suffix.group(1)
                label = r"xhigh|extra\s+high" if effort == "xhigh" else effort
                display = re.sub(r"\s+(?:%s)$" % label, "", display, flags=re.IGNORECASE)
                groups.setdefault(base, (display, set()))[1].add(effort)
            else:
                bare_ids.add(model)
                groups.setdefault(model, (display, set()))
        return [self.make_model(base, base, [effort for effort in _EFFORTS if effort in efforts],
                                display, has_bare=base in bare_ids)
                for base, (display, efforts) in groups.items()]
