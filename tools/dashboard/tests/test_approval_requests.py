from __future__ import annotations

import asyncio
import base64
import time

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard.dao import approval_requests as ar
from tools.dashboard import approvals_routes
from tools.dashboard import attention_routes
from tools.dashboard.event_bus import event_bus


@pytest.fixture(autouse=True)
def _legacy_example_kind(monkeypatch):
    """The legacy rendezvous refuses a kind nothing can review, so the
    stand-in kind these tests exercise is registered (an identity GET
    enrichment), as a real legacy kind is."""
    monkeypatch.setitem(approvals_routes.ENRICH, "legacy_example", lambda row: {})


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")
    # The operator boundary itself is tested in test_only_the_operator_decides.
    monkeypatch.setattr(attention_routes, "operator_mutation_guard", lambda request: None)
    return TestClient(Starlette(routes=approvals_routes.ROUTES))


COMMIT_PAYLOAD = b"tree abc\nauthor Dev <d@x> 1 +0000\ncommitter Dev <d@x> 1 +0000\n\nfix\n"


def _create_example(client, session="auto-1"):
    """Create a request on the legacy rendezvous (commit_sign itself is a
    Central approval now: tests/test_commit_sign_central.py)."""
    r = client.post("/api/approvals", json={
        "kind": "legacy_example", "session": session,
        "request": {"repo": "repo",
                    "payload_b64": base64.b64encode(COMMIT_PAYLOAD).decode("ascii")},
    })
    assert r.status_code == 200, r.text
    return r.json()["id"]


def test_legacy_flow_carries_the_verdict_body(client):
    """The generic primitive: byte-exact payload round trip, result NULL while
    pending, the approval carries the decision body."""
    rid = _create_example(client)
    d = client.get(f"/api/approvals/{rid}").json()
    assert d["kind"] == "legacy_example" and d["session"] == "auto-1"
    assert base64.b64decode(d["request"]["payload_b64"]) == COMMIT_PAYLOAD
    assert d["result"] is None                       # the shim's PENDING state
    assert ar.pending_for_session("auto-1") == {"id": rid, "kind": "legacy_example"}
    sig = "-----BEGIN PGP SIGNATURE-----\nx\n-----END PGP SIGNATURE-----"
    ok = client.post(f"/api/approvals/{rid}/decision",
                     json={"approved": True, "signature": sig})
    assert ok.json() == {"ok": True}
    d = client.get(f"/api/approvals/{rid}").json()
    # exactly what the shim polls for: approved + a non-empty signature
    assert d["result"]["approved"] is True
    assert d["result"]["signature"].startswith("-----BEGIN PGP SIGNATURE-----")
    assert ar.pending_for_session("auto-1") is None


def test_decline_is_kind_agnostic(client):
    """Decline is the same {approved: false} for every kind; the shim maps a
    non-approved result to DECLINED and fails the commit."""
    rid = _create_example(client)
    client.post(f"/api/approvals/{rid}/decision", json={"approved": False})
    d = client.get(f"/api/approvals/{rid}").json()
    assert d["result"] == {"approved": False}
    assert ar.pending_for_session("auto-1") is None


def test_first_writer_wins(client):
    rid = _create_example(client)
    assert client.post(f"/api/approvals/{rid}/decision",
                       json={"approved": True, "signature": "SIG"}).json() == {"ok": True}
    # a second decision on an already-decided request does nothing
    refused = client.post(f"/api/approvals/{rid}/decision",
                          json={"approved": False}).json()
    assert refused == {
        "ok": False,
        "error": "This approval has already been completed.",
    }
    assert client.get(f"/api/approvals/{rid}").json()["result"]["signature"] == "SIG"


def test_oldest_pending_first(client):
    """pending_for_session returns the OLDEST pending request so blocked
    requesters are served in order."""
    first = _create_example(client)
    second = _create_example(client)
    assert ar.pending_for_session("auto-1")["id"] == first
    client.post(f"/api/approvals/{first}/decision", json={"approved": False})
    assert ar.pending_for_session("auto-1")["id"] == second


def test_validation_and_unknown(client):
    # create: kind, session, and a non-empty request object are all required
    assert client.post("/api/approvals", json={"kind": "", "session": "s",
                                               "request": {"a": 1}}).status_code == 400
    assert client.post("/api/approvals", json={"kind": "k", "session": "",
                                               "request": {"a": 1}}).status_code == 400
    assert client.post("/api/approvals", json={"kind": "k", "session": "s",
                                               "request": {}}).status_code == 400
    assert client.post("/api/approvals", json={"kind": "k", "session": "s",
                                               "request": "not-an-object"}).status_code == 400
    assert client.post("/api/approvals", json={"kind": ["k"], "session": "s",
                                               "request": {"a": 1}}).status_code == 400
    assert client.post("/api/approvals", json={"kind": "k", "session": {"s": 1},
                                               "request": {"a": 1}}).status_code == 400
    # decision: approved must be a boolean
    rid = _create_example(client)
    assert client.post(f"/api/approvals/{rid}/decision",
                       json={"approved": "yes"}).status_code == 400
    assert client.post(f"/api/approvals/{rid}/decision",
                       json=["approved", True]).status_code == 400
    # unknown ids
    assert client.get("/api/approvals/nope").status_code == 404
    assert client.post("/api/approvals/nope/decision",
                       json={"approved": True}).status_code == 404

    # Fleet admissions are produced only after the RelayKit request has been
    # validated and frozen; a caller cannot manufacture one through the
    # generic create route.
    fleet = client.post("/api/approvals", json={
        "kind": "fleet_machine_admission",
        "session": "fleet:forged",
        "request": {"source_request_id": "00" * 32},
    })
    assert fleet.status_code == 400
    # The Central approval bridge answers with bounded codes only, never
    # prose (d224ca0f).
    assert fleet.json()["error"] == "invalid_request"


def test_stable_source_id_is_idempotent_and_byte_bound(tmp_path):
    db = tmp_path / "approval_requests.db"
    fields = {
        "request_id": "fleet-" + "ab" * 32,
        "kind": "fleet_machine_admission",
        "session": "fleet:invite",
        "request": {"source_request_id": "ab" * 32},
        "staged": {"v": 1, "channel_binding": "cd" * 32},
        "created_at": 123.5,
        "db_path": db,
    }
    assert ar.create_idempotent(**fields) is True
    assert ar.create_idempotent(**fields) is False
    assert ar.decided_ids_for_kind("fleet_machine_admission", db) == set()
    assert ar.set_result(fields["request_id"], {"approved": False}, db) is True
    assert ar.decided_ids_for_kind("fleet_machine_admission", db) == {
        fields["request_id"]
    }
    with pytest.raises(ValueError, match="different bytes"):
        ar.create_idempotent(**{**fields, "staged": {"v": 2}})


def test_recent_for_kind_returns_parsed_newest_records(tmp_path):
    db = tmp_path / "approval_requests.db"
    first = ar.create(
        kind="link_publish", session="one", request={"target_type": "fleet:join"},
        staged={"frozen": 1}, created_at=1, db_path=db,
    )
    ar.create(
        kind="other", session="other", request={"value": 1},
        created_at=2, db_path=db,
    )
    second = ar.create(
        kind="link_publish", session="two", request={"target_type": "fleet:join"},
        created_at=3, db_path=db,
    )
    ar.set_result(second, {"approved": False}, db)

    rows = ar.recent_for_kind("link_publish", db_path=db)
    assert [row["id"] for row in rows] == [second, first]
    assert rows[0]["request"] == {"target_type": "fleet:join"}
    assert rows[0]["result"] == {"approved": False}
    assert rows[1]["staged"] == {"frozen": 1}


def test_pending_count_can_filter_one_external_application(tmp_path):
    db = tmp_path / "approval_requests.db"
    for scope in ("dropbox", "dropbox", "mission_control"):
        ar.create(
            kind="external_service_access",
            session="device",
            request={"application_scope": scope},
            created_at=1,
            db_path=db,
        )
    assert ar.pending_count(
        kind="external_service_access", db_path=db,
    ) == 3
    assert ar.pending_count(
        kind="external_service_access",
        application_scope="dropbox",
        db_path=db,
    ) == 2


def test_commit_sign_diff_from_parent_and_tree(tmp_path):
    """The live diff-tree of a not-yet-committed change (parent + tree), the way
    the commit_sign review renders a pending request."""
    import subprocess
    from agents import workspace_manager as wm
    wt = tmp_path / "auto-1" / "repo"
    wt.mkdir(parents=True)
    def g(*a):
        subprocess.run(["git", "-C", str(wt), *a], check=True, capture_output=True)
    def out(*a):
        return subprocess.run(["git", "-C", str(wt), *a], capture_output=True, text=True).stdout.strip()
    g("init", "-q"); g("config", "user.email", "d@x"); g("config", "user.name", "d")
    (wt / "f1").write_text("a\nb\n"); g("add", "."); g("commit", "-qm", "base")
    parent = out("rev-parse", "HEAD")
    (wt / "f1").write_text("a\nB\n"); (wt / "f2").write_text("new\n"); g("add", "-A")
    tree = out("write-tree")   # the tree that would go in the payload — no commit yet
    d = wm.sign_request_diff("auto-1", "repo", parent, tree, worktrees_dir=tmp_path)
    statuses = {(f["status"], f["path"]) for f in d["files"]}
    assert ("M", "f1") in statuses and ("A", "f2") in statuses
    assert "B" in d["patch"] and "f2" in d["patch"]
    # A tree that is not in the repository is an error, never an empty diff
    # (which would read as "no changes" to someone about to sign it).
    with pytest.raises(wm.WorkspaceError):
        wm.sign_request_diff("auto-1", "repo", parent, "0" * 40, worktrees_dir=tmp_path)


def test_byte_exact_round_trip_hostile_payload(client):
    """Byte-exactness over a payload with a trailing newline and non-ASCII
    bytes — the property GitHub's Verified check depends on."""
    payload = ("tree abc\nauthor Dév <d@x> 1 +0000\n"
               "committer Dév <d@x> 1 +0000\n\nfix \U0001f510\n").encode("utf-8")
    assert payload.endswith(b"\n") and any(b >= 0x80 for b in payload)
    r = client.post("/api/approvals", json={
        "kind": "legacy_example", "session": "auto-1",
        "request": {"repo": "repo",
                    "payload_b64": base64.b64encode(payload).decode("ascii")},
    })
    d = client.get(f"/api/approvals/{r.json()['id']}").json()
    assert base64.b64decode(d["request"]["payload_b64"]) == payload


# ── push side of the rendezvous: held GETs + SSE events (no polling) ──


def _async_client():
    app = Starlette(routes=approvals_routes.ROUTES)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                             base_url="http://testserver")


def test_wait_get_wakes_on_decision(tmp_path, monkeypatch):
    """GET ?wait=N is held open server-side and returns the moment the decision
    is written — the requester never busy-polls."""
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")

    async def scenario():
        async with _async_client() as c:
            r = await c.post("/api/approvals", json={
                "kind": "legacy_example", "session": "auto-1",
                "request": {"repo": "repo",
                            "payload_b64": base64.b64encode(COMMIT_PAYLOAD).decode("ascii")},
            })
            rid = r.json()["id"]

            async def decide():
                await asyncio.sleep(0.15)
                return await c.post(f"/api/approvals/{rid}/decision",
                                    json={"approved": True, "signature": "SIG"})

            t0 = time.monotonic()
            held, decision = await asyncio.gather(
                c.get(f"/api/approvals/{rid}?wait=30"), decide())
            elapsed = time.monotonic() - t0
            assert decision.json() == {"ok": True}
            assert held.json()["result"]["signature"] == "SIG"
            assert elapsed < 5, "held GET must wake on the decision, not the wait window"
            # a held GET is the requester's path: no review enrichment attached
            assert "files" not in held.json() and "patch" not in held.json()

    asyncio.run(scenario())


def test_wait_get_times_out_pending_and_decided_returns_immediately(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")

    async def scenario():
        async with _async_client() as c:
            r = await c.post("/api/approvals", json={
                "kind": "legacy_example", "session": "auto-1",
                "request": {"repo": "repo",
                            "payload_b64": base64.b64encode(COMMIT_PAYLOAD).decode("ascii")},
            })
            rid = r.json()["id"]
            # undecided: the held call elapses and reports still-pending
            d = (await c.get(f"/api/approvals/{rid}?wait=0.1")).json()
            assert d["result"] is None
            # decided: a subsequent wait call returns immediately
            await c.post(f"/api/approvals/{rid}/decision", json={"approved": False})
            t0 = time.monotonic()
            d = (await c.get(f"/api/approvals/{rid}?wait=30")).json()
            assert d["result"] == {"approved": False}
            assert time.monotonic() - t0 < 1

    asyncio.run(scenario())


# ── post-approval executors: verdict now, backend execution, outcome in result ──


def _legacy_write(client_or_none=None):
    return {"kind": "legacy_example", "session": "auto-2",
            "request": {"op": "comment", "key": "ENT-1", "body_markdown": "hi"}}


def test_executor_runs_after_verdict_and_delivers_outcome(tmp_path, monkeypatch):
    """Approve on an executor kind: the operator's POST is acknowledged
    immediately, the operation runs as a backend task, and the requester's held
    GET receives the execution outcome in the single result write."""
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")
    calls = []

    async def fake_executor(row, decision):
        calls.append(row["request"])
        await asyncio.sleep(0.05)
        return {"ok": True, "ticket": "ENT-1"}

    monkeypatch.setitem(approvals_routes.EXECUTORS, "legacy_example", fake_executor)

    async def scenario():
        async with _async_client() as c:
            rid = (await c.post("/api/approvals", json=_legacy_write())).json()["id"]
            held_task = asyncio.create_task(c.get(f"/api/approvals/{rid}?wait=30"))
            await asyncio.sleep(0.05)
            d = await c.post(f"/api/approvals/{rid}/decision", json={"approved": True})
            assert d.json() == {"ok": True}   # acknowledged before execution completes
            held = await held_task
            assert held.json()["result"] == {
                "approved": True, "execution": {"ok": True, "ticket": "ENT-1"}}
            assert calls == [{"op": "comment", "key": "ENT-1", "body_markdown": "hi"}]
            # after completion the result row is decided; further decisions refused
            again = await c.post(f"/api/approvals/{rid}/decision", json={"approved": False})
            assert again.json() == {
                "ok": False,
                "error": "This approval has already been completed.",
            }

    asyncio.run(scenario())


def test_executor_never_runs_on_decline(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")
    calls = []

    async def fake_executor(row, decision):
        calls.append(row)
        return {"ok": True}

    monkeypatch.setitem(approvals_routes.EXECUTORS, "legacy_example", fake_executor)
    client = TestClient(Starlette(routes=approvals_routes.ROUTES))
    rid = client.post("/api/approvals", json=_legacy_write()).json()["id"]
    assert client.post(f"/api/approvals/{rid}/decision",
                       json={"approved": False}).json() == {"ok": True}
    assert client.get(f"/api/approvals/{rid}").json()["result"] == {"approved": False}
    assert calls == []


def test_executor_failure_reported_not_hung(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")

    async def fake_executor(row, decision):
        raise ValueError("boom")

    monkeypatch.setitem(approvals_routes.EXECUTORS, "legacy_example", fake_executor)

    async def scenario():
        async with _async_client() as c:
            rid = (await c.post("/api/approvals", json=_legacy_write())).json()["id"]
            await c.post(f"/api/approvals/{rid}/decision", json={"approved": True})
            d = (await c.get(f"/api/approvals/{rid}?wait=10")).json()
            assert d["result"]["approved"] is True
            assert d["result"]["execution"] == {"ok": False, "error": "boom"}

    asyncio.run(scenario())


def test_double_approve_executes_once(tmp_path, monkeypatch):
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")
    calls = []

    async def slow_executor(row, decision):
        calls.append(1)
        await asyncio.sleep(0.2)
        return {"ok": True}

    monkeypatch.setitem(approvals_routes.EXECUTORS, "legacy_example", slow_executor)

    async def scenario():
        async with _async_client() as c:
            rid = (await c.post("/api/approvals", json=_legacy_write())).json()["id"]
            first = await c.post(f"/api/approvals/{rid}/decision", json={"approved": True})
            second = await c.post(f"/api/approvals/{rid}/decision", json={"approved": True})
            assert first.json() == {"ok": True}
            assert second.json() == {
                "ok": False,
                "error": "This approval is already being processed.",
            }
            d = (await c.get(f"/api/approvals/{rid}?wait=10")).json()
            assert d["result"]["execution"] == {"ok": True}
            assert calls == [1]

    asyncio.run(scenario())


def test_sse_events_on_create_and_decision(tmp_path, monkeypatch):
    """The viewer trigger: creating a request broadcasts approval:pending on the
    event bus; deciding it broadcasts approval:decided. No poll anywhere."""
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")

    async def scenario():
        queue = event_bus.subscribe()
        try:
            async with _async_client() as c:
                r = await c.post("/api/approvals", json={
                    "kind": "legacy_example", "session": "auto-9",
                    "request": {"repo": "repo",
                                "payload_b64": base64.b64encode(COMMIT_PAYLOAD).decode("ascii")},
                })
                rid = r.json()["id"]
                await c.post(f"/api/approvals/{rid}/decision", json={"approved": False})
            events = []
            while not queue.empty():
                topic, data, _seq = queue.get_nowait()
                if topic.startswith("approval:"):
                    events.append((topic, data))
            assert ("approval:pending",
                    {"id": rid, "kind": "legacy_example", "session": "auto-9"}) in events
            assert ("approval:decided",
                    {"id": rid, "kind": "legacy_example", "session": "auto-9"}) in events
        finally:
            event_bus.unsubscribe(queue)

    asyncio.run(scenario())


def test_get_names_the_requesting_session_with_its_working_title(client, monkeypatch):
    """The review sheet shows "Requested by <session · title>": the legacy
    GET carries the same resolved label Central attaches to its requester."""
    from tools.dashboard.dao import dashboard_db

    monkeypatch.setattr(
        dashboard_db, "get_session",
        lambda name: {"tmux_name": name, "label": "Release notes"} if name == "auto-2" else None,
    )
    rid = _create_example(client, session="auto-2")
    d = client.get(f"/api/approvals/{rid}").json()
    assert d["session"] == "auto-2"
    assert d["session_label"] == "auto-2 · Release notes"


def test_an_unknown_kind_is_refused_at_create(client):
    """Nothing could review it, so the operator would hold an item that neither
    opens nor declines (operator report 2026-10-05, kind not_a_kind)."""
    r = client.post("/api/approvals", json={"kind": "not_a_kind", "session": "s",
                                            "request": {"a": 1}})
    assert r.status_code == 400
    assert "unknown approval kind" in r.json()["error"]
    assert ar.pending_for_session("s") is None


def test_only_the_operator_decides(tmp_path, monkeypatch):
    """A session bearer must not answer its own or another session's request."""
    from starlette.responses import JSONResponse

    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approval_requests.db")
    client = TestClient(Starlette(routes=approvals_routes.ROUTES))
    rid = _create_example(client)
    monkeypatch.setattr(attention_routes, "operator_mutation_guard",
                        lambda request: JSONResponse({"error": "operator_required"}, status_code=403))
    r = client.post(f"/api/approvals/{rid}/decision", json={"approved": False})
    assert r.status_code == 403
    assert client.get(f"/api/approvals/{rid}").json()["result"] is None
