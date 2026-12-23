"""POST /api/fleet/restore restarts the serving connectors — the server half of
the profile tray's restart button (bead auto-sdrsa) — and the connector counts
the pulls it refuses while unarmed, so the sync flag can say how many."""


import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import fleet_enrollment_routes
from tools.dashboard import link_serving_supervisor as sup
from tools.dashboard import unlock_routes
from tools.network import fleet_relay_sync


class _FakeSupervisor:
    def __init__(self):
        self.restarted = []

    def restart(self, org):
        self.restarted.append(org)
        return {"running": True, "reason": None}


@pytest.fixture
def client(monkeypatch):
    # Operator-gated route: satisfy the unlocked-session check.
    monkeypatch.setattr(unlock_routes, "session_from_request",
                        lambda _request: object())
    with TestClient(Starlette(routes=fleet_enrollment_routes.ROUTES)) as c:
        yield c


def test_restore_restarts_set_up_serving_scopes_only(client, monkeypatch):
    fake = _FakeSupervisor()
    monkeypatch.setattr(sup, "get_supervisor", lambda: fake)
    monkeypatch.setattr(sup, "_discover_startup_orgs",
                        lambda: [None, "anchore", "blindhash"])
    status = {None: "ok", "anchore": "expired", "blindhash": "missing"}
    monkeypatch.setattr(sup, "serve_cert_state",
                        lambda org, **k: {"status": status[org]})

    resp = client.post("/api/fleet/restore", json={})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["ok"] is True
    # personal (None) + anchore restart; blindhash (never set up) is skipped.
    assert body["restarted"] == ["personal", "anchore"]
    assert fake.restarted == [None, "anchore"]


def test_restore_requires_an_operator_session(monkeypatch):
    monkeypatch.setattr(unlock_routes, "session_from_request",
                        lambda _request: None)
    with TestClient(Starlette(routes=fleet_enrollment_routes.ROUTES)) as c:
        resp = c.post("/api/fleet/restore", json={})
    assert resp.status_code == 401


def test_one_scope_failing_does_not_stall_the_others(client, monkeypatch):
    class _Flaky(_FakeSupervisor):
        def restart(self, org):
            if org == "anchore":
                raise RuntimeError("boom")
            return super().restart(org)

    fake = _Flaky()
    monkeypatch.setattr(sup, "get_supervisor", lambda: fake)
    monkeypatch.setattr(sup, "_discover_startup_orgs", lambda: ["anchore", "autonomy"])
    monkeypatch.setattr(sup, "serve_cert_state", lambda org, **k: {"status": "ok"})

    body = client.post("/api/fleet/restore", json={}).json()
    assert body["restarted"] == ["autonomy"]
    assert [f["scope"] for f in body["failed"]] == ["anchore"]


def test_restore_does_not_claim_a_connector_owned_elsewhere_was_restarted(
    client, monkeypatch
):
    class _Locked(_FakeSupervisor):
        def restart(self, org):
            self.restarted.append(org)
            return {"running": True, "reason": "owned-by-other-dashboard"}

    fake = _Locked()
    monkeypatch.setattr(sup, "get_supervisor", lambda: fake)
    monkeypatch.setattr(sup, "_discover_startup_orgs", lambda: ["autonomy"])
    monkeypatch.setattr(sup, "serve_cert_state", lambda org, **k: {"status": "ok"})

    body = client.post("/api/fleet/restore", json={}).json()

    assert body["restarted"] == []
    assert body["failed"] == [
        {"scope": "autonomy", "error": "owned-by-other-dashboard"}
    ]


def test_the_state_says_when_a_round_is_over_and_a_second_press_starts_none(client, monkeypatch):
    """A page whose line ran through a restarted connector asks the state, not
    its line: running while any organization still restarts, then a new count."""
    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "running", False)
    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "generation", 0)
    seen = []

    class _Watching(_FakeSupervisor):
        def restart(self, org):
            # Mid-round, the state says running.
            seen.append(dict(fleet_enrollment_routes._RESTORE_STATE))
            return super().restart(org)

    monkeypatch.setattr(sup, "get_supervisor", lambda: _Watching())
    monkeypatch.setattr(sup, "_discover_startup_orgs", lambda: [None, "a", "b"])
    monkeypatch.setattr(sup, "serve_cert_state", lambda org, **k: {"status": "ok"})

    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "last", None)
    assert client.get("/api/fleet/restore").json() == {"ok": True, "running": False, "generation": 0, "last": None}
    assert client.post("/api/fleet/restore", json={}).status_code == 200
    assert [s["running"] for s in seen] == [True, True, True]
    assert client.get("/api/fleet/restore").json() == {
        "ok": True, "running": False, "generation": 1,
        "last": {"ok": True, "restarted": ["personal", "a", "b"], "failed": []}}

    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "running", True)
    second = client.post("/api/fleet/restore", json={})
    assert second.status_code == 409 and second.json()["error"] == "restore_running"
    assert fleet_enrollment_routes._RESTORE_STATE["generation"] == 1   # no second round counted


def test_the_restore_state_is_for_the_operator_only(monkeypatch):
    monkeypatch.setattr(unlock_routes, "session_from_request", lambda _request: None)
    with TestClient(Starlette(routes=fleet_enrollment_routes.ROUTES)) as c:
        assert c.get("/api/fleet/restore").status_code == 401



def test_a_caller_that_hangs_up_does_not_stop_the_round(monkeypatch):
    """The page gives up its request after 5 s and its line is cut by the
    round itself: the round runs on, every organization is restarted, and the
    count moves once, only at the end."""
    import asyncio
    import threading

    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "running", False)
    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "generation", 0)
    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "last", None)
    monkeypatch.setattr(fleet_enrollment_routes, "_operator_required", lambda _r: None)
    first_started, release = threading.Event(), threading.Event()
    restarted, counts = [], []

    class _Slow(_FakeSupervisor):
        def restart(self, org):
            counts.append(fleet_enrollment_routes._RESTORE_STATE["generation"])
            if org is None:
                first_started.set()
                release.wait(5)
            restarted.append(org)
            return {"running": True, "reason": None}

    monkeypatch.setattr(sup, "get_supervisor", lambda: _Slow())
    monkeypatch.setattr(sup, "_discover_startup_orgs", lambda: [None, "a", "b"])
    monkeypatch.setattr(sup, "serve_cert_state", lambda org, **k: {"status": "ok"})

    async def scenario():
        asker = asyncio.create_task(fleet_enrollment_routes.restore_fleet_serving(object()))
        while not first_started.is_set():
            await asyncio.sleep(0.01)
        asker.cancel()                      # the caller is gone during the first
        release.set()
        await fleet_enrollment_routes._RESTORE_TASK
        try:
            await asker
        except asyncio.CancelledError:
            pass

    asyncio.run(scenario())
    assert restarted == [None, "a", "b"]
    assert counts == [0, 0, 0]              # nothing counted mid-round
    assert fleet_enrollment_routes._RESTORE_STATE["generation"] == 1
    assert fleet_enrollment_routes._RESTORE_STATE["running"] is False
    assert fleet_enrollment_routes._RESTORE_STATE["last"]["ok"] is True
    assert fleet_enrollment_routes._RESTORE_STATE["last"]["restarted"] == ["personal", "a", "b"]



@pytest.mark.parametrize("fails, ok", [({"a"}, True), ({None, "a", "b"}, False)],
                         ids=["one-of-three", "none-restarted"])
def test_one_organization_that_wont_restart_stands_for_itself(client, monkeypatch, fails, ok):
    """One organization that can't be restarted doesn't make the round fail
    for the others: they're restarted and the page arms them; only when none
    was restarted is the round not ok."""
    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "running", False)
    monkeypatch.setitem(fleet_enrollment_routes._RESTORE_STATE, "generation", 0)

    class _Some(_FakeSupervisor):
        def restart(self, org):
            if org in fails:
                return {"running": False, "reason": "owned-by-other-dashboard"}
            return super().restart(org)

    monkeypatch.setattr(sup, "get_supervisor", lambda: _Some())
    monkeypatch.setattr(sup, "_discover_startup_orgs", lambda: [None, "a", "b"])
    monkeypatch.setattr(sup, "serve_cert_state", lambda org, **k: {"status": "ok"})
    assert client.post("/api/fleet/restore", json={}).status_code == 200
    last = fleet_enrollment_routes._RESTORE_STATE["last"]
    assert last["ok"] is ok
    assert {f["scope"] for f in last["failed"]} == {("personal" if f is None else f) for f in fails}
