import copy
import json
import warnings

import pytest

from lemma.manifest import (DEFAULT_LIMITS, ManifestError, limits, load_manifest, manifest_hash,
                            task_order, validate)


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


def test_cycle_reported_once_with_same_message(make_manifest):
    """R3: Validation reuses iterative task ordering, reporting cycles once and preserving messages/order."""
    base_slot = make_manifest()["lineup"]["T1"]
    final_slot = make_manifest()["lineup"]["_final"]

    two_cycles = [task("T1", ["T2"]), task("T2", ["T1"]),
                  task("T3", ["T4"]), task("T4", ["T3"])]
    m_cycles = make_manifest(
        tasks=two_cycles,
        lineup=dict({t["id"]: base_slot for t in two_cycles}, _final=final_slot),
    )
    problems = validate(m_cycles)
    assert problems == ["tasks have a dependency cycle"]
    with pytest.raises(ManifestError) as exc:
        task_order(m_cycles)
    assert str(exc.value) == "tasks have a dependency cycle"

    unknown_only = [task("T1", ["T99"]), task("T2")]
    m_unknown = make_manifest(
        tasks=unknown_only,
        lineup=dict({t["id"]: base_slot for t in unknown_only}, _final=final_slot),
    )
    assert validate(m_unknown) == ["task T1 depends on unknown task T99"]

    unknown_and_cycle = [task("T1", ["T99"]), task("T2", ["T3"]), task("T3", ["T2"])]
    m_both = make_manifest(
        tasks=unknown_and_cycle,
        lineup=dict({t["id"]: base_slot for t in unknown_and_cycle}, _final=final_slot),
    )
    assert validate(m_both) == [
        "task T1 depends on unknown task T99",
        "tasks have a dependency cycle",
    ]

    ordered = [task("T3"), task("T1", ["T3"]), task("T2"), task("T4", ["T2"])]
    m_order = make_manifest(
        tasks=ordered,
        lineup=dict({t["id"]: base_slot for t in ordered}, _final=final_slot),
    )
    assert task_order(m_order) == ["T3", "T1", "T2", "T4"]

    # Iterative ordering handles deep cycles past sys.getrecursionlimit() without RecursionError.
    n = 1200
    deep_tasks = [task("T%d" % i, ["T%d" % ((i + 1) % n)]) for i in range(n)]
    m_deep = make_manifest(
        tasks=deep_tasks,
        lineup=dict({t["id"]: base_slot for t in deep_tasks}, _final=final_slot),
    )
    assert validate(m_deep) == ["tasks have a dependency cycle"]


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


# --- review round 1 ---

def test_final_test_writer_same_family_as_lead_rejected(make_manifest):
    m = make_manifest()
    m["lineup"]["_final"]["test_writer"][0]["family"] = "claude"
    assert has(validate(m), "independence", "_final", "lead")


def test_missing_final_rejected(make_manifest):
    m = make_manifest()
    del m["lineup"]["_final"]
    assert has(validate(m), "_final")


def test_missing_or_bad_lead_rejected(make_manifest):
    m = make_manifest()
    del m["lead"]
    assert has(validate(m), "lead")
    assert has(validate(make_manifest(lead={"cli": "claude"})), "lead")


def test_duplicate_and_missing_task_ids_rejected(make_manifest):
    m = make_manifest(tasks=[task("T1"), task("T1")])
    assert has(validate(m), "duplicate", "T1")
    t = task("T1")
    del t["id"]
    assert has(validate(make_manifest(tasks=[t])), "id")


def _mut(fn):
    def apply(m):
        fn(m)
        return m
    return apply


MALFORMED = [
    lambda m: m.update(lineup=[]),
    lambda m: m["lineup"].update(_final=[]),
    lambda m: m["lineup"].update(_final={"test_writer": "x"}),
    lambda m: m["lineup"]["T1"].update(reviewers=[]),
    lambda m: m["lineup"]["T1"].update(reviewers={"security": 5}),
    lambda m: m["lineup"].update(T1="x"),
    lambda m: m["tasks"][0].update(panel="requirements_logic"),
    lambda m: m["tasks"][0].update(panel=[["a"]]),
    lambda m: m.update(tasks=["x"]),
    lambda m: m.update(tasks="x"),
    lambda m: m.update(requirements=["x"]),
    lambda m: m.update(requirements="x"),
    lambda m: m.update(checks=["x"]),
    lambda m: m.update(checks="x"),
    lambda m: m["tasks"][0].update(id=["T1"]),
    lambda m: m["tasks"][0].update(depends_on=[["T1"]]),
    lambda m: m["tasks"][0].update(depends_on="T1"),
    lambda m: m["tasks"][0].update(requirements=[{"a": 1}]),
    lambda m: m["tasks"][0].update(requirements="R1"),
    lambda m: m["requirements"].append({"id": ["R2"]}),
    lambda m: m.update(lead="x"),
    lambda m: m["lineup"]["T1"].update(builder=["x"]),
    lambda m: m["lineup"]["T1"].update(builder=[{"family": ["g"]}]),
]


@pytest.mark.parametrize("i", range(len(MALFORMED)))
def test_malformed_shapes_report_problems_without_raising(make_manifest, i):
    m = make_manifest()
    MALFORMED[i](m)
    assert validate(m)


@pytest.mark.parametrize("tid", ["../../..", "a/b", "T1--x", "a..b", "_run", "-x", ".x", "a b"])
def test_unsafe_task_id_rejected(make_manifest, tid):
    t = task(tid)
    lineup = copy.deepcopy(make_manifest()["lineup"])
    lineup[tid] = lineup.pop("T1")
    problems = validate(make_manifest(tasks=[t], lineup=lineup))
    assert has(problems, "task id", tid)


@pytest.mark.parametrize("rid", ["../x", "a/b", "run--T1", "a..b", "_x", "a b"])
def test_unsafe_run_id_rejected(make_manifest, rid):
    assert has(validate(make_manifest(run_id=rid)), "run_id")


def test_safe_ids_accepted(make_manifest):
    t = task("T1.a_b-2")
    lineup = copy.deepcopy(make_manifest()["lineup"])
    lineup["T1.a_b-2"] = lineup.pop("T1")
    assert validate(make_manifest(run_id="20261206-demo.1", tasks=[t], lineup=lineup)) == []


@pytest.mark.parametrize("check", [{"name": "unit"}, {"cmd": "true"}, {"name": "", "cmd": "true"},
                                   {"name": "unit", "cmd": ""}, {"name": "unit", "cmd": 5},
                                   {"name": 1, "cmd": "true"}])
def test_check_needs_name_and_cmd(make_manifest, check):
    assert has(validate(make_manifest(checks=[check])), "checks[0]", "name", "cmd")


def test_slot_cli_must_be_known(make_manifest):
    m = make_manifest()
    m["lineup"]["T1"]["builder"][0]["cli"] = "unknown-cli"
    assert has(validate(m), "lineup.T1.builder[0]", "unknown-cli", "claude|codex|agy|cursor")
    m = make_manifest()
    m["lead"]["cli"] = "gpt"
    assert has(validate(m), "lead", "gpt")


@pytest.mark.parametrize("efforts", ["high", [1]])
def test_efforts_must_be_list_of_strings(make_manifest, efforts):
    """R12: Malformed effort lists produce a slot-specific problem."""
    m = make_manifest()
    m["lineup"]["T1"]["builder"][0]["efforts"] = efforts
    problems = validate(m)
    assert has(problems, "lineup.T1.builder[0]", "efforts"), problems


@pytest.mark.parametrize("repo", ["relative/repo", "./repo", "~/repo", 5])
def test_repo_must_be_absolute(make_manifest, repo):
    assert has(validate(make_manifest(repo=repo)), "repo", "absolute")


def test_limits_optional_with_defaults(make_manifest):
    m = make_manifest()
    del m["limits"]
    assert validate(m) == []
    assert limits(m) == {"task_rounds": 2, "verdict_retries": 1,
                         "goldfish_timeout_s": 1800, "max_quota_wait_min": 360}
    assert DEFAULT_LIMITS == limits(m)


def test_limits_partial_fills_defaults(make_manifest):
    m = make_manifest(limits={"task_rounds": 5, "verdict_retries": 0})
    assert validate(m) == []
    assert limits(m) == {"task_rounds": 5, "verdict_retries": 0,
                         "goldfish_timeout_s": 1800, "max_quota_wait_min": 360}


@pytest.mark.parametrize("key,value", [("task_rounds", 0), ("task_rounds", -1),
                                       ("goldfish_timeout_s", 0),
                                       ("goldfish_timeout_s", "1800"), ("task_rounds", 1.5),
                                       ("task_rounds", True), ("verdict_retries", -1),
                                       ("verdict_retries", None)])
def test_bad_limit_values_rejected(make_manifest, key, value):
    assert has(validate(make_manifest(limits={key: value})), "limits.%s" % key)


def test_limits_must_be_object(make_manifest):
    assert has(validate(make_manifest(limits=[2])), "limits")


@pytest.mark.parametrize("bad", ["Auto", "MANUAL", "auto ", " manual", "never", "pr", "",
                                 None, True, False, 1, ["auto"]])
def test_merge_mode_must_be_exact(make_manifest, tmp_path, bad):
    """R7: manifest validation rejects any merge value other than 'auto' or 'manual'."""
    assert validate(make_manifest(merge="auto")) == []
    assert validate(make_manifest(merge="manual")) == []
    problems = validate(make_manifest(merge=bad))
    assert has(problems, "merge"), (bad, problems)
    p = tmp_path / "run.json"
    p.write_text(json.dumps(make_manifest(merge=bad)), encoding="utf-8")
    with pytest.raises(ManifestError, match="merge"):
        load_manifest(p)


def test_old_manifest_with_run_repairs_loads_and_is_ignored(make_manifest, tmp_path,
                                                            capsys, caplog):
    """R9: run_repairs is removed from defaults; old manifests still load and ignore it with a note."""
    assert "run_repairs" not in DEFAULT_LIMITS

    clean = make_manifest(limits={"task_rounds": 2, "verdict_retries": 1,
                                  "goldfish_timeout_s": 1800})
    clean_path = tmp_path / "clean.json"
    clean_path.write_text(json.dumps(clean), encoding="utf-8")
    caplog.set_level("DEBUG")
    loaded_clean = load_manifest(clean_path)
    out, err = capsys.readouterr()
    assert out == ""
    assert "run_repairs" not in limits(loaded_clean)
    assert "run_repairs" not in err and "run_repairs" not in caplog.text

    old = make_manifest(limits={"task_rounds": 3, "run_repairs": 2,
                                "verdict_retries": 0, "goldfish_timeout_s": 900})
    assert validate(old) == []
    assert validate(make_manifest(limits={"run_repairs": 0})) == []
    old_path = tmp_path / "old.json"
    old_path.write_text(json.dumps(old), encoding="utf-8")
    caplog.clear()
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        loaded = load_manifest(old_path)
    out, err = capsys.readouterr()
    assert out == ""
    assert limits(loaded) == {"task_rounds": 3, "verdict_retries": 0,
                              "goldfish_timeout_s": 900, "max_quota_wait_min": 360}
    assert "run_repairs" not in limits(loaded)
    assert "run_repairs" not in limits(old)
    notes = "\n".join([err, caplog.text] + [str(w.message) for w in caught])
    assert "run_repairs" in notes and "ignor" in notes.lower(), notes


# --- Plan 2: degraded mode ---

def test_degraded_skips_independence_and_must_be_bool(make_manifest):
    m = make_manifest()
    m["lineup"]["T1"]["test_writer"][0]["family"] = "gpt"
    m["lineup"]["T1"]["reviewers"]["tests_ci"][0]["family"] = "gpt"
    m["lineup"]["_final"]["test_writer"][0]["family"] = "claude"
    assert has(validate(m), "independence")
    m["degraded"] = True
    assert has(validate(m), "degraded requires the edit roles to span one family")
    for slot in (m["lineup"]["T1"]["builder"][0], m["lineup"]["_final"]["test_writer"][0]):
        slot["family"] = "gpt"
    # edit roles (builder, test writers) all gpt; lead and reviewers may be any family
    assert validate(m) == []
    m["degraded"] = False
    assert has(validate(m), "independence")
    m["degraded"] = "yes"
    assert has(validate(m), "degraded")
