"""Environment allowlist for goldfish: the user's secrets never reach them, and a CLI's
own credential variables reach only that CLI (data/env_allow.json; `*` = prefix match).
Check commands get the user's environment minus secret-looking names (check_deny,
shell-style patterns matched against the upper-cased name)."""
from __future__ import annotations

import json
import os
from fnmatch import fnmatchcase
from pathlib import Path
from typing import Dict, Mapping, Optional

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "env_allow.json"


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


def goldfish_env(cli: str, base: Optional[Mapping[str, str]] = None,
                 table: Optional[dict] = None) -> Dict[str, str]:
    table = _load() if table is None else table
    patterns = list(table.get("common", [])) + list(table.get(cli, []))
    src = os.environ if base is None else base
    return {k: v for k, v in src.items() if _allowed(k, patterns)}


def check_env(tmpdir: str, base: Optional[Mapping[str, str]] = None,
              table: Optional[dict] = None) -> Dict[str, str]:
    """Environment for check commands: the user's, minus secret-looking variables, with
    TMPDIR set to tmpdir."""
    table = _load() if table is None else table
    deny = list(table.get("check_deny", []))
    src = os.environ if base is None else base
    env = {k: v for k, v in src.items()
           if not any(fnmatchcase(k.upper(), p) for p in deny)}
    env["TMPDIR"] = tmpdir
    return env
