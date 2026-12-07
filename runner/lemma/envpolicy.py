"""Environment allowlist for goldfish: the user's secrets never reach them, and a CLI's
own credential variables reach only that CLI (data/env_allow.json; `*` = prefix match)."""
from __future__ import annotations

import json
import os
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
