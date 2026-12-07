"""Command line: python -m lemma run|resume|clean."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path
from typing import List, Optional

from . import NAME, gitops
from .manifest import ManifestError, load_manifest, manifest_hash
from .proc import Supervisor
from .report import write_report
from .resume import clean, reconcile
from .scheduler import Scheduler
from .state import LockHeld, StateStore

MANIFEST_COPY = "manifest.json"
EXIT_OK, EXIT_PARTIAL, EXIT_INVALID, EXIT_LOCKED = 0, 1, 2, 3

EPILOG = """exit codes: 0 complete; 1 partial or failed; 2 invalid or changed manifest,
existing run, or bad run dir; 3 run locked by another process.

testing hook: LEMMA_BACKOFF_S overrides the backoff (seconds, default 30) before
retrying a rate-limited or timed-out CLI call."""


PARENT_HELP = ("die when this PID dies, wherever it is in the process tree (default: our "
               "parent); we also die if we are orphaned")


def _err(msg: str) -> None:
    sys.stderr.write("%s: %s\n" % (NAME, msg))


def _parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog=NAME, epilog=EPILOG,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run", help="start a run from a manifest")
    r.add_argument("--manifest", required=True, type=Path)
    r.add_argument("--parent-pid", type=int, help=PARENT_HELP)
    s = sub.add_parser("resume", help="continue a run after a crash or stop")
    s.add_argument("--run-dir", required=True, type=Path)
    s.add_argument("--parent-pid", type=int, help=PARENT_HELP)
    c = sub.add_parser("clean", help="remove a run's worktrees and branches")
    c.add_argument("--run-dir", required=True, type=Path)
    c.add_argument("--all", action="store_true", help="also failed/blocked task worktrees")
    return ap


def _execute(m: dict, store: StateStore, run_dir: Path, parent_pid: int) -> int:
    sup = Supervisor(parent_pid=parent_pid)
    sup.install()
    backoff = float(os.environ.get("LEMMA_BACKOFF_S", "30"))
    result = Scheduler(m, store, sup, run_dir, backoff_s=backoff).run()
    print(write_report(m, store.load(), run_dir))
    return EXIT_OK if result == "complete" else EXIT_PARTIAL


def _run(args, parent_pid: int) -> int:
    try:
        m = load_manifest(args.manifest)
    except ManifestError as e:
        _err(str(e))
        return EXIT_INVALID
    repo = Path(m["repo"])
    try:
        gitops.ensure_excluded(repo)  # keep .lemma/ out of the user's status
    except gitops.GitError as e:
        _err("repo %s: %s" % (repo, e))
        return EXIT_INVALID
    run_dir = repo / ("." + NAME) / "runs" / m["run_id"]
    store = StateStore(run_dir)
    try:
        store.acquire_lock()
    except LockHeld as e:
        _err(str(e))
        return EXIT_LOCKED
    try:
        if store.path.exists():
            _err("run already exists; use resume or clean (%s)" % run_dir)
            return EXIT_INVALID
        copy = run_dir / MANIFEST_COPY
        shutil.copyfile(str(args.manifest), str(copy))
        store.init(m, manifest_hash(copy))
        return _execute(m, store, run_dir, parent_pid)
    finally:
        store.release_lock()


def _run_dir(path: Path) -> Optional[Path]:
    """A run dir is <repo>/.lemma/runs/<run_id> holding a state.json."""
    rd = Path(path).resolve()
    if (rd.parent.name != "runs" or rd.parent.parent.name != "." + NAME
            or not (rd / "state.json").is_file()):
        _err("%s is not a %s run dir (<repo>/.%s/runs/<run_id>)" % (path, NAME, NAME))
        return None
    return rd


def _resume(args, parent_pid: int) -> int:
    run_dir = _run_dir(args.run_dir)
    if run_dir is None:
        return EXIT_INVALID
    store = StateStore(run_dir)
    try:
        store.acquire_lock()
    except LockHeld as e:
        _err(str(e))
        return EXIT_LOCKED
    try:
        copy = run_dir / MANIFEST_COPY
        try:
            m = load_manifest(copy)
        except ManifestError as e:
            _err(str(e))
            return EXIT_INVALID
        if manifest_hash(copy) != store.load().get("manifest_hash"):
            _err("manifest changed since the run started (%s); start a new run instead" % copy)
            return EXIT_INVALID
        reconcile(m, store)
        return _execute(m, store, run_dir, parent_pid)
    finally:
        store.release_lock()


def _clean(args) -> int:
    run_dir = _run_dir(args.run_dir)
    if run_dir is None:
        return EXIT_INVALID
    store = StateStore(run_dir)
    try:
        store.acquire_lock()
    except LockHeld as e:
        _err("refusing to clean while the run is active: %s" % e)
        return EXIT_LOCKED
    try:
        removed = clean(run_dir.parents[2], run_dir.name, everything=args.all)
    except (ValueError, gitops.GitError) as e:
        _err(str(e))
        return EXIT_INVALID
    finally:
        store.release_lock()
    for p in removed:
        print("removed %s" % p)
    return EXIT_OK


def main(argv: Optional[List[str]] = None) -> int:
    args = _parser().parse_args(argv)
    if args.cmd == "clean":
        return _clean(args)
    parent_pid = args.parent_pid if args.parent_pid is not None else os.getppid()
    if args.cmd == "run":
        return _run(args, parent_pid)
    return _resume(args, parent_pid)
