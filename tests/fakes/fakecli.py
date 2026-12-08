#!/usr/bin/env python3
"""Scenario-driven fake of claude/codex/agy/cursor-agent. argv[1] is the invoked path (from the shim)."""
import json
import os
import subprocess
import sys
import time


def main():
    invoked, args = sys.argv[1], sys.argv[2:]
    cli = os.path.basename(invoked)
    scen = os.environ["LEMMA_FAKE_SCENARIO"]
    with open(scen) as f:
        steps = json.load(f)
    stdin = b""
    if cli in ("claude", "codex"):
        stdin = sys.stdin.buffer.read()
    with open(os.environ["LEMMA_FAKE_LOG"], "a") as f:
        f.write(json.dumps({"cli": cli, "argv": [cli] + args, "stdin_len": len(stdin),
                            "stdin": stdin.decode("utf-8", "replace"),
                            "cwd": os.getcwd(),
                            "cwd_files": sorted(os.listdir("."))}) + "\n")
    idx_path = scen + ".idx"
    idx = {}
    if os.path.exists(idx_path):
        with open(idx_path) as f:
            idx = json.load(f)
    n = idx.get(cli, 0)
    mine = [s for s in steps if s.get("cli") == cli]
    if n >= len(mine):
        sys.stderr.write("fakecli: no scenario step left for %s\n" % cli)
        sys.exit(99)
    idx[cli] = n + 1
    with open(idx_path, "w") as f:
        json.dump(idx, f)
    step = mine[n]
    if step.get("pidfile"):
        with open(step["pidfile"], "w") as f:
            f.write(str(os.getpid()))
    if step.get("dump_env"):
        with open(step["dump_env"], "w") as f:
            json.dump(dict(os.environ), f)
    if step.get("sleep"):
        time.sleep(step["sleep"])
    def write(files):
        for rel, content in (files or {}).items():
            os.makedirs(os.path.dirname(os.path.abspath(rel)), exist_ok=True)
            with open(rel, "w") as f:
                f.write(content)

    write(step.get("write"))
    for rel in step.get("delete") or []:
        if os.path.exists(rel):
            os.remove(rel)
    if step.get("commit"):
        subprocess.run(["git", "add", "-A"], check=True)
        subprocess.run(["git", "-c", "user.name=fake", "-c", "user.email=f@x",
                        "commit", "-q", "-m", "fake commit", "--allow-empty"], check=True)
    write(step.get("write_after"))  # files left untracked after a self-commit
    out = step.get("stdout", "")
    if cli == "codex" and "-o" in args:
        with open(args[args.index("-o") + 1], "w") as f:
            f.write(out)
    else:
        sys.stdout.write(out)
    sys.stderr.write(step.get("stderr", ""))
    sys.exit(step.get("exit", 0))


main()
