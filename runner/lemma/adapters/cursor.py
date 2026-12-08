from __future__ import annotations

import re

from lemma.adapters.base import Adapter

_ANSI = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")
_EFFORTS = ("low", "medium", "high", "xhigh", "max")
_SUFFIX = re.compile(r"-(%s)$" % "|".join(_EFFORTS))


class CursorAdapter(Adapter):
    cli = "cursor"
    binary = "cursor-agent"

    def capabilities(self):
        return {"read_only": True, "worktree_edits": False,
                "network_off": False, "per_run_grants": True}

    def argv(self, role, slot, cwd, prompt, out_file, timeout_s, read_dirs=()):
        model = slot["model"]
        if model != slot.get("bare_model") and slot.get("efforts", []):
            model = "%s-%s" % (_SUFFIX.sub("", model), slot["effort"])
        argv = [self.binary, "-p", "--output-format", "text", "--model", model,
                "--mode", "ask", "--trust", "--workspace", str(cwd)]
        if role != "blind_reviewer":
            for directory in read_dirs:
                argv.extend(["--add-dir", str(directory)])
        argv.append(prompt)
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
                groups.setdefault(model, (display, set()))
        return [self.make_model(base, base, [effort for effort in _EFFORTS if effort in efforts],
                                display) for base, (display, efforts) in groups.items()]
