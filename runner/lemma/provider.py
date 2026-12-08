"""Remote pull requests and CI through the user's authenticated CLI."""
from __future__ import annotations

import json
import re
from abc import ABC, abstractmethod
from functools import cached_property
from pathlib import Path
from typing import Optional, Union
from urllib.parse import quote, urlencode, urlsplit

from .proc import Supervisor

_TIMEOUT_S = 120
_HOSTS = {"github.com": "github", "gitlab.com": "gitlab"}


class ProviderError(Exception):
    pass


def _run(sup, repo, *argv, stdin=None):
    try:
        result = sup.run(list(argv), repo, timeout_s=_TIMEOUT_S, stdin=stdin)
    except OSError as exc:
        raise ProviderError(f"{argv[0]}: {exc}") from exc
    if result.timed_out:
        raise ProviderError(f"{argv[0]} timed out")
    return result


def _error(result, command):
    detail = result.stderr.strip() or result.stdout.strip()
    return ProviderError(detail or f"{command} failed ({result.exit_code})")


def _remote_target(url):
    if "://" not in url:
        match = re.fullmatch(r"(?:[^/@:]+@)?([^/:]+):(.+)", url)
        if not match:
            return "", ""
        url = f"ssh://{match[1]}/{match[2]}"
    try:
        parsed = urlsplit(url)
        return parsed.hostname or "", parsed.path.strip("/").removesuffix(".git")
    except ValueError:
        return "", ""


def detect(repo: Path, remote: str = "origin") -> Optional[str]:
    result = _run(Supervisor(), repo, "git", "remote", "get-url", "--", remote)
    if result.exit_code:
        return None
    return _HOSTS.get(_remote_target(result.stdout.strip())[0])


def _json(stdout):
    try:
        return json.loads(stdout)
    except ValueError as exc:
        raise ProviderError("invalid JSON from provider") from exc


def _ci_status(buckets):
    buckets = set(buckets)
    if buckets & {"fail", "cancel"}:
        return "red"
    if buckets - {"pass", "skipping"}:
        return "pending"
    return "green" if buckets else "none"


def _github_bucket(row):
    if row["status"] != "completed":
        return "pending"
    return "pass" if row["conclusion"] in {"success", "neutral", "skipped"} else "fail"


class Provider(ABC):
    def __init__(self, repo: Path, remote: str, sup: Supervisor):
        self.repo = repo
        self.remote = remote
        self.sup = sup

    def _run(self, *argv, stdin=None):
        return _run(self.sup, self.repo, *argv, stdin=stdin)

    def _command(self, *argv, stdin=None):
        result = self._run(*argv, stdin=stdin)
        if result.exit_code:
            raise _error(result, argv[0])
        return result.stdout

    @cached_property
    def _target(self):
        return _remote_target(self._command("git", "remote", "get-url", "--", self.remote).strip())

    def _branch_ref(self, branch):
        ref = f"refs/heads/{branch}"
        self._command("git", "check-ref-format", ref)
        return ref

    def push(self, branch: str) -> str:
        ref = self._branch_ref(branch)
        sha = self._command("git", "show-ref", "--verify", "--hash", ref).strip()
        self._command("git", "push", "--no-follow-tags", "--", self.remote, f"{sha}:{ref}")
        return sha

    def remote_sha(self, branch: str) -> Optional[str]:
        ref = self._branch_ref(branch)
        refs = self._command("git", "ls-remote", "--heads", "--", self.remote, ref)
        for line in refs.splitlines():
            sha, _, name = line.partition("\t")
            if name == ref:
                return sha
        return None

    def delete_branch(self, branch: str) -> None:
        self._command("git", "push", "--no-follow-tags", "--delete", "--", self.remote,
                      self._branch_ref(branch))

    def pr(self, number: int) -> dict:
        return self._pr_info(self._view(number))

    def merge(self, number: int, expected_head: str, message: str) -> str:
        row = self._view(number)
        if self._pr_info(row)["head_sha"] != expected_head:
            raise ProviderError("head moved")
        self._merge(number, row, expected_head, message)
        row = self._view(number)
        sha = self._merge_sha(row)
        if not self._pr_info(row)["merged"] or not sha:
            raise ProviderError("provider did not return a merge commit")
        return sha

    def open_pr(self, head: str, base: str, title: str, body: str) -> dict:
        row = self._find_open(head)
        if row is None:
            try:
                row = self._create(head, base, title, body)
            except ProviderError:
                row = self._find_open(head)
                if row is None:
                    raise
        info = self._pr_info(row)
        del info["merged"]
        return info

    @abstractmethod
    def ci(self, number_or_ref: Union[int, str]) -> tuple[str, str]:
        ...

    @abstractmethod
    def close(self, number: int) -> None:
        ...

    @abstractmethod
    def permissions(self) -> dict:
        ...

    @abstractmethod
    def require_check(self, branch: str, check: str) -> None:
        ...


class _GitHub(Provider):
    _fields = "number,url,headRefOid,state"

    def _gh_args(self, *args):
        host, path = self._target
        return ("gh", *args, "--repo", f"{host}/{path}") if host and path else ("gh", *args)

    def _api(self, endpoint="", *args, body=None):
        host, path = self._target
        slug = path if host and path else "{owner}/{repo}"
        flags = ("--hostname", host) if host else ()
        if body is not None:
            args = (*args, "--input", "-")
        return self._command("gh", "api", f"repos/{slug}{endpoint}", *flags, *args,
                             stdin=json.dumps(body) if body is not None else None)

    def _view(self, number):
        return _json(self._command(*self._gh_args(
            "pr", "view", str(number), "--json", f"{self._fields},baseRefName,mergeCommit")))

    def _pr_info(self, row):
        state = row["state"].lower()
        return dict(number=row["number"], url=row["url"], head_sha=row["headRefOid"],
                    state=state, merged=state == "merged")

    def _find_open(self, head):
        host, path = self._target
        if host and path:
            query = urlencode({"head": f"{path.split('/')[0]}:{head}", "state": "open"})
            rows = _json(self._api(f"/pulls?{query}"))
            return self._view(rows[0]["number"]) if rows else None
        rows = _json(self._command(*self._gh_args(
            "pr", "list", f"--head={head}", "--state", "open", "--json", self._fields)))
        return rows[0] if rows else None

    def _create(self, head, base, title, body):
        url = self._command(*self._gh_args(
            "pr", "create", f"--head={head}", f"--base={base}", f"--title={title}",
            "--body-file", "-"), stdin=body).strip()
        return self._view(url)

    def _merge(self, number, row, expected_head, message):
        if self._target[0]:
            base = quote(row["baseRefName"], safe="")
            if any(rule["type"] == "merge_queue"
                   for rule in self._api_rows(f"/rules/branches/{base}")):
                raise ProviderError("base branch requires a merge queue")
        subject, _, body = message.partition("\n")
        body = body.lstrip("\n")
        result = self._run(*self._gh_args(
            "pr", "merge", str(number), "--merge", "--match-head-commit", expected_head,
            f"--subject={subject}", f"--body={body}"))
        if result.exit_code:
            if "head branch was modified" in result.stderr.lower():
                raise ProviderError("head moved")
            raise _error(result, "gh pr merge")

    def _merge_sha(self, row):
        return (row.get("mergeCommit") or {}).get("oid")

    def close(self, number: int) -> None:
        self._command(*self._gh_args("pr", "close", str(number)))

    def permissions(self) -> dict:
        permissions = _json(self._api()).get("permissions") or {}
        return {"push": bool(permissions.get("push")), "admin": bool(permissions.get("admin"))}

    def require_check(self, branch: str, check: str) -> None:
        endpoint = f"/branches/{quote(branch, safe='')}/protection"
        required = {"strict": False, "contexts": [check]}
        try:
            protection = _json(self._api(endpoint))
        except ProviderError as exc:
            if "branch not protected" not in str(exc).lower():
                raise
            self._api(endpoint, "--method", "PUT", body={
                "required_status_checks": required, "enforce_admins": None,
                "required_pull_request_reviews": None, "restrictions": None,
                "allow_force_pushes": False, "allow_deletions": False,
            })
            return
        checks = protection.get("required_status_checks")
        if checks is None:
            self._api(f"{endpoint}/required_status_checks", "--method", "PATCH", body=required)
        elif (check not in (checks.get("contexts") or [])
              and all(row["context"] != check for row in checks.get("checks") or [])):
            self._api(f"{endpoint}/required_status_checks/contexts", "--method", "POST",
                      body={"contexts": [check]})

    def ci(self, number_or_ref: Union[int, str]) -> tuple[str, str]:
        if isinstance(number_or_ref, int):
            result = self._run(*self._gh_args(
                "pr", "checks", str(number_or_ref), "--json", "bucket,link"))
            if result.exit_code == 1 and "no checks reported on the " in result.stderr.lower():
                return "none", ""
            if result.exit_code not in (0, 1, 8) or not result.stdout.strip():
                raise _error(result, "gh pr checks")
            rows = _json(result.stdout)
        else:
            endpoint = f"/commits/{quote(number_or_ref, safe='')}"
            rows = [dict(bucket=_github_bucket(run), link=run["details_url"])
                    for run in self._api_rows(f"{endpoint}/check-runs", "check_runs")]
            buckets = {"success": "pass", "failure": "fail", "error": "fail"}
            rows.extend(dict(bucket=buckets.get(status["state"], "pending"),
                             link=status["target_url"])
                        for status in self._api_rows(f"{endpoint}/status", "statuses"))
        status = _ci_status(row["bucket"] for row in rows)
        runs = {}
        for row in rows:
            if row["bucket"] not in {"fail", "cancel"}:
                continue
            path = urlsplit(row["link"] or "").path
            match = re.search(r"/actions/runs/(\d+)(?:/job/(\d+))?", path)
            if match:
                runs.setdefault(match[1], set()).add(match[2])
        logs = []
        for run, jobs in runs.items():
            try:
                logs.append(self._command(*self._gh_args("run", "view", run, "--log-failed")))
            except ProviderError:
                if None in jobs:
                    raise
                for job in sorted(jobs):
                    logs.append(self._api(f"/actions/jobs/{job}/logs"))
        return status, "\n".join(filter(None, logs))

    def _api_rows(self, endpoint, key=None):
        page = 1
        while True:
            data = _json(self._api(f"{endpoint}?per_page=100&page={page}"))
            rows = data[key] if key else data
            yield from rows
            if len(rows) < 100:
                return
            page += 1


class _GitLab(Provider):
    @cached_property
    def _lab_target(self):
        host, path = self._target
        if not host or not path:
            raise ProviderError("GitLab remote must identify a project")
        return host, path

    def _glab_args(self, *args):
        host, path = self._lab_target
        return "glab", *args, "--repo", f"https://{host}/{path}"

    def _api(self, endpoint="", project=None, paginate=False):
        host, path = self._lab_target
        args = ("--paginate", "--output", "ndjson") if paginate else ()
        project = str(project) if project is not None else quote(path, safe="")
        stdout = self._command("glab", "api", f"projects/{project}{endpoint}",
                               "--hostname", host, *args)
        if paginate:
            return [_json(line) for line in stdout.splitlines() if line.strip()]
        return _json(stdout)

    def _view(self, number):
        return _json(self._command(*self._glab_args("mr", "view", str(number), "--output", "json")))

    def _pr_info(self, row):
        state = "open" if row["state"] == "opened" else row["state"]
        return dict(number=row["iid"], url=row["web_url"], head_sha=row["sha"],
                    state=state, merged=state == "merged")

    def _find_open(self, head):
        project = self._api()["id"]
        query = urlencode({"state": "opened", "source_branch": head, "scope": "all"})
        for row in self._api(f"/merge_requests?{query}", project=project, paginate=True):
            if row["source_project_id"] == project:
                return row
        return None

    def _create(self, head, base, title, body):
        self._command(*self._glab_args(
            "mr", "create", f"--source-branch={head}", f"--target-branch={base}",
            f"--title={title}", "--description-file", "-", "--yes"), stdin=body)
        row = self._find_open(head)
        if row is None:
            raise ProviderError("GitLab did not return the open merge request")
        return row

    def _merge(self, number, row, expected_head, message):
        result = self._run(*self._glab_args(
            "mr", "merge", str(number), "--sha", expected_head, f"--message={message}",
            "--auto-merge=false", "--remove-source-branch=false", "--yes"))
        if result.exit_code:
            if "sha does not match head" in result.stderr.lower():
                raise ProviderError("head moved")
            raise _error(result, "glab mr merge")

    def _merge_sha(self, row):
        return row.get("merge_commit_sha") or row.get("squash_commit_sha") or row["sha"]

    def close(self, number: int) -> None:
        self._command(*self._glab_args("mr", "close", str(number)))

    def permissions(self) -> dict:
        permissions = self._api().get("permissions") or {}
        level = max((permissions.get(key) or {}).get("access_level", 0)
                    for key in ("project_access", "group_access"))
        return {"push": level >= 30, "admin": level >= 40}

    def require_check(self, branch: str, check: str) -> None:
        raise ProviderError("GitLab cannot require a named CI job on one branch")

    def ci(self, number_or_ref: Union[int, str]) -> tuple[str, str]:
        if isinstance(number_or_ref, int):
            row = self._view(number_or_ref)
            pipeline = row.get("head_pipeline")
            if not pipeline or pipeline["sha"] != row["sha"]:
                source = row["source_project_id"]
                pipeline = self._pipeline(row["sha"], row["source_branch"], source) if source else None
        elif re.fullmatch(r"[a-fA-F0-9]{40}|[a-fA-F0-9]{64}", number_or_ref):
            pipeline = self._pipeline(number_or_ref)
        else:
            sha = self.remote_sha(number_or_ref)
            pipeline = self._pipeline(sha, number_or_ref) if sha else None
        if not pipeline:
            return "none", ""
        state = pipeline["status"]
        if state in {"success", "skipped"}:
            return "green", ""
        if state not in {"failed", "canceled"}:
            return "pending", ""
        jobs = self._api(f"/pipelines/{pipeline['id']}/jobs?scope[]=failed",
                         project=pipeline.get("project_id"), paginate=True)
        logs = [self._command(*self._glab_args("ci", "trace", job["web_url"])) for job in jobs]
        return "red", "\n".join(filter(None, logs))

    def _pipeline(self, sha, ref=None, project=None):
        filters = {"sha": sha, "per_page": 1}
        if ref is not None:
            filters["ref"] = ref
        rows = self._api(f"/pipelines?{urlencode(filters)}", project=project)
        return rows[0] if rows else None


def get(provider: str, repo: Path, remote: str, sup: Supervisor) -> Provider:
    if provider == "github":
        return _GitHub(repo, remote, sup)
    if provider == "gitlab":
        return _GitLab(repo, remote, sup)
    raise ProviderError(f"unsupported provider: {provider}")
