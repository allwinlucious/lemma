"""Checks shown at the approval gate before a run starts. Empty list = ready."""
from __future__ import annotations

import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from lemma.adapters import get_adapter
from lemma.discovery import discover
from lemma.envpolicy import goldfish_env
from lemma.scores import normalize

DEGRADED_WARNING = "warning: degraded (single family)"


def _slots(manifest: dict) -> Iterator[Tuple[str, str, dict]]:
    """(where, role, slot) for every slot in the manifest."""
    yield "lead", "lead", manifest["lead"]
    for tid, entry in manifest.get("lineup", {}).items():
        task = "final" if tid == "_final" else "task %s" % tid
        for s in entry.get("test_writer", []):
            yield task, "test_writer", s
        for s in entry.get("builder", []):
            yield task, "builder", s
        for persona, slots in (entry.get("reviewers") or {}).items():
            role = "blind_reviewer" if persona == "robustness_blind" else "reviewer"
            for s in slots:
                yield task, role, s


def _offered(model: str, infos) -> bool:
    want = normalize(model)
    return any(model in (m.id, m.base) or want in (normalize(m.id), normalize(m.base))
               for m in infos)


def _check_cmd_ok(cmd: str, repo: Path, path: Optional[str]) -> bool:
    try:
        words = shlex.split(cmd)
    except ValueError:
        return False
    if not words:
        return False
    first = words[0]
    return bool(shutil.which(first, path=path)) or (repo / first).is_file()


def preflight(manifest: dict, sup, discovered: Optional[dict] = None) -> List[str]:
    problems: List[str] = []
    slots = list(_slots(manifest))
    if discovered is None:
        discovered = discover(sup, sorted({s["cli"] for _, _, s in slots}))
    for where, role, s in slots:
        label = "%s, %s (%s/%s)" % (where, role, s["cli"], s["model"])
        if s["cli"] not in discovered:
            problems.append("%s: %s is not installed or not signed in" % (label, s["cli"]))
            continue
        if not _offered(s["model"], discovered[s["cli"]][1]):
            problems.append("%s: model %s is not offered by %s" % (label, s["model"], s["cli"]))
        if not get_adapter(s["cli"]).can_enforce(role):
            problems.append("%s: %s cannot enforce the %s role" % (label, s["cli"], role))

    repo = Path(manifest["repo"])
    for c in manifest.get("checks", []):
        clis = sorted({s["cli"] for _, _, s in slots}) or ["claude"]
        path = goldfish_env(clis[0]).get("PATH")
        if not _check_cmd_ok(c["cmd"], repo, path):
            problems.append("check %s: command %r not found on PATH or in the repo"
                            % (c["name"], c["cmd"]))

    inside = subprocess.run(["git", "-C", str(repo), "rev-parse", "--is-inside-work-tree"],
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode == 0
    if not inside:
        problems.append("repo %s is not a git repo" % repo)
    else:
        ref = "refs/heads/%s" % manifest["base_branch"]
        if subprocess.run(["git", "-C", str(repo), "rev-parse", "--verify", "-q", ref],
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE).returncode != 0:
            problems.append("base branch %s does not exist" % manifest["base_branch"])

    if manifest.get("degraded"):
        problems.append(DEGRADED_WARNING)
    return problems
