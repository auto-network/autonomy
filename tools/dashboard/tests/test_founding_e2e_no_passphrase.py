"""The whole browser founding ceremony, over HTTP, with no passphrase (I1).

The three routes were built and proven one at a time; this drives all of them
in sequence the way a browser actually would -- shell, sealed root, folded
batch -- against a live server, and then asserts the two things that matter:
the organization really is founded and its root really is recoverable by its
owner, and the operator's passphrase appears nowhere on the wire.

The wire-absence claim is asserted from the bytes the client actually sent,
not from reading the client.
"""

from __future__ import annotations

import json
import shutil
import socket
import subprocess
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest
import uvicorn
from starlette.applications import Starlette
from starlette.routing import Route

from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.network_identity import (
    NETWORK_ORG_KEY_SET_ID,
    ORG_ROOT_ARMOR_PURPOSE,
)
from tools.network.idkit.keys import KeyPair
from tools.vault.testkit import signed_personal_root_inventory
from tools.network.idkit.sealing import derive_encapsulation_keypair
from tools.network.idkit.sealing import open as seal_open
from tools.network.ledger.store import LedgerStore, org_ledger_db_path

REPO_ROOT = Path(__file__).resolve().parents[3]
DRIVER = (
    REPO_ROOT / "tools" / "dashboard" / "static" / "js" / "ceremony"
    / "tests" / "founding-e2e.mjs"
)
NOW = 1_800_000_000_000
#: The operator's real personal passphrase never enters this ceremony at all;
#: the browser works from the seed it already unlocked locally.
PERSONAL_PASSPHRASE = "an-operator-passphrase-that-must-never-travel"
PERSONAL_ROOT_SEED = bytes(reversed(range(32)))
ORG = "acme"
REGISTRY_URL = "http://registry.test"
#: The registry app the live server's founding talks to, for assertions.
live_registry: dict = {}


def network_routes_module():
    from tools.dashboard import network_routes
    return network_routes


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


@contextmanager
def _live_server(app, port):
    server = uvicorn.Server(
        uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    )
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.time() + 10
    while not server.started and thread.is_alive() and time.time() < deadline:
        time.sleep(0.02)
    assert server.started
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def live(tmp_path, monkeypatch):
    """A live server mounting what the vault-bearing founding calls (auto-i15c4).

    Founding opens the sealed sign-in preparation, stores the sealed root,
    folds the batch and hands the new organization's recovery and storage
    delegate to the vault. Those handlers are the real ones; the personal
    identity they need is derived from PERSONAL_ROOT_SEED, the way
    test_org_vault_signon_write.py sets it up. Registration and set-up are not
    mounted: founding reports their failure and never throws on it.
    """
    from starlette.responses import JSONResponse

    from tools.dashboard import (
        fleet_enrollment_routes, identity_routes, link_serving_supervisor,
        network_routes, server as dashboard_server, service_certificate_manager,
        signon_preparation, unlock_routes, vault_routes,
    )
    from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
    from tools.vault.key_holder import _scoped_db
    from tools.vault.personal_object import derive_delegate_audited_recipient
    from tools.vault.store import VaultStore

    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("GRAPH_ORG", ORG)
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    # Pinned, not inherited. The sealed-key route is operator-only
    # (auto-6ff9b) and this app mounts no identity middleware, so its requests
    # are compatibility traffic that reaches the handler only through the
    # unenforced-gate stand-down. Stating it keeps this a test of the FOUNDING
    # SEQUENCE: the authorization contract is
    # test_org_key_routes_require_operator.py, and if that stand-down ever
    # changes these should fail loudly rather than quietly swap meaning.
    monkeypatch.setattr(unlock_routes, "gate_enforced", lambda: False)
    monkeypatch.setattr(unlock_routes, "session_from_request", lambda request: {"sid": "test"})
    # Empty process vault state: nothing pre-supplied by the test.
    monkeypatch.setattr(unlock_routes, "_VAULT_CACHE", {})
    monkeypatch.setattr(settings_ops, "_vault_sealer", None)
    monkeypatch.setattr(settings_ops, "_vault_key_holder", None)
    monkeypatch.setattr(settings_ops, "_personal_delegate_audited_key", None)
    monkeypatch.setattr(unlock_routes, "save_vault_across_hot_reload", lambda: False)
    monkeypatch.setattr(service_certificate_manager, "request_reconcile", lambda: None)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()

    # The operator's personal identity, derived from the seed the browser
    # unlocks: its root and the audited recipient the preparation seals to.
    root_pub = KeyPair.from_private_hex(PERSONAL_ROOT_SEED.hex()).public_hex
    personal_inventory = signed_personal_root_inventory(
        KeyPair.from_private_hex(PERSONAL_ROOT_SEED.hex()))
    _, audited_public = derive_delegate_audited_recipient(PERSONAL_ROOT_SEED)
    with VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None)) as store:
        store.put_delegate_audited_recipient(audited_public)
    monkeypatch.setattr(identity_routes, "_personal_member",
                        lambda: SimpleNamespace(payload={"root_pub": root_pub}))
    # Personal policy inventory, fleet runtime and serving certificates are
    # outside the founding sequence.
    monkeypatch.setattr(vault_routes, "root_anchor_inventory", lambda: personal_inventory)
    monkeypatch.setattr(fleet_enrollment_routes, "runtime_preparation",
                        lambda: JSONResponse({"enabled": False}))
    monkeypatch.setattr(fleet_enrollment_routes, "_local_completion_state",
                        lambda: (None, None, None))
    monkeypatch.setattr(link_serving_supervisor, "serve_cert_state", lambda org: {})
    monkeypatch.setattr(link_serving_supervisor, "serve_cert_requirement",
                        lambda org: {"required": False})

    async def enroll_anchor(request):
        # A first credential's ORG persona class anchor (auto-r2lpw.8): the
        # real envelope check, root-signed by this personal root.
        from tools.vault.root_anchor import RootAnchorRecord, parse_org_persona_anchor_id
        anchor = RootAnchorRecord.from_dict((await request.json())["anchor"])
        assert parse_org_persona_anchor_id(anchor.anchor_id) is not None
        return JSONResponse({"anchor": anchor.to_dict()}, status_code=201)

    # The operator's personal armor carries a recovery slot: founding seals
    # the organization's recovery key to that code (auto-60mc9).
    from tools.network.idkit import root_factor_policy as rfp
    from tools.network.idkit.recovery import derive_recovery_factors, generate_recovery_code
    recovery_code = generate_recovery_code()
    live_registry["recovery_code"] = recovery_code
    founder = KeyPair.from_private_hex(PERSONAL_ROOT_SEED.hex())
    armor = rfp.emit_armored_envelope(rfp.add_recovery_slot(
        rfp.parse_armored_envelope(rfp.mint_password_armor(founder, PERSONAL_PASSPHRASE, iterations=10_000)),
        root_seed=PERSONAL_ROOT_SEED,
        recovery_recipient_pub=rfp.recovery_recipient_public_key(recovery_code),
        recovery_pub=derive_recovery_factors(recovery_code)["recovery_pub"]))

    async def personal_identity(request):
        return JSONResponse({"armored_private_key": armor, "root_pub": founder.public_hex})

    async def existing_personal_class(request):
        return JSONResponse(personal_inventory)

    async def reported(request):
        return JSONResponse({"ok": True})

    # The registry founding reaches first (auto-awyxd): a real registry app,
    # in process, behind the dashboard's own registry client.
    import httpx
    from tools.network.registry.app import create_app as create_registry_app
    registry_app = create_registry_app(":memory:", base_url=REGISTRY_URL,
                                       secure_cookies=False)
    monkeypatch.setenv("AUTONOMY_NETWORK_REGISTRY_URL", REGISTRY_URL)
    monkeypatch.setattr(network_routes, "_registry_client", lambda base_url: httpx.AsyncClient(
        transport=httpx.ASGITransport(app=registry_app), base_url=base_url))
    live_registry["app"] = registry_app
    # The binding row is a signed organization setting, written after the
    # vault hand-off by this founding's own delegate: no signer cached by an
    # earlier test may stand in for it.
    from tools.dashboard import org_storage_delegate
    monkeypatch.setattr(org_storage_delegate, "_SIGNING_CONTEXTS", {})
    # The adopt step reads the registry synchronously (httpx.Client), not
    # through _registry_client: point that read at the same registry app.
    from starlette.testclient import TestClient as _RegistryReader

    def registry_membership_state(binding, *, slug=None, envelope=None):
        # The registry answers only the org's own keys (auto-qy39h): the
        # founding's browser signs the read with the root it holds. This node
        # holds no serving delegate, so any other read is refused.
        live_registry.setdefault("reads", []).append(envelope is not None)
        if envelope is None:
            return None, "the registry's membership state could not be read (404: unknown org binding)"
        probe = _RegistryReader(registry_app).post(
            f"/v1/orgs/{binding['org_uuid']}/membership/query", json=envelope)
        if probe.status_code != 200:
            return None, f"registry has no membership state ({probe.status_code})"
        return probe.json(), None
    monkeypatch.setattr(network_routes, "_registry_membership_state", registry_membership_state)

    app = Starlette(routes=[
        Route("/api/orgs", dashboard_server.api_orgs_list, methods=["GET"]),
        Route("/api/orgs", dashboard_server.api_orgs_create, methods=["POST"]),
        Route("/api/network/founding/seed-record",
              network_routes.post_founding_seed_record, methods=["POST"]),
        Route("/api/network/founding/registry",
              network_routes.post_founding_registry, methods=["POST"]),
        Route("/api/network/register", network_routes.post_register, methods=["POST"]),
        Route("/api/identity/personal", personal_identity),
        Route("/api/network/org-recovery-key",
              network_routes.post_org_recovery_key, methods=["POST"]),
        Route("/api/network/membership-checkpoint/adopt",
              network_routes.post_membership_checkpoint_adopt, methods=["POST"]),
        Route("/api/identity/unlock/preparation", signon_preparation.get_preparation),
        Route("/api/identity/ceremony-error", reported, methods=["POST"]),
        Route("/api/identity/vault-anchors", existing_personal_class),
        Route("/api/identity/vault-anchors", enroll_anchor, methods=["POST"]),
        Route(
            "/api/network/org-key/sealed",
            network_routes.post_sealed_org_key, methods=["POST"],
        ),
        Route(
            "/api/network/ledger/found",
            network_routes.post_ledger_found, methods=["POST"],
        ),
        Route("/api/identity/unlock/vault-keys",
              unlock_routes.post_unlock_vault_keys, methods=["POST"]),
        # The founding's last step defines the member role through the one
        # role ceremony (auto-te5go), which reads the sealed organization
        # key and the ledger's heads and posts a role.define.
        Route("/api/network/org-key", network_routes.get_org_key, methods=["GET"]),
        Route("/api/network/ledger/heads", network_routes.get_ledger_heads, methods=["GET"]),
        Route("/api/network/ledger/role-define",
              network_routes.post_ledger_role_define, methods=["POST"]),
    ])
    with _live_server(app, _free_port()) as url:
        yield url
    GraphDB.close_all_pooled()


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_a_browser_founds_an_organization_without_ever_sending_a_passphrase(
    live, tmp_path
):
    fixture = tmp_path / "e2e.json"
    fixture.write_text(json.dumps({
        "server_url": live,
        "org": ORG,
        "personal_root_seed_hex": PERSONAL_ROOT_SEED.hex(),
        "now": NOW,
    }))
    proc = subprocess.run(
        ["node", str(DRIVER), str(fixture)],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    result = json.loads(proc.stdout)

    # ── The ceremony completed ────────────────────────────────────────────
    assert result["founded_flag"] is False, "the shell must start un-founded"
    assert len(result["event_ids"]) == 4
    assert result["genesis_id"] == result["event_ids"][0]

    # ── Registered and seeded at the registry, in the founding itself ─────
    registry_store = live_registry["app"].state.store
    assert registry_store.get_org(result["org_id"]).root_pub == result["root_pub"]
    assert registry_store.get_membership_state(result["org_id"]).seq == 0
    # The founding's adopt read the registry with a root-signed envelope
    # (auto-qy39h), and the seed is adopted here.
    assert True in live_registry.get("reads", []), live_registry.get("reads")
    from tools.dashboard import membership_checkpoint
    assert 0 in membership_checkpoint.adopted_history(ORG)
    from tools.graph.schemas.network_identity import NETWORK_BINDING_SET_ID
    binding = network_routes_module()._first_member(NETWORK_BINDING_SET_ID, ORG)
    assert binding is not None and binding.payload["org_uuid"] == result["org_id"]

    # ── A recovery key is declared, and only the recovery code opens it ───
    # (auto-60mc9): in the genesis, at the registry, and sealed in the
    # operator's personal store.
    from tools.graph.schemas.network_identity import (
        NETWORK_ORG_RECOVERY_KEY_SET_ID, ORG_RECOVERY_KEY_PURPOSE)
    from tools.network.idkit.recovery import derive_recovery_factors
    from tools.network.idkit.sealing import derive_encapsulation_keypair as derive_kem
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        declared = store.get(store.genesis_id).payload["recovery"]
    assert declared["policy"] == "recovery-key"
    bound = registry_store.get_org(result["org_id"])
    assert (bound.recovery_policy, bound.recovery_pub) == ("recovery-key", declared["recovery_pub"])
    row = settings_ops.read_set_key(NETWORK_ORG_RECOVERY_KEY_SET_ID, result["genesis_id"],
                                       org=None, peers=[])
    assert row is not None and row["payload"]["recovery_pub"] == declared["recovery_pub"]
    kek = derive_recovery_factors(live_registry["recovery_code"])["kek_recovery_seed"]
    private, _public = derive_kem(kek, "autonomy/recovery-armor/v1")
    opened = seal_open(bytes.fromhex(row["payload"]["sealed_recovery_key"]), private,
                       ORG_RECOVERY_KEY_PURPOSE)
    assert KeyPair.from_private_hex(opened.hex()).public_hex == declared["recovery_pub"]

    # ── The ledger really is founded, with the client's own events ────────
    # The four founding events, then exactly two more: the event the vault
    # handoff appends (the founder delegating storage to this node,
    # vault-bearing founding, auto-2vseu) and the member role the founding
    # defines last (auto-te5go). Nothing else may be written.
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        events = store.events()
        state = store.fold(now=NOW + 60_000)
    ids = [event.event_id for event in events]
    assert len(ids) == 6, [event.payload.get("type") for event in events]
    assert set(result["event_ids"]) <= set(ids)
    extra = [event for event in events if event.event_id not in result["event_ids"]]
    defined = [event for event in extra if event.payload.get("type") == "role.define"]
    delegated = [event for event in extra if event not in defined]
    assert len(delegated) == 1 and "delegat" in json.dumps(delegated[0].payload), delegated
    # The member role exists from the start, signed by the organization root,
    # with exactly what a member needs to write organization data.
    from tools.network.ledger.projections import organization_content_domain_id
    from tools.network.storagekit.delegate import storage_delegate_scopes
    assert len(defined) == 1 and defined[0].payload["name"] == "member"
    member = state.role_defs["member"]
    assert set(member.scope_set) == set(
        storage_delegate_scopes(organization_content_domain_id(result["genesis_id"])))
    assert (member.claim_requires, member.approver_threshold, member.version) == ("admin-ack", 1, 1)

    # ── No unsigned directory row ─────────────────────────────────────────
    # Founding writes none: the founder's own row is written at the vault
    # handoff, once the delegate it appends is held, and is signed by it. An
    # unsigned row here is refused by every other member's store
    # (settings_unsigned; the simulation's Bob never saw Alice's photo, 2026-10-02).
    import sqlite3
    from tools.graph.schemas.org_member_profile import MEMBER_PROFILE_SET_ID
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        unsigned = conn.execute(
            "SELECT key FROM settings WHERE set_id=? AND signature IS NULL",
            (MEMBER_PROFILE_SET_ID,)).fetchall()
    finally:
        conn.close()
    assert unsigned == [], f"unsigned member-profile rows after founding: {unsigned}"

    # ── The identity row is signed, so it reaches the other machines ──────
    # It is written with the store, before any delegate exists; the vault
    # handoff re-saves it signed once the delegate is held. Unsigned, every
    # other machine refuses it and the organization arrives nameless.
    from tools.graph.schemas.org import ORG_SET_ID
    conn = sqlite3.connect(org_ledger_db_path(ORG))
    try:
        identity_rows = conn.execute(
            "SELECT payload, signature FROM settings WHERE set_id=? AND key=?",
            (ORG_SET_ID, ORG)).fetchall()
    finally:
        conn.close()
    assert len(identity_rows) == 1, identity_rows
    assert json.loads(identity_rows[0][0])["color"] == "#2D7DD2"
    assert identity_rows[0][1], "the organization's identity row is still unsigned"
    # A later sign-on accepts a new grant: a signed row is left as it is.
    from tools.dashboard import org_storage_delegate
    assert org_storage_delegate.sign_identity_row(ORG) is False
    # Only the founder's own delegate re-saves it; a member's never does.
    assert org_storage_delegate._is_founder(ORG, result["founder_persona_pub"]) is True
    assert org_storage_delegate._is_founder(ORG, "00" * 32) is False

    # ── Every fleet machine learns the organization exists ────────────────
    # The fleet org roster (personal.db, carried by personal sync) is what
    # makes each of the operator's other machines materialize and pull it.
    from tools.network import fleet_org_roster
    roster = fleet_org_roster.current_orgs(org=None)
    assert ORG in roster, "the founded organization is not in the fleet org roster"
    assert roster[ORG].org_id == result["org_id"]

    # ── The organization root really is recoverable by its owner ──────────
    stored = list(settings_ops.read_owned_set(NETWORK_ORG_KEY_SET_ID, org=ORG))
    assert len(stored) == 1
    payload = stored[0].payload
    assert payload["root_pub"] == result["root_pub"]
    recipient_priv, _ = derive_encapsulation_keypair(
        PERSONAL_ROOT_SEED, ORG_ROOT_ARMOR_PURPOSE
    )
    recovered = seal_open(
        bytes.fromhex(payload["sealed_root_key"]),
        recipient_priv,
        ORG_ROOT_ARMOR_PURPOSE,
    )
    assert KeyPair.from_private_hex(recovered.hex()).public_hex == result["root_pub"], (
        "the founded organization's root cannot be reopened by its owner"
    )

    # ── I1: nothing secret was ever on the wire ───────────────────────────
    sent = "\n".join(entry["sent"] for entry in result["wire"])
    assert PERSONAL_PASSPHRASE not in sent
    assert PERSONAL_ROOT_SEED.hex() not in sent, "the personal root seed travelled"
    assert recovered.hex() not in sent, "the organization root travelled in the clear"
    for field in ("password", "passphrase", "personal_password"):
        assert field not in sent, f"the client sent a {field} field"
    # It really did talk to the server -- an empty transcript would pass the
    # absence checks vacuously.
    # The founding sequence, in order (auto-awyxd, registry first): sealed
    # sign-in preparation, the seed record and the registry (register, then
    # seed) before anything is stored, then the store, sealed root, folded
    # batch, vault handoff, binding row and adopted seed. The serving set-up
    # follows but is not mounted here; founding reports it without throwing.
    routes = [entry["route"] for entry in result["wire"]]
    sequence = [
        "/api/identity/unlock/preparation",
        "/api/network/founding/seed-record",
        "/api/network/founding/registry",
        "/api/orgs",
        "/api/network/org-key/sealed",
        "/api/network/ledger/found",
        "/api/identity/unlock/vault-keys",
        "/api/network/register",
        "/api/network/org-recovery-key",
        "/api/network/membership-checkpoint/adopt",
    ]
    # The first /api/orgs is the read-only name check (GET); the store is the POST.
    assert routes[0] == "/api/orgs" and result["wire"][0]["sent"] == ""
    routes[0] = "/api/orgs#name-check"
    positions = [routes.index(route) for route in sequence]
    assert positions == sorted(positions), routes
    for entry in result["wire"]:
        if entry["route"] in sequence:
            assert entry["status"] < 300, entry["route"]


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_browser_founding_records_which_member_this_node_is(live, tmp_path):
    """The ledger says that persona is a member; only this says it is US.

    Without it a browser-founded organization has no record of its owner on
    this node -- the seed that would derive it never leaves the browser, so it
    cannot be recovered later without the passphrase this whole change exists
    to stop asking for.
    """
    from tools.graph.schemas.network_identity import NETWORK_PERSONA_SET_ID

    fixture = tmp_path / "e2e.json"
    fixture.write_text(json.dumps({
        "server_url": live,
        "org": ORG,
        "personal_root_seed_hex": PERSONAL_ROOT_SEED.hex(),
        "now": NOW,
    }))
    proc = subprocess.run(
        ["node", str(DRIVER), str(fixture)],
        cwd=REPO_ROOT, capture_output=True, text=True,
    )
    assert proc.returncode == 0, proc.stderr or proc.stdout
    result = json.loads(proc.stdout)

    # personal.db, not the org's database -- two members must never share a row.
    rows = list(settings_ops.read_owned_set(NETWORK_PERSONA_SET_ID, org=None))
    assert len(rows) == 1, "exactly one persona record for this founding"
    payload = rows[0].payload
    assert payload["persona_pub"] == result["founder_persona_pub"], (
        "the recorded persona is not the one the browser actually claimed"
    )
    # Keyed by the organization's genesis, not repeated in the payload
    # (049e01f7): the genesis is what binds this persona to ORG's ledger.
    assert rows[0].key == result["genesis_id"]
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        assert result["genesis_id"] in {event.event_id for event in store.events()}
    assert payload["source"] == "found"
    # And it did not ride in on the wire from the client.
    sent = "\n".join(entry["sent"] for entry in result["wire"])
    assert "persona_record" not in sent and "derived_at" not in sent
