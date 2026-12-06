from __future__ import annotations

import json
from fnmatch import fnmatchcase
from pathlib import Path
from typing import List, Optional, Tuple

DEFAULT_PATH = Path(__file__).resolve().parents[2] / "data" / "families.json"


def load_families(path: Optional[Path] = None) -> List[dict]:
    return json.loads(Path(path or DEFAULT_PATH).read_text())


def classify(model_id: str, table: List[dict]) -> Optional[Tuple[str, str]]:
    for row in table:
        if fnmatchcase(model_id, row["pattern"]):
            return row["family"], row["tier"]
    return None


def independent(a: dict, b: dict) -> bool:
    return a["family"] != b["family"]
