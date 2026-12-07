"""Checks shown at the approval gate before a run starts. Empty list = ready."""
from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from lemma.adapters import get_adapter
from lemma.discovery import discover
from lemma.config import load_config
from lemma.envpolicy import goldfish_env
from lemma.families import classify, load_families
from lemma.scores import normalize

DEGRADED_WARNING = "warning: degraded (one family does all writing: tests and code)"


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


_BUILTINS = {"cd", "export", "source", ".", "test", "[", "exit", "true", "false",
             "set", "unset", "eval", "exec", ":", "command"}
# shell keywords: these lead into a command (dropped, the next word is checked) ...
_LEADING = {"if", "then", "else", "elif", "while", "until", "do", "!", "time", "{", "(",
            "fi", "done", "esac", "}", ")"}
# ... and these start a segment whose words are names or patterns, not commands
_SKIP = {"for", "case", "in", "function", "select"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_OPS = {"&&", "||", ";", "|", "&", ";;", "|&"}


def _missing_word(cmd: str, repo: Path, path: Optional[str]) -> Optional[str]:
    """First command word (per shell segment) not found on PATH or in the repo."""
    try:
        lex = shlex.shlex(cmd, posix=True, punctuation_chars=True)
        lex.whitespace_split = True
        toks = list(lex)
    except ValueError:
        return cmd
    segs, cur = [], []
    for t in toks:
        if t in _OPS:
            segs.append(cur)
            cur = []
        else:
            cur.append(t)
    segs.append(cur)
    for seg in segs:
        words = list(seg)
        while words and (_ASSIGN.match(words[0]) or words[0] in _LEADING):
            words.pop(0)
        if not words or words[0] in _BUILTINS or words[0] in _SKIP:
            continue
        if words[0].startswith(("$", "`")):  # $VAR / $(...) / `...`: known only at run time
            continue
        first = words[0]
        if not (shutil.which(first, path=path) or (repo / first).is_file()):
            return first
    return None


def _edit_families(discovered: dict, repo: Path) -> set:
    """Families with a discovered, non-banned model whose CLI can enforce both edit roles
    (the lineup's own test for degraded)."""
    cfg, _ = load_config(repo)
    banned_models = set(cfg.get("ban_models") or [])
    banned_fams = set(cfg.get("ban_families") or [])
    fams = set()
    for cli, (_, models) in discovered.items():
        ad = get_adapter(cli)
        if not (ad.can_enforce("builder") and ad.can_enforce("test_writer")):
            continue
        for m in models:
            if m.family and m.family not in banned_fams \
                    and m.id not in banned_models and m.base not in banned_models:
                fams.add(m.family)
    return fams


def preflight(manifest: dict, sup, discovered: Optional[dict] = None) -> List[str]:
    problems: List[str] = []
    slots = list(_slots(manifest))
    if discovered is None:
        discovered = discover(sup, sorted({s["cli"] for _, _, s in slots}))
    table = load_families()
    for where, role, s in slots:
        label = "%s, %s (%s/%s)" % (where, role, s["cli"], s["model"])
        if s["cli"] not in discovered:
            problems.append("%s: %s is not installed or not signed in" % (label, s["cli"]))
            continue
        if not _offered(s["model"], discovered[s["cli"]][1]):
            problems.append("%s: model %s is not offered by %s" % (label, s["model"], s["cli"]))
        if not get_adapter(s["cli"]).can_enforce(role):
            problems.append("%s: %s cannot enforce the %s role" % (label, s["cli"], role))
        fam = classify(s["model"], table)
        if fam is None:
            problems.append("%s: model %s is not in data/families.json, so its family "
                            "cannot be checked" % (label, s["model"]))
        elif fam[0] != s["family"]:
            problems.append("%s: slot says family %s but model %s is %s"
                            % (label, s["family"], s["model"], fam[0]))

    repo = Path(manifest["repo"])
    clis = sorted({s["cli"] for _, _, s in slots}) or ["claude"]
    path = goldfish_env(clis[0]).get("PATH")
    for c in manifest.get("checks", []):
        bad = _missing_word(c["cmd"], repo, path)
        if bad is not None:
            problems.append("check %s: command %r not found on PATH or in the repo"
                            % (c["name"], bad))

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
        editors = _edit_families(discovered, repo)
        if len(editors) >= 2:
            problems.append("run is marked degraded but models of %s can all write tests "
                            "and code: re-run the lineup" % ", ".join(sorted(editors)))
        else:
            problems.append(DEGRADED_WARNING)
    return problems
