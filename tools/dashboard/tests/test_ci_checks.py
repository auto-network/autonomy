"""CI results from the sources a fine-grained token's organization can read
(tools/dashboard/ci_checks.py, auto-f8tm8): GitHub commit statuses, GitHub
Actions runs and jobs, and CircleCI with its own vaulted token, merged by the
head commit and served as ``gh pr checks``."""
from __future__ import annotations

import json

import httpx
import pytest

from tools.dashboard import ci_checks as cc
from tools.dashboard import gh_broker as gb

SHA = "a" * 40
SLUG = "acme/app"


def gh_api_from(routes: dict):
    """A ``gh api`` reader answering from *routes* (path without query -> body)."""
    seen = []

    def gh_api(path):
        seen.append(path)
        key = path.split("?")[0]
        if key not in routes:
            raise cc.CiError(f"GitHub {key}: HTTP 403: Resource not accessible by personal access token")
        return routes[key]

    gh_api.seen = seen
    return gh_api


STATUSES = {f"repos/{SLUG}/commits/{SHA}/status": {"statuses": [
    {"context": "jenkins/build", "state": "success", "target_url": "https://ci/1",
     "description": "ok", "created_at": "2026-11-03T10:00:00Z", "updated_at": "2026-11-03T10:01:30Z"},
    {"context": "jenkins/lint", "state": "pending", "created_at": "2026-11-03T10:00:00Z"},
]}}

ACTIONS = {
    f"repos/{SLUG}/actions/runs": {"workflow_runs": [{"id": 7, "name": "CI", "event": "pull_request"}]},
    f"repos/{SLUG}/actions/runs/7/jobs": {"jobs": [
        {"name": "test", "status": "completed", "conclusion": "failure", "html_url": "https://gh/j/1",
         "started_at": "2026-11-03T10:00:00Z", "completed_at": "2026-11-03T10:02:05Z"},
        {"name": "docs", "status": "completed", "conclusion": "skipped"},
        {"name": "build", "status": "in_progress", "started_at": "2026-11-03T10:00:00Z"},
    ]},
}


def circleci(monkeypatch, *, revision=SHA, seen=None):
    def handler(request: httpx.Request) -> httpx.Response:
        if seen is not None:
            seen.append((request.url.path, dict(request.url.params),
                         request.headers.get("Circle-Token")))
        path = request.url.path.removeprefix("/api/v2")
        if path == f"/project/gh/{SLUG}/pipeline":
            if request.url.params["branch"] != "feature":
                return httpx.Response(200, json={"items": []})
            return httpx.Response(200, json={"items": [
                {"id": "p-new", "number": 12, "vcs": {"revision": "b" * 40}},
                {"id": "p-mine", "number": 11, "vcs": {"revision": revision}},
            ]})
        if path == "/pipeline/p-mine/workflow":
            return httpx.Response(200, json={"items": [
                {"id": "w-old", "name": "build_test", "created_at": "2026-11-03T10:00:00Z"},
                {"id": "w-rerun", "name": "build_test", "created_at": "2026-11-03T11:00:00Z"},
            ]})
        if path == "/workflow/w-rerun/job":
            return httpx.Response(200, json={"items": [
                {"name": "unit", "status": "success", "job_number": 501,
                 "started_at": "2026-11-03T11:00:00Z", "stopped_at": "2026-11-03T11:10:00Z"},
                {"name": "e2e", "status": "running", "job_number": 502,
                 "started_at": "2026-11-03T11:00:00Z"},
                {"name": "hold", "status": "on_hold"},
            ]})
        return httpx.Response(404)

    monkeypatch.setattr(cc, "_transport", httpx.MockTransport(handler))


def collect(gh_api, sources, entries=None):
    def circleci_token(entry, org):
        if entries is not None:
            entries.append((entry, org))
        return "circle-token"

    return cc.collect(gh_api, SLUG, SHA, org="acme-org", branches=["feature", "pull/5"],
                      sources=sources, circleci_token=circleci_token)


# ---------------------------------------------------------------- sources

def test_commit_statuses_read_as_checks():
    checks, errors = collect(gh_api_from(STATUSES), ("statuses",))
    assert errors == []
    assert [(c.name, c.bucket, cc._elapsed(c)) for c in checks] == [
        ("jenkins/build", "pass", "1m30s"), ("jenkins/lint", "pending", "0")]


def test_actions_runs_read_as_their_jobs():
    checks, errors = collect(gh_api_from(ACTIONS), ("actions",))
    assert errors == []
    assert [(c.workflow, c.name, c.bucket, c.event) for c in checks] == [
        ("CI", "build", "pending", "pull_request"), ("CI", "docs", "skipping", "pull_request"),
        ("CI", "test", "fail", "pull_request")]


def test_circleci_reads_the_newest_workflows_of_the_pipeline_built_for_the_commit(monkeypatch):
    seen = []
    circleci(monkeypatch, seen=seen)
    checks, errors = collect(gh_api_from({}), ("circleci",))
    assert errors == []
    assert [(c.name, c.bucket) for c in checks] == [("e2e", "pending"), ("hold", "pending"),
                                                    ("unit", "pass")]
    unit = next(c for c in checks if c.name == "unit")
    assert unit.link == "https://app.circleci.com/pipelines/gh/acme/app/11/workflows/w-rerun/jobs/501"
    assert cc._elapsed(unit) == "10m0s"
    assert next(c for c in checks if c.name == "hold").description == "on hold"
    # The CircleCI token is sent to CircleCI only, in its own header.
    assert {token for _, _, token in seen} == {"circle-token"}


def test_a_failed_circleci_workflow_ends_its_blocked_jobs(monkeypatch):
    """Jobs behind a failed one stay ``blocked`` in a workflow that has
    finished: they will never run, so they must not keep a watch pending."""
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v2")
        if path.endswith("/pipeline"):
            return httpx.Response(200, json={"items": [{"id": "p", "number": 3,
                                                        "vcs": {"revision": SHA}}]})
        if path == "/pipeline/p/workflow":
            return httpx.Response(200, json={"items": [
                {"id": "w", "name": "ci", "status": "failed", "created_at": "t"},
                {"id": "w2", "name": "deploy", "status": "running", "created_at": "t"}]})
        if path == "/workflow/w/job":
            return httpx.Response(200, json={"items": [
                {"name": "unit", "status": "failed", "job_number": 1},
                {"name": "e2e", "status": "blocked"}]})
        return httpx.Response(200, json={"items": [{"name": "push", "status": "blocked"}]})

    monkeypatch.setattr(cc, "_transport", httpx.MockTransport(handler))
    checks, _ = collect(gh_api_from({}), ("circleci",))
    assert [(c.workflow, c.name, c.bucket) for c in checks] == [
        ("ci", "e2e", "skipping"), ("ci", "unit", "fail"), ("deploy", "push", "pending")]


def test_circleci_reads_the_organizations_own_vault_entry(monkeypatch):
    circleci(monkeypatch)
    entries = []
    collect(gh_api_from({}), ("circleci",), entries)
    assert entries == [("acme-org:circleci.token", "acme-org")]


def test_a_missing_circleci_entry_is_reported_at_read_time(monkeypatch):
    from tools.graph import settings_ops
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: None)
    checks, errors = cc.collect(gh_api_from(STATUSES), SLUG, SHA, org="acme-org",
                                branches=["feature"], sources=("statuses", "circleci"))
    assert {c.source for c in checks} == {"statuses"}
    assert errors == ["circleci: vault entry acme-org:circleci.token is not in this "
                      "member's vault for acme-org"]


def test_sources_merge_and_an_unreadable_one_is_reported_not_fatal(monkeypatch):
    circleci(monkeypatch)
    checks, errors = collect(gh_api_from({**STATUSES}), ("statuses", "check_runs", "circleci"))
    assert {c.source for c in checks} == {"statuses", "circleci"}
    assert len(errors) == 1 and errors[0].startswith("check_runs:") and "403" in errors[0]


def test_a_repository_without_a_row_reads_statuses_and_actions(monkeypatch):
    from tools.graph import settings_ops
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: None)
    assert cc.sources_for(SLUG, "acme-org") == ("statuses", "actions")


def test_a_row_names_the_sources(monkeypatch):
    from tools.graph import settings_ops
    seen = {}

    def read_set_key(set_id, key, *, org, peers):
        seen.update(set_id=set_id, key=key, org=org)
        return {"payload": {"sources": ["circleci", "statuses"]}}

    monkeypatch.setattr(settings_ops, "read_set_key", read_set_key)
    assert cc.sources_for("Acme/App", "acme-org") == ("circleci", "statuses")
    assert seen == {"set_id": "autonomy.github.ci-source", "key": "acme/app", "org": "acme-org"}


# ---------------------------------------------------------------- gh pr checks

class Clock:
    def __init__(self):
        self.t = 0.0

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += s


def serve(argv, rounds, *, timeout=600, clock=None):
    """Serve ``gh pr checks`` with *rounds*: the checks each read returns in turn."""
    clock = clock or Clock()
    reads = iter(rounds)

    def fake_collect(gh_api, slug, sha, *, org, branches):
        assert (slug, sha, org, branches) == (SLUG, SHA, "acme-org", ["feature", "pull/5"])
        return next(reads), []

    rc, out, err = cc.serve(gb.parse(["pr", "checks", *argv]), slug=SLUG, org="acme-org",
                            gh_view=lambda ref: {"number": 5, "headRefOid": SHA,
                                                 "headRefName": "feature"},
                            gh_api=None, watch_timeout=timeout, sleep=clock.sleep,
                            clock=clock, collect_fn=fake_collect)
    return rc, out.decode(), err, clock


PASS = cc.Check("build", "pass", "actions", link="https://x/1")
FAIL = cc.Check("test", "fail", "actions", link="https://x/2")
PENDING = cc.Check("e2e", "pending", "circleci")


@pytest.mark.parametrize("checks,rc", [([PASS], 0), ([PASS, PENDING], 8), ([PASS, FAIL, PENDING], 1)])
def test_checks_print_as_gh_does_to_a_pipe_with_its_exit_code(checks, rc):
    code, out, err, _ = serve(["5"], [checks])
    assert code == rc and err == ""
    assert out.splitlines()[0] == "build\tpass\t0\thttps://x/1\t"


def test_watch_blocks_until_nothing_is_pending_at_no_faster_than_the_minimum_interval():
    code, out, _, clock = serve(["5", "--watch", "-i", "1"],
                                [[], [PENDING, FAIL], [cc.Check("e2e", "pass", "circleci"), FAIL]])
    assert code == 1 and clock.t == 2 * cc.MIN_INTERVAL_S and "e2e\tpass" in out


def test_fail_fast_ends_the_watch_at_the_first_failure():
    code, _, _, clock = serve(["5", "--watch", "--fail-fast"], [[PENDING, FAIL]])
    assert code == 1 and clock.t == 0


def test_a_watch_is_bounded():
    code, out, err, _ = serve(["5", "--watch"], [[PENDING]] * 100, timeout=30)
    assert code == 124 and "e2e\tpending" in out and "stopped watching after 30 s" in err


def test_a_cancelled_check_prints_as_fail_as_gh_does():
    _, out, _, _ = serve(["5"], [[cc.Check("x", "cancel", "actions")]])
    assert out.startswith("x\tfail\t")


@pytest.mark.parametrize("flag", ["--required", "--template"])
def test_flags_the_dashboard_cannot_serve_are_refused(flag):
    code, out, err, _ = serve(["5", flag, *(["{{.}}"] if flag == "--template" else [])], [[PASS]])
    assert (code, out) == (1, "") and flag in err


def test_no_checks_is_reported_as_gh_does():
    code, out, err, _ = serve(["5"], [[]])
    assert (code, out) == (1, "") and "no checks reported on the 'feature' branch" in err


def test_json_carries_the_named_fields():
    code, out, _, _ = serve(["5", "--json", "name,bucket,state"], [[PASS, FAIL]])
    assert code == 0
    assert json.loads(out) == [{"name": "build", "bucket": "pass", "state": "SUCCESS"},
                               {"name": "test", "bucket": "fail", "state": "FAILURE"}]


def test_an_unknown_json_field_lists_the_available_ones():
    code, _, err, _ = serve(["5", "--json", "nope"], [[PASS]])
    assert code == 1 and "Unknown JSON field: nope" in err and "bucket" in err


# ---------------------------------------------------------------- pull-request tracking

def test_tracking_entries_use_the_monitors_vocabulary():
    started = cc.Check("e2e", "pending", "circleci", workflow="wf", started_at="2026-11-03T11:00:00Z")
    entries = cc.tracking_checks([PASS, FAIL, started, PENDING,
                                  cc.Check("docs", "skipping", "actions"),
                                  cc.Check("x", "cancel", "actions", description="stopped")])
    assert [(e["label"], e["status"]) for e in entries] == [
        ("build", "pass"), ("test", "fail"), ("e2e", "running"), ("e2e", "pending"), ("x", "fail")]
    assert entries[-1]["detail"] == "stopped" and entries[2]["id"] == "circleci:wf:e2e"


# ---------------------------------------------------------------- the ci-source row

def test_the_row_names_sources_and_never_a_credential():
    from tools.graph.schemas.github_ci_source import GithubCiSourceV1 as Row
    from tools.graph.schemas.registry import SchemaValidationError

    Row.validate({"sources": ["statuses", "circleci"]})
    Row.validate_member_key("acme/app")
    for payload in ({"sources": ["circleci"], "circleci_credential": "acme-org:github.token"},
                    {"sources": ["jenkins"]}, {"sources": []}):
        with pytest.raises(SchemaValidationError):
            Row.validate(payload)
    for key in ("Acme/app", "acme", "acme/app/x"):
        with pytest.raises(SchemaValidationError):
            Row.validate_member_key(key)
