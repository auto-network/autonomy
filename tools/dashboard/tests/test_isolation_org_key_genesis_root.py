"""A registration is signed only with the organization key its genesis names.

Finding R3 (bead auto-mj1n7): the sealed organization root
(``autonomy.network.org-key``) carries ``root_pub`` and the sealed seed,
and nothing compares it with the ``root_pub`` the organization's genesis
event committed to. For an organization not yet registered, a copy of
that row naming another key (sealed to the owner's PUBLIC encapsulation
key, so the owner's browser opens it without complaint) makes the next
"Register now" sign with that key, and the dashboard forwards it.

Real path: an organization store holding a real founded ledger (ledger
events replicated as settings rows), the forged org-key row arriving from
a fleet peer through ``MutationCatalog.apply_remote_batch`` into
``materialize`` signed by a real member of the organization, then the real
``POST /api/network/register`` route against the real in-process registry.
The property asserted: the registry never ends up bound to a key other than
the organization's genesis root.

Not exercised: the browser half (``registerFoundedOrganizationLater`` in
``static/js/ceremony/founding.js`` signs with whatever
``GET /api/network/org-key`` serves); the envelope here is signed as that
browser would sign it with the key the forged row seals.
"""

from __future__ import annotations

import json
import time
import uuid

import httpx
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import network_routes
from tools.graph.schemas.network_identity import (
    NETWORK_ORG_KEY_REVISION_2,
    NETWORK_ORG_KEY_SET_ID,
    ORG_ROOT_ARMOR_PURPOSE,
)
from tools.network.fleet_sync.tests.test_signed_settings_boundary import (
    _exchange,
    _member,
    _open,
    _write_ledger,
)
from tools.network.idkit import KeyPair
from tools.network.ledger.tests.conftest import Sim
from tools.network.registry.app import create_app as create_registry_app
from tools.network.registry.signing import sign_request
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import build_record, sign_record

ORG = "netorg"
ORG_UUID = "33333333-3333-4333-8333-333333333333"
REGISTRY_URL = "http://registry.test"
OWNER_SEED = bytes(range(32))
PEER = "a" * 64


@pytest.fixture(autouse=True)
def _fresh_fold_cache():
    authority.forget()
    yield
    authority.forget()


@pytest.fixture
def registry_app():
    return create_registry_app(":memory:", base_url=REGISTRY_URL, secure_cookies=False)


@pytest.fixture
def org(tmp_path, monkeypatch, registry_app):
    """An unregistered, founded organization ``netorg`` whose genesis names
    root R (``sim.root``). This dashboard's org store and a fleet peer's
    copy both hold the ledger; a member of the org holds a role entitled
    to sign settings."""
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    GraphDB.create_org_db(ORG, org_id=ORG_UUID).close()
    monkeypatch.setenv("GRAPH_ORG", ORG)
    monkeypatch.setenv("AUTONOMY_NETWORK_REGISTRY_URL", REGISTRY_URL)

    def fake_registry_client(base_url):
        return httpx.AsyncClient(
            transport=httpx.ASGITransport(app=registry_app), base_url=base_url)

    monkeypatch.setattr(network_routes, "_registry_client", fake_registry_client)

    sim = Sim(org=ORG_UUID)
    member = _member(sim, "member")
    here_db, here = _open(orgs_dir / f"{ORG}.db", "b" * 64)
    peer_db, peer = _open(tmp_path / "peer.db", PEER)
    _write_ledger(here_db, here, 10, sim)
    _write_ledger(peer_db, peer, 11, sim)
    try:
        with TestClient(Starlette(routes=network_routes.ROUTES)) as client:
            yield client, sim, member, here_db, peer_db, peer, here
    finally:
        here_db.close()
        peer_db.close()
        GraphDB.close_all_pooled()


def _sealed(root: KeyPair) -> dict:
    """An org-key payload sealing *root* to the owner's public encapsulation
    key, exactly as the founding ceremony stores it. Only public material is
    needed to make one."""
    from tools.network.idkit.sealing import derive_encapsulation_keypair, seal

    _, recipient_pub = derive_encapsulation_keypair(OWNER_SEED, ORG_ROOT_ARMOR_PURPOSE)
    sealed = seal(bytes.fromhex(root.private_hex), recipient_pub, ORG_ROOT_ARMOR_PURPOSE)
    return {
        "root_pub": root.public_hex,
        "sealed_root_key": sealed.hex(),
        "owner_kem_pub": recipient_pub,
        "seal_purpose": ORG_ROOT_ARMOR_PURPOSE,
    }


def _deliver_org_key(sim, member, peer_db, peer, here, key: KeyPair) -> None:
    """The member signs an org-key row sealing *key*; the peer syncs it here."""
    payload = _sealed(key)
    signed_at = int(time.time() * 1000)
    record = build_record(
        org=sim.genesis_id, set_id=NETWORK_ORG_KEY_SET_ID, key="default",
        schema_revision=NETWORK_ORG_KEY_REVISION_2, publication_state="raw",
        deprecated=False, successor_id=None, payload=payload, signed_at=signed_at,
        signing_key=member.public_hex, witness=None,
    )
    with peer.transaction(100, "org-key"):
        peer_db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,"
            "publication_state,deprecated,successor_id,signed_at,signing_key,"
            "signature,witness,terminal_persona) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (str(uuid.uuid4()), NETWORK_ORG_KEY_SET_ID, NETWORK_ORG_KEY_REVISION_2,
             "default", json.dumps(payload), "raw", 0, None, signed_at,
             member.public_hex, sign_record(member, record), None, member.public_hex),
        )
    _exchange(peer, PEER, here)


def _held_org_key_roots(here_db) -> list[str]:
    return [json.loads(p)["root_pub"] for (p,) in here_db.conn.execute(
        "SELECT payload FROM settings WHERE set_id=?", (NETWORK_ORG_KEY_SET_ID,))]


def _register(client, key: KeyPair):
    payload = {"org_uuid": ORG_UUID, "root_pub": key.public_hex, "recovery_policy": "none"}
    envelope = sign_request(key, "POST", "/v1/orgs", payload, ts=int(time.time()))
    return client.post("/api/network/register", json={"org": ORG, "envelope": envelope})


def test_a_registration_signed_with_a_key_other_than_the_genesis_root_is_not_bound(
    org, registry_app,
):
    """A member's org-key row sealing key X (not the genesis root) reaches
    this dashboard by sync; "Register now" then signs with X. The
    organization must not end up registered under X."""
    client, sim, member, here_db, peer_db, peer, here = org
    attacker = KeyPair.generate()
    _deliver_org_key(sim, member, peer_db, peer, here, attacker)
    assert _held_org_key_roots(here_db) == [attacker.public_hex]  # it arrived
    r = _register(client, attacker)
    bound = registry_app.state.store.get_org(ORG_UUID)
    assert bound is None or bound.root_pub == sim.root.public_hex, (
        f"the registry bound {ORG_UUID} to a key that is not the genesis root "
        f"(route answered {r.status_code}: {r.text[:200]})"
    )
