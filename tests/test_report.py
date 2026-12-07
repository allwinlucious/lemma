from lemma.report import write_report

CLAUDE = {"cli": "claude", "model": "opus", "effort": "high", "family": "claude"}
CODEX = {"cli": "codex", "model": "gpt-6.2-astra", "effort": "high", "family": "gpt"}
AGY = {"cli": "agy", "model": "gemini-3", "effort": "high", "family": "gemini"}


def two_tasks(make_manifest):
    return make_manifest(
        requirements=[{"id": "R1", "text": "one"}, {"id": "R2", "text": "two"}],
        tasks=[{"id": "T1", "title": "a", "depends_on": [], "requirements": ["R1"],
                "panel": ["requirements_logic"]},
               {"id": "T2", "title": "b", "depends_on": [], "requirements": ["R2"],
                "panel": ["requirements_logic"]}])


def state(t1="merged", t2="failed", final=None, result="partial"):
    def task(s, acc):
        return {"state": s, "rounds": 1, "notes": ["note|x"], "acceptance_files": acc,
                "slots": {"test_writer": AGY, "builder": CODEX,
                          "reviewer:requirements_logic": CLAUDE}}
    return {"run_id": "20261206-demo", "result": result,
            "tasks": {"T1": task(t1, ["tests/test_t1.py"]), "T2": task(t2, ["tests/test_t2.py"])},
            "final": final or {"state": "passed"}, "intent": None, "events": []}


def rows(text, first):
    return [l for l in text.splitlines() if l.startswith("| %s " % first)]


def test_report_traceability_marks_unmerged_as_unproven(make_manifest, tmp_path):
    m = two_tasks(make_manifest)
    path = write_report(m, state(), tmp_path)
    assert path == tmp_path / "report.md"
    text = path.read_text()
    for section in ("## Summary", "## Tasks", "## Traceability", "## Degraded", "## Left behind"):
        assert section in text
    assert "| Task | State | Test-writer | Builder | Reviewers | Rounds | Notes |" in text
    assert "| Requirement | Task | Tests | Status |" in text
    r1, r2 = rows(text, "R1"), rows(text, "R2")
    assert len(r1) == 1 and "T1" in r1[0] and "tests/test_t1.py" in r1[0]
    assert r1[0].rstrip().endswith("| proven |")
    assert len(r2) == 1 and "T2" in r2[0] and "unproven" in r2[0]
    t1 = rows(text, "T1")[0]
    assert "agy gemini-3 (high)" in t1 and "codex gpt-6.2-astra (high)" in t1
    assert "claude opus (high)" in t1
    assert "note\\|x" in t1  # pipes escaped in table cells


def test_report_merged_but_gate_failed_is_unproven(make_manifest, tmp_path):
    m = two_tasks(make_manifest)
    text = write_report(m, state(t2="merged", final={"state": "failed"}, result="failed"),
                        tmp_path).read_text()
    assert "unproven" in rows(text, "R1")[0]


def test_report_shows_manual_merge_command_when_left(make_manifest, tmp_path):
    m = two_tasks(make_manifest)
    cmd = "git merge --no-ff lemma/20261206-demo"
    st = state(t2="merged", result="complete",
               final={"state": "passed", "merge": "left", "merge_command": cmd,
                      "merge_reason": "manual"})
    text = write_report(m, st, tmp_path).read_text()
    summary = text.split("## Tasks")[0]
    assert cmd in summary
    assert "manual" in summary
    assert cmd in text.split("## Left behind")[1]


def test_report_tests_passing_before_implementation_is_unproven(make_manifest, tmp_path):
    m = two_tasks(make_manifest)
    st = state(t1="merged", t2="merged", result="complete")
    st["tasks"]["T1"]["acc_passed_early"] = True
    text = write_report(m, st, tmp_path).read_text()
    assert rows(text, "R1")[0].endswith("| unproven (tests passed before implementation) |")
    assert rows(text, "R2")[0].endswith("| proven |")


def test_report_lists_swaps_and_degraded(make_manifest, tmp_path):
    m = two_tasks(make_manifest)
    st = state()
    st["tasks"]["T1"]["swaps"] = [{"role": "reviewer", "persona": "requirements_logic",
                                   "from": CODEX, "to": CLAUDE, "reason": "rate_limited"}]
    st["final"]["swaps"] = [{"role": "test_writer", "persona": None, "from": AGY, "to": CODEX,
                             "reason": "error"}]
    text = write_report(m, st, tmp_path).read_text()
    assert "## Swaps" in text
    assert "| Task | Role | From | To | Reason |" in text
    assert ("| T1 | reviewer:requirements_logic | codex/gpt-6.2-astra | claude/opus "
            "| rate_limited |") in text
    assert "| final | test_writer | agy/gemini-3 | codex/gpt-6.2-astra | error |" in text
    assert "one family does all writing" not in text
    m["degraded"] = True
    text = write_report(m, state(), tmp_path).read_text()
    deg = text.split("## Degraded", 1)[1].split("##", 1)[0]
    assert "one family does all writing (tests and code)" in deg
    swaps = text.split("## Swaps", 1)[1].split("##", 1)[0]
    assert "None." in swaps
