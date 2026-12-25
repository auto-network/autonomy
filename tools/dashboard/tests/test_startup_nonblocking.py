"""Startup must not block on serving bring-up.

The serving supervisor's ``bootstrap()`` reconciles serving per org, which
now does real tunnel-connector bring-up (network work) and can take tens of
seconds once grants are live. It must run as a background task so the
lifespan returns immediately — otherwise the server accepts connections but
answers nothing until bootstrap finishes (the ~55s restart dead window,
2026-07-30). This drives the real lifespan with a deliberately slow
bootstrap and asserts startup returns well before it could have completed.
"""

from __future__ import annotations

import threading
import time

from starlette.testclient import TestClient

from tools.dashboard import (
    link_serving_supervisor,
    service_certificate_manager,
    web_gateway_supervisor,
)


def test_lifespan_startup_does_not_block_on_bootstrap(
    test_app, monkeypatch
):
    started = {"called": False, "finished": False}
    gateway_worker = {"started": False, "stopped": False}
    # Gate the fake bootstrap on an event rather than a wall-clock sleep: the
    # proof that startup is fire-and-forget is that the lifespan returns while
    # bootstrap is still blocked, which holds regardless of scheduling latency.
    # A wall-clock threshold (entered < 2s vs a 3s sleep) flakes under -n 8
    # CPU contention even though the code is correct.
    release = threading.Event()

    def slow_bootstrap(orgs=None):
        started["called"] = True
        release.wait(timeout=30)  # blocks until the test releases it
        started["finished"] = True
        return None

    monkeypatch.setattr(link_serving_supervisor, "bootstrap", slow_bootstrap)
    async def start_gateway_worker(_event_bus):
        gateway_worker["started"] = True

    async def stop_gateway_worker():
        gateway_worker["stopped"] = True

    monkeypatch.setattr(web_gateway_supervisor, "start_worker", start_gateway_worker)
    monkeypatch.setattr(web_gateway_supervisor, "stop_worker", stop_gateway_worker)
    monkeypatch.setattr(service_certificate_manager, "start_worker", start_gateway_worker)
    monkeypatch.setattr(service_certificate_manager, "stop_worker", stop_gateway_worker)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)

    try:
        with TestClient(test_app) as client:
            # Startup returned even though bootstrap is still blocked on the
            # event — that is the fire-and-forget proof, with no timing margin.
            resp = client.get("/api/version")
            assert resp.status_code == 200
            assert gateway_worker["started"] is True
            # The background task was kicked off (poll briefly; it runs on
            # another thread and may not have been scheduled yet).
            for _ in range(200):
                if started["called"]:
                    break
                time.sleep(0.02)
            assert started["called"] is True
            # Still running: blocked on the event, not finished — no race with
            # a wall-clock sleep.
            assert started["finished"] is False
            # Release before leaving the context so lifespan shutdown does not
            # wait on the background task (keeps the test fast).
            release.set()
    finally:
        release.set()  # safety if an assertion above raised first
    assert gateway_worker["stopped"] is True


def test_who_may_sign_in_is_asked_at_a_start_and_when_the_rules_arrive(monkeypatch):
    """The real startup and the real hook: a row that says who may sign in
    ends the sessions it shuts out here; any other row asks nothing."""
    from types import SimpleNamespace

    from tools.dashboard import (
        identity_routes,
        link_serving_supervisor,
        server,
        service_certificate_manager,
        unlock_routes,
        web_gateway_supervisor,
    )
    from tools.network import fleet_sync_scheduler

    async def nothing(*_args):
        return None
    for module in (web_gateway_supervisor, service_certificate_manager):
        monkeypatch.setattr(module, "start_worker", nothing)
        monkeypatch.setattr(module, "stop_worker", nothing)
    monkeypatch.setattr(link_serving_supervisor, "bootstrap", lambda *a, **k: None)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    asked, gate = [], []
    monkeypatch.setattr(unlock_routes, "end_sessions_not_let_in", lambda **_: asked.append(1))
    monkeypatch.setattr(identity_routes, "_refresh_passkey_gate", lambda: gate.append(1))

    def until(count):
        for _ in range(200):
            if len(asked) >= count:
                break
            time.sleep(0.02)
        time.sleep(0.05)
        assert len(asked) == count

    with TestClient(server.app):
        until(1)  # a machine that was off while a passkey was removed
        hook = fleet_sync_scheduler._settings_materialization_hook
        hook(addresses=(SimpleNamespace(set_id="dashboard.session.labels"),), gap=False)
        until(1)
        for number, set_id in enumerate(sorted(identity_routes.SIGN_IN_SET_IDS), start=2):
            hook(addresses=(SimpleNamespace(set_id=set_id),), gap=False)
            until(number)
        hook(addresses=(), gap=True)  # something was missed: ask
        until(4)
        assert len(gate) == 3


def test_lifespan_startup_does_not_wait_for_old_vault_releases(test_app, monkeypatch):
    """With 30,000 rows left open a new worker could not finish starting for
    hours, so that no update and no restart went through (2026-12-25)."""
    from tools.dashboard import server, vault_release_sweeper

    begun, release, passes = threading.Event(), threading.Event(), []

    def first(**_kw):
        passes.append("first")
        begun.set()
        release.wait(timeout=30)
        return {"destroyed": 0, "closed": 5, **({"more": True} if len(passes) < 2 else {})}

    monkeypatch.setattr(vault_release_sweeper, "reconcile_on_startup", first)
    monkeypatch.setattr(vault_release_sweeper, "sweep", lambda **_kw: passes.append("later") or {"destroyed": 0, "closed": 0})
    monkeypatch.setattr(vault_release_sweeper, "SWEEP_INTERVAL_S", 0.01)
    monkeypatch.setattr(server, "_live_session_names_or_none", lambda: set())

    async def nothing(*_a, **_kw):
        return None

    for worker in (web_gateway_supervisor, service_certificate_manager):
        monkeypatch.setattr(worker, "start_worker", nothing)
        monkeypatch.setattr(worker, "stop_worker", nothing)
    monkeypatch.setattr(link_serving_supervisor, "bootstrap", lambda orgs=None: None)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    try:
        with TestClient(test_app):
            assert begun.wait(timeout=10) and passes == ["first"]      # it is through, the pass isn't
            release.set()
            until = time.monotonic() + 20
            while "later" not in passes and time.monotonic() < until:
                time.sleep(0.02)
            assert passes[:3] == ["first", "first", "later"]
    finally:
        release.set()
