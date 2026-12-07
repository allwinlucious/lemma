"""Environment allowlist for goldfish: the user's secrets never reach them, and a CLI's
own credential variables reach only that CLI (data/env_allow.json; `*` = prefix match).
Check commands omit secret-looking names and values containing credentials in URLs."""
from __future__ import annotations

import json
import logging
import os
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Dict, Mapping, Optional, Tuple

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "env_allow.json"
# An explicit password may contain unescaped /, ? or #. Commas and apostrophes
# can be part of those credentials, but delimit text around a bare username.
_URL_USERINFO = re.compile(r"""://(?:[^\s:/?#@"<>]*:[^\s@"<>]*|[^\s:/?#@"',<>]*)@""")


def _load() -> dict:
    return json.loads(DEFAULT_PATH.read_text(encoding="utf-8"))


def _allowed(name: str, patterns) -> bool:
    for p in patterns:
        if p.endswith("*"):
            if name.startswith(p[:-1]):
                return True
        elif name == p:
            return True
    return False


def _proxy_has_userinfo(name: str, value: str) -> bool:
    return name.upper().endswith("_PROXY") and "@" in value


def goldfish_env(cli: str, base: Optional[Mapping[str, str]] = None,
                 table: Optional[dict] = None) -> Dict[str, str]:
    table = _load() if table is None else table
    patterns = list(table.get("common", [])) + list(table.get(cli, []))
    src = os.environ if base is None else base
    env = {k: v for k, v in src.items() if _allowed(k, patterns)}
    withheld = sorted(k for k, v in env.items() if _proxy_has_userinfo(k, v))
    for k in withheld:
        del env[k]
    if withheld:
        logging.getLogger(__name__).warning("Withheld proxy settings containing userinfo for %s: %s",
                                            cli, ", ".join(withheld))
    return env


def check_env(tmpdir: str, base: Optional[Mapping[str, str]] = None,
              table: Optional[dict] = None) -> Dict[str, str]:
    """Return the filtered environment for checks with TMPDIR set to tmpdir."""
    return check_env_with_notice(tmpdir, base, table)[0]


def check_env_with_notice(tmpdir: str, base: Optional[Mapping[str, str]] = None,
                          table: Optional[dict] = None) -> Tuple[Dict[str, str], str]:
    """Return the check environment and a names-only notice about value filtering."""
    table = _load() if table is None else table
    deny = [p.upper() for p in table.get("check_deny", [])]
    allow = table.get("check_allow", [])
    src = os.environ if base is None else base
    env = {}
    withheld = []
    for k, v in src.items():
        if _proxy_has_userinfo(k, v) or _URL_USERINFO.search(v):
            withheld.append(k)
        elif _allowed(k, allow) or not any(fnmatchcase(k.upper(), p) for p in deny):
            env[k] = v
    env["TMPDIR"] = tmpdir
    notice = "Withheld check environment variables containing userinfo: %s" % (
        ", ".join(sorted(withheld))) if withheld else ""
    return env, notice
