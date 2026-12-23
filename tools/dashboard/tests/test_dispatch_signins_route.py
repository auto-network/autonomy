"""auto-u0q28 step 1: the dispatcher's launcher asks the dashboard to choose
an account before docker run and to deliver its sign-ins into the container
after; replies carry names only, and the dispatcher's scoped token holds
these routes and no settings read."""

from __future__ import annotations

import asyncio
import json
from types import SimpleNamespace

import pytest

pytest.importorskip("starlette")

from starlette.requests import Request  # noqa: E402

from tools.dashboard import api_auth  # noqa: E402

CHOOSE = "/api/monitor/dispatch-signins/choose"
DELIVER = "/api/monitor/dispatch-signins/deliver"
CHECK = "/api/monitor/dispatch-secrets/check"
DISPATCHER = api_auth.ApiPrincipal(
    api_auth.ApiPrincipalKind.EXTERNAL_SERVICE, subject="dispatcher-monitor",
    api_capabilities=(("POST", CHOOSE), ("POST", DELIVER)),
    application_scope="dispatcher-monitor", resource_audience="dashboard-local")
CONTAINER = "d" * 64
SESSION = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.LOCAL_SESSION, subject="auto-x")


def _call(handler, path, principal, body):
    raw = json.dumps(body).encode()

    async def receive():
        return {"type": "http.request", "body": raw, "more_body": False}

    request = Request({"type": "http", "method": "POST", "path": path, "headers": [],
                       "query_string": b"", "state": {"api_principal": principal}},
                      receive)
    response = asyncio.run(handler(request))
    return response.status_code, json.loads(response.body)


@pytest.fixture
def launcher(monkeypatch):
    from agents import session_launcher as sl

    delivered = []
    monkeypatch.setattr(sl, "choose_launch_signins", lambda harness, account_id: (
        "org-A", [sl.CLAUDE_BUNDLE_FILENAME],
        {"harness": "claude", "account_id": "org-A", "method": "headroom",
         "candidates": ["org-A", "org-B"], "excluded": []}))
    monkeypatch.setattr(sl, "open_launch_signins", lambda harness, account_id: {
        sl.CLAUDE_BUNDLE_FILENAME: b"SECRET-BUNDLE"})
    monkeypatch.setattr(sl, "deliver_signins", lambda container, payloads, **k:
                        delivered.append((container, payloads)) or [])
    return delivered


def test_the_choice_names_the_account_and_files_and_delivers_nothing(launcher):
    from tools.dashboard import server

    status, body = _call(server.api_monitor_dispatch_signin_choose, CHOOSE, DISPATCHER,
                         {"harness": "claude"})
    assert status == 200
    assert body["account_id"] == "org-A"
    assert body["signins"] == ["claude-credentials.json"]
    assert body["selection"]["candidates_count"] == 2
    assert "candidates" not in body["selection"]
    assert launcher == []


def test_delivery_goes_to_the_named_container_and_only_names_come_back(launcher):
    from tools.dashboard import server

    status, body = _call(server.api_monitor_dispatch_signin_deliver, DELIVER, DISPATCHER,
                         {"container": "0123abcd", "harness": "claude",
                          "account_id": "org-A"})
    assert status == 200
    assert "SECRET" not in json.dumps(body)
    assert body == {"delivered": ["claude-credentials.json"]}
    assert launcher == [("0123abcd", {"claude-credentials.json": b"SECRET-BUNDLE"})]


@pytest.mark.parametrize("handler, path", [
    ("api_monitor_dispatch_signin_choose", CHOOSE),
    ("api_monitor_dispatch_signin_deliver", DELIVER),
    ("api_monitor_dispatch_secrets_check", CHECK)])
def test_a_session_bearer_is_refused(launcher, handler, path):
    from tools.dashboard import server

    status, _ = _call(getattr(server, handler), path, SESSION,
                      {"container": "c", "harness": "claude", "account_id": "org-A"})
    assert status == 403 and launcher == []


def test_the_dispatcher_token_holds_the_routes_and_no_settings_read(tmp_path, monkeypatch):
    from tools.dashboard import server
    from tools.dashboard.dao import auth_db
    from tools.network.storagekit import memory_cache

    minted = {}
    monkeypatch.setattr(memory_cache, "assert_memory_backed", lambda path, **k: None)
    monkeypatch.setattr(auth_db, "insert_scoped_service_token",
                        lambda _hash, _name, **kw: minted.update(kw))
    monkeypatch.setenv("AUTONOMY_DISPATCH_TOKEN_FILE", str(tmp_path / "dispatcher" / "token"))
    monkeypatch.setattr(server, "_LEGACY_DISPATCHER_TOKEN_FILE", tmp_path / ".dispatch_token")
    server._ensure_dispatcher_service_token()
    paths = [c["path"] for c in minted["capabilities"]]
    assert {CHOOSE, DELIVER, CHECK} <= set(paths)
    assert not any(p.startswith("/api/graph/settings") for p in paths)


@pytest.fixture
def jobs(monkeypatch, tmp_path):
    """The real job table, with one running job; ``add`` puts in another."""
    from agents import dispatch_db, librarian_db, session_launcher as sl

    monkeypatch.setattr(dispatch_db, "DB_PATH", tmp_path / "dispatch.db")
    dispatch_db.init_db()
    vault = {"widgets:disclosure.denylist": "SECRET-TERMS", "widgets:other": "SECRET-OTHER"}
    monkeypatch.setattr(sl, "_resolve_credential", lambda key, **_k: vault.get(key))
    names = {}
    monkeypatch.setattr(sl.subprocess, "run", lambda cmd, **_k: SimpleNamespace(
        returncode=0 if cmd[-1] in names else 1, stdout=f"{CONTAINER} /{names.get(cmd[-1])}\n"))

    def add(job_type="disclosure_scan", org="widgets", status="running"):
        job_id = librarian_db.enqueue(job_type, json.dumps({"org": org}))
        if status != "pending":
            assert librarian_db.dequeue(100)["id"] == job_id
        if status not in ("pending", "running"):
            librarian_db.complete_job(job_id, status=status)
        names[CONTAINER] = names["by-name"] = f"librarian-{job_type}-77-{job_id[:8]}"      # the newest job's
        return job_id

    return add


def _deliver(**body):
    from tools.dashboard import server

    return _call(server.api_monitor_dispatch_signin_deliver, DELIVER, DISPATCHER,
                 {"container": CONTAINER, "harness": "claude", "account_id": "org-A", **body})


def test_another_jobs_container_gets_nothing(launcher, jobs):
    scan, _other = jobs(), jobs("review_report")
    status, body = _deliver(job_id=scan)
    assert status == 409 and "not that of librarian job" in body["error"] and launcher == []


@pytest.mark.parametrize("container", ["by-name", "e" * 64])
def test_a_container_is_named_by_its_full_id_and_exists(launcher, jobs, container):
    assert _deliver(job_id=jobs(), container=container)[0] == 409 and launcher == []


def test_a_running_job_is_handed_its_types_secret(launcher, jobs):
    status, body = _deliver(job_id=jobs())
    assert (status, body) == (200, {"delivered": ["claude-credentials.json", "vault.disclosure.denylist"]})
    assert launcher[0][1]["vault.disclosure.denylist"] == b"SECRET-TERMS"


@pytest.mark.parametrize("job", [{"status": "pending"}, {"status": "done"}, {"status": "failed"}, {"org": "gadgets"}])
def test_a_job_that_waits_or_ended_or_is_another_organizations_gets_nothing(launcher, jobs, job):
    jobs()                                      # one that may have it runs beside it
    status, body = _deliver(job_id=jobs(**job))
    assert status == 409 and "SECRET" not in json.dumps(body) and launcher == []


def test_a_job_of_another_type_gets_no_secret(launcher, jobs):
    assert _deliver(job_id=jobs("review_report"))[1] == {"delivered": ["claude-credentials.json"]}


def test_a_job_nobody_queued_gets_nothing(launcher, jobs):
    assert _deliver(job_id="made-up")[0] == 409 and launcher == []


def test_only_the_jobs_id_counts_of_what_the_dispatcher_sends(launcher, jobs):
    status, _body = _deliver(job_id=jobs(org="gadgets"), org="widgets", job_type="disclosure_scan", vault=["other"])
    assert status == 409 and launcher == []
    _deliver(job_id=jobs(), vault=["other"], vault_links=[{"vault": "other"}])
    assert sorted(launcher[0][1]) == ["claude-credentials.json", "vault.disclosure.denylist"]
