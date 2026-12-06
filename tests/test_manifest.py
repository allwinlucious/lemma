import copy

import pytest

from lemma.manifest import ManifestError, load_manifest, manifest_hash, task_order, validate


def has(problems, *words):
    return any(all(w in p for w in words) for p in problems)


def task(tid, deps=(), reqs=("R1",)):
    return {"id": tid, "title": tid, "depends_on": list(deps), "requirements": list(reqs),
            "risk": "routine", "brief": "b", "test_spec": "s", "panel": ["requirements_logic"]}


def test_valid_manifest_has_no_problems(make_manifest):
    assert validate(make_manifest()) == []


def test_cycle_is_rejected(make_manifest):
    m = make_manifest(tasks=[task("T1", ["T2"]), task("T2", ["T1"])])
    m["lineup"]["T2"] = copy.deepcopy(m["lineup"]["T1"])
    assert has(validate(m), "cycle")


def test_unknown_requirement_is_rejected(make_manifest):
    m = make_manifest()
    m["tasks"][0]["requirements"] = ["R1", "R9"]
    assert has(validate(m), "R9")


def test_requirement_without_task_is_rejected(make_manifest):
    m = make_manifest(requirements=[{"id": "R1", "text": "a"}, {"id": "R2", "text": "b"}])
    assert has(validate(m), "R2")


def test_empty_checks_rejected(make_manifest):
    assert has(validate(make_manifest(checks=[])), "checks")


def test_missing_lineup_slot_rejected(make_manifest):
    m = make_manifest()
    del m["lineup"]["T1"]["builder"]
    assert has(validate(m), "T1", "builder")


def test_panel_persona_without_lineup_rejected(make_manifest):
    m = make_manifest()
    m["tasks"][0]["panel"] = ["requirements_logic", "security"]
    assert has(validate(m), "T1", "security")


def test_unknown_persona_rejected(make_manifest):
    m = make_manifest()
    m["tasks"][0]["panel"] = ["requirements_logic", "vibes"]
    assert has(validate(m), "vibes")


def test_bad_schema_rejected(make_manifest):
    assert has(validate(make_manifest(schema=2)), "schema")


def test_reviewer_same_family_as_builder_rejected(make_manifest):
    m = make_manifest()
    m["lineup"]["T1"]["reviewers"]["tests_ci"].append(
        {"cli": "codex", "model": "x", "effort": "high", "family": "gpt"})
    assert has(validate(m), "independence")


def test_test_writer_same_family_as_builder_rejected(make_manifest):
    m = make_manifest()
    m["lineup"]["T1"]["test_writer"][0]["family"] = "gpt"
    assert has(validate(m), "independence")


def test_remote_mode_not_supported_yet(make_manifest):
    assert has(validate(make_manifest(mode="remote")), "remote")


def test_task_order_is_topological_and_stable(make_manifest):
    m = make_manifest(tasks=[task("T1"), task("T2", ["T1"]), task("T3")])
    assert task_order(m) == ["T1", "T2", "T3"]
    m = make_manifest(tasks=[task("T2", ["T3"]), task("T3"), task("T1")])
    assert task_order(m) == ["T3", "T2", "T1"]


def test_hash_changes_when_file_changes(tmp_path):
    p = tmp_path / "run.json"
    p.write_text("{}")
    h1 = manifest_hash(p)
    p.write_text('{"a":1}')
    assert manifest_hash(p) != h1


def test_load_manifest_lists_problems(tmp_path, make_manifest):
    import json
    p = tmp_path / "run.json"
    p.write_text(json.dumps(make_manifest(checks=[], mode="remote")))
    with pytest.raises(ManifestError) as e:
        load_manifest(p)
    assert "checks" in str(e.value) and "remote" in str(e.value)
    p.write_text(json.dumps(make_manifest()))
    assert load_manifest(p)["run_id"] == "20261206-demo"
