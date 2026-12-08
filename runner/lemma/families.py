from __future__ import annotations

import json
from fnmatch import fnmatchcase
from pathlib import Path
from typing import List, Optional, Tuple

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "families.json"


class FamiliesError(ValueError):
    pass


def load_families(path: Optional[Path] = None) -> List[dict]:
    rows = json.loads(Path(path or DEFAULT_PATH).read_text(encoding="utf-8"))
    for i, row in enumerate(rows):
        for key in ("pattern", "family", "tier"):
            if key not in row:
                raise FamiliesError("row %d: missing %s" % (i, key))
        if row["tier"] not in ("strong", "mid", "fast"):
            raise FamiliesError("row %d: bad tier %r" % (i, row["tier"]))
    return rows


def classify(model_id: str, table: List[dict]) -> Optional[Tuple[str, str]]:
    for row in table:
        if fnmatchcase(model_id, row["pattern"]):
            return row["family"], row["tier"]
    return None


def independent(a: dict, b: dict) -> bool:
    return a["family"] != b["family"]
