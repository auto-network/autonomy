"""The routes founding added are operator-only, and the sealed recovery key
cannot be overwritten (auto-60mc9 review).

``POST /api/network/org-recovery-key`` writes the operator's PERSONAL store,
and its only other check uses public values (every member holds the
genesis). Scoped by org alone, an org-bound session could replace the
founder's only sealed recovery key with arbitrary ciphertext: not steal it,
but silently destroy the recovery factor. It now refuses any caller without
operator authority before reading the body, as its sibling
``post_sealed_org_key`` does, and it refuses to replace an existing row
unless the re-send is identical.

``/api/network/founding/seed-record`` and ``/api/network/founding/registry``
are steps of founding, an operator act: the same gate.

The harness is ``test_org_key_routes_require_operator.py``'s: the real
identity middleware with a fake bearer table, and the gate pinned.
"""

from __future__ import annotations

import time

import pytest
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import api_auth, network_routes, unlock_routes
from tools.graph import org_ops, settings_ops
from tools.graph.schemas.network_identity import NETWORK_ORG_RECOVERY_KEY_SET_ID
from tools.network.idkit import KeyPair
from tools.network.ledger.found import found_org_ledger
from tools.network.ledger.store import LedgerStore, org_ledger_db_path

COOKIE = "test_dashboard_session"
OPERATOR = {COOKIE: "valid-cookie"}
ORG_BEARER = {"Authorization": "Bearer org-a"}


def _authenticate_bearer(request):
    identities = {
        "Bearer org-a": ("agent-a", "acme"),   # ORG_SESSION, its OWN org
        "Bearer local": ("host-local", None),  # LOCAL_SESSION
    }
    identity = identities.get(request.headers.get("authorization", ""))
    if identity is not None:
        return identity, None
    return None, JSONResponse({"error": "invalid bearer"}, status_code=401)


def _verify_cookie(value):
    return {"sid": "browser-1"} if value == "valid-cookie" else None


@pytest.fixture
def enforced(monkeypatch):
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: True)


@pytest.fixture
def client(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("GRAPH_ORG", "acme")
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    app = Starlette(
        routes=[
            Route("/api/network/org-recovery-key", network_routes.post_org_recovery_key,
                  methods=["POST"]),
            Route("/api/network/founding/seed-record",
                  network_routes.post_founding_seed_record, methods=["POST"]),
            Route("/api/network/founding/registry",
                  network_routes.post_founding_registry, methods=["POST"]),
            Route("/api/orgs", __import__("tools.dashboard.server", fromlist=["x"]).api_orgs_create,
                  methods=["POST"]),
        ],
        middleware=[Middleware(api_auth.ApiIdentityMiddleware,
                               authenticate_bearer=_authenticate_bearer,
                               verify_cookie=_verify_cookie, cookie_name=COOKIE)],
    )
    with TestClient(app) as c:
        yield c
    GraphDB.close_all_pooled()


@pytest.fixture
def founded(client):
    """acme founded with a declared recovery key: (genesis_id, recovery_pub)."""
    ref = org_ops.create_org_shell("acme")
    recovery = KeyPair.generate()
    with LedgerStore(org_ledger_db_path("acme")) as store:
        ledger = found_org_ledger(store, org_id=ref.id, org_root=KeyPair.generate(),
                                  personal_root_seed=bytes(range(32)),
                                  now=int(time.time()), recovery_pub=recovery.public_hex)
    return ledger.genesis_id, recovery.public_hex


def _body(genesis_id, recovery_pub, sealed="01" + "cd" * 80):
    return {"org": "acme", "genesis_id": genesis_id, "recovery_pub": recovery_pub,
            "recipient_public_key": "ab" * 32, "sealed_recovery_key": sealed}


def _stored(genesis_id):
    row = settings_ops.read_set_key(NETWORK_ORG_RECOVERY_KEY_SET_ID, genesis_id,
                                    org=None, peers=[])
    return row and row["payload"]["sealed_recovery_key"]


# ── the sealed recovery key ─────────────────────────────────────────────


@pytest.mark.parametrize(("label", "headers", "cookies", "status"), [
    ("no credential", {}, {}, 401),
    ("an agent's own-org bearer", ORG_BEARER, {}, 403),
    ("an agent bearer alongside a browser cookie", ORG_BEARER, OPERATOR, 403),
])
def test_a_caller_without_operator_authority_cannot_write_the_recovery_key(
        founded, client, enforced, label, headers, cookies, status):
    genesis_id, recovery_pub = founded
    response = client.post("/api/network/org-recovery-key", json=_body(genesis_id, recovery_pub),
                           headers=headers, cookies=cookies)
    assert response.status_code == status, label
    assert _stored(genesis_id) is None


def test_a_refused_caller_s_body_is_never_read(founded, client, enforced):
    response = client.post("/api/network/org-recovery-key", content=b"not json",
                           headers={**ORG_BEARER, "Content-Type": "application/json"})
    assert response.status_code == 403


def test_the_operator_stores_it_and_an_identical_resend_is_idempotent(founded, client, enforced):
    genesis_id, recovery_pub = founded
    first = client.post("/api/network/org-recovery-key", json=_body(genesis_id, recovery_pub),
                        cookies=OPERATOR)
    assert first.status_code == 200, first.text
    again = client.post("/api/network/org-recovery-key", json=_body(genesis_id, recovery_pub),
                        cookies=OPERATOR)
    assert again.status_code == 200, again.text
    assert _stored(genesis_id) == "01" + "cd" * 80


def test_even_the_operator_cannot_replace_a_stored_recovery_key(founded, client, enforced):
    genesis_id, recovery_pub = founded
    assert client.post("/api/network/org-recovery-key", json=_body(genesis_id, recovery_pub),
                       cookies=OPERATOR).status_code == 200
    other = client.post("/api/network/org-recovery-key",
                        json=_body(genesis_id, recovery_pub, sealed="01" + "ef" * 80),
                        cookies=OPERATOR)
    assert other.status_code == 409, other.text
    assert _stored(genesis_id) == "01" + "cd" * 80


# ── the founding routes ─────────────────────────────────────────────────


@pytest.mark.parametrize("path", ["/api/network/founding/seed-record",
                                  "/api/network/founding/registry"])
@pytest.mark.parametrize(("headers", "status"), [({}, 401), (ORG_BEARER, 403)])
def test_the_founding_routes_refuse_a_caller_without_operator_authority(
        client, enforced, path, headers, status):
    response = client.post(path, content=b"not json",
                           headers={**headers, "Content-Type": "application/json"})
    assert response.status_code == status


@pytest.mark.parametrize("path", ["/api/network/founding/seed-record",
                                  "/api/network/founding/registry"])
def test_the_operator_reaches_the_founding_routes(client, enforced, path):
    # Past the gate, a malformed body is the route's own 400.
    response = client.post(path, json={}, cookies=OPERATOR)
    assert response.status_code == 400, response.text


# ── two concurrent first writers (auto-60mc9 gate: TOCTOU) ─────────────────


def test_two_concurrent_first_writes_leave_exactly_one_row(founded, client, enforced, monkeypatch):
    """Both writers are held at a barrier after anything they read and before
    they write. A read-then-upsert lets both see no row, and the second
    UPDATEs the first's ciphertext. The insert-if-absent transaction lets
    exactly one in; the other gets 409 and nothing changes."""
    import threading

    genesis_id, recovery_pub = founded
    barrier = threading.Barrier(2, timeout=3)
    real_read = settings_ops.read_set_key

    def held_read(*args, **kwargs):
        result = real_read(*args, **kwargs)
        try:
            barrier.wait()
        except threading.BrokenBarrierError:
            pass
        return result
    monkeypatch.setattr(settings_ops, "read_set_key", held_read)

    results = {}

    def write(name, sealed):
        with TestClient(client.app) as own:
            results[name] = own.post("/api/network/org-recovery-key",
                                     json=_body(genesis_id, recovery_pub, sealed=sealed),
                                     cookies=OPERATOR).status_code
    first = threading.Thread(target=write, args=("a", "01" + "aa" * 80))
    second = threading.Thread(target=write, args=("b", "01" + "bb" * 80))
    first.start(); second.start(); first.join(10); second.join(10)

    monkeypatch.setattr(settings_ops, "read_set_key", real_read)
    assert sorted(results.values()) == [200, 409], results
    winner = "01" + ("aa" if results["a"] == 200 else "bb") * 80
    assert _stored(genesis_id) == winner
    rows = [m for m in settings_ops.read_owned_set(NETWORK_ORG_RECOVERY_KEY_SET_ID, org=None).members
            if m.key == genesis_id]
    assert len(rows) == 1


def test_upsert_if_absent_refuses_an_existing_row_in_the_same_transaction(founded, client):
    genesis_id, recovery_pub = founded
    payload = {"recovery_pub": recovery_pub, "recipient_public_key": "ab" * 32,
               "sealed_recovery_key": "01" + "cd" * 80, "created_at": "2026-11-22T00:00:00Z"}
    from tools.graph.schemas.network_identity import NETWORK_ORG_RECOVERY_KEY_REVISION
    settings_ops.upsert_by_key(NETWORK_ORG_RECOVERY_KEY_SET_ID, NETWORK_ORG_RECOVERY_KEY_REVISION,
                               genesis_id, payload, org=None, if_absent=True)
    with pytest.raises(settings_ops.SettingExists) as held:
        settings_ops.upsert_by_key(
            NETWORK_ORG_RECOVERY_KEY_SET_ID, NETWORK_ORG_RECOVERY_KEY_REVISION, genesis_id,
            {**payload, "sealed_recovery_key": "01" + "ef" * 80}, org=None, if_absent=True)
    assert held.value.payload["sealed_recovery_key"] == "01" + "cd" * 80
    assert _stored(genesis_id) == "01" + "cd" * 80


# ── POST /api/orgs (auto-trtji) ─────────────────────────────────────────
#
# Creating a local organization store is an operator act: an org-bound
# session could otherwise take a name or an id a founding is about to use.
# Every real caller holds operator authority: the founding ceremony runs in
# the operator's browser (onboarding, Welcome, the Central approval dialog),
# and the fleet acceptance harness signs in with warm_client.


@pytest.mark.parametrize(("label", "headers", "cookies", "status"), [
    ("no credential", {}, {}, 401),
    ("an agent's own-org bearer", ORG_BEARER, {}, 403),
    ("an agent bearer alongside a browser cookie", ORG_BEARER, OPERATOR, 403),
])
def test_a_caller_without_operator_authority_cannot_create_an_org(
        client, enforced, label, headers, cookies, status):
    response = client.post("/api/orgs", json={"slug": "pre-empted"}, headers=headers, cookies=cookies)
    assert response.status_code == status, label
    assert org_ops.get_org("pre-empted") is None


def test_a_refused_org_create_body_is_never_read(client, enforced):
    response = client.post("/api/orgs", content=b"not json",
                           headers={**ORG_BEARER, "Content-Type": "application/json"})
    assert response.status_code == 403


@pytest.mark.parametrize("cookies, headers", [(OPERATOR, {}), ({}, {"Authorization": "Bearer local"})])
def test_the_operator_still_creates_an_org(client, enforced, cookies, headers):
    response = client.post("/api/orgs", json={"slug": "ember"}, cookies=cookies, headers=headers)
    assert response.status_code == 201, response.text
    assert org_ops.get_org("ember") is not None
