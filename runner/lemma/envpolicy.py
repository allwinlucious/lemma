"""Environment allowlist for goldfish: the user's secrets never reach them, and a CLI's
own credential variables reach only that CLI (data/env_allow.json; `*` = prefix match).
Check commands omit secret-looking names and values containing credentials in URLs."""
from __future__ import annotations

import json
import os
import re
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Dict, Mapping, Optional

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "env_allow.json"
# Userinfo ends at @ in the authority, before the path, query or fragment starts.
_URL_USERINFO = re.compile(r"://[^\s/?#@]*@")
_PROXY_USERINFO = re.compile(r"(?:(?:[A-Za-z][A-Za-z0-9+.-]*:)?//)?[^\s/?#@]*@")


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
    if not name.upper().endswith("_PROXY"):
        return False
    entries = value.split(",") if name.upper() == "NO_PROXY" else (value,)
    return any(_PROXY_USERINFO.match(entry.strip()) for entry in entries)


def goldfish_env(cli: str, base: Optional[Mapping[str, str]] = None,
                 table: Optional[dict] = None) -> Dict[str, str]:
    table = _load() if table is None else table
    patterns = list(table.get("common", [])) + list(table.get(cli, []))
    src = os.environ if base is None else base
    return {k: v for k, v in src.items() if _allowed(k, patterns)
            and not _proxy_has_userinfo(k, v)}


def check_env(tmpdir: str, base: Optional[Mapping[str, str]] = None,
              table: Optional[dict] = None) -> Dict[str, str]:
    """Environment for check commands: the user's, minus secret-looking variables, with
    TMPDIR set to tmpdir."""
    table = _load() if table is None else table
    deny = [p.upper() for p in table.get("check_deny", [])]
    allow = table.get("check_allow", [])
    src = os.environ if base is None else base
    env = {k: v for k, v in src.items()
           if not _URL_USERINFO.search(v) and not _proxy_has_userinfo(k, v)
           and (_allowed(k, allow) or not any(fnmatchcase(k.upper(), p) for p in deny))}
    env["TMPDIR"] = tmpdir
    return env
