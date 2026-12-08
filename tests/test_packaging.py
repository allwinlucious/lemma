"""Plugin manifests agree with the runner's NAME and VERSION and point at skills/."""
from __future__ import annotations

import json
from pathlib import Path

from lemma import NAME, VERSION

ROOT = Path(__file__).resolve().parent.parent
PLUGIN_JSONS = (".claude-plugin/plugin.json", ".codex-plugin/plugin.json")


def _load(rel):
    return json.loads((ROOT / rel).read_text(encoding="utf-8"))


def test_manifest_names_match_NAME():
    for rel in PLUGIN_JSONS + ("plugin.json",):
        assert _load(rel)["name"] == NAME, rel
    market = _load(".claude-plugin/marketplace.json")
    assert market["name"] == NAME
    assert [p["name"] for p in market["plugins"]] == [NAME]


def test_manifest_versions_match_VERSION():
    for rel in PLUGIN_JSONS:
        assert _load(rel)["version"] == VERSION, rel
    assert _load(".claude-plugin/marketplace.json")["plugins"][0]["version"] == VERSION


def test_manifests_point_at_skills_dir():
    for rel in PLUGIN_JSONS:
        data = _load(rel)
        assert data["skills"] == "./skills/", rel
        assert "hooks" not in data, rel
        assert data["license"] == "Apache-2.0"
        assert data["repository"] == "https://github.com/allwinlucious/lemma"
    assert (ROOT / "skills").is_dir()
    assert _load(".claude-plugin/marketplace.json")["plugins"][0]["source"] == "./"
