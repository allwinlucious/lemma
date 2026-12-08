"""Fake `gh` for tests: PR, check and branch-protection state lives in a JSON file and
branches live in a local bare repo. No network. Run as `fakegh.py STATE_FILE <gh args>`.

It follows real gh where a caller could depend on it: unknown flags and JSON fields are
errors, `pr view` has no "merged" field, `pr merge` needs a merge method, `pr checks`
exits 8 while pending and 1 on failure (0 with --json).

State keys a test may edit:
  permissions  {"admin": bool, "push": bool}
  checks       {head SHA or branch: [{"name", "bucket": pass|fail|pending|skipping|cancel,
                "log"}]}; a SHA entry wins over a branch entry
  down         true: every command fails as if the API were unreachable
  signed_out   true: `auth status` and every other command fail as with no login
  race_on_merge  true: the PR head moves just as `pr merge` reaches the server
Recorded: calls [{"argv", "user_env"}], prs, protection {branch: body}.
"""
import json
import os
import re
import subprocess
import sys
from urllib.parse import parse_qs, unquote, urlsplit

SLUG = "acme/widget"
WEB = "https://github.com/" + SLUG


class Fail(Exception):
    def __init__(self, message, code=1, stdout=""):
        super().__init__(message)
        self.code = code
        self.stdout = stdout


def git(state, *args, check=True):
    env = dict(os.environ, GIT_AUTHOR_NAME="gh", GIT_AUTHOR_EMAIL="gh@example.invalid",
               GIT_COMMITTER_NAME="gh", GIT_COMMITTER_EMAIL="gh@example.invalid")
    p = subprocess.run(["git", "--git-dir", state["bare"], *args], env=env,
                       capture_output=True, text=True)
    if check and p.returncode:
        raise Fail("fake gh: git %s: %s" % (" ".join(args), p.stderr))
    return p.stdout.strip() if p.returncode == 0 else None


def sha_of(state, ref):
    return git(state, "rev-parse", "--verify", "-q", ref + "^{commit}", check=False)


def branch_sha(state, branch):
    return sha_of(state, "refs/heads/" + branch)


# --- argument parsing ---------------------------------------------------

def parse(args, flags):
    """flags: {"--long": (short or None, takes_value)}. Returns (positionals, {long: [values]})."""
    flags = dict(flags, **{"--repo": ("-R", True)})
    short = {s: long for long, (s, _) in flags.items() if s}
    pos, opts, i = [], {}, 0
    while i < len(args):
        a = args[i]
        i += 1
        if not a.startswith("-") or a == "-":
            pos.append(a)
            continue
        name, eq, value = a.partition("=") if a.startswith("--") else (a, "", "")
        if name[:2] in short and len(name) > 2 and not name.startswith("--"):  # -XPUT
            name, eq, value = name[:2], "=", name[2:]
        name = short.get(name, name)
        if name not in flags:
            raise Fail("unknown flag: %s" % a)
        if flags[name][1]:
            if not eq:
                if i >= len(args):
                    raise Fail("flag needs an argument: %s" % a)
                value = args[i]
                i += 1
        else:
            value = value or "true"
        opts.setdefault(name, []).append(value)
    return pos, opts


def one(opts, name, default=None):
    return opts[name][-1] if name in opts else default


def read_file(path):
    if path == "-":
        return sys.stdin.read()
    with open(path) as f:
        return f.read()


def jq(data, expr):
    """Only paths: .a.b, .[0], .[], pipes and a trailing `// empty`."""
    expr = expr.strip()
    expr = re.sub(r"\s*//\s*empty$", "", expr)
    values = [data]
    for part in expr.split("|"):
        part = part.strip()
        tokens = re.findall(r"\.?\[\d*\]|\.[A-Za-z_]\w*", part)
        if part != "." and "".join(tokens) != part:
            raise Fail("fake gh: unsupported --jq %r (parse the JSON yourself)" % expr)
        for t in tokens:
            t = t.lstrip(".")
            if t == "[]":
                values = [x for v in values for x in (v or [])]
            elif t.startswith("["):
                n = int(t[1:-1])
                values = [v[n] if v and n < len(v) else None for v in values]
            else:
                values = [(v or {}).get(t) for v in values]
    return values


def emit(data, opts):
    if "--jq" in opts:
        for v in jq(data, one(opts, "--jq")):
            if v is not None:
                print(v if isinstance(v, str) else json.dumps(v))
    else:
        print(json.dumps(data))


def select(obj, opts):
    fields = [f for v in opts["--json"] for f in v.split(",")]
    for f in fields:
        if f not in obj:
            raise Fail('Unknown JSON field: "%s"' % f)
    return {f: obj[f] for f in fields}


# --- checks -------------------------------------------------------------

def checks_for(state, ref):
    sha = branch_sha(state, ref) or sha_of(state, ref)
    table = state["checks"]
    if sha in table:
        found = table[sha]
    else:
        branches = [b for b in table if branch_sha(state, b) == sha]
        found = table[ref] if ref in table else (table[branches[0]] if branches else [])
    out = []
    for c in found:
        key = "%s/%s" % (sha, c["name"])
        run_id = state["run_ids"].setdefault(key, 7000 + len(state["run_ids"]))
        state["logs"][str(run_id)] = {"name": c["name"], "bucket": c["bucket"],
                                      "log": c.get("log", ""), "sha": sha}
        out.append(dict(c, run_id=run_id, job_id=run_id + 100000, sha=sha))
    return out


_CONCLUSION = {"pass": "success", "fail": "failure", "skipping": "skipped",
               "cancel": "cancelled", "pending": None}
_PR_STATE = {"pass": "SUCCESS", "fail": "FAILURE", "skipping": "SKIPPED",
             "cancel": "CANCELLED", "pending": "IN_PROGRESS"}


def link(c):
    return "%s/actions/runs/%d/job/%d" % (WEB, c["run_id"], c["job_id"])


def rest_check(c):
    return {"id": c["job_id"], "name": c["name"], "head_sha": c["sha"],
            "status": "in_progress" if c["bucket"] == "pending" else "completed",
            "conclusion": _CONCLUSION[c["bucket"]], "details_url": link(c), "html_url": link(c),
            "app": {"slug": "github-actions"}}


def rollup(c):
    r = rest_check(c)
    return {"__typename": "CheckRun", "name": c["name"], "status": r["status"].upper(),
            "conclusion": (r["conclusion"] or "").upper(), "detailsUrl": link(c),
            "workflowName": "ci"}


# --- pull requests ------------------------------------------------------

def find_pr(state, ref):
    if ref is None:
        raise Fail("fake gh: pass a PR number, URL or branch")
    number = ref.rstrip("/").rsplit("/", 1)[-1] if "/pull/" in ref else ref.lstrip("#")
    if number.isdigit():
        for p in state["prs"]:
            if p["number"] == int(number):
                return p
    else:
        matches = [p for p in state["prs"] if p["head"] == ref]
        if matches:
            return sorted(matches, key=lambda p: (p["state"] == "OPEN", p["number"]))[-1]
    raise Fail("GraphQL: Could not resolve to a PullRequest with the number of %s." % ref)


def head_sha(state, p):
    return (branch_sha(state, p["head"]) if p["state"] == "OPEN" else None) or p["head_sha"]


def view(state, p):
    merged = p["state"] == "MERGED"
    sha = head_sha(state, p)
    return {"number": p["number"], "url": "%s/pull/%d" % (WEB, p["number"]),
            "title": p["title"], "body": p["body"], "state": p["state"],
            "headRefName": p["head"], "headRefOid": sha,
            "baseRefName": p["base"], "baseRefOid": branch_sha(state, p["base"]),
            "mergedAt": "2026-01-01T00:00:00Z" if merged else None,
            "mergeCommit": {"oid": p["merge_sha"]} if merged else None,
            "closed": p["state"] != "OPEN", "isDraft": False,
            "mergeable": "UNKNOWN", "mergeStateStatus": "UNKNOWN",
            "statusCheckRollup": [rollup(c) for c in checks_for(state, sha)]}


def create_pr(state, head, base, title, body):
    head = head.split(":", 1)[-1]
    if not branch_sha(state, head) or not branch_sha(state, base):
        raise Fail("pull request create failed: GraphQL: Head sha can't be blank, "
                   "Base sha can't be blank (createPullRequest)")
    for p in state["prs"]:
        if p["state"] == "OPEN" and p["head"] == head and p["base"] == base:
            raise Fail('a pull request for branch "%s" into branch "%s" already exists:\n%s/pull/%d'
                       % (head, base, WEB, p["number"]))
    p = {"number": len(state["prs"]) + 1, "head": head, "base": base, "title": title,
         "body": body, "state": "OPEN", "head_sha": branch_sha(state, head), "merge_sha": None}
    state["prs"].append(p)
    return p


def advance(state, branch):
    old = branch_sha(state, branch)
    new = git(state, "commit-tree", old + "^{tree}", "-p", old, "-m", "pushed by someone else")
    git(state, "update-ref", "refs/heads/" + branch, new)


def merge_pr(state, p, match, message, method):
    if not state["permissions"]["push"]:
        raise Fail("GraphQL: %s does not have permission to merge (mergePullRequest)" % SLUG)
    if p["state"] != "OPEN":
        raise Fail("GraphQL: Pull Request is not mergeable (mergePullRequest)")
    if state.get("race_on_merge"):
        advance(state, p["head"])
    sha, base = head_sha(state, p), branch_sha(state, p["base"])
    if match is not None and match != sha:
        raise Fail("GraphQL: Head branch was modified. Review and try the merge again. "
                   "(mergePullRequest)")
    tree = git(state, "merge-tree", "--write-tree", base, sha, check=False)
    if tree is None:
        raise Fail("Pull request %s#%d is not mergeable: the merge commit cannot be cleanly "
                   "created." % (SLUG, p["number"]))
    parents = ["-p", base] + (["-p", sha] if method == "merge" else [])
    merged = git(state, "commit-tree", tree.splitlines()[0], *parents, "-m",
                 message or "Merge pull request #%d" % p["number"])
    git(state, "update-ref", "refs/heads/" + p["base"], merged)
    p.update(state="MERGED", head_sha=sha, merge_sha=merged)
    return merged


def close_pr(state, p):
    if p["state"] == "OPEN":
        p.update(head_sha=head_sha(state, p), state="CLOSED")


def cmd_pr(state, sub, args):
    if sub == "create":
        pos, o = parse(args, {"--head": ("-H", True), "--base": ("-B", True),
                              "--title": ("-t", True), "--body": ("-b", True),
                              "--body-file": ("-F", True), "--draft": ("-d", False)})
        body = one(o, "--body")
        if "--body-file" in o:
            body = read_file(one(o, "--body-file"))
        if None in (one(o, "--head"), one(o, "--base"), one(o, "--title"), body):
            raise Fail("must provide `--title` and `--body` (and, here, `--head` and `--base`) "
                       "when not running interactively")
        p = create_pr(state, one(o, "--head"), one(o, "--base"), one(o, "--title"), body)
        print("%s/pull/%d" % (WEB, p["number"]))
    elif sub == "list":
        pos, o = parse(args, {"--head": ("-H", True), "--base": ("-B", True),
                              "--state": ("-s", True), "--limit": ("-L", True),
                              "--json": (None, True), "--jq": ("-q", True)})
        wanted = one(o, "--state", "open").upper()
        found = [view(state, p) for p in reversed(state["prs"])
                 if (wanted == "ALL" or p["state"] == wanted)
                 and one(o, "--head", p["head"]) == p["head"]
                 and one(o, "--base", p["base"]) == p["base"]]
        if "--json" not in o:
            raise Fail("fake gh: pr list needs --json")
        emit([select(v, o) for v in found], o)
    elif sub == "view":
        pos, o = parse(args, {"--json": (None, True), "--jq": ("-q", True)})
        p = find_pr(state, pos[0] if pos else None)
        if "--json" not in o:
            raise Fail("fake gh: pr view needs --json")
        emit(select(view(state, p), o), o)
    elif sub == "merge":
        pos, o = parse(args, {"--merge": ("-m", False), "--squash": ("-s", False),
                              "--rebase": ("-r", False), "--match-head-commit": (None, True),
                              "--subject": ("-t", True), "--body": ("-b", True),
                              "--body-file": ("-F", True), "--delete-branch": ("-d", False),
                              "--auto": (None, False), "--admin": (None, False)})
        methods = [m for m in ("merge", "squash", "rebase") if "--" + m in o]
        if len(methods) != 1:
            raise Fail("--merge, --rebase, or --squash required when not running interactively")
        p = find_pr(state, pos[0] if pos else None)
        body = one(o, "--body")
        if "--body-file" in o:
            body = read_file(one(o, "--body-file"))
        message = "\n\n".join(x for x in (one(o, "--subject"), body) if x)
        merge_pr(state, p, one(o, "--match-head-commit"), message, methods[0])
        if "--delete-branch" in o:
            git(state, "update-ref", "-d", "refs/heads/" + p["head"])
    elif sub == "close":
        pos, o = parse(args, {"--comment": ("-c", True), "--delete-branch": ("-d", False)})
        close_pr(state, find_pr(state, pos[0] if pos else None))
    elif sub == "checks":
        pos, o = parse(args, {"--json": (None, True), "--jq": ("-q", True),
                              "--required": (None, False)})
        p = find_pr(state, pos[0] if pos else None)
        found = checks_for(state, head_sha(state, p))
        if not found:
            raise Fail("no checks reported on the '%s' branch" % p["head"])
        rows = [{"name": c["name"], "bucket": c["bucket"], "state": _PR_STATE[c["bucket"]],
                 "link": link(c), "workflow": "ci", "description": ""} for c in found]
        if "--json" in o:
            emit([select(r, o) for r in rows], o)
            return
        text = "".join("%s\t%s\t1s\t%s\n" % (r["name"], r["bucket"], r["link"]) for r in rows)
        buckets = {r["bucket"] for r in rows}
        if "fail" in buckets:
            raise Fail("", 1, text)
        if "pending" in buckets:
            raise Fail("", 8, text)
        sys.stdout.write(text)
    else:
        raise Fail("fake gh: unsupported command: pr %s" % sub, 2)


# --- workflow runs ------------------------------------------------------

def run_json(state, run_id):
    c = state["logs"][str(run_id)]
    pending = c["bucket"] == "pending"
    return {"databaseId": int(run_id), "name": c["name"], "workflowName": "ci",
            "displayTitle": c["name"], "headSha": c["sha"],
            "status": "in_progress" if pending else "completed",
            "conclusion": _CONCLUSION[c["bucket"]] or "",
            "url": "%s/actions/runs/%s" % (WEB, run_id)}


def cmd_run(state, sub, args):
    if sub == "view":
        pos, o = parse(args, {"--log-failed": (None, False), "--log": (None, False),
                              "--job": ("-j", True), "--json": (None, True),
                              "--jq": ("-q", True)})
        run_id = pos[0] if pos else str(int(one(o, "--job", "0")) - 100000)
        if run_id not in state["logs"]:
            raise Fail("failed to get run: HTTP 404: Not Found")
        c = state["logs"][run_id]
        if "--json" in o:
            data = run_json(state, run_id)
            data["jobs"] = [{"databaseId": int(run_id) + 100000, "name": c["name"],
                             "status": data["status"], "conclusion": data["conclusion"]}]
            emit(select(data, o), o)
        elif "--log" in o or ("--log-failed" in o and c["bucket"] in ("fail", "cancel")):
            if c["bucket"] == "pending":
                raise Fail("run %s is still in progress; logs will be available when it is "
                           "complete" % run_id)
            for line in c["log"].splitlines():
                print("%s\tstep\t%s" % (c["name"], line))
    elif sub == "list":
        pos, o = parse(args, {"--branch": ("-b", True), "--commit": ("-c", True),
                              "--limit": ("-L", True), "--json": (None, True),
                              "--jq": ("-q", True), "--workflow": ("-w", True)})
        ref = one(o, "--commit") or one(o, "--branch")
        if ref is None or "--json" not in o:
            raise Fail("fake gh: run list needs --commit or --branch, and --json")
        emit([select(run_json(state, c["run_id"]), o) for c in checks_for(state, ref)], o)
    else:
        raise Fail("fake gh: unsupported command: run %s" % sub, 2)


# --- gh api -------------------------------------------------------------

def set_field(body, key, value):
    """gh's nested syntax: a[b]=v, a[b][]=v, a[]."""
    parts = [key.split("[", 1)[0]] + re.findall(r"\[([^\]]*)\]", key)
    node = body
    for i, part in enumerate(parts[:-1]):
        empty = [] if parts[i + 1] == "" else {}
        if not isinstance(node.get(part), type(empty)):
            node[part] = empty
        node = node[part]
    if parts[-1] != "":
        node[parts[-1]] = value
    elif value is not None:
        node.append(value)


def typed(value):
    if value.startswith("@"):
        return read_file(value[1:])
    if value in ("true", "false", "null"):
        return json.loads(value)
    return int(value) if re.fullmatch(r"-?\d+", value) else value


def not_found():
    raise Fail("gh: Not Found (HTTP 404)")


def rest_pr(state, p):
    v = view(state, p)
    return {"number": p["number"], "html_url": v["url"], "title": p["title"], "body": p["body"],
            "state": "open" if p["state"] == "OPEN" else "closed",
            "merged": p["state"] == "MERGED", "merged_at": v["mergedAt"],
            "merge_commit_sha": p["merge_sha"],
            "head": {"ref": p["head"], "sha": v["headRefOid"]},
            "base": {"ref": p["base"], "sha": v["baseRefOid"]}}


def protection_api(state, method, branch, rest, body):
    if not state["permissions"]["admin"]:
        raise Fail("gh: Must have admin rights to Repository. (HTTP 403)")
    if not branch_sha(state, branch):
        raise Fail("gh: Branch not found (HTTP 404)")
    current = state["protection"].get(branch)
    if rest == "" and method == "PUT":
        required = ("required_status_checks", "enforce_admins",
                    "required_pull_request_reviews", "restrictions")
        missing = [k for k in required if k not in body]
        if missing:
            raise Fail('gh: Invalid request. "%s" wasn\'t supplied. (HTTP 422)' % missing[0])
        state["protection"][branch] = body
        return body
    if current is None:
        raise Fail("gh: Branch not protected (HTTP 404)")
    checks = current.get("required_status_checks")
    if method == "GET" and rest == "":
        return current
    if rest.startswith("/required_status_checks"):
        if checks is None:
            raise Fail("gh: Required status checks not enabled (HTTP 404)")
        if rest == "/required_status_checks":
            if method == "PATCH":
                checks.update(body)
            return checks
        if rest == "/required_status_checks/contexts":
            if method in ("POST", "PUT"):
                new = body.get("contexts", []) if isinstance(body, dict) else body
                old = checks.get("contexts", []) if method == "POST" else []
                checks["contexts"] = old + [c for c in new if c not in old]
            return checks.get("contexts", [])
    not_found()


def api(state, method, path, query, body):
    if path == "user":
        return {"login": "acme"}
    m = re.fullmatch(r"repos/(?:\{owner\}/\{repo\}|:owner/:repo|%s)(/.*)?" % SLUG, path)
    if not m:
        not_found()
    rest = m.group(1) or ""
    if rest == "":
        perms = state["permissions"]
        return {"full_name": SLUG, "default_branch": "main",
                "permissions": {"admin": perms["admin"], "maintain": perms["admin"],
                                "push": perms["push"], "triage": perms["push"], "pull": True}}
    m = re.fullmatch(r"/branches/(.+?)/protection(/.*)?", rest)
    if m:
        return protection_api(state, method, unquote(m.group(1)), m.group(2) or "", body)
    m = re.fullmatch(r"/git/(?:ref|refs|matching-refs)/heads/(.+)", rest)
    if m:
        branch = unquote(m.group(1))
        sha = branch_sha(state, branch)
        if not sha:
            not_found()
        if method == "DELETE":
            git(state, "update-ref", "-d", "refs/heads/" + branch)
            return None
        return {"ref": "refs/heads/" + branch, "object": {"sha": sha, "type": "commit"}}
    m = re.fullmatch(r"/commits/(.+)/(check-runs|status|statuses)", rest)
    if m:
        ref = unquote(m.group(1))
        sha = branch_sha(state, ref) or sha_of(state, ref)
        if not sha:
            raise Fail("gh: No commit found for the ref %s (HTTP 422)" % ref)
        if m.group(2) == "check-runs":
            runs = [rest_check(c) for c in checks_for(state, ref)]
            return {"total_count": len(runs), "check_runs": runs}
        if m.group(2) == "statuses":
            return []
        # Actions reports check runs, not commit statuses: GitHub says "pending" with none.
        return {"state": "pending", "total_count": 0, "statuses": [], "sha": sha}
    m = re.fullmatch(r"/actions/runs", rest)
    if m:
        ref = query.get("head_sha") or query.get("branch")
        runs = [run_json(state, c["run_id"]) for c in checks_for(state, ref)] if ref else []
        return {"total_count": len(runs), "workflow_runs": [
            {"id": r["databaseId"], "name": r["name"], "head_sha": r["headSha"],
             "status": r["status"], "conclusion": r["conclusion"] or None} for r in runs]}
    m = re.fullmatch(r"/actions/jobs/(\d+)/logs", rest)
    if m and str(int(m.group(1)) - 100000) in state["logs"]:
        return Raw(state["logs"][str(int(m.group(1)) - 100000)]["log"])
    if rest == "/pulls":
        if method == "POST":
            return rest_pr(state, create_pr(state, body["head"], body["base"], body["title"],
                                            body.get("body", "")))
        wanted = query.get("state", "open")
        head = query.get("head", "").split(":", 1)[-1]
        return [rest_pr(state, p) for p in reversed(state["prs"])
                if (not head or p["head"] == head)
                and (wanted == "all" or (p["state"] == "OPEN") == (wanted == "open"))]
    m = re.fullmatch(r"/pulls/(\d+)(/merge)?", rest)
    if m:
        p = find_pr(state, m.group(1))
        if m.group(2):
            if method != "PUT":
                if p["state"] != "MERGED":
                    not_found()
                return None
            message = "\n\n".join(x for x in (body.get("commit_title"),
                                              body.get("commit_message")) if x)
            sha = merge_pr(state, p, body.get("sha"), message, body.get("merge_method", "merge"))
            return {"sha": sha, "merged": True}
        if method == "PATCH" and body.get("state") == "closed":
            close_pr(state, p)
        return rest_pr(state, p)
    not_found()


class Raw(str):
    pass


def cmd_api(state, args):
    pos, o = parse(args, {"--method": ("-X", True), "--raw-field": ("-f", True),
                          "--field": ("-F", True), "--input": (None, True),
                          "--header": ("-H", True), "--jq": ("-q", True),
                          "--silent": (None, False), "--paginate": (None, False)})
    if len(pos) != 1:
        raise Fail("accepts 1 arg(s), received %d" % len(pos))
    url = urlsplit(pos[0].lstrip("/"))
    query = {k: v[-1] for k, v in parse_qs(url.query).items()}
    fields = {}
    for name, convert in (("--raw-field", str), ("--field", typed)):
        for item in o.get(name, []):
            key, eq, value = item.partition("=")
            set_field(fields, key, convert(value) if eq else None)
    body = fields
    if "--input" in o:
        body = json.loads(read_file(one(o, "--input")))
        query.update(fields)
    method = one(o, "--method", "POST" if fields or "--input" in o else "GET").upper()
    if method == "GET":
        query.update(body)
        body = {}
    data = api(state, method, url.path, query, body)
    if isinstance(data, Raw):
        sys.stdout.write(data)
    elif data is not None and "--silent" not in o:
        emit(data, o)


def dispatch(state, argv):
    if state.get("down"):
        raise Fail("error connecting to api.github.com\ncheck your internet connection")
    if state.get("signed_out"):
        raise Fail("You are not logged into any GitHub hosts. To log in, run: gh auth login",
                   1 if argv[:1] == ["auth"] else 4)
    if argv[:2] == ["auth", "status"]:
        parse(argv[2:], {"--hostname": ("-h", True), "--active": ("-a", False)})
        print("github.com\n  Logged in to github.com account acme (keyring)")
    elif argv[:1] == ["api"]:
        cmd_api(state, argv[1:])
    elif argv[:1] == ["pr"] and len(argv) > 1:
        cmd_pr(state, argv[1], argv[2:])
    elif argv[:1] == ["run"] and len(argv) > 1:
        cmd_run(state, argv[1], argv[2:])
    elif argv[:2] == ["repo", "view"]:
        pos, o = parse(argv[2:], {"--json": (None, True), "--jq": ("-q", True)})
        perms = state["permissions"]
        level = "ADMIN" if perms["admin"] else "WRITE" if perms["push"] else "READ"
        emit(select({"viewerPermission": level, "nameWithOwner": SLUG, "url": WEB,
                     "defaultBranchRef": {"name": "main"}}, o), o)
    else:
        raise Fail("fake gh: unsupported command: %s" % " ".join(argv), 2)


def main():
    path, argv = sys.argv[1], sys.argv[2:]
    with open(path) as f:
        state = json.load(f)
    state["calls"].append({"argv": argv, "user_env": os.environ.get("LEMMA_TEST_USER_ENV")})
    code = 0
    try:
        dispatch(state, argv)
    except Fail as e:
        sys.stdout.write(e.stdout)
        if str(e):
            print(e, file=sys.stderr)
        code = e.code
    finally:
        with open(path, "w") as f:
            json.dump(state, f, indent=1)
    sys.exit(code)


if __name__ == "__main__":
    main()
