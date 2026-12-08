"""Checks shown at the approval gate before a run starts. Empty list = ready."""
from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from collections import deque
from pathlib import Path
from typing import Iterator, List, Optional, Tuple

from lemma import provider
from lemma.adapters import get_adapter
from lemma.adapters.agy import _SUFFIX as _AGY_EFFORT_SUFFIX
from lemma.discovery import discover
from lemma.config import load_config
from lemma.envpolicy import goldfish_env
from lemma.families import classify, load_families
from lemma.proc import Supervisor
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
             "set", "unset", "eval", "exec", ":"}
# shell keywords: these lead into a command (dropped, the next word is checked) ...
_LEADING = {"if", "then", "else", "elif", "while", "until", "do", "!", "{", "(",
            "fi", "done", "esac", "}", ")"}
# ... and these start a segment whose words are names or patterns, not commands
_SKIP = {"for", "in", "function", "select"}
_ASSIGN = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")
_OPS = {"&&", "||", ";", "|", "&", ";;", "|&"}
# Match longer operators first. Adjacent quoted and unquoted fragments form one word.
_SHELL_TOKEN = re.compile(
    r"""(?P<skip>[ \t\r\n]+|\#[^\n]*)|"""
    r""";;|&&|\|\||\|&|<<-?|>>|<>|>&|<&|>\||[();<>|&]|"""
    r"""(?:[^ \t\r\n();<>|&'"`\\]+|\\[\s\S]|'[^']*'|"(?:[^"\\]|\\[\s\S])*"|"""
    r"""`(?:[^`\\]|\\[\s\S])*`)+"""
)


def _shell_words(cmd: str) -> Iterator[str]:
    """Keep quotes in words so literal punctuation and shell operators stay distinct."""
    start = 0
    while start < len(cmd):
        token = _SHELL_TOKEN.match(cmd, start)
        if token is None:
            raise ValueError("unclosed shell quote or escape")
        if token.group("skip") is None:
            yield token.group()
        start = token.end()


def _missing_word(cmd: str, repo: Path, path: Optional[str]) -> Optional[str]:
    """First command word (per shell segment) not found on PATH or in the repo."""
    try:
        words = deque(_shell_words(cmd))
    except ValueError:
        return cmd

    case_depth = 0
    in_pattern = False
    at_command = True
    wrapper = None
    while words:
        word = words.popleft()
        if in_pattern:
            in_pattern = False
            if word == "esac":
                case_depth -= 1
            else:
                while words and word != ")":
                    word = words.popleft()
            continue
        if word.startswith(("<", ">")):
            if words:
                words.popleft()
            continue
        if word in _OPS:
            in_pattern = word == ";;" and case_depth > 0
            at_command = True
            wrapper = None
            continue
        if not at_command:
            continue
        if wrapper and word.startswith("-") and word != "-":
            if word == "--":
                wrapper = None
            elif wrapper == "command" and ("v" in word or "V" in word):
                at_command = False
            continue
        wrapper = None
        if word in ("time", "command"):
            wrapper = word
            continue
        if word == "case":
            if words:
                words.popleft()  # first word of the subject
            depth = 0
            while words:
                word = words.popleft()
                if word == "in" and depth == 0:
                    case_depth += 1
                    in_pattern = True
                    break
                if word == "(":
                    depth += 1
                elif word == ")":
                    depth -= 1
            continue
        if word == "esac" and case_depth:
            case_depth -= 1
            continue
        if _ASSIGN.match(word) or word in _LEADING:
            continue
        at_command = False
        if word in _SKIP or word.startswith(("$", "`")):
            continue
        try:
            word = shlex.split(word)[0]
        except ValueError:
            return cmd
        if word in _BUILTINS or word.startswith(("$", "`")):
            continue
        if not (shutil.which(word, path=path) or (repo / word).is_file()):
            return word
    return None


def _edit_families(discovered: dict, repo: Path, table: List[dict]) -> set:
    """Families with signed-in, non-banned models whose CLI can enforce builder."""
    cfg, _ = load_config(repo)
    banned_models = set(cfg.get("ban_models") or [])
    banned_fams = set(cfg.get("ban_families") or [])
    fams = set()
    for cli, (info, models) in discovered.items():
        if not (info.installed and info.signed_in and get_adapter(cli).can_enforce("builder")):
            continue
        for m in models:
            if m.id in banned_models or m.base in banned_models:
                continue
            classified = classify(m.base, table) if not m.family else None
            family = classified[0] if classified else m.family
            if family and family not in banned_fams:
                fams.add(family)
    return fams


def _check_remote(manifest: dict, repo: Path, sup, problems: List[str]) -> None:
    remote = manifest["remote"]
    name = remote["name"]
    cli = {"github": "gh", "gitlab": "glab"}[remote["provider"]]
    if not shutil.which(cli):
        problems.append("%s is not installed" % cli)
        return

    sup = Supervisor() if sup is None else sup
    try:
        result = provider._run(sup, repo, "git", "remote", "get-url", "--", name)
        if result.exit_code:
            problems.append("git remote %r does not exist" % name)
            return
        host, _ = provider._remote_target(result.stdout.strip())
        host_args = ("--hostname", host) if host else ()
        auth = provider._run(sup, repo, cli, "auth", "status", *host_args)
        if auth.exit_code:
            detail = provider._error(auth, "%s auth status" % cli)
            problems.append("could not verify that %s is signed in for remote %r: %s"
                            % (cli, name, detail))
            return
        access = provider.get(remote["provider"], repo, name, sup).permissions()
    except provider.ProviderError as exc:
        problems.append("%s preflight for remote %r failed: %s" % (cli, name, exc))
        return

    if not access["push"]:
        problems.append("remote %r requires push permission" % name)
    if manifest.get("ci", {}).get("owned") and not access["admin"]:
        problems.append("warning: no admin permission for remote %r, so the required check "
                        "will not be enforced" % name)


def preflight(manifest: dict, sup, discovered: Optional[dict] = None) -> List[str]:
    problems: List[str] = []
    slots = list(_slots(manifest))
    if discovered is None:
        discovered = (discover(sup) if manifest.get("degraded")
                      else discover(sup, sorted({s["cli"] for _, _, s in slots})))
    table = load_families()
    for where, role, s in slots:
        label = "%s, %s (%s/%s)" % (where, role, s["cli"], s["model"])
        info, models = discovered.get(s["cli"], (None, []))
        if info is None or not (info.installed and info.signed_in):
            problems.append("%s: %s is not installed or not signed in" % (label, s["cli"]))
            continue
        if s["cli"] == "agy":
            model_id = s["model"]
            if model_id == s.get("bare_model"):
                offered = any(m.id == model_id and not m.efforts for m in models)
            else:
                base = _AGY_EFFORT_SUFFIX.sub("", model_id)
                effort = s["effort"]
                model_id = "%s-%s" % (base, effort)
                offered = any(m.id == model_id or (m.base == base and effort in m.efforts)
                              for m in models)
            if not offered:
                problems.append("%s: model %s is not offered by agy" % (label, model_id))
        elif not _offered(s["model"], models):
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
        if manifest.get("mode") == "remote":
            _check_remote(manifest, repo, sup, problems)

    if manifest.get("degraded"):
        editors = _edit_families(discovered, repo, table)
        if len(editors) >= 2:
            problems.append("run is marked degraded but these families can write independently: "
                            "%s" % ", ".join(sorted(editors)))
        elif editors:
            problems.append(DEGRADED_WARNING)
        else:
            problems.append("run is marked degraded but no signed-in, non-banned model can "
                            "fill the builder role")
    return problems
