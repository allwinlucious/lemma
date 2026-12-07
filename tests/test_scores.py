import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from lemma import scores
from lemma.adapters.base import ModelInfo

FIX = Path(__file__).parent / "fixtures" / "livebench"
NOW = datetime(2026, 12, 7, 12, 0, tzinfo=timezone.utc)


def fixture_fetch(calls=None):
    def fetch(url):
        if calls is not None:
            calls.append(url)
        if url == "https://livebench.ai/":
            return (FIX / "index.html").read_text()
        if "/static/js/main." in url:
            return (FIX / "main.js").read_text()
        if url.endswith("/data/20261106/table.csv"):
            return (FIX / "table.csv").read_text()
        if url.endswith("/data/20261106/categories.json"):
            return (FIX / "categories.json").read_text()
        raise AssertionError("unexpected url %s" % url)
    return fetch


def boom(url):
    raise AssertionError("fetch must not be called")


def failing(url):
    raise OSError("network down")


def write_cache(path, fetched, models=None, release="20261025"):
    data = {"release": release, "fetched": fetched.isoformat(),
            "source": "https://livebench.ai/", "license": "CC BY 4.0",
            "columns": ["coding"], "models": models or {"cached-model-1.0": {"coding": 1.0}}}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data))
    return path


def test_normalize_examples():
    assert scores.normalize("claude-opus-5-5-high") == "claude-opus-5.5"
    assert scores.normalize("gpt-6.2-sol") == "gpt-6.2-sol"
    assert scores.normalize("gemini-4-neon-low") == "gemini-4-neon"
    assert scores.normalize("claude-fable-5-2") == "claude-fable-5.2"
    assert scores.normalize("Claude-Opus-5.5") == "claude-opus-5.5"


def test_latest_release_from_bundle_fixture():
    calls = []
    assert scores.latest_release(fixture_fetch(calls)) == "20261106"
    assert calls[1] == "https://livebench.ai/static/js/main.c4466d1c.js"


def test_snapshot_parses_fixture():
    snap = scores.fetch_snapshot("20261106", fixture_fetch())
    assert snap["release"] == "20261106"
    assert snap["source"] == "https://livebench.ai/"
    assert snap["license"] == "CC BY 4.0"
    assert snap["columns"] == ["long_agentic", "reasoning", "coding", "browser",
                               "data_analysis", "research", "design"]
    assert len(snap["models"]) == 45
    assert snap["models"]["claude-fable-5.2"]["long_agentic"] == 82.9
    datetime.fromisoformat(snap["fetched"])


def test_fresh_cache_is_used_without_fetch(tmp_path):
    cache = write_cache(tmp_path / "lemma" / "livebench.json", NOW - timedelta(days=1))
    s = scores.load_scores(now=NOW, cache=cache, fetch=boom)
    assert s["origin"] == "cache"
    assert "cached-model-1.0" in s["models"]


def test_stale_cache_refreshes(tmp_path):
    cache = write_cache(tmp_path / "livebench.json", NOW - timedelta(days=8))
    s = scores.load_scores(now=NOW, cache=cache, fetch=fixture_fetch())
    assert s["origin"] == "fresh"
    assert s["release"] == "20261106"
    on_disk = json.loads(cache.read_text())
    assert on_disk["release"] == "20261106" and "origin" not in on_disk
    assert not [p for p in cache.parent.iterdir() if p.name != "livebench.json"]


def test_missing_needed_model_triggers_refresh(tmp_path):
    cache = write_cache(tmp_path / "livebench.json", NOW - timedelta(days=1))
    s = scores.load_scores(need={"cached-model-1.0"}, now=NOW, cache=cache, fetch=boom)
    assert s["origin"] == "cache"
    s = scores.load_scores(need={"claude-opus-5-5-high"}, now=NOW, cache=cache,
                           fetch=fixture_fetch())
    assert s["origin"] == "fresh"
    assert "claude-opus-5.5" in s["models"]


def test_refresh_failure_falls_back_to_cache_then_shipped(tmp_path):
    cache = write_cache(tmp_path / "livebench.json", NOW - timedelta(days=30))
    s = scores.load_scores(now=NOW, cache=cache, fetch=failing)
    assert s["origin"] == "cache" and "cached-model-1.0" in s["models"]
    missing = tmp_path / "none" / "livebench.json"
    s = scores.load_scores(now=NOW, cache=missing, fetch=failing)
    assert s["origin"] == "shipped"
    assert s["release"] == "20261106" and len(s["models"]) == 45
    # parse failure (garbage bundle) also falls back, never raises
    s = scores.load_scores(now=NOW, cache=missing, fetch=lambda url: "<html></html>")
    assert s["origin"] == "shipped"
    # corrupt cache is ignored too
    missing.parent.mkdir(parents=True)
    missing.write_text("{not json")
    s = scores.load_scores(now=NOW, cache=missing, fetch=failing)
    assert s["origin"] == "shipped"


def test_default_cache_path_uses_xdg(monkeypatch, tmp_path):
    monkeypatch.setenv("XDG_CACHE_HOME", str(tmp_path))
    assert scores.cache_path() == tmp_path / "lemma" / "livebench.json"


def test_alias_resolves_to_newest_version():
    s = {"models": {"claude-fable-5.1": {}, "claude-fable-5.2": {}, "claude-fable-5.10": {},
                    "claude-opus-5.5": {}, "gemini-4-neon": {}}}
    fable = ModelInfo("fable", "claude", "anthropic", "strong", "fable", ["low"])
    assert scores.resolve(s, fable) == "claude-fable-5.10"
    assert scores.resolve(s, "claude-opus-5-5-high") == "claude-opus-5.5"
    neon = ModelInfo("gemini-4-neon-low", "agy", "google", "strong", "gemini-4-neon", ["low"])
    assert scores.resolve(s, neon) == "gemini-4-neon"
    assert scores.resolve(s, "unknown-model") is None


def test_role_score_weights():
    s = {"models": {"m": {"long_agentic": 80.0, "coding": 90.0, "reasoning": 70.0}}}
    assert scores.role_score(s, "m", "builder") == pytest.approx(84.0)
    assert scores.role_score(s, "m", "fixer") == pytest.approx(84.0)
    assert scores.role_score(s, "m", "lead") == pytest.approx(70.0)
    assert scores.role_score(s, "nope", "builder") is None
    s2 = {"models": {"m": {"coding": 90.0}}}
    assert scores.role_score(s2, "m", "builder") is None


def test_role_weights_file_values():
    w = json.loads((Path(scores.__file__).resolve().parents[2] / "data" /
                    "role_weights.json").read_text())
    assert w["builder"] == w["fixer"] == {"long_agentic": 0.6, "coding": 0.4}
    assert w["reviewer"] == w["blind_reviewer"] == {"reasoning": 0.6, "coding": 0.4}
    assert w["test_writer"] == {"coding": 0.5, "reasoning": 0.5}
    assert w["plan_reviewer"] == {"reasoning": 0.7, "coding": 0.3}
    assert w["lead"] == {"reasoning": 1.0}
    assert w["_tier_scores"] == {"strong": 70, "mid": 55, "fast": 40}
