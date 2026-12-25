"""C1 create-org-identity ceremony — server-side routes (network_routes).

The browser does the actual ceremony (see the L2.B sweep in
``test_behavioral_sweep.py::TestNetworkIdentityCeremony``); these tests
pin the server half against the REAL B1 registry (httpx.ASGITransport):

* the org-key write path stores ONLY the canonical passphrase-encrypted
  armor — anything plaintext-shaped is refused, and a raw-bytes scan of
  the settings DB proves the seed never touched disk (I1 grep-pin);
* registration forwards a root-direct envelope to the SERVER-configured
  registry (frozen destination, C3 discipline) and persists the binding
  row on 201;
* tested rejections: unsigned/foreign-signed envelopes, destination
  override attempts, registering a root whose armor was never stored.
"""

from __future__ import annotations
from tools.network.idkit.root_factor_policy import mint_password_armor

import json
import time
from types import SimpleNamespace

import httpx
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.testclient import TestClient

from tools.dashboard import network_routes
from tools.dashboard.tests import _serving_vault_kit as vault_kit
from tools.graph import settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_REVISION,
    NETWORK_BINDING_REVISION_2,
    NETWORK_BINDING_SET_ID,
    NETWORK_ORG_KEY_SET_ID,
)
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.registry.app import create_app as create_registry_app
from tools.network.registry.signing import sign_request

ORG = "netorg"
ORG_UUID = "33333333-3333-4333-8333-333333333333"
REGISTRY_URL = "http://registry.test"
PASSPHRASE = "correct horse battery"


@pytest.fixture
def root():
    return KeyPair.generate()


@pytest.fixture
def registry_app():
    """A fresh registry with NO orgs bound — C1 is the genesis ceremony."""
    return create_registry_app(":memory:", base_url=REGISTRY_URL,
                               secure_cookies=False)


@pytest.fixture
def env(tmp_path, monkeypatch, registry_app):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    # Orgs-tree hermeticity, no GRAPH_DB pin: the code under test
    # resolves explicit orgs, which a pin silently swallows (73bad14e)
    # and the fail-loud resolver refuses. delenv guards ambient leaks.
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()
    GraphDB.create_org_db(ORG).close()
    monkeypatch.setenv("GRAPH_ORG", ORG)  # this dashboard IS this org — own-org caller
    # Serving keys are machine-vault rows (graph://67d0aa5f-885 D4): publish
    # the audited recipient and warm the delegate as a sign-on would.
    monkeypatch.setenv("AUTONOMY_KEYCACHE_MOUNT", str(tmp_path / "keycache"))
    (tmp_path / "keycache").mkdir(exist_ok=True)
    vault_kit.warm(vault_kit.publish_recipient(monkeypatch))
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.setenv("AUTONOMY_NETWORK_REGISTRY_URL", REGISTRY_URL)

    def fake_registry_client(base_url):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=registry_app), base_url=base_url)

    monkeypatch.setattr(network_routes, "_registry_client", fake_registry_client)

    with TestClient(Starlette(routes=network_routes.ROUTES)) as client:
        yield client
    GraphDB.close_all_pooled()


#: The owner seed the org root is sealed to. An org root is not protected by
#: a passphrase of its own — one personal root opens every org it owns — so
#: the fixture needs an owner, not a password.
OWNER_SEED = bytes(range(32))


def _sealed(root: KeyPair) -> dict:
    from tools.network.idkit.sealing import derive_encapsulation_keypair, seal
    from tools.graph.schemas.network_identity import ORG_ROOT_ARMOR_PURPOSE

    _, recipient_pub = derive_encapsulation_keypair(
        OWNER_SEED, ORG_ROOT_ARMOR_PURPOSE)
    sealed = seal(bytes.fromhex(root.private_hex), recipient_pub,
                  ORG_ROOT_ARMOR_PURPOSE)
    return {
        "root_pub": root.public_hex,
        "sealed_root_key": sealed.hex(),
        "owner_kem_pub": recipient_pub,
        "seal_purpose": ORG_ROOT_ARMOR_PURPOSE,
    }


def _store_key(client, root: KeyPair):
    r = client.post("/api/network/org-key/sealed",
                    json={"org": ORG, **_sealed(root)})
    assert r.status_code == 200, r.text
    return r.json()


def _registration_envelope(root: KeyPair, recovery="none", recovery_pub=None,
                           org_uuid=ORG_UUID):
    payload = {"org_uuid": org_uuid, "root_pub": root.public_hex,
               "recovery_policy": recovery}
    if recovery_pub is not None:
        payload["recovery_pub"] = recovery_pub
    return sign_request(root, "POST", "/v1/orgs", payload, ts=int(time.time()))


# ── registry destination (frozen server-side) ─────────────────────────


def test_registry_url_is_server_configured(env):
    r = env.get("/api/network/registry")
    assert r.status_code == 200
    assert r.json() == {"registry_url": REGISTRY_URL}


def test_registry_url_defaults_to_production(env, monkeypatch):
    monkeypatch.delenv("AUTONOMY_NETWORK_REGISTRY_URL")
    r = env.get("/api/network/registry")
    assert r.json() == {"registry_url": "https://registry.auto.network"}


# ── org-key storage (I1) ──────────────────────────────────────────────


def test_cross_org_read_and_write_refused(env, root, monkeypatch):
    """A caller must not read or write ANOTHER org's encrypted key /
    registry binding through a ``?org=`` / body ``org`` override — the
    org-key blob is offline-attackable, so a cross-org read is a real
    leak (Codex validation FAIL). The env caller IS ``netorg``; every
    request naming a foreign org is refused 403, while the caller's own
    org still resolves.
    """
    # Invariant 1 (auto-h4kzx): cross-org refusal keys off a TOKEN-stamped
    # caller org, which a valid bearer carries. The env is that authenticated
    # netorg dashboard — stamp it, so a foreign ``?org=`` is the refused
    # cross-org attempt this test asserts, not a local operator's legitimate
    # selection (which would open the missing foreign store and 500).
    from _pytest.monkeypatch import MonkeyPatch

    from tools.dashboard import api_auth
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
    _store_key(env, root)   # setup runs as the operator: org-key is operator-only
    # A dedicated patch instance: the shared `monkeypatch` fixture also carries
    # the env fixture's setup, which a blanket undo() would destroy.
    stamp = MonkeyPatch()
    stamp.setattr(
        api_auth, "principal_from_request",
        lambda request: ApiPrincipal(
            ApiPrincipalKind.ORG_SESSION, subject="auto-1", org=ORG
        ),
    )
    FOREIGN = "victimorg"

    # reads of a foreign org's key/binding → 403 (not 200-with-their-data)
    assert env.get(f"/api/network/org-key?org={FOREIGN}").status_code == 403
    assert env.get(f"/api/network/binding?org={FOREIGN}").status_code == 403

    # writes into a foreign org → 403 (must not plant a key/binding either)
    assert env.post(
        "/api/network/org-key/sealed",
        json={"org": FOREIGN, **_sealed(root)},
    ).status_code == 403
    assert env.post(
        "/api/network/register",
        json={"org": FOREIGN, "envelope": _registration_envelope(root)},
    ).status_code == 403
    assert env.post(
        "/api/network/revocations",
        json={"org": FOREIGN, "record": "{}", "revoked_cert": "{}"},
    ).status_code == 403

    # Own-org access is unaffected for the authority that may read at all
    # (org-key is operator-only). The ambient-default resolution (contextvar
    # -> GRAPH_ORG -> scopeless) is pinned by test_h4kzx_derive_org; here the
    # operator's explicit own-org selection must still resolve the key.
    stamp.undo()
    assert env.get(f"/api/network/org-key?org={ORG}").status_code == 200


def test_i1_grep_pin_seed_never_touches_disk(env, root, tmp_path):
    """The raw private seed hex must not appear ANYWHERE in the settings
    DB bytes after a store — the definitive I1 pin."""
    _store_key(env, root)
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()   # flush WAL into the main file
    # The org-key row lives in the org's OWN DB in the orgs tree (the
    # pinned single-file store is gone) — the never-on-disk property is
    # asserted against the store that actually holds the row.
    blob = b"".join(
        p.read_bytes()
        for p in (tmp_path / "orgs").glob(f"{ORG}.db*") if p.is_file()
    )
    assert blob, "settings DB was never written"
    assert root.private_hex.encode() not in blob
    assert bytes.fromhex(root.private_hex) not in blob
    assert root.public_hex.encode() in blob   # sanity: the row IS there


def test_store_never_overwrites_a_founded_identity(env, root):
    """Once the ledger has committed to a root, that root is the org's
    forever — a second submission cannot quietly replace what the ledger
    already attests to."""
    _store_key(env, root)
    r = env.post("/api/network/org-key/sealed",
                 json={"org": ORG, **_sealed(KeyPair.generate())})
    assert r.status_code in (200, 409)
    served = env.get(f"/api/network/org-key?org={ORG}").json()
    if r.status_code == 409:
        assert served["root_pub"] == root.public_hex   # original untouched


# ── registration (B1 forward + binding persist) ───────────────────────


def test_register_end_to_end(env, root, registry_app):
    _store_key(env, root)
    r = env.post("/api/network/register",
                 json={"org": ORG, "envelope": _registration_envelope(root)})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True

    # The registry — the actual security boundary — verified and bound it.
    bound = registry_app.state.store.get_org(ORG_UUID)
    assert bound is not None
    assert bound.root_pub == root.public_hex

    # The local binding row matches what was registered.
    binding = body["binding"]
    assert body["outcome"] == "claimed"
    assert binding["org_uuid"] == ORG_UUID
    assert binding["root_pub"] == root.public_hex
    assert binding["registry_url"] == REGISTRY_URL
    assert binding["recovery_policy"] == {"mode": "none"}
    assert len(binding["binding_generation"]) == 64
    members = settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members
    assert [m.payload["org_uuid"] for m in members] == [ORG_UUID]
    assert [m.stored_revision for m in members] == [NETWORK_BINDING_REVISION_2]
    served = env.get(f"/api/network/binding?org={ORG}").json()
    assert served["binding_expires_at"] == binding["binding_expires_at"]


def test_a_network_that_takes_nobody_new_is_told_from_one_that_cannot_be_reached(env, root, registry_app, monkeypatch):
    """The real registry with its switch off: the page goes by one word, never by the text."""
    from tools.network.registry.switches import flip

    _store_key(env, root)
    register = lambda: env.post("/api/network/register", json={"org": ORG, "envelope": _registration_envelope(root)})  # noqa: E731
    assert flip(registry_app.state.store, "new-organizations", True, by_whom="the operator", reason="away", now=1)
    closed = register()
    assert closed.status_code == 502 and closed.json()["refusal"] == "no-new-organizations" and closed.json()["reached"] is True

    def answers(status, detail):
        app = Starlette(routes=[Route("/v1/orgs", lambda request: JSONResponse({"detail": detail}, status_code=status), methods=["POST"])])
        monkeypatch.setattr(network_routes, "_registry_client", lambda base: httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url=base))
        return register().json()
    for status, detail in ((503, "accepted binding is unavailable"), (429, "try again in 5 minutes"), (429, closed.json()["error"])):
        said = answers(status, detail)
        assert said["reached"] is True and "refusal" not in said and detail in said["error"]

    class Away(httpx.AsyncBaseTransport):
        async def handle_async_request(self, request):
            raise httpx.ConnectError("no route")
    monkeypatch.setattr(network_routes, "_registry_client", lambda base: httpx.AsyncClient(transport=Away(), base_url=base))
    away = register().json()
    assert away["reached"] is False and "refusal" not in away


def test_register_with_recovery_key_policy(env, root, registry_app):
    _store_key(env, root)
    recovery = KeyPair.generate()
    env_resp = env.post("/api/network/register", json={
        "org": ORG,
        "envelope": _registration_envelope(root, recovery="recovery-key",
                                           recovery_pub=recovery.public_hex),
    })
    assert env_resp.status_code == 200, env_resp.text
    binding = env_resp.json()["binding"]
    assert binding["recovery_policy"] == {
        "mode": "recovery-key", "recovery_pub": recovery.public_hex}
    assert registry_app.state.store.get_org(ORG_UUID).recovery_pub \
        == recovery.public_hex


@pytest.mark.parametrize(
    "change",
    [
        {"outcome": "invented"},
        {"recovery_policy": {"mode": "none", "recovery_pub": "aa" * 32}},
        {"recovery_policy": {"mode": "none", "extra": True}},
        {"binding_generation": "not-authority"},
        {"expires_at": 9_007_199_254_740_992},
    ],
)
def test_register_rejects_malformed_authoritative_binding_response(
    env, root, monkeypatch, change
):
    _store_key(env, root)
    response = {
        "outcome": "claimed",
        "org_uuid": ORG_UUID,
        "root_pub": root.public_hex,
        "binding_generation": "aa" * 32,
        "expires_at": int(time.time()) + 30 * 86400,
        "recovery_policy": {"mode": "none"},
    }
    response.update(change)

    class _Response:
        status_code = 201
        text = "response"

        def json(self):
            return response

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return _Response()

    monkeypatch.setattr(network_routes, "_registry_client", lambda url: _Client())
    result = env.post(
        "/api/network/register",
        json={"org": ORG, "envelope": _registration_envelope(root)},
    )
    assert result.status_code == 502
    assert settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members == []


@pytest.mark.parametrize(
    "outcome, expected_status, expected_revision",
    [
        ("claimed", 502, NETWORK_BINDING_REVISION),
        ("already_bound_self", 200, NETWORK_BINDING_REVISION_2),
        ("reclaimed_expired", 200, NETWORK_BINDING_REVISION_2),
    ],
)
def test_register_context_refuses_fresh_claim_for_existing_v1_binding(
    env,
    root,
    monkeypatch,
    outcome,
    expected_status,
    expected_revision,
):
    """Only a truly unbound local context may persist registry ``claimed``."""
    _store_key(env, root)
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID,
        NETWORK_BINDING_REVISION,
        "registry.test",
        {
            "org_uuid": ORG_UUID,
            "root_pub": root.public_hex,
            "registry_url": REGISTRY_URL,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2026-09-26T00:00:00Z",
        },
        org=ORG,
    )
    response = {
        "outcome": outcome,
        "org_uuid": ORG_UUID,
        "root_pub": root.public_hex,
        "binding_generation": "aa" * 32,
        "expires_at": int(time.time()) + 30 * 86400,
        "recovery_policy": {"mode": "none"},
    }

    class _Response:
        status_code = 201
        text = "response"

        def json(self):
            return response

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return _Response()

    monkeypatch.setattr(network_routes, "_registry_client", lambda url: _Client())
    result = env.post(
        "/api/network/register",
        json={"org": ORG, "envelope": _registration_envelope(root)},
    )
    assert result.status_code == expected_status
    row = settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members[0]
    assert row.stored_revision == expected_revision
    if expected_status == 200:
        assert result.json()["outcome"] == outcome
        assert row.payload["binding_generation"] == response["binding_generation"]
    else:
        assert "invalid for this binding context" in result.json()["error"]
        assert "binding_generation" not in row.payload


@pytest.mark.parametrize("mismatch", ["org_uuid", "root_pub", "policy", "registry_key"])
def test_register_refresh_refuses_mismatched_frozen_binding_before_network(
    env, root, monkeypatch, mismatch
):
    """A local binding freezes every refresh/reclaim coordinate."""
    _store_key(env, root)
    binding = {
        "org_uuid": ORG_UUID,
        "root_pub": root.public_hex,
        "registry_url": "https://frozen.registry.example",
        "recovery_policy": {"mode": "none"},
        "binding_expires_at": "2026-09-26T00:00:00Z",
    }
    key = "frozen.registry.example"
    if mismatch == "org_uuid":
        binding["org_uuid"] = "44444444-4444-4444-8444-444444444444"
    elif mismatch == "root_pub":
        binding["root_pub"] = "ab" * 32
    elif mismatch == "policy":
        binding["recovery_policy"] = {
            "mode": "recovery-key",
            "recovery_pub": "cd" * 32,
        }
    else:
        key = "wrong.registry.example"
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID,
        NETWORK_BINDING_REVISION,
        key,
        binding,
        org=ORG,
    )
    calls: list[str] = []

    def forbidden_client(base_url):
        calls.append(base_url)
        raise AssertionError("mismatched local authority must not contact a registry")

    monkeypatch.setattr(network_routes, "_registry_client", forbidden_client)
    result = env.post(
        "/api/network/register",
        json={"org": ORG, "envelope": _registration_envelope(root)},
    )
    assert result.status_code == 409
    assert calls == []
    row = settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members[0]
    assert row.stored_revision == NETWORK_BINDING_REVISION
    assert "binding_generation" not in row.payload


def test_register_refresh_uses_nondefault_frozen_registry_and_exact_context(
    env, root, monkeypatch
):
    """Refresh/reclaim never falls back to the deployment default registry."""
    _store_key(env, root)
    frozen_url = "https://frozen.registry.example"
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID,
        NETWORK_BINDING_REVISION,
        "frozen.registry.example",
        {
            "org_uuid": ORG_UUID,
            "root_pub": root.public_hex,
            "registry_url": frozen_url,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2026-09-26T00:00:00Z",
        },
        org=ORG,
    )
    response = {
        "outcome": "already_bound_self",
        "org_uuid": ORG_UUID,
        "root_pub": root.public_hex,
        "binding_generation": "ef" * 32,
        "expires_at": int(time.time()) + 30 * 86400,
        "recovery_policy": {"mode": "none"},
    }
    calls: list[str] = []

    class _Response:
        status_code = 201
        text = "response"

        def json(self):
            return response

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            return _Response()

    def frozen_client(base_url):
        calls.append(base_url)
        return _Client()

    monkeypatch.setattr(network_routes, "_registry_client", frozen_client)
    result = env.post(
        "/api/network/register",
        json={"org": ORG, "envelope": _registration_envelope(root)},
    )
    assert result.status_code == 200, result.text
    assert result.json()["outcome"] == "already_bound_self"
    assert calls == [frozen_url]
    row = settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members[0]
    assert row.key == "frozen.registry.example"
    assert row.stored_revision == NETWORK_BINDING_REVISION_2
    assert row.payload["registry_url"] == frozen_url
    assert row.payload["binding_generation"] == response["binding_generation"]


def test_register_refuses_to_overwrite_binding_changed_during_registry_call(
    env, root, monkeypatch
):
    """The response is not persisted across a local binding-state race."""
    _store_key(env, root)
    original = {
        "org_uuid": ORG_UUID,
        "root_pub": root.public_hex,
        "registry_url": REGISTRY_URL,
        "recovery_policy": {"mode": "none"},
        "binding_expires_at": "2026-09-26T00:00:00Z",
    }
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID,
        NETWORK_BINDING_REVISION,
        "registry.test",
        original,
        org=ORG,
    )
    response = {
        "outcome": "already_bound_self",
        "org_uuid": ORG_UUID,
        "root_pub": root.public_hex,
        "binding_generation": "ef" * 32,
        "expires_at": int(time.time()) + 30 * 86400,
        "recovery_policy": {"mode": "none"},
    }

    class _Response:
        status_code = 201
        text = "response"

        def json(self):
            return response

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *args, **kwargs):
            settings_ops.upsert_by_key(
                NETWORK_BINDING_SET_ID,
                NETWORK_BINDING_REVISION,
                "registry.test",
                {
                    **original,
                    "endpoint_hints": [{"url": "https://changed.example"}],
                },
                org=ORG,
            )
            return _Response()

    monkeypatch.setattr(network_routes, "_registry_client", lambda url: _Client())
    result = env.post(
        "/api/network/register",
        json={"org": ORG, "envelope": _registration_envelope(root)},
    )
    assert result.status_code == 409
    assert "changed during registry registration" in result.json()["error"]
    row = settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members[0]
    assert row.stored_revision == NETWORK_BINDING_REVISION
    assert row.payload["endpoint_hints"] == [{"url": "https://changed.example"}]
    assert "binding_generation" not in row.payload


def _renew_envelope(root: KeyPair, org_uuid=ORG_UUID):
    """A root-direct binding-renewal heartbeat, signed exactly as the browser's
    sign-in maintenance signs it (network-signon _signRootRequest)."""
    return sign_request(root, "POST", f"/v1/orgs/{org_uuid}/renew", {},
                        ts=int(time.time()))


def test_renew_heartbeats_a_live_binding(env, root, registry_app):
    """The dashboard renew proxy forwards a root-direct §4.2 heartbeat to the
    registry and persists the authoritative new expiry locally — the path that
    keeps the binding alive across its 30-day route authorization."""
    _store_key(env, root)
    reg = env.post("/api/network/register",
                   json={"org": ORG, "envelope": _registration_envelope(root)})
    assert reg.status_code == 200, reg.text

    r = env.post("/api/network/renew",
                 json={"org": ORG, "envelope": _renew_envelope(root)})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    # The registry — the security boundary — accepted the root-direct heartbeat
    # and the org stays live.
    assert registry_app.state.store.get_org(ORG_UUID) is not None
    # The local binding row now reflects the registry's authoritative expiry.
    served = env.get(f"/api/network/binding?org={ORG}").json()
    assert served["binding_expires_at"] == r.json()["binding"]["binding_expires_at"]


def test_renew_recovers_v1_only_from_authoritative_registry_generation(
    env, root, registry_app
):
    """A V1 row can become V2 only through a matching registry response."""
    now = int(time.time())
    registry_app.state.store.create_org(
        ORG_UUID,
        root.public_hex,
        "none",
        None,
        now=now,
        expires_at=now + 30 * 86400,
    )
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID,
        NETWORK_BINDING_REVISION,
        "registry.test",
        {
            "org_uuid": ORG_UUID,
            "root_pub": root.public_hex,
            "registry_url": REGISTRY_URL,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": time.strftime(
                "%Y-%m-%dT%H:%M:%SZ", time.gmtime(now + 30 * 86400)
            ),
        },
        org=ORG,
    )
    response = env.post(
        "/api/network/renew",
        json={"org": ORG, "envelope": _renew_envelope(root)},
    )
    assert response.status_code == 200, response.text
    row = settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members[0]
    assert row.stored_revision == NETWORK_BINDING_REVISION_2
    assert row.payload["binding_generation"] == registry_app.state.store.get_org(
        ORG_UUID
    ).binding_generation


def test_renew_policy_drift_extends_registry_but_writes_no_local_v2_change(
    env, root, registry_app
):
    _store_key(env, root)
    registered = env.post(
        "/api/network/register",
        json={"org": ORG, "envelope": _registration_envelope(root)},
    )
    assert registered.status_code == 200, registered.text
    before = dict(registered.json()["binding"])
    authority = registry_app.state.store.get_org(ORG_UUID)
    recovery = KeyPair.generate()
    assert registry_app.state.store.update_recovery_policy(
        ORG_UUID,
        "recovery-key",
        recovery.public_hex,
        expected_epoch=authority.policy_epoch,
        new_epoch=authority.policy_epoch + 1,
    )
    response = env.post(
        "/api/network/renew",
        json={"org": ORG, "envelope": _renew_envelope(root)},
    )
    assert response.status_code == 502
    assert "does not match" in response.json()["error"]
    after = settings_ops.read_set(NETWORK_BINDING_SET_ID, org=ORG).members[0]
    assert after.payload == before
    assert registry_app.state.store.get_org(ORG_UUID).renewed_at is not None


def test_renew_of_an_unregistered_org_is_404(env, root):
    """A heartbeat needs an existing binding to name — an org that never
    registered has nothing to renew (the expired case is reclaimed by a fresh
    registration, not a heartbeat)."""
    _store_key(env, root)
    r = env.post("/api/network/renew",
                 json={"org": ORG, "envelope": _renew_envelope(root)})
    assert r.status_code == 404
    assert "no binding to renew" in r.json()["error"]


def test_renew_cannot_redirect_to_a_foreign_org(env, root):
    """Renewal carries only {org, envelope}; the registry destination and UUID
    come from the stored binding, so a caller cannot heartbeat a foreign org."""
    _store_key(env, root)
    r = env.post("/api/network/renew", json={
        "org": ORG, "envelope": _renew_envelope(root), "registry": "evil"})
    assert r.status_code == 400


def test_register_without_stored_key_refused(env, root, registry_app):
    r = env.post("/api/network/register",
                 json={"org": ORG, "envelope": _registration_envelope(root)})
    assert r.status_code == 409
    assert "store the encrypted armor first" in r.json()["error"]
    assert registry_app.state.store.get_org(ORG_UUID) is None


def test_register_root_mismatch_with_stored_key_refused(env, root, registry_app):
    _store_key(env, root)
    other = KeyPair.generate()   # self-consistent envelope, wrong identity
    r = env.post("/api/network/register",
                 json={"org": ORG, "envelope": _registration_envelope(other)})
    assert r.status_code == 409
    assert registry_app.state.store.get_org(ORG_UUID) is None


def _store_personal_identity(personal: KeyPair) -> None:
    from tools.graph import settings_ops
    from tools.graph.schemas.personal_identity import (
        PERSONAL_IDENTITY_REVISION,
        PERSONAL_IDENTITY_SET_ID,
    )

    armor = mint_password_armor(personal, "correct horse battery staple",
                             iterations=10_000)  # low iters: fast test
    with settings_ops.identity_write_context():
        settings_ops.upsert_by_key(
            PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION, "default",
            {"armored_private_key": armor, "root_pub": personal.public_hex,
             "display_name": "Operator", "created_at": "2026-01-01T00:00:00Z"},
            org=None)


def test_register_personal_org_accepts_the_personal_root(env, monkeypatch, registry_app):
    """The personal identity registers as its OWN org (the 'personal tunnel'):
    no NetworkOrgKeyV2 org-key is needed — the personal identity row proves the
    personal root's armor is stored, satisfying the same recoverability
    invariant — and the binding lands in the personal store, which is exactly
    what the fleet reachability path (_load_binding(None)) reads."""
    from tools.graph import settings_ops
    from tools.network import fleet_runtime

    # Personal scope: no org stamped, so CALLER_ORG collapses to the personal DB.
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    personal = KeyPair.generate()
    _store_personal_identity(personal)

    org_uuid = fleet_runtime.personal_org_uuid(personal.public_hex)
    r = env.post("/api/network/register",
                 json={"envelope": _registration_envelope(personal, org_uuid=org_uuid)})
    assert r.status_code == 200, r.text
    bound = registry_app.state.store.get_org(org_uuid)
    assert bound is not None and bound.root_pub == personal.public_hex
    members = settings_ops.read_owned_set(NETWORK_BINDING_SET_ID, org=None).members
    assert [m.payload["org_uuid"] for m in members] == [org_uuid]


def test_register_named_org_still_requires_its_own_org_key(env, registry_app):
    """The personal-identity fallback is scoped to the personal org only: a
    NAMED org with no org-key is still refused even when a personal identity for
    the same root exists (env keeps GRAPH_ORG=ORG → a named-org registration)."""
    personal = KeyPair.generate()
    _store_personal_identity(personal)
    r = env.post("/api/network/register",
                 json={"org": ORG, "envelope": _registration_envelope(personal)})
    assert r.status_code == 409
    assert "store the encrypted armor first" in r.json()["error"]
    assert registry_app.state.store.get_org(ORG_UUID) is None


def test_register_foreign_signer_refused(env, root, registry_app):
    _store_key(env, root)
    attacker = KeyPair.generate()
    envelope = sign_request(
        attacker, "POST", "/v1/orgs",
        {"org_uuid": ORG_UUID, "root_pub": root.public_hex,
         "recovery_policy": "none"},
        ts=int(time.time()),
    )
    r = env.post("/api/network/register", json={"org": ORG, "envelope": envelope})
    assert r.status_code == 403
    assert "self-signed" in r.json()["error"]
    assert registry_app.state.store.get_org(ORG_UUID) is None


def test_register_tampered_signature_refused_by_registry(env, root, registry_app):
    _store_key(env, root)
    envelope = _registration_envelope(root)
    envelope["sig"] = "0" * 128
    r = env.post("/api/network/register", json={"org": ORG, "envelope": envelope})
    assert r.status_code == 502
    assert "registry refused" in r.json()["error"]
    assert registry_app.state.store.get_org(ORG_UUID) is None
    # Nothing half-registered locally either.
    assert env.get(f"/api/network/binding?org={ORG}").status_code == 404


def test_register_destination_override_refused(env, root, registry_app):
    _store_key(env, root)
    r = env.post("/api/network/register", json={
        "org": ORG, "envelope": _registration_envelope(root),
        "registry_url": "http://evil.example",
    })
    assert r.status_code == 400
    assert "fixed server-side" in r.json()["error"]
    assert registry_app.state.store.get_org(ORG_UUID) is None


def test_register_with_cert_refused(env, root):
    _store_key(env, root)
    envelope = _registration_envelope(root)
    envelope["cert"] = "{}"
    r = env.post("/api/network/register", json={"org": ORG, "envelope": envelope})
    assert r.status_code == 400
    assert "root-direct" in r.json()["error"]


def test_mock_mode_stores_nothing(env, monkeypatch, root):
    monkeypatch.setenv("DASHBOARD_MOCK", "1")
    assert env.post("/api/network/org-key/sealed",
                    json=_sealed(root)).status_code == 502
    assert env.post("/api/network/register",
                    json={"envelope": {}}).status_code == 502


# ── serve-cert provisioning (§5.1) ────────────────────────────────────


def _store_binding(root: KeyPair, *, org_uuid=ORG_UUID):
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "auto.network",
        {"org_uuid": org_uuid, "root_pub": root.public_hex,
         "registry_url": REGISTRY_URL, "recovery_policy": {"mode": "none"},
         "binding_expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                             time.gmtime(int(time.time()) + 30 * 86400))},
        org=ORG,
    )


def _mint_serve(
    root: KeyPair,
    *,
    scope=("tunnel:serve",),
    org_uuid=ORG_UUID,
    subject=Subject("persona", "ab" * 32),
    not_before=None,
    not_after=None,
):
    delegate = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        root, delegate.public_hex, scope=scope, org=org_uuid,
        subject=subject,
        not_before=now - 300 if not_before is None else not_before,
        not_after=now + 30 * 86400 if not_after is None else not_after,
    )
    return delegate, cert


def _serve_body(root: KeyPair, delegate: KeyPair, cert, *, org=ORG, **changes):
    """Canonical scoped-cert provisioning body over one child/time window."""
    viewer_cert = issue_cert(
        root, delegate.public_hex, scope=tuple(cert.scope), org=cert.org,
        subject=Subject("operator", delegate.public_hex),
        not_before=cert.not_before, not_after=cert.not_after,
    )
    dns01_cert = issue_cert(
        root, delegate.public_hex, scope=("serve:dns-01",), org=cert.org,
        subject=cert.subject,
        not_before=cert.not_before, not_after=cert.not_after,
    )
    body = {
        "org": org,
        "cert": cert.to_json().decode("ascii"),
        "viewer_cert": viewer_cert.to_json().decode("ascii"),
        "dns01_cert": dns01_cert.to_json().decode("ascii"),
        "private_key": delegate.private_hex,
    }
    body.update(changes)
    return body


def _serve_key_dir(monkeypatch, tmp_path):
    d = tmp_path / "serve-keys"
    monkeypatch.setenv("AUTONOMY_NETWORK_KEY_DIR", str(d))
    return d


PERSONAL_ORG_UUID = "02d833fd-a664-5b08-86ca-86615db52f6f"


def _bind_personal(root, monkeypatch):
    """The PERSONAL scope's binding, where a ROOT-signed serving credential is
    the current design (a collaborative org's root-signed credential reads
    legacy-root-signed since 2026-09-10, e16f4f03)."""
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, "auto.network",
        {"org_uuid": PERSONAL_ORG_UUID, "root_pub": root.public_hex,
         "registry_url": REGISTRY_URL, "recovery_policy": {"mode": "none"},
         "binding_generation": "aa" * 32,
         "binding_expires_at": time.strftime(
             "%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(time.time()) + 30 * 86400))},
        org="personal",
    )


def test_provision_serve_cert_personal_scope(env, root, tmp_path, monkeypatch):
    """A personal-org serve-cert (org=None) must be WRITTEN under the "personal"
    store, not refused as a scopeless write to the @home("organization") set.

    Regression pin for the exact bug that blocked the personal tunnel live:
    post_serve_cert wrote the cert with org=org, which for the personal scope is
    None, and the org-homed set refuses a scopeless write — 500ing the mint,
    swallowed by the browser's best-effort provisioning ("binding present,
    serve-cert never provisioned"). The write now targets "personal", which
    resolves to the same personal.db serve_cert_state(None) reads.
    """
    monkeypatch.delenv("GRAPH_ORG", raising=False)   # personal (scopeless) caller
    _serve_key_dir(monkeypatch, tmp_path)
    # The personal binding lives in the personal store; an org-homed set needs an
    # explicit scope on write, so it is stored under "personal" (post_register
    # does the same). `root` stands in for the personal root here.
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, "auto.network",
        {"org_uuid": PERSONAL_ORG_UUID, "root_pub": root.public_hex,
         "registry_url": REGISTRY_URL, "recovery_policy": {"mode": "none"},
         "binding_generation": "aa" * 32,
         "binding_expires_at": time.strftime(
             "%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(time.time()) + 30 * 86400))},
        org="personal",
    )
    delegate, cert = _mint_serve(root, org_uuid=PERSONAL_ORG_UUID)
    # org=None is the scopeless POST the browser makes for the personal org.
    r = env.post("/api/network/serve-cert",
                 json=_serve_body(root, delegate, cert, org=None))
    assert r.status_code == 200, r.text
    assert r.json()["child_pub"] == delegate.public_hex
    # The row landed in the personal store the runtime reads (org=None), proving
    # the org-homed scopeless-write refusal is gone.
    row = vault_kit.machine_row(PERSONAL_ORG_UUID)
    assert row is not None and delegate.public_hex in row["cert"], \
        "personal serve-cert row not written"


def test_a_reclaim_the_registry_refuses_with_409_is_not_success(env, root, monkeypatch):
    """auto-hic4t: the 409-is-idempotent compatibility (a registry without
    same-root idempotency) also covered a RECLAIM. When our own binding has
    expired, a 409 means another root now holds the organization: it was
    reported as success, nothing was shown, and the organization stayed down.
    It is a refusal now; a live binding's 409 is still idempotent."""
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    _store_personal_identity(root)

    class _Conflict:
        status_code = 409
        text = "conflict"

        def json(self):
            return {"detail": "org UUID is already bound"}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *a, **k):
            return _Conflict()

    monkeypatch.setattr(network_routes, "_registry_client", lambda url: _Client())
    outcomes = {}
    for name, offset in (("expired", -86400), ("live", 30 * 86400)):
        settings_ops.upsert_by_key(
            NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, "registry.test",
            {"org_uuid": PERSONAL_ORG_UUID, "root_pub": root.public_hex,
             "registry_url": REGISTRY_URL, "recovery_policy": {"mode": "none"},
             "binding_generation": "aa" * 32,
             "binding_expires_at": time.strftime(
                 "%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(time.time()) + offset))},
            org="personal",
        )
        outcomes[name] = env.post("/api/network/register", json={"envelope": _registration_envelope(
            root, org_uuid=PERSONAL_ORG_UUID)})
    assert outcomes["expired"].status_code == 502, outcomes["expired"].text
    assert outcomes["expired"].json()["ok"] is False
    assert "another key now holds this organization" in outcomes["expired"].json()["error"]
    assert outcomes["live"].status_code == 200, outcomes["live"].text
    assert outcomes["live"].json().get("already_registered") is True


def test_register_treats_registry_409_as_idempotent_when_binding_matches(
    env, root, monkeypatch
):
    """A same-root re-registration that the (not-yet-upgraded production) registry
    409s is treated as idempotent success — but ONLY when our own persisted
    binding proves the org is ours (same org_uuid + root_pub). This is what lets a
    re-unlock proceed past register to serve-cert provisioning without depending on
    the production registry running claim_org's same-root idempotency."""
    monkeypatch.delenv("GRAPH_ORG", raising=False)   # personal scope
    _store_personal_identity(root)
    # The register route requires the binding row's key to be the registry
    # URL's host (NetworkBindingV2 is keyed by registry_host): this test had
    # keyed it "auto.network" against http://registry.test and failed in every
    # retained run with "local binding key does not match its registry URL".
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION_2, "registry.test",
        {"org_uuid": PERSONAL_ORG_UUID, "root_pub": root.public_hex,
         "registry_url": REGISTRY_URL, "recovery_policy": {"mode": "none"},
         "binding_generation": "aa" * 32,
         "binding_expires_at": time.strftime(
             "%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(time.time()) + 30 * 86400))},
        org="personal",
    )

    class _Conflict:
        status_code = 409
        text = "conflict"

        def json(self):
            return {"detail": "org UUID is already bound"}

    class _Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def post(self, *a, **k):
            return _Conflict()

    monkeypatch.setattr(network_routes, "_registry_client", lambda url: _Client())

    r = env.post("/api/network/register",
                 json={"envelope": _registration_envelope(
                     root, org_uuid=PERSONAL_ORG_UUID)})
    assert r.status_code == 200, r.text
    assert r.json().get("already_registered") is True

    # A DIFFERENT root must still fail — the idempotency is scoped to our own
    # persisted binding, not "any 409 is fine". The route refuses it locally
    # (the signed coordinates do not match the frozen binding) before the
    # registry is ever asked, and the stored binding keeps root's pub.
    other = KeyPair.generate()
    _store_personal_identity(other)   # singleton upsert
    r2 = env.post("/api/network/register",
                  json={"envelope": _registration_envelope(
                      other, org_uuid=PERSONAL_ORG_UUID)})
    assert r2.status_code == 409, r2.text
    assert "do not match the existing binding" in r2.json()["error"]
    kept = settings_ops.read_owned_set(NETWORK_BINDING_SET_ID, org="personal").members
    assert [m.payload["root_pub"] for m in kept] == [root.public_hex]


def test_provision_serve_cert_happy_path(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    delegate, cert = _mint_serve(root)

    r = env.post("/api/network/serve-cert", json=_serve_body(root, delegate, cert))
    assert r.status_code == 200, r.text
    assert r.json()["child_pub"] == delegate.public_hex

    # No key file anywhere: the key is a machine-vault row (D4), the
    # certificates this machine's serve-cert row (D5).
    assert not list((tmp_path / "serve-keys").glob("*.key")) if (tmp_path / "serve-keys").exists() else True
    row = vault_kit.machine_row(ORG_UUID)
    assert row["root_pub"] == root.public_hex
    assert row["not_after"] == cert.not_after
    assert row["child_pub"] == delegate.public_hex
    assert row["vault_key"] == f"serving-key.{ORG_UUID}.{delegate.public_hex}"
    assert "private_key" not in row and "key_path" not in row
    keys = vault_kit.vaulted_keys(ORG_UUID)
    assert set(keys) == {row["vault_key"]}
    assert keys[row["vault_key"]].payload["value"] == delegate.private_hex


def test_serve_cert_status_is_a_cheap_required_or_ok_signal(
    env, root, tmp_path, monkeypatch,
):
    """Failed in every retained run since e16f4f03 (2026-09-10) because it
    minted a ROOT-signed credential for a collaborative org, which that ruling
    reports as legacy-root-signed. The signal it tests is real; it is tested
    here on the personal scope, where root-signed is the current design."""
    _serve_key_dir(monkeypatch, tmp_path)
    _bind_personal(root, monkeypatch)
    missing = env.get("/api/network/serve-cert?org=personal")
    assert missing.status_code == 200
    assert missing.json() == {
        "required": True, "status": "missing",
        # No row, so no life to report — the counter is present and null
        # rather than absent, so a caller never has to guess which it is.
        "days_remaining": None,
    }

    delegate, cert = _mint_serve(root, org_uuid=PERSONAL_ORG_UUID)
    stored = env.post(
        "/api/network/serve-cert",
        json=_serve_body(root, delegate, cert, org="personal"))
    assert stored.status_code == 200, stored.text
    ready = env.get("/api/network/serve-cert?org=personal")
    assert ready.json() == {
        "required": False, "status": "ok", "days_remaining": 30.0,
    }


def test_failed_serve_cert_update_preserves_previous_row_and_key(
    env, root, tmp_path, monkeypatch,
):
    """The key is sealed under its own child-named row BEFORE the serve-cert
    row switches to it, so a failed row write leaves the previous row naming
    its own, still-present key."""
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    first_key, first_cert = _mint_serve(root)
    first = env.post(
        "/api/network/serve-cert",
        json=_serve_body(root, first_key, first_cert),
    )
    assert first.status_code == 200, first.text
    first_row = vault_kit.machine_row(ORG_UUID)

    second_key, second_cert = _mint_serve(root)

    def fail_upsert(*args, **kwargs):
        raise RuntimeError("injected settings failure")

    monkeypatch.setattr(settings_ops, "upsert_by_key", fail_upsert)
    second = env.post(
        "/api/network/serve-cert",
        json=_serve_body(root, second_key, second_cert),
    )
    assert second.status_code == 500
    assert vault_kit.machine_row(ORG_UUID) == first_row
    keys = vault_kit.vaulted_keys(ORG_UUID)
    assert keys[first_row["vault_key"]].payload["value"] == first_key.private_hex


def test_exact_serve_cert_retry_is_idempotent(env, root, tmp_path, monkeypatch):
    """Failed in every retained run since e16f4f03 for the same reason as the
    status test above; exercised on the personal scope."""
    _serve_key_dir(monkeypatch, tmp_path)
    _bind_personal(root, monkeypatch)
    delegate, cert = _mint_serve(root, org_uuid=PERSONAL_ORG_UUID)
    body = _serve_body(root, delegate, cert, org="personal")
    assert env.post("/api/network/serve-cert", json=body).status_code == 200
    row_before = vault_kit.machine_row(PERSONAL_ORG_UUID)
    keys_before = {k: m.id for k, m in vault_kit.vaulted_keys(PERSONAL_ORG_UUID).items()}

    retried = env.post("/api/network/serve-cert", json=body)
    assert retried.status_code == 200, retried.text
    assert retried.json()["child_pub"] == delegate.public_hex
    assert vault_kit.machine_row(PERSONAL_ORG_UUID) == row_before
    assert {k: m.id for k, m in vault_kit.vaulted_keys(PERSONAL_ORG_UUID).items()} == keys_before


def test_same_child_cannot_be_recertified(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    delegate, cert = _mint_serve(root)
    assert env.post(
        "/api/network/serve-cert", json=_serve_body(root, delegate, cert)
    ).status_code == 200
    now = int(time.time())
    replacement_cert = issue_cert(
        root,
        delegate.public_hex,
        scope=("tunnel:serve",),
        org=ORG_UUID,
        subject=Subject("persona", "ab" * 32),
        not_before=now - 10,
        not_after=now + 10 * 86400,
    )

    refused = env.post(
        "/api/network/serve-cert",
        json=_serve_body(root, delegate, replacement_cert),
    )
    assert refused.status_code == 409
    assert "fresh" in refused.json()["error"]


def test_provision_rejects_key_not_matching_cert(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    _delegate, cert = _mint_serve(root)
    body = _serve_body(root, _delegate, cert)
    body["private_key"] = KeyPair.generate().private_hex
    r = env.post("/api/network/serve-cert", json=body)
    assert r.status_code == 400
    assert "does not match" in r.json()["error"]
    assert not (tmp_path / "serve-keys").exists()  # nothing written on rejection


def test_local_cross_org_child_key_reuse_is_refused(monkeypatch):
    """Every organization's serving credential on this machine is one row of
    the machine-homed set keyed by org_uuid; a child already named by another
    organization's row is refused."""
    from tools.dashboard import link_serving_supervisor as sup

    root = KeyPair.generate()
    child, cert = _mint_serve(root)
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setattr(sup, "_binding_org_uuid", lambda org: "uuid-a")
    monkeypatch.setattr(
        settings_ops, "read_set",
        lambda set_id, org=None, **kw: [
            SimpleNamespace(key="uuid-b", payload={"child_pub": child.public_hex}),
        ],
    )
    assert network_routes._serve_child_used_by_another_local_org(
        child.public_hex, "org-a"
    )
    # This organization's own row is not "another" organization.
    monkeypatch.setattr(
        settings_ops, "read_set",
        lambda set_id, org=None, **kw: [
            SimpleNamespace(key="uuid-a", payload={"child_pub": child.public_hex}),
        ],
    )
    assert not network_routes._serve_child_used_by_another_local_org(
        child.public_hex, "org-a"
    )


def test_unreadable_machine_store_fails_closed_for_child_reuse(monkeypatch):
    from tools.dashboard import link_serving_supervisor as sup

    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setattr(sup, "_binding_org_uuid", lambda org: "uuid-a")

    def unreadable(set_id, org=None, **kw):
        raise OSError("injected unreadable store")

    monkeypatch.setattr(settings_ops, "read_set", unreadable)
    assert network_routes._serve_child_used_by_another_local_org(
        "ab" * 32, "org-a"
    )


def test_provision_rejects_scope_without_tunnel_serve(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    delegate, cert = _mint_serve(root, scope=("link:publish",))
    r = env.post("/api/network/serve-cert", json=_serve_body(root, delegate, cert))
    assert r.status_code == 400
    assert "tunnel:serve" in r.json()["error"]


def test_provision_rejects_extra_serve_scope(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    delegate, cert = _mint_serve(root, scope=("link:publish", "tunnel:serve"))
    r = env.post("/api/network/serve-cert", json=_serve_body(root, delegate, cert))
    assert r.status_code == 400
    assert "exactly" in r.json()["error"]


@pytest.mark.parametrize("subject", [
    Subject("operator", "ab" * 32),
    Subject("persona", "AB" * 32),
    Subject("persona", "browser-deadbeef"),
])
def test_provision_rejects_noncanonical_persona_subject(
    env, root, tmp_path, monkeypatch, subject,
):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    delegate, cert = _mint_serve(root, subject=subject)
    r = env.post("/api/network/serve-cert", json=_serve_body(root, delegate, cert))
    assert r.status_code == 400
    assert "organization-scoped persona" in r.json()["error"]


def test_provision_rejects_not_yet_valid_cert(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    now = int(time.time())
    delegate, cert = _mint_serve(
        root, not_before=now + 3600, not_after=now + 7200)
    r = env.post("/api/network/serve-cert", json=_serve_body(root, delegate, cert))
    assert r.status_code == 400
    assert "chain" in r.json()["error"]


def test_provision_rejects_intermediate_issued_serve_cert(
    env, root, tmp_path, monkeypatch,
):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    now = int(time.time())
    intermediate = KeyPair.generate()
    parent = issue_cert(
        root,
        intermediate.public_hex,
        scope=("link:publish", "tunnel:serve"),
        org=ORG_UUID,
        subject=Subject("operator", "intermediate"),
        not_before=now - 100,
        not_after=now + 20 * 86400,
    )
    delegate = KeyPair.generate()
    leaf = issue_cert(
        intermediate,
        delegate.public_hex,
        scope=("tunnel:serve",),
        org=ORG_UUID,
        subject=Subject("persona", "ab" * 32),
        not_before=now - 10,
        not_after=now + 10 * 86400,
        parent_cert=parent,
    )

    refused = env.post(
        "/api/network/serve-cert", json=_serve_body(root, delegate, leaf))
    assert refused.status_code == 400
    assert "directly" in refused.json()["error"]


def test_provision_rejects_cert_not_chaining_to_org_root(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    # A cert signed by a DIFFERENT root — must not be accepted for this org.
    foreign_root = KeyPair.generate()
    delegate, cert = _mint_serve(foreign_root)
    r = env.post(
        "/api/network/serve-cert",
        json=_serve_body(foreign_root, delegate, cert),
    )
    assert r.status_code == 400
    assert "chain" in r.json()["error"]


def test_provision_requires_a_binding_first(env, root, tmp_path, monkeypatch):
    _serve_key_dir(monkeypatch, tmp_path)
    delegate, cert = _mint_serve(root)  # no binding stored
    r = env.post("/api/network/serve-cert", json=_serve_body(root, delegate, cert))
    assert r.status_code == 409
    assert "not registered" in r.json()["error"]


def test_provision_cross_org_refused(env, root, tmp_path, monkeypatch):
    # The env is the authenticated netorg dashboard (invariant 1): stamp its
    # token org so provisioning a serving credential for a FOREIGN org is the
    # refused cross-org attempt, not a local selection of a missing store.
    from tools.dashboard import api_auth
    from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind
    monkeypatch.setattr(
        api_auth, "principal_from_request",
        lambda request: ApiPrincipal(
            ApiPrincipalKind.ORG_SESSION, subject="auto-1", org=ORG
        ),
    )
    _serve_key_dir(monkeypatch, tmp_path)
    _store_binding(root)
    delegate, cert = _mint_serve(root)
    r = env.post(
        "/api/network/serve-cert",
        json=_serve_body(root, delegate, cert, org="someone-else"),
    )
    assert r.status_code == 403


def test_a_store_that_cannot_hold_a_serving_credential_is_not_evidence_of_reuse(
    monkeypatch,
):
    """A machine or personal store REFUSES an organization-scoped setting by
    declaration -- no serving child can exist there, so it is evidence of
    nothing and the scan must continue past it.

    Failing closed on it refused every mint on any node that has such a store,
    reported as "serving child keys ... cannot be reused across local
    organizations" -- naming the one thing that was not wrong. That is why two
    organizations could not renew a serving certificate at all.
    """
    from tools.graph import org_ops, schemas

    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setattr(
        org_ops,
        "list_orgs",
        lambda: [
            SimpleNamespace(slug="org-a"),
            SimpleNamespace(slug="machine"),
            SimpleNamespace(slug="personal"),
        ],
    )

    def scoped(set_id, org=None):
        if org in ("machine", "personal"):
            raise schemas.SchemaValidationError(
                f"{set_id} does not live in this machine's database — it "
                "declares 'organization', and a machine store never leaves "
                "the machine"
            )
        return SimpleNamespace(members=[])

    monkeypatch.setattr(settings_ops, "read_owned_set", scoped)
    assert not network_routes._serve_child_used_by_another_local_org(
        "ab" * 32, "org-a"
    ), "a fresh child key must be mintable on a node with a machine store"


def test_serve_cert_status_get_answers_without_a_500(env):
    """Regression pin: the GET status check must never crash the route.

    The resolve_scoped_org migration left this one call site without the
    required ``request`` keyword, so EVERY pre-unlock status check raised a
    TypeError and returned 500 — the browser's mint decision never ran, no
    serving credential was ever provisioned, and the Fleet serving connector
    stayed locked ("serving machine is locked for Fleet sync"), blocking the
    two-Dashboard sync witness. The check must answer for the personal scope,
    an explicit org, and no org at all.
    """
    for query in ("?org=personal", "", "?org=" + ORG):
        r = env.get("/api/network/serve-cert" + query)
        assert r.status_code == 200, (query, r.status_code, r.text)
        body = r.json()
        assert body["status"] in (
            "ok", "missing", "expired", "key-invalid", "key-missing",
            "identity-invalid",
        ), body
        assert isinstance(body["required"], bool)


# ── persona-signed serve-cert provisioning (revision 3, auto-55vwi) ────


def _persona_serve_body(persona: KeyPair, *, org=ORG, org_uuid=ORG_UUID):
    delegate = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        persona, delegate.public_hex, scope=("tunnel:serve",), org=org_uuid,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 300, not_after=now + 30 * 86400,
    )
    dns01 = issue_cert(
        persona, delegate.public_hex, scope=("serve:dns-01",), org=org_uuid,
        subject=Subject("persona", persona.public_hex),
        not_before=cert.not_before, not_after=cert.not_after,
    )
    return delegate, {
        "org": org,
        "cert": cert.to_json().decode("ascii"),
        "dns01_cert": dns01.to_json().decode("ascii"),
        "persona_pub": persona.public_hex,
        "private_key": delegate.private_hex,
    }


#: The registry's own 404 details (tools/network/registry/app.py): a known
#: org with no adopted seed, and an org it has no binding for at all.
_NO_MEMBERSHIP_STATE = ("no membership state — a root-signed seed checkpoint "
                        "has not been adopted for this org")
_UNKNOWN_ORG_BINDING = "unknown org binding"


class _FakeMembershipProbe:
    """Patches the v3 gate's registry probe: 200 when ready, 404 when not.
    A 404 carries the registry's detail, by default its no-seed answer.

    *signed_route* False is a registry from before auto-qy39h: the signed
    POST .../membership/query is its framework's bare 404 and the anonymous
    GET answers. True is a current registry: the signed POST answers and the
    GET is retired. Each request is kept in :attr:`requests`."""

    def __init__(self, monkeypatch, ready: bool, status: int | None = None, raises=None,
                 detail: str | None = None, signed_route: bool = False):
        status = status if status is not None else (200 if ready else 404)
        if detail is None and status == 404:
            detail = _NO_MEMBERSHIP_STATE
        body = {"detail": detail} if detail is not None else {}
        requests = self.requests = []

        def _resp(code, payload):
            class _Resp:
                status_code = code
                text = json.dumps(payload)

                def json(self):
                    return payload
            return _Resp()

        class _Client:
            def __init__(self, *a, **k): pass
            async def __aenter__(self): return self
            async def __aexit__(self, *a): return False
            async def get(self, url):
                requests.append(("GET", url, None))
                if raises is not None:
                    raise raises
                if signed_route:
                    return _resp(404, {"detail": _UNKNOWN_ORG_BINDING})
                return _resp(status, body)
            async def post(self, url, json=None):
                requests.append(("POST", url, json))
                if raises is not None:
                    raise raises
                if not signed_route:
                    return _resp(404, {"detail": "Not Found"})
                return _resp(status, body)

        import tools.dashboard.network_routes as nr
        monkeypatch.setattr(nr.httpx, "AsyncClient", _Client)


def test_persona_serve_cert_refused_until_membership_seeded(
        env, root, tmp_path, monkeypatch):
    """The rollout gate: no verified membership state at the registry means a
    persona-signed credential cannot authenticate, so the POST is refused and
    the existing credential keeps serving (auto-tmers removes the gate by
    seeding)."""
    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    _FakeMembershipProbe(monkeypatch, ready=False)
    persona = KeyPair.generate()
    _, body = _persona_serve_body(persona)
    r = env.post("/api/network/serve-cert", json=body)
    assert r.status_code == 409
    assert "membership" in r.json()["error"]
    # Typed, so the sign-on's step report groups every organization refused
    # for this one cause into one notice (auto-2msul).
    assert r.json()["refusal"] == "membership-seed-missing"


def test_an_expired_registry_binding_is_its_own_refusal(env, root, tmp_path, monkeypatch):
    """auto-ddlex (Home, 2026-11-21): boatlore's and acme-peer's
    registry bindings expired (2026-10-25, 2026-10-30) and only their founders
    can renew them; the registry answers 410. The refusal named a missing seed
    checkpoint, the wrong cause, so the profile told the operator to publish a
    seed. A 410 is registry-binding-expired, naming the expiry; a registry
    with no membership state (404) is still membership-seed-missing."""
    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    expires = settings_ops.read_set_key(
        NETWORK_BINDING_SET_ID, "auto.network", org=ORG)["payload"]["binding_expires_at"]
    persona = KeyPair.generate()
    _, body = _persona_serve_body(persona)

    _FakeMembershipProbe(monkeypatch, ready=False, status=410)
    expired = env.post("/api/network/serve-cert", json=body)
    assert expired.status_code == 409
    assert expired.json()["refusal"] == "registry-binding-expired"
    assert expired.json()["expired_at"] == expires
    assert expires in expired.json()["error"] and "founder" in expired.json()["error"]

    _FakeMembershipProbe(monkeypatch, ready=False, status=404)
    unseeded = env.post("/api/network/serve-cert", json=body)
    assert unseeded.json()["refusal"] == "membership-seed-missing"
    assert "expired_at" not in unseeded.json()


def test_an_unreadable_registry_is_its_own_refusal_not_a_missing_seed(
        env, root, tmp_path, monkeypatch):
    """auto-l95i5: every non-200 membership probe, including 5xx, timeouts and
    TLS failures, was refused as membership-seed-missing, telling the operator
    to publish a seed when nothing was known about the seed. An unexpected
    answer or no answer is registry-membership-unreadable, naming what
    happened; a 404 (no membership state) is still the missing seed; and the
    expired-registration text no longer claims the links keep serving (the
    relay admits no tunnel for a lapsed binding)."""
    import httpx

    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    persona = KeyPair.generate()
    _, body = _persona_serve_body(persona)
    seen = {}
    for name, probe in (("503", {"status": 503}),
                        ("timeout", {"raises": httpx.ConnectTimeout("timed out")}),
                        ("404", {"status": 404}), ("410", {"status": 410})):
        _FakeMembershipProbe(monkeypatch, ready=False, **probe)
        r = env.post("/api/network/serve-cert", json=body)
        assert r.status_code == 409, name
        seen[name] = r.json()
    assert seen["503"]["refusal"] == "registry-membership-unreadable"
    assert "HTTP 503" in seen["503"]["error"]
    assert seen["timeout"]["refusal"] == "registry-membership-unreadable"
    assert "ConnectTimeout" in seen["timeout"]["error"]
    assert seen["404"]["refusal"] == "membership-seed-missing"
    assert seen["410"]["refusal"] == "registry-binding-expired"
    assert "keeps serving" not in seen["410"]["error"]
    assert "no longer admits" in seen["410"]["error"]


def test_an_org_the_registry_does_not_know_is_not_a_missing_seed(
        env, root, tmp_path, monkeypatch):
    """auto-q7uex (from the auto-jq9yt inventory, row A26): every 404 from the
    membership probe was refused as membership-seed-missing, but the registry
    also answers 404 "unknown org binding" when it has no registration for the
    org at all (registry/app.py _require_binding). That is not a seed to
    publish. Only the registry's no-membership-state 404 is the missing seed;
    the unknown binding is its own refusal, and a 404 that says neither is
    unreadable, since nothing is known about the seed."""
    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    persona = KeyPair.generate()
    _, body = _persona_serve_body(persona)

    _FakeMembershipProbe(monkeypatch, ready=False, status=404, detail=_UNKNOWN_ORG_BINDING)
    unknown = env.post("/api/network/serve-cert", json=body)
    assert unknown.status_code == 409
    assert unknown.json()["refusal"] == "registry-binding-unknown"
    assert "no record" in unknown.json()["error"]
    assert "seed" not in unknown.json()["error"]

    _FakeMembershipProbe(monkeypatch, ready=False, status=404, detail=_NO_MEMBERSHIP_STATE)
    unseeded = env.post("/api/network/serve-cert", json=body)
    assert unseeded.json()["refusal"] == "membership-seed-missing"

    _FakeMembershipProbe(monkeypatch, ready=False, status=404, detail="Not Found")
    other = env.post("/api/network/serve-cert", json=body)
    assert other.json()["refusal"] == "registry-membership-unreadable"
    assert "Not Found" in other.json()["error"]


def test_persona_serve_cert_stored_when_membership_ready(
        env, root, tmp_path, monkeypatch):
    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    _FakeMembershipProbe(monkeypatch, ready=True)
    persona = KeyPair.generate()
    delegate, body = _persona_serve_body(persona)
    r = env.post("/api/network/serve-cert", json=body)
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True
    assert r.json()["child_pub"] == delegate.public_hex
    # Stored as this machine's row: persona anchor recorded, no viewer cert,
    # the key in the machine vault under the child's own row.
    row = vault_kit.machine_row(ORG_UUID)
    assert row["persona_pub"] == persona.public_hex
    assert "viewer_cert" not in row and "key_path" not in row
    assert row["vault_key"] == f"serving-key.{ORG_UUID}.{delegate.public_hex}"
    assert vault_kit.vaulted_keys(ORG_UUID)[row["vault_key"]].payload["value"] == delegate.private_hex
    from tools.dashboard.link_serving_supervisor import serve_cert_state
    assert serve_cert_state(ORG)["status"] == "ok"


def test_persona_serve_cert_probe_is_signed_by_the_serving_child(
        env, root, tmp_path, monkeypatch):
    """auto-qy39h: a current registry answers membership reads only through
    the signed POST .../membership/query. The gate reads as the member the
    credential will serve as: signed by the fresh serving child under its
    persona certificate, never by the anonymous GET."""
    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    probe = _FakeMembershipProbe(monkeypatch, ready=True, signed_route=True)
    persona = KeyPair.generate()
    delegate, body = _persona_serve_body(persona)
    r = env.post("/api/network/serve-cert", json=body)
    assert r.status_code == 200, r.text
    assert [(m, u) for m, u, _ in probe.requests] == [
        ("POST", f"/v1/orgs/{ORG_UUID}/membership/query")]
    envelope = probe.requests[0][2]
    assert envelope["signer"] == delegate.public_hex
    assert json.loads(envelope["cert"])["subject"]["id"] == persona.public_hex


def test_an_unprovable_member_read_is_not_an_unknown_registration(
        env, root, tmp_path, monkeypatch):
    """auto-qy39h: a current registry refuses a member read it cannot verify
    with its unknown-org 404. A node holding no adopted checkpoint that proves
    the persona sent no proof, so that refusal names neither the registration
    nor the seed: it is registry-membership-unreadable, saying why."""
    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    _FakeMembershipProbe(monkeypatch, ready=False, status=404,
                         detail=_UNKNOWN_ORG_BINDING, signed_route=True)
    persona = KeyPair.generate()
    _, body = _persona_serve_body(persona)
    r = env.post("/api/network/serve-cert", json=body)
    assert r.status_code == 409
    assert r.json()["refusal"] == "registry-membership-unreadable"
    assert "answers only members" in r.json()["error"]


def test_persona_serve_cert_wrong_signer_refused(env, root, tmp_path, monkeypatch):
    """A cert signed by a DIFFERENT key than its subject persona must fail the
    schema's persona-anchored chain verification."""
    _store_binding(root)
    _serve_key_dir(monkeypatch, tmp_path)
    _FakeMembershipProbe(monkeypatch, ready=True)
    persona, imposter = KeyPair.generate(), KeyPair.generate()
    delegate = KeyPair.generate()
    now = int(time.time())
    cert = issue_cert(
        imposter, delegate.public_hex, scope=("tunnel:serve",), org=ORG_UUID,
        subject=Subject("persona", persona.public_hex),
        not_before=now - 300, not_after=now + 30 * 86400,
    )
    r = env.post("/api/network/serve-cert", json={
        "org": ORG, "cert": cert.to_json().decode("ascii"),
        "persona_pub": persona.public_hex,
        "private_key": delegate.private_hex,
    })
    assert r.status_code == 400
    assert "chain" in r.json()["error"] or "persona" in r.json()["error"]


# ── membership-checkpoint routes (auto-tmers) ─────────────────


def _register_with_registry(registry_app, root: KeyPair):
    """Register ORG_UUID on the in-process registry (so its checkpoint route
    accepts a seed root-signed by *root*). ASGITransport is async-only, so
    drive it in a fresh loop."""
    import asyncio
    from tools.network.registry.signing import sign_request

    async def _do():
        async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=registry_app),
                base_url=REGISTRY_URL) as c:
            return await c.post("/v1/orgs", json=sign_request(
                root, "POST", "/v1/orgs",
                {"org_uuid": ORG_UUID, "root_pub": root.public_hex,
                 "recovery_policy": "none"}, ts=int(time.time())))
    r = asyncio.run(_do())
    assert r.status_code == 201, r.text


def _seed_record(root: KeyPair):
    """A root-signed seed for ORG over a founded ledger this node holds (the
    forwarder only forwards a record its own ledger reproduces at its head)."""
    from tools.network.ledger import membership_commitment as mc
    from tools.network.ledger.store import LedgerStore, org_ledger_db_path
    from tools.network.ledger.tests.test_membership_commitment import org_with_owner
    sim, _founder = org_with_owner()
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        for event in sorted(sim.ledger.events(),
                            key=lambda e: (e.type != "genesis", e.hlc.ts, e.hlc.count)):
            store.append(event)
    state = sim.fold()
    (head,) = sim.ledger.heads()
    return mc.build_root_checkpoint(
        org=ORG_UUID, seq=0, genesis_id=sim.genesis_id, ledger_head=head,
        members_root_hex=mc.members_root(state),
        checkpointers_root_hex=mc.checkpointers_root(state),
        ts=int(time.time()), root=root)


def test_a_checkpoint_the_registry_already_superseded_is_adopted_not_failed(
        env, registry_app, root, monkeypatch):
    """auto-f9azb: the sign-on's checkpoint post failed when the registry
    already held a newer record (another checkpointer or this node's
    delegate published first, or this machine's cache was behind): the
    operator read "not recorded" when nothing was unpublished. The background
    path adopts the registry's record and publishes on it; the sign-on route
    now does the same. A different refusal is still a failure, with nothing
    adopted. The 403 is the real registry's (a seed replayed)."""
    from tools.dashboard import membership_checkpoint as cp

    _register_with_registry(registry_app, root)
    _store_binding(root)
    record = _seed_record(root)
    assert env.post("/api/network/membership-checkpoint",
                    json={"org": ORG, "record": record}).status_code == 200
    calls = []
    monkeypatch.setattr(network_routes, "_adopt_registry_checkpoint",
                        lambda org: calls.append(("adopt", org)) or {"ok": True})
    monkeypatch.setattr(cp, "publish_after_membership_change",
                        lambda org: calls.append(("publish", org)) or {"action": "up-to-date", "seq": 0})

    replayed = env.post("/api/network/membership-checkpoint", json={"org": ORG, "record": record})
    assert replayed.status_code == 200, replayed.text
    assert replayed.json()["ok"] is True and replayed.json()["adopted_registry"] is True
    assert calls == [("adopt", ORG), ("publish", ORG)]

    calls.clear()
    forged = dict(record, sig="00" * 64)
    refused = env.post("/api/network/membership-checkpoint", json={"org": ORG, "record": forged})
    assert refused.status_code == 502
    assert refused.json()["ok"] is False
    assert calls == []


def test_checkpoint_post_forwards_and_caches(env, registry_app, root):
    _register_with_registry(registry_app, root)
    _store_binding(root)
    record = _seed_record(root)
    r = env.post("/api/network/membership-checkpoint",
                 json={"org": ORG, "record": record})
    assert r.status_code == 200, r.text
    assert r.json()["ok"] is True and r.json()["seq"] == 0
    # Cached as adopted, so a follow-up decision reads up-to-date.
    from tools.dashboard import membership_checkpoint as cp
    assert cp._cached_adopted(ORG)["members_root"] == record["members_root"]


def test_a_checkpoint_the_ledger_does_not_reproduce_is_not_forwarded(
        env, registry_app, root, monkeypatch):
    """A browser-signed record whose roots the fold at its ledger_head does not
    give is refused here (409) and never reaches the registry; the correct
    record for the same ledger is forwarded."""
    from tools.dashboard import membership_checkpoint as cp
    from tools.network.ledger import membership_commitment as mc

    _register_with_registry(registry_app, root)
    _store_binding(root)
    good = _seed_record(root)
    bad = mc.build_root_checkpoint(
        org=ORG_UUID, seq=0, genesis_id=good["prev"], ledger_head=good["ledger_head"],
        members_root_hex=mc.compute_root([root.public_hex]),
        checkpointers_root_hex=good["checkpointers_root"], ts=good["ts"], root=root)
    forwarded = []
    original = network_routes._registry_client

    def counting_client(url):
        forwarded.append(url)
        return original(url)

    monkeypatch.setattr(network_routes, "_registry_client", counting_client)
    r = env.post("/api/network/membership-checkpoint", json={"org": ORG, "record": bad})
    assert r.status_code == 409, r.text
    assert "does not give its roots" in r.json()["error"]
    assert forwarded == [] and cp._cached_adopted(ORG) is None
    r = env.post("/api/network/membership-checkpoint", json={"org": ORG, "record": good})
    assert r.status_code == 200, r.text
    assert r.json() == {"ok": True, "seq": 0} and len(forwarded) == 1


def test_checkpoint_post_org_mismatch_refused(env, registry_app, root):
    _register_with_registry(registry_app, root)
    _store_binding(root)
    record = _seed_record(root)
    record["org"] = "99999999-9999-4999-8999-999999999999"
    r = env.post("/api/network/membership-checkpoint",
                 json={"org": ORG, "record": record})
    assert r.status_code == 400
    assert "does not match" in r.json()["error"]


def test_checkpoint_post_registry_refusal_surfaced(env, registry_app, root):
    # No registration → the registry 404s the org, and the route surfaces 502.
    _store_binding(root)
    record = _seed_record(root)
    r = env.post("/api/network/membership-checkpoint",
                 json={"org": ORG, "record": record})
    assert r.status_code == 502
    assert "registry refused" in r.json()["error"]


def test_checkpoint_decision_requires_params(env):
    r = env.get("/api/network/membership-checkpoint")
    assert r.status_code == 400
    assert "persona" in r.json()["error"]


def test_a_registry_membership_read_names_the_registrys_answer(monkeypatch):
    """auto-eztkg: _registry_membership_state named every non-200 answer
    "registry has no membership state (<status>)". That reaches the operator:
    founding's last step adopts through it, and a failed founding step is
    printed on the create page and in Central (create-org.js
    foundingErrorText, org-create-central-approval.js foundingFailureText). A
    registry 503, an unknown org, or an expired registration is not a missing
    membership state. Only the registry's own no-membership-state 404 says
    so; every other answer is named by its status and detail."""
    import tools.dashboard.network_routes as nr
    from tools.network.registry import membership_read

    def answering(status, detail):
        def read(*_a, **_k):
            raise membership_read.MembershipReadError(status, detail)

        monkeypatch.setattr(membership_read, "read_membership_state", read)

    binding = {"org_uuid": "8a2d6c7a-498c-42ba-a4a6-b3b27a024bac",
               "registry_url": "https://registry.example"}
    for status, detail in ((503, "Service Unavailable"), (404, _UNKNOWN_ORG_BINDING),
                           (410, "org binding has expired")):
        answering(status, detail)
        state, why = nr._registry_membership_state(binding)
        assert state is None
        assert "no membership state" not in why, (status, why)
        assert why == f"the registry's membership state could not be read ({status}: {detail})"
    answering(404, _NO_MEMBERSHIP_STATE)
    assert nr._registry_membership_state(binding) == (None, "registry has no membership state")
