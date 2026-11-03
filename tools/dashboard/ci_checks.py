"""One commit's CI results from every source the organization can read
(auto-f8tm8; design graph://96a69f45-524, UC2 and UC3).

GitHub offers no Checks permission for fine-grained tokens, so ``gh pr
checks``, the GitHub check-runs API and GraphQL ``statusCheckRollup`` all
answer 403 to the member's token (graph://9451355b-790). The checks a pull
request shows are instead read here from the sources its repository's
``autonomy.github.ci-source`` row names, merged by the head commit:

- ``statuses``: GitHub commit statuses (``statuses`` permission);
- ``actions``: GitHub Actions runs and their jobs (``actions`` permission),
  a different API from check runs;
- ``circleci``: CircleCI's API with the read-only token in the organization's
  audited vault entry ``<org>:circleci.token``, opened here and never released
  to a session;
- ``check_runs``: GitHub check runs, for a credential that can read them.

The gh broker serves ``gh pr checks`` (and ``--watch``) from :func:`serve`;
the worktree monitor's pull-request tracking reads :func:`tracking_checks`.
"""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import time
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

import httpx

from tools.graph.schemas.github_ci_source import CIRCLECI_ENTRY

logger = logging.getLogger(__name__)

CIRCLECI_API = "https://circleci.com/api/v2"
DEFAULT_INTERVAL_S = 10
#: Each watch poll costs a handful of GitHub and CircleCI calls.
MIN_INTERVAL_S = 5
#: Test seam: CircleCI calls go through this transport when set.
_transport: httpx.BaseTransport | None = None

#: ``gh pr checks --json`` fields.
JSON_FIELDS = ("bucket", "completedAt", "description", "event", "link", "name",
               "startedAt", "state", "workflow")
_STATE = {"pass": "SUCCESS", "fail": "FAILURE", "pending": "PENDING",
          "skipping": "SKIPPED", "cancel": "CANCELLED"}


class CiError(Exception):
    """A source could not be read."""


@dataclass
class Check:
    name: str
    bucket: str                 # pass | fail | pending | skipping | cancel (gh's buckets)
    source: str
    link: str = ""
    description: str = ""
    workflow: str = ""
    started_at: str = ""
    completed_at: str = ""
    event: str = ""

    def to_json(self) -> dict:
        return {"bucket": self.bucket, "completedAt": self.completed_at,
                "description": self.description, "event": self.event, "link": self.link,
                "name": self.name, "startedAt": self.started_at,
                "state": _STATE[self.bucket], "workflow": self.workflow}


# ---------------------------------------------------------------- configuration

def sources_for(slug: str, org: str) -> tuple[str, ...]:
    """The CI sources the repository's row names, or the default."""
    from tools.graph import settings_ops
    from tools.graph.schemas.github_ci_source import DEFAULT_SOURCES, SET_ID, SOURCES

    try:
        row = settings_ops.read_set_key(SET_ID, slug.lower(), org=org, peers=[])
    except Exception:
        logger.warning("ci_checks: could not read %s for %s in %s", SET_ID, slug, org,
                       exc_info=True)
        row = None
    payload = (row or {}).get("payload") or {}
    sources = tuple(s for s in (payload.get("sources") or ()) if s in SOURCES)
    return sources or DEFAULT_SOURCES


def vault_token(entry: str, org: str) -> str:
    """The value of audited vault entry *entry* in *org*; raises CiError."""
    from tools.graph import settings_ops
    from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

    try:
        row = settings_ops.read_set_key(VAULT_AUDITED_SET_ID, entry, org=org, peers=[])
    except Exception as exc:
        raise CiError(f"reading vault entry {entry} failed ({type(exc).__name__})") from None
    if row is None:
        raise CiError(f"vault entry {entry} is not in this member's vault for {org}")
    if row.get("vault_error") is not None:
        reason = (row["vault_error"] or {}).get("reason") or "unopened"
        raise CiError(f"the vault did not open {entry} ({reason}); unlock the vault")
    token = ((row.get("payload") or {}).get("value") or "").strip()
    if not token:
        raise CiError(f"the vault released no value for {entry}")
    return token


# ---------------------------------------------------------------- sources

def _github_bucket(status: str, conclusion: str) -> str:
    if status != "completed":
        return "pending"
    if conclusion == "success":
        return "pass"
    if conclusion == "cancelled":
        return "cancel"
    if conclusion in ("skipped", "neutral"):
        return "skipping"
    return "fail"


def read_statuses(gh_api, slug: str, sha: str) -> list[Check]:
    data = gh_api(f"repos/{slug}/commits/{sha}/status?per_page=100")
    bucket = {"success": "pass", "failure": "fail", "error": "fail"}
    return [Check(name=s.get("context") or "(status)", bucket=bucket.get(s.get("state"), "pending"),
                  source="statuses", link=s.get("target_url") or "",
                  description=s.get("description") or "", started_at=s.get("created_at") or "",
                  completed_at=(s.get("updated_at") or "") if s.get("state") != "pending" else "")
            for s in data.get("statuses") or []]


def read_actions(gh_api, slug: str, sha: str) -> list[Check]:
    runs = gh_api(f"repos/{slug}/actions/runs?head_sha={sha}&per_page=100").get("workflow_runs") or []
    out = []
    for run in runs:
        jobs = gh_api(f"repos/{slug}/actions/runs/{run['id']}/jobs?per_page=100").get("jobs") or []
        for job in jobs:
            out.append(Check(
                name=job.get("name") or "(job)",
                bucket=_github_bucket(job.get("status") or "", job.get("conclusion") or ""),
                source="actions", link=job.get("html_url") or "",
                workflow=run.get("name") or "", event=run.get("event") or "",
                started_at=job.get("started_at") or "", completed_at=job.get("completed_at") or ""))
    return out


def read_check_runs(gh_api, slug: str, sha: str) -> list[Check]:
    runs = gh_api(f"repos/{slug}/commits/{sha}/check-runs?per_page=100").get("check_runs") or []
    return [Check(name=r.get("name") or "(check)",
                  bucket=_github_bucket(r.get("status") or "", r.get("conclusion") or ""),
                  source="check_runs", link=r.get("html_url") or "",
                  description=((r.get("output") or {}).get("title") or ""),
                  started_at=r.get("started_at") or "", completed_at=r.get("completed_at") or "")
            for r in runs]


_CIRCLECI_BUCKET = {
    "success": "pass", "failed": "fail", "failing": "fail", "error": "fail",
    "infrastructure_fail": "fail", "timedout": "fail", "unauthorized": "fail",
    "canceled": "cancel", "terminated-unknown": "cancel",
    "not_run": "skipping", "retried": "skipping",
}
#: A workflow in one of these states has finished: its jobs still blocked
#: behind a failed one will never run.
_CIRCLECI_WORKFLOW_DONE = frozenset({"success", "failed", "error", "canceled", "unauthorized",
                                     "not_run"})


def read_circleci(token: str, slug: str, sha: str, branches: list[str]) -> list[Check]:
    """The jobs of the newest CircleCI pipeline built for *sha*, looked up on
    each of *branches* in turn (a fork's pull request builds as ``pull/<n>``)."""
    project = f"gh/{slug}"
    with httpx.Client(base_url=CIRCLECI_API, headers={"Circle-Token": token}, timeout=30,
                      transport=_transport) as c:
        def get(path, **params):
            resp = c.get(path, params=params)
            if resp.status_code >= 300:
                raise CiError(f"CircleCI {path} answered HTTP {resp.status_code}")
            return resp.json()

        pipeline = None
        for branch in branches:
            items = get(f"/project/{project}/pipeline", branch=branch).get("items") or []
            pipeline = next((p for p in items if (p.get("vcs") or {}).get("revision") == sha), None)
            if pipeline:
                break
        if pipeline is None:
            return []
        workflows: dict[str, dict] = {}
        for wf in get(f"/pipeline/{pipeline['id']}/workflow").get("items") or []:
            # A rerun adds a workflow of the same name to the pipeline: the newest counts.
            if (wf.get("created_at") or "") >= (workflows.get(wf.get("name"), {}).get("created_at") or ""):
                workflows[wf.get("name")] = wf
        out = []
        base = f"https://app.circleci.com/pipelines/{project}/{pipeline.get('number')}/workflows"
        for name, wf in workflows.items():
            done = wf.get("status") in _CIRCLECI_WORKFLOW_DONE
            for job in get(f"/workflow/{wf['id']}/job").get("items") or []:
                number = job.get("job_number")
                status = job.get("status") or ""
                bucket = _CIRCLECI_BUCKET.get(status, "skipping" if done else "pending")
                out.append(Check(
                    name=job.get("name") or "(job)", bucket=bucket,
                    source="circleci", workflow=name or "", event="push",
                    link=f"{base}/{wf['id']}" + (f"/jobs/{number}" if number else ""),
                    description="" if status in _CIRCLECI_BUCKET else status.replace("_", " "),
                    started_at=job.get("started_at") or "", completed_at=job.get("stopped_at") or ""))
        return out


def collect(gh_api, slug: str, sha: str, *, org: str, branches: list[str],
            sources: tuple[str, ...] | None = None,
            circleci_token: Callable[[str, str], str] = vault_token) -> tuple[list[Check], list[str]]:
    """Every check of *sha* from the repository's sources: ``(checks, errors)``,
    one error line per source that could not be read."""
    if sources is None:
        sources = sources_for(slug, org)
    checks: list[Check] = []
    errors: list[str] = []
    for source in sources:
        try:
            if source == "statuses":
                checks += read_statuses(gh_api, slug, sha)
            elif source == "actions":
                checks += read_actions(gh_api, slug, sha)
            elif source == "check_runs":
                checks += read_check_runs(gh_api, slug, sha)
            elif source == "circleci":
                # Always the organization's own entry: the row never names one.
                checks += read_circleci(circleci_token(f"{org}:{CIRCLECI_ENTRY}", org), slug, sha,
                                        branches)
        except (CiError, httpx.HTTPError, KeyError, ValueError) as exc:
            errors.append(f"{source}: {exc}")
    checks.sort(key=lambda c: (c.workflow.casefold(), c.name.casefold()))
    return checks, errors


# ---------------------------------------------------------------- gh pr checks

def _elapsed(c: Check) -> str:
    """gh's elapsed column: a Go duration in whole seconds, ``0`` when unknown."""
    try:
        start = datetime.fromisoformat(c.started_at.replace("Z", "+00:00"))
        end = datetime.fromisoformat(c.completed_at.replace("Z", "+00:00"))
    except ValueError:
        return "0"
    seconds = max(0, int((end - start).total_seconds()))
    h, rest = divmod(seconds, 3600)
    m, s = divmod(rest, 60)
    return (f"{h}h{m}m{s}s" if h else f"{m}m{s}s" if m else f"{s}s") if seconds else "0"


def table(checks: list[Check]) -> str:
    """gh pr checks' output to a pipe: name, bucket (a cancelled check prints
    as ``fail``, as gh's does), elapsed, link, description."""
    return "".join(f"{c.name}\t{'fail' if c.bucket == 'cancel' else c.bucket}\t{_elapsed(c)}"
                   f"\t{c.link}\t{c.description}\n" for c in checks)


def exit_code(checks: list[Check]) -> int:
    """gh's: 1 when any check failed, 8 while any is pending, else 0."""
    if any(c.bucket == "fail" for c in checks):
        return 1
    if any(c.bucket == "pending" for c in checks):
        return 8
    return 0


def _jq(data: Any, expr: str) -> tuple[int, bytes, str]:
    jq = shutil.which("jq")
    if not jq:
        return 1, b"", "--jq needs jq, which this dashboard does not have: use --json and parse it\n"
    proc = subprocess.run([jq, "-r", expr], input=json.dumps(data).encode(),
                          capture_output=True, timeout=30)
    return proc.returncode, proc.stdout, proc.stderr.decode(errors="replace")


def serve(parsed, *, slug: str, org: str, gh_view: Callable[[str], dict], gh_api,
          watch_timeout: int, sleep: Callable[[float], None] = time.sleep,
          clock: Callable[[], float] = time.monotonic,
          collect_fn=collect) -> tuple[int, bytes, str]:
    """Answer one ``gh pr checks`` from the CI sources: ``(rc, stdout, stderr)``.

    *gh_view(ref)* returns the pull request's ``number``, ``headRefOid`` and
    ``headRefName``; *parsed* is the broker's parse of the command line."""
    if parsed.has("-t", "--template"):
        return 1, b"", "gh pr checks --template is not served through the dashboard: use --json\n"
    if parsed.has("--required"):
        return 1, b"", ("gh pr checks --required is not served through the dashboard: the "
                        "member's token cannot read which checks branch protection requires\n")
    fields = None
    if parsed.has("--json"):
        fields = [f.strip() for v in parsed.values("--json") for f in v.split(",") if f.strip()]
        unknown = [f for f in fields if f not in JSON_FIELDS]
        if unknown:
            return 1, b"", (f"Unknown JSON field: {', '.join(unknown)}\n"
                            f"Available fields:\n  " + "\n  ".join(JSON_FIELDS) + "\n")
    watch = parsed.has("--watch")
    fail_fast = parsed.has("--fail-fast")
    try:
        interval = max(MIN_INTERVAL_S, int((parsed.values("-i", "--interval") or [DEFAULT_INTERVAL_S])[-1]))
    except ValueError:
        return 1, b"", "invalid --interval\n"
    ref = parsed.positionals[0] if parsed.positionals else ""
    deadline = clock() + watch_timeout
    while True:
        try:
            pr = gh_view(ref)
        except CiError as exc:
            return 1, b"", f"{exc}\n"
        sha, branch, number = pr.get("headRefOid") or "", pr.get("headRefName") or "", pr.get("number")
        checks, errors = collect_fn(gh_api, slug, sha, org=org,
                                    branches=[b for b in (branch, f"pull/{number}") if b])
        err = "".join(f"checks source unavailable: {e}\n" for e in errors)
        rc = exit_code(checks)
        pending = any(c.bucket == "pending" for c in checks)
        # A watch waits through no checks yet (CI has not started) and pending
        # ones; --fail-fast ends it at the first failure.
        if not watch or (checks and not pending) or (fail_fast and rc == 1):
            break
        if clock() + interval > deadline:
            return 124, table(checks).encode(), err + (
                f"gh (dashboard broker): stopped watching after {watch_timeout} s with checks "
                "still pending: run it again to keep watching\n")
        sleep(interval)
    if not checks:
        return 1, b"", err + f"no checks reported on the '{branch}' branch\n"
    if fields is not None:
        data = [{k: v for k, v in c.to_json().items() if k in fields} for c in checks]
        jq = parsed.values("-q", "--jq")
        if jq:
            code, out, jq_err = _jq(data, jq[-1])
            return code, out, err + jq_err
        return 0, (json.dumps(data, indent=2) + "\n").encode(), err
    return rc, table(checks).encode(), err


# ---------------------------------------------------------------- pull-request tracking

def tracking_checks(checks: list[Check]) -> list[dict]:
    """The worktree monitor's check entries: ``{id, label, status, detail}`` with
    status pass / fail / running / pending; skipped checks drop out."""
    out = []
    for c in checks:
        if c.bucket == "skipping":
            continue
        status = {"pass": "pass", "fail": "fail", "cancel": "fail"}.get(
            c.bucket, "running" if c.started_at else "pending")
        entry = {"id": f"{c.source}:{c.workflow}:{c.name}", "label": c.name, "status": status}
        if c.description:
            entry["detail"] = c.description[:500]
        out.append(entry)
    return out


def gh_api_with(token: str, slug: str):
    """A ``gh api`` GET reader running through the broker's sandboxed gh with *token*."""
    from tools.dashboard import gh_broker

    def gh_api(path: str) -> dict:
        code, out, err, _ = gh_broker.execute(["api", path], files={}, slug=slug, token=token)
        if code:
            raise CiError(f"GitHub {path.split('?')[0]}: {err.strip()[:300]}")
        return json.loads(out or b"{}")

    return gh_api


def read_for_tracking(slug: str, sha: str, branch: str, number: str, *, org: str) -> list[dict] | None:
    """The tracked pull request's checks, or None when no source could be read."""
    from agents.capabilities.github.service import github_token_for_owner

    try:
        token = github_token_for_owner(slug.split("/")[0], org=org)
    except Exception:
        logger.warning("ci_checks: no GitHub token for %s in %s", slug, org, exc_info=True)
        return None
    checks, errors = collect(gh_api_with(token, slug), slug, sha, org=org,
                             branches=[b for b in (branch, f"pull/{number}") if b])
    for e in errors:
        logger.warning("ci_checks: %s %s: %s", slug, sha[:12], e)
    if errors and not checks:
        return None
    return tracking_checks(checks)
