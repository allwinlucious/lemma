"""LiveBench scores (https://livebench.ai/, results CC BY 4.0) with automatic refresh.

The only network access in lemma: planning-time GETs to livebench.ai, fixed User-Agent,
10 s timeout, nothing about the user or repo sent.
"""
from __future__ import annotations

import csv
import io
import json
import os
import re
import tempfile
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Callable, Dict, Optional, Union

from lemma import VERSION
from lemma.adapters.base import ModelInfo

SITE = "https://livebench.ai/"
LICENSE = "CC BY 4.0"
DATA_DIR = Path(__file__).resolve().parents[2] / "data"
SHIPPED_PATH = DATA_DIR / "livebench.json"
WEIGHTS_PATH = DATA_DIR / "role_weights.json"

_EFFORT = re.compile(r"-(low|medium|high|xhigh|max|ultra)$")
_VERSION = re.compile(r"-(\d+)-(\d+)$")
_BUNDLE = re.compile(r"static/js/main\.[A-Za-z0-9]+\.js")
_RELEASES = re.compile(r'\[\s*"\d{8}"(?:\s*,\s*"\d{8}")*\s*\]')

Fetch = Callable[[str], str]


def normalize(model_id: str) -> str:
    name = _EFFORT.sub("", model_id.strip().lower())
    return _VERSION.sub(r"-\1.\2", name)


def http_fetch(url: str) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": "lemma/%s" % VERSION})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.read().decode("utf-8")


def latest_release(fetch: Fetch) -> str:
    m = _BUNDLE.search(fetch(SITE))
    if not m:
        raise ValueError("no main bundle in livebench index")
    bundle = fetch(SITE + m.group(0))
    if "./data/${" not in bundle:
        raise ValueError("no data loader in livebench bundle")
    dates = [d for arr in _RELEASES.findall(bundle) for d in re.findall(r"\d{8}", arr)]
    if not dates:
        raise ValueError("no release list in livebench bundle")
    return max(dates)


def fetch_snapshot(release: str, fetch: Fetch) -> dict:
    if not re.fullmatch(r"\d{8}", release):
        raise ValueError("bad release %r" % release)
    base = "%sdata/%s/" % (SITE, release)
    rows = list(csv.reader(io.StringIO(fetch(base + "table.csv"))))
    json.loads(fetch(base + "categories.json"))  # sanity: release is complete
    if not rows or rows[0][0] != "model":
        raise ValueError("unexpected table.csv header")
    columns = rows[0][1:]
    models: Dict[str, Dict[str, float]] = {}
    for row in rows[1:]:
        if not row or not row[0].strip():
            continue
        models[row[0].strip()] = {c: float(v) for c, v in zip(columns, row[1:]) if v.strip()}
    if not models:
        raise ValueError("empty table.csv")
    return {"release": release, "fetched": datetime.now(timezone.utc).isoformat(),
            "source": SITE, "license": LICENSE, "columns": columns, "models": models}


def cache_path() -> Path:
    root = os.environ.get("XDG_CACHE_HOME") or str(Path.home() / ".cache")
    return Path(root) / "lemma" / "livebench.json"


def _read(path: Path) -> Optional[dict]:
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("models"), dict):
        return None
    return data


def _write_atomic(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=str(path.parent), prefix=".livebench.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=1, sort_keys=True)
        os.replace(tmp, str(path))
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _age(data: dict, now: datetime) -> Optional[timedelta]:
    try:
        fetched = datetime.fromisoformat(data["fetched"])
    except (KeyError, TypeError, ValueError):
        return None
    if fetched.tzinfo is None:
        fetched = fetched.replace(tzinfo=timezone.utc)
    return now - fetched


def load_scores(need=frozenset(), now: Optional[datetime] = None, cache: Optional[Path] = None,
                fetch: Optional[Fetch] = None, max_age_days: int = 7) -> dict:
    now = now or datetime.now(timezone.utc)
    if now.tzinfo is None:
        now = now.replace(tzinfo=timezone.utc)
    cache = cache or cache_path()
    fetch = fetch or http_fetch
    cached = _read(cache)
    if cached is not None:
        age = _age(cached, now)
        fresh = age is not None and age <= timedelta(days=max_age_days)
        if fresh and all(resolve(cached, n) is not None for n in need):
            return dict(cached, origin="cache")
    try:
        snap = fetch_snapshot(latest_release(fetch), fetch)
    except Exception:
        snap = None
    if snap is not None:
        try:
            _write_atomic(cache, snap)
        except OSError:
            pass
        return dict(snap, origin="fresh")
    if cached is not None:
        return dict(cached, origin="cache")
    shipped = _read(SHIPPED_PATH) or {"release": "", "source": SITE, "license": LICENSE,
                                      "columns": [], "models": {}}
    return dict(shipped, origin="shipped")


def _vkey(v: str):
    return tuple(int(p) for p in v.split("."))


def resolve(scores: dict, model: Union[ModelInfo, str]) -> Optional[str]:
    models = scores.get("models") or {}
    names = [model.base, model.id] if isinstance(model, ModelInfo) else [model]
    for n in names:
        if n and normalize(n) in models:
            return normalize(n)
    # Alias (e.g. a bare family alias): newest "<prefix>-<alias>-<version>" in the snapshot.
    alias = normalize(names[0])
    pat = re.compile(r"(?:[a-z0-9.]+-)?%s-(\d+(?:\.\d+)*)" % re.escape(alias))
    best = None
    for name in models:
        m = pat.fullmatch(name)
        if m and (best is None or _vkey(m.group(1)) > best[0]):
            best = (_vkey(m.group(1)), name)
    return best[1] if best else None


def load_weights(path: Path = WEIGHTS_PATH) -> dict:
    return json.loads(path.read_text())


def role_score(scores: dict, name: str, role: str) -> Optional[float]:
    row = (scores.get("models") or {}).get(name)
    weights = load_weights().get(role)
    if row is None or not weights:
        return None
    if any(col not in row for col in weights):
        return None
    return sum(row[col] * w for col, w in weights.items())
