"""run.json v1: loading, validation, task ordering."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

PERSONAS = ("requirements_logic", "regression", "robustness_blind", "security",
            "tests_ci", "design", "performance")
SLOT_KEYS = ("cli", "model", "effort", "family")


class ManifestError(Exception):
    pass


def _slot_list(label, slots, problems):
    """Check a fallback list of slots; return its valid slots."""
    if not isinstance(slots, list) or not slots:
        problems.append("%s: must be a non-empty list of slots" % label)
        return []
    good = []
    for i, s in enumerate(slots):
        if not isinstance(s, dict) or any(not isinstance(s.get(k), str) or not s.get(k) for k in SLOT_KEYS):
            problems.append("%s[%d]: slot needs %s" % (label, i, ", ".join(SLOT_KEYS)))
        else:
            good.append(s)
    return good


def _find_cycle(deps):
    state = {}

    def visit(n):
        if state.get(n) == 1:
            return True
        if state.get(n) == 2:
            return False
        state[n] = 1
        for d in deps.get(n, []):
            if d in deps and visit(d):
                return True
        state[n] = 2
        return False

    return any(visit(n) for n in deps)


def validate(data):
    problems = []
    if data.get("schema") != 1:
        problems.append("schema must be 1")
    if data.get("mode") != "local":
        problems.append("mode %r not supported (remote mode is not supported yet)" % data.get("mode"))
    for key in ("run_id", "repo", "base_branch"):
        if not data.get(key):
            problems.append("%s is required" % key)
    if not data.get("checks"):
        problems.append("checks must not be empty")

    reqs = [r.get("id") for r in data.get("requirements") or []]
    tasks = data.get("tasks") or []
    if not tasks:
        problems.append("tasks must not be empty")
    ids = [t.get("id") for t in tasks]
    covered = set()
    deps = {}
    for t in tasks:
        tid = t.get("id")
        deps[tid] = list(t.get("depends_on") or [])
        for d in deps[tid]:
            if d not in ids:
                problems.append("task %s depends on unknown task %s" % (tid, d))
        for r in t.get("requirements") or []:
            covered.add(r)
            if r not in reqs:
                problems.append("task %s requires unknown requirement %s" % (tid, r))
    for r in reqs:
        if r not in covered:
            problems.append("requirement %s has no task" % r)
    if _find_cycle(deps):
        problems.append("tasks have a dependency cycle")

    lineup = data.get("lineup") or {}
    for t in tasks:
        tid = t.get("id")
        entry = lineup.get(tid)
        if not isinstance(entry, dict):
            problems.append("lineup.%s is missing" % tid)
            continue
        builders = _slot_list("lineup.%s.builder" % tid, entry.get("builder"), problems) \
            if "builder" in entry else (problems.append("lineup.%s.builder is missing" % tid) or [])
        writers = _slot_list("lineup.%s.test_writer" % tid, entry.get("test_writer"), problems) \
            if "test_writer" in entry else (problems.append("lineup.%s.test_writer is missing" % tid) or [])
        bfam = builders[0]["family"] if builders else None
        for s in writers:
            if s["family"] == bfam:
                problems.append("independence: lineup.%s.test_writer family %s equals builder family" % (tid, bfam))
        reviewers = entry.get("reviewers") or {}
        for p in t.get("panel") or []:
            if p not in PERSONAS:
                problems.append("task %s: unknown persona %s" % (tid, p))
            elif p not in reviewers:
                problems.append("lineup.%s.reviewers.%s is missing" % (tid, p))
        for p, slots in reviewers.items():
            if p not in PERSONAS:
                problems.append("lineup.%s.reviewers: unknown persona %s" % (tid, p))
            for s in _slot_list("lineup.%s.reviewers.%s" % (tid, p), slots, problems):
                if s["family"] == bfam:
                    problems.append("independence: lineup.%s.reviewers.%s family %s equals builder family"
                                    % (tid, p, bfam))
    final = lineup.get("_final")
    if final is not None:
        _slot_list("lineup._final.test_writer", final.get("test_writer"), problems)
    return problems


def load_manifest(path):
    path = Path(path)
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ManifestError("cannot read %s: %s" % (path, e))
    if not isinstance(data, dict):
        raise ManifestError("%s: top level must be an object" % path)
    problems = validate(data)
    if problems:
        raise ManifestError("invalid manifest:\n- " + "\n- ".join(problems))
    return data


def manifest_hash(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def task_order(data):
    """Topological order; among ready tasks, file order."""
    remaining = [(t["id"], set(t.get("depends_on") or [])) for t in data["tasks"]]
    done, order = set(), []
    while remaining:
        for i, (tid, d) in enumerate(remaining):
            if d <= done:
                order.append(tid)
                done.add(tid)
                del remaining[i]
                break
        else:
            raise ManifestError("tasks have a dependency cycle")
    return order
