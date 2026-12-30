"""Personal identity + passkey enrollment routes (identity_routes).

The browser does the visible ceremony (Get started UI); these tests pin
the server half:

* status reflects none → identity-only → fully-enrolled, and the
  ``onboarding_needed`` activation condition (true for accounts that
  predate the identity system — no corner-case code path);
* the personal-identity write path stores ONLY the canonical
  password-encrypted armor (I1) — plaintext-shaped payloads are refused
  and a raw-bytes scan of the settings DB proves the seed never touched
  disk; the personal root is DISTINCT from the org key row;
* WebAuthn registration: the RP ID derives from the request host
  (localhost AND the .ts.net name both enroll working, domain-bound
  credentials; IP literals are refused), the challenge/origin/RP ID are
  frozen at options time, and verification accepts a well-formed
  authenticator response (built here from a real P-256 key, 'none'
  attestation — what platform authenticators send);
* tested rejections: unknown/expired/replayed challenge, origin
  mismatch, RP ID mismatch, missing user-verification flag, duplicate
  credential, and options before an identity exists; caller org context
  is ignored by every personal identity operation.
"""

from __future__ import annotations
from tools.network.idkit.root_factor_policy import ARMOR_BEGIN, ARMOR_END, mint_password_armor, open_armor_with_password

import base64
import hashlib
import json
import os
import struct
import shutil
import subprocess
from pathlib import Path

import cbor2
from types import SimpleNamespace

import pytest
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import identity_routes
from tools.dashboard.dao import identity_sessions
from tools.graph import settings_ops
from tools.graph.schemas.personal_identity import (
    PASSKEY_SET_ID,
    PERSONAL_IDENTITY_SET_ID,
)
from tools.network.idkit import KeyPair
from tools.vault.personal_object import derive_delegate_audited_recipient

ORG = "idorg"
PASSWORD = "week-glacier-thirty-nine"
HOST = "localhost:8080"
TSNET_HOST = "dash.tail1234.ts.net"


@pytest.fixture
def root():
    return KeyPair.generate()


@pytest.fixture
def env(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    # Honest personal-store routing (auto-01d2y, crypto-adjudicated):
    # the routes write at org=None -> personal.db, and the tests read
    # back at explicit org="personal" — same store by production's own
    # routing, no pin needed. GRAPH_ORG stays set to a DIFFERENT org so
    # the tests also prove personal routing is immune to ambient org.
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.create_org_db(
        "personal", type_="personal", path=orgs_dir / "personal.db").close()
    monkeypatch.setenv("GRAPH_ORG", ORG)
    # post_personal mints the bootstrap unlock session — keep its HMAC
    # secret out of the repo's data/ during tests.
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET_FILE",
                       str(tmp_path / "session.secret"))
    monkeypatch.setenv("DASHBOARD_IDENTITY_SESSION_DB",
                       str(tmp_path / "identity-sessions.db"))
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    identity_routes._pending.clear()
    identity_sessions.reset_for_tests()
    with TestClient(Starlette(routes=identity_routes.ROUTES),
                    base_url=f"https://{HOST}") as client:
        yield client
    identity_routes._pending.clear()
    identity_sessions.reset_for_tests()
    GraphDB.close_all_pooled()


def _armor(root: KeyPair) -> str:
    return mint_password_armor(root, PASSWORD, iterations=10_000)


def _audited_public(root):
    return derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))[1]


def _store_identity(client, root: KeyPair, name="Alex"):
    r = client.post("/api/identity/personal",
                    json={"display_name": name,
                          "delegate_audited_public_key": _audited_public(root),
                          "armored_private_key": _armor(root)})
    assert r.status_code == 200, r.text
    return r.json()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


# ── authenticator emulation ───────────────────────────────────────────
#
# A minimal software authenticator: P-256 credential, 'none' attestation
# (what platform authenticators send with attestation: 'none' options),
# flags UP|UV|AT. Enough to drive verify_registration_response for real.


def _cose_p256(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    nums = private_key.public_key().public_numbers()
    return cbor2.dumps({
        1: 2,      # kty: EC2
        3: -7,     # alg: ES256
        -1: 1,     # crv: P-256
        -2: nums.x.to_bytes(32, "big"),
        -3: nums.y.to_bytes(32, "big"),
    })


def _make_attestation(challenge_b64url: str, *, rp_id: str, origin: str,
                      cred_id: bytes = b"test-credential-0001",
                      flags: int = 0x45,  # UP | UV | AT
                      sign_count: int = 0,
                      cred_type: str = "webauthn.create") -> dict:
    private_key = ec.generate_private_key(ec.SECP256R1())
    cose_key = _cose_p256(private_key)
    auth_data = (
        hashlib.sha256(rp_id.encode()).digest()
        + bytes([flags])
        + struct.pack(">I", sign_count)
        + b"\x00" * 16                      # AAGUID
        + struct.pack(">H", len(cred_id))
        + cred_id
        + cose_key
    )
    client_data = json.dumps({
        "type": cred_type,
        "challenge": challenge_b64url,
        "origin": origin,
        "crossOrigin": False,
    }).encode()
    attestation_object = cbor2.dumps({
        "fmt": "none", "attStmt": {}, "authData": auth_data,
    })
    return {
        "id": _b64url(cred_id),
        "rawId": _b64url(cred_id),
        "type": "public-key",
        "authenticatorAttachment": "platform",
        "clientExtensionResults": {},
        "response": {
            "clientDataJSON": _b64url(client_data),
            "attestationObject": _b64url(attestation_object),
            "transports": ["internal"],
        },
    }


def _statement_for(root, credential, opts, *, prf_input=None):
    """The root-signed enrollment statement the register route requires, minted
    from a built attestation + its options — the test-side mirror of what the
    browser does. The tests hold the identity's root, so this verifies for real."""
    from tools.network.idkit import enrollment
    auth = cbor2.loads(_b64url_decode(
        credential["response"]["attestationObject"]))["authData"]
    cred_id_len = int.from_bytes(auth[53:55], "big")
    return enrollment.mint(
        root=root,
        credential_id=credential["rawId"],
        credential_public_key=auth[55 + cred_id_len:].hex(),
        rp_id=opts["rp_id"],
        origin=opts["origin"],
        nonce=opts["nonce"],
        created_hlc=(0, 0),
        initial_sign_count=int.from_bytes(auth[33:37], "big"),
        prf_input=prf_input,
    ).to_dict()


def _enroll(
    client, root, *, host=HOST, label=None,
    cred_id=b"test-credential-0001", flags=0x45,
    prf_input=None, body_prf_input=None,
):
    """Full happy-path ceremony against *host*; returns the verify response."""
    opts = client.post("/api/identity/passkey/register-options", json={},
                       headers={"host": host})
    assert opts.status_code == 200, opts.text
    body = opts.json()
    credential = _make_attestation(
        body["options"]["challenge"], rp_id=body["rp_id"], origin=body["origin"],
        cred_id=cred_id, flags=flags)
    payload = {"credential": credential,
               "statement": _statement_for(root, credential, body,
                                           prf_input=prf_input)}
    if body_prf_input is not None:
        payload["prf_input"] = body_prf_input
    if label is not None:
        payload["label"] = label
    return client.post("/api/identity/passkey/register", json=payload,
                       headers={"host": host})


# ── status / activation condition ─────────────────────────────────────



def _policy_commit_body(root, base_generation, operations, candidate_armor):
    return {
        "base_generation": base_generation,
        "operations": operations,
        "candidate_armor": candidate_armor,
        "root_signature": root.sign_hex(identity_routes._transition_message(
            base_generation, operations, candidate_armor,
        )),
    }

def test_status_starts_needing_onboarding(env):
    r = env.get("/api/identity/status")
    assert r.status_code == 200
    body = r.json()
    assert body["personal_identity"] is None
    assert body["passkeys"] == []
    assert body["onboarding_needed"] is True
    assert body["signed_in"] is False
    assert body["method"] is None
    assert body["enforced"] is False
    assert body["gate_disabled"] is False


def test_status_identity_alone_still_needs_onboarding(env, root):
    """The activation condition is 'no personal identity / no passkey' —
    an account that created the identity but never enrolled a device
    still lands in the flow (at the device step)."""
    _store_identity(env, root)
    body = env.get("/api/identity/status").json()
    assert body["personal_identity"]["display_name"] == "Alex"
    assert body["personal_identity"]["root_pub"] == root.public_hex
    assert body["onboarding_needed"] is True
    assert body["signed_in"] is True
    assert body["method"] == "bootstrap"
    assert body["enforced"] is True


def test_status_says_when_a_sign_in_comes_first(env, root, monkeypatch):
    from tools.dashboard import org_sync_channels
    waiting, asked = ["acorn"], []
    monkeypatch.setattr(org_sync_channels, "waiting_for_sign_in", lambda: asked.append(1) or waiting)
    assert "sign_in_first" not in env.get("/api/identity/status").json()        # nobody is here yet
    _store_identity(env, root)
    assert env.get("/api/identity/status").json()["sign_in_first"] is True
    waiting.clear()
    assert "sign_in_first" not in env.get("/api/identity/status").json()
    n = len(asked)
    assert _enroll(env, root).status_code == 200
    waiting.append("acorn")
    assert "sign_in_first" not in env.get("/api/identity/status").json() and len(asked) == n     # nothing opens by itself any more


def test_status_fully_enrolled(env, root):
    _store_identity(env, root)
    assert _enroll(env, root).status_code == 200
    body = env.get("/api/identity/status").json()
    assert body["onboarding_needed"] is False
    assert len(body["passkeys"]) == 1
    assert body["passkeys"][0]["rp_id"] == "localhost"
    # Its row alone lets nobody in; the signed policy has to name it.
    assert body["passkeys_for_host"] == 0 and body["passkeys"][0]["lets_in"] is False


def test_status_never_leaks_the_armor(env, root):
    """Status is read on every page load — it carries public metadata
    only, never the encrypted blob (defense in depth on top of I1)."""
    _store_identity(env, root)
    body = env.get("/api/identity/status").json()
    assert "armored_private_key" not in json.dumps(body)


def test_status_pins_reads_to_personal_scope(env, root):
    """The shell's org header/query must never move personal identity."""
    _store_identity(env, root)
    response = env.get(
        "/api/identity/status?org=someone-else",
        headers={"X-Graph-Org": "someone-else"},
    )
    assert response.status_code == 200
    assert response.json()["personal_identity"]["display_name"] == "Alex"


def test_personal_scope_stays_consistent_when_graph_org_is_set(
    tmp_path, monkeypatch, root,
):
    """Writes, gate reads, and status reads use one physical personal DB.

    ``GRAPH_DB`` would make every org argument resolve to one fixture file,
    masking the production split this test is intended to catch. Materialize
    distinct personal and env-org databases instead.
    """
    from tools.dashboard import unlock_routes
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    personal_db = orgs_dir / "personal.db"
    env_org_db = orgs_dir / f"{ORG}.db"
    GraphDB(personal_db).close()
    GraphDB(env_org_db).close()

    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.setenv("GRAPH_ORG", ORG)
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET_FILE",
                       str(tmp_path / "session.secret"))
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    identity_routes._pending.clear()
    unlock_routes.bust_enforce_cache()

    with TestClient(Starlette(routes=identity_routes.ROUTES),
                    base_url=f"https://{HOST}") as client:
        created = client.post(
            "/api/identity/personal",
            json={"org": ORG, "display_name": "Personal Alex",
                  "delegate_audited_public_key": _audited_public(root),
                  "armored_private_key": _armor(root)},
            headers={"X-Graph-Org": ORG},
        )
        assert created.status_code == 200, created.text
        status = client.get(
            "/api/identity/status?org=another-org",
            headers={"X-Graph-Org": "another-org"},
        ).json()

    assert status["personal_identity"]["display_name"] == "Personal Alex"
    assert status["enforced"] is True
    assert len(settings_ops.read_set(PERSONAL_IDENTITY_SET_ID,
                                     org=None).members) == 1
    # The personal set is pinned to the personal store: a read naming the
    # env org resolves to the SAME single identity, not a per-org copy —
    # the "stays consistent when GRAPH_ORG is set" this test is named for.
    via_env_org = settings_ops.read_set(PERSONAL_IDENTITY_SET_ID,
                                        org=ORG).members
    assert len(via_env_org) == 1
    assert via_env_org[0].payload["display_name"] == "Personal Alex"
    GraphDB.close_all_pooled()


def test_status_org_identity_does_not_satisfy_personal(env, root):
    """C1's ORG key is not a personal identity — an account with only
    the org root (the operator's real pre-existing state) still needs
    onboarding. The org root is the sealed revision-2 record (B4 Option B),
    the only org-key shape the schema now knows."""
    from tools.network.idkit.sealing import derive_encapsulation_keypair, seal
    from tools.graph.schemas.network_identity import (
        NETWORK_ORG_KEY_REVISION_2,
        NETWORK_ORG_KEY_SET_ID,
        ORG_ROOT_ARMOR_PURPOSE,
    )
    org_root = KeyPair.generate()
    # Seal the org seed to the owner's recipient key derived from THIS
    # account's personal root — exactly as org_ops._seal_org_key does.
    _, owner_kem_pub = derive_encapsulation_keypair(
        bytes.fromhex(root.private_hex), ORG_ROOT_ARMOR_PURPOSE)
    sealed = seal(bytes.fromhex(org_root.private_hex), owner_kem_pub,
                  ORG_ROOT_ARMOR_PURPOSE)
    settings_ops.upsert_by_key(
        NETWORK_ORG_KEY_SET_ID, NETWORK_ORG_KEY_REVISION_2, "default",
        {"root_pub": org_root.public_hex,
         "sealed_root_key": sealed.hex(),
         "owner_kem_pub": owner_kem_pub,
         "seal_purpose": ORG_ROOT_ARMOR_PURPOSE},
        org="personal")
    body = env.get("/api/identity/status").json()
    assert body["personal_identity"] is None
    assert body["onboarding_needed"] is True


# ── personal identity storage (I1) ────────────────────────────────────


def test_personal_roundtrip(env, root):
    body = _store_identity(env, root)
    assert body["root_pub"] == root.public_hex
    served = env.get("/api/identity/personal").json()
    assert served["display_name"] == "Alex"
    opened = open_armor_with_password(served["armored_private_key"], PASSWORD)
    assert opened.public_hex == root.public_hex


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")
def test_new_identity_can_fetch_encrypted_signin_preparation(env, monkeypatch):
    """Initial enrollment must enable the preparation required before root login.

    Run the real browser identity creation and real identity/recipient storage. Unlike
    the organization-write regression, do not pre-seed the audited recipient
    or call the authenticated vault-keys handoff before requesting preparation.
    Only the unrelated contents of the encrypted preparation are a fixture.
    """
    from starlette.routing import Route
    from tools.dashboard import signon_preparation
    from tools.network.idkit import sealing
    from tools.vault.personal_object import derive_delegate_audited_recipient

    expected = {"vault": {}, "organizations": [], "runtime": {"enabled": False}}
    monkeypatch.setattr(signon_preparation, "collect", lambda only_org=None: expected)
    env.app.router.routes.append(Route(
        "/api/identity/unlock/preparation", signon_preparation.get_preparation,
        methods=["GET"],
    ))
    browser = subprocess.run(["node", "--input-type=module", "-e", r"""
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');
const base = new URL('../static/js/', import.meta.url);
const primitives = await import(new URL('ceremony/primitives.js', base));
const dom = new JSDOM('', { url: 'https://localhost/', runScripts: 'outside-only' });
const w = dom.window;
Object.defineProperty(w, 'crypto', { value: globalThis.crypto });
w.TextEncoder = TextEncoder;
w.TextDecoder = TextDecoder;
// Imported ceremony modules run in Node's realm; use its byte-array type too,
// as the browser uses one realm for both the page and its imported modules.
w.Uint8Array = Uint8Array;
w.__AUTONOMY_WELCOME_SHELL__ = true;
w.AutonomyNetworkSession = { _internals: { ...primitives, prepareRootMaintenance: async () => [] } };
w.__dynImport = spec => import(new URL(spec.replace(/^\/static\/js\//, ''), base));
for (const name of ['network-identity.js', 'network-onboarding.js']) {
  w.eval(fs.readFileSync(new URL(name, base), 'utf8').replace(/\bimport\(/g, '__dynImport('));
}
const identity = w.AutonomyNetworkIdentity._internals;
identity.overrideIterations(10000);
const generate = identity.generateEd25519;
let seed;
identity.generateEd25519 = async () => {
  const pair = await generate(); seed = pair.seed; return pair;
};
let payload;
w.fetch = async (url, options) => {
  if (url === '/api/identity/unlock/preparation') {
    assert.ok(payload, 'identity is persisted before initialization');
    const { sealToEncapsulationKey } = await import(new URL('ceremony/sealing.js', base));
    const inputs = { vault: { root_pub: payload.root_pub, inventory: { anchors: [], classes: [] } },
      organizations: [], runtime: { enabled: false } };
    const sealed = await sealToEncapsulationKey(new TextEncoder().encode(JSON.stringify(inputs)),
      payload.delegate_audited_public_key, 'autonomy/identity/sign-in-preparation/v1');
    return Response.json({ sealed: Buffer.from(sealed).toString('hex') });
  }
  if (url.startsWith('/api/identity/vault-anchors') || url === '/api/identity/unlock/vault-keys'
      || url === '/api/identity/personal-persona') {
    assert.ok(seed.every(byte => byte === 0), 'root seed cleared before handoff');
    return Response.json({ ok: true });
  }
  assert.equal(url, '/api/identity/personal');
  assert.ok(seed.every(byte => byte === 0), 'root seed cleared before submission');
  assert.equal(payload, undefined, 'only the existing creation request is made');
  payload = JSON.parse(options.body);
  assert.deepEqual(Object.keys(payload).sort(),
    ['armored_private_key', 'delegate_audited_public_key', 'display_name', 'local_roster_entry', 'root_pub']);
  return { ok: true, json: async () => ({ ok: true }) };
};
await w.AutonomyOnboarding._internals.createIdentity(
  'Alex', 'week-glacier-thirty-nine', 'week-glacier-thirty-nine');
process.stdout.write(JSON.stringify(payload));
dom.window.close();
"""], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=30)
    assert browser.returncode == 0, browser.stderr
    payload = json.loads(browser.stdout)
    root = open_armor_with_password(payload["armored_private_key"], PASSWORD)
    assert payload["delegate_audited_public_key"] == _audited_public(root)
    created = env.post("/api/identity/personal", json=payload)
    assert created.status_code == 200, created.text
    # The SAME browser creation now installs its first machine, without a
    # later login or another machine's enrollment approval.
    from tools.network import fleet_roster, machine_boot
    from tools.dashboard import fleet_enrollment_routes
    from tools.network.idkit import derive_machine_key
    entry = fleet_roster.RosterEntry.from_dict(payload["local_roster_entry"])
    fleet_roster.verify(entry, anchor_root_pub=root.public_hex)
    assert machine_boot.machine_id() == entry.machine_id
    assert entry.machine_pub == derive_machine_key(
        bytes.fromhex(root.private_hex), entry.machine_id).public_hex
    runtime = json.loads(fleet_enrollment_routes.runtime_preparation().body)
    assert runtime["enabled"] is True
    assert runtime["machine_id"] == entry.machine_id
    assert runtime["machine_pub"] == entry.machine_pub
    # The subject the personal serving delegate must name (auto-8sdrr): the
    # personal ledger's persona, or None until that ledger has a genesis.
    persona = runtime["personal_persona_pub"]
    assert persona is None or (isinstance(persona, str) and len(persona) == 64)
    assert "machine_private_seed" not in json.dumps(payload)
    # Model the next sign-in, not the initial bootstrap session.
    env.cookies.clear()
    response = env.get("/api/identity/unlock/preparation")
    assert response.status_code == 200, response.text
    assert set(response.json()) == {"sealed"}
    private, _ = derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))
    opened = sealing.open(bytes.fromhex(response.json()["sealed"]), private,
                          signon_preparation.PURPOSE)
    assert json.loads(opened) == expected


@pytest.mark.parametrize("fault", ["wrong-root", "bad-signature", "conflicting-machine"])
def test_first_machine_evidence_refused_before_identity_write(env, root, fault):
    from dataclasses import replace
    from tools.network import fleet_roster, machine_boot
    from tools.network.idkit import derive_machine_key

    signer = KeyPair.generate() if fault == "wrong-root" else root
    mid = "cd" * 32
    key = derive_machine_key(bytes.fromhex(signer.private_hex), mid)
    entry = fleet_roster.enroll(signer, machine_id=mid, machine_pub=key.public_hex)
    if fault == "bad-signature":
        entry = replace(entry, signature="00" * 64)
    if fault == "conflicting-machine":
        other_id = "ef" * 32
        other_key = derive_machine_key(bytes.fromhex(root.private_hex), other_id)
        machine_boot.accept_local_bootstrap(fleet_roster.enroll(
            root, machine_id=other_id, machine_pub=other_key.public_hex),
            anchor_root_pub=root.public_hex)
    response = env.post('/api/identity/personal', json={
        'display_name': 'Alice', 'armored_private_key': _armor(root),
        'delegate_audited_public_key': _audited_public(root),
        'local_roster_entry': entry.to_dict(),
    })
    assert response.status_code == 400, response.text
    assert identity_routes._personal_member() is None
    if fault != "conflicting-machine":
        assert machine_boot.machine_id() is None


def test_existing_identity_without_recipient_gets_metadata_free_refusal(env, root, monkeypatch):
    from starlette.routing import Route
    from tools.dashboard import signon_preparation
    from tools.graph.schemas.personal_identity import PERSONAL_IDENTITY_REVISION

    # Persist an existing identity exactly as before recipient publication was
    # part of enrollment. Do not run the new enrollment endpoint to set it up.
    with settings_ops.identity_write_context():
        settings_ops.upsert_by_key(PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION,
            "default", {"root_pub": root.public_hex, "armored_private_key": _armor(root),
                        "display_name": "Alex", "created_at": "2026-09-10T00:00:00Z"}, org=None)
    def must_not_collect():
        pytest.fail("missing recipient must not collect organization metadata")
    monkeypatch.setattr(signon_preparation, "collect", must_not_collect)
    env.app.router.routes.append(Route(
        "/api/identity/unlock/preparation", signon_preparation.get_preparation))
    response = env.get("/api/identity/unlock/preparation")
    assert response.status_code == 409
    assert response.json() == {"error": "recipient_missing"}
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")
def test_missing_recipient_browser_message_does_not_offer_nonexistent_recovery():
    result = subprocess.run(["node", "--input-type=module", "-e", """
import assert from 'node:assert/strict';
import { fetchPreparation } from '../static/js/ceremony/signon-phases.js';
await assert.rejects(fetchPreparation(async () => ({
  status: 409, ok: false, json: async () => ({ error: 'recipient_missing' }),
})), { message: 'Sign-in is blocked because this dashboard is missing part of your identity’s encryption setup.' });
"""], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=15)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("public", [None, "", "not-hex", "ab" * 31])
def test_personal_rejects_missing_or_malformed_recipient_before_identity_write(env, root, public):
    response = env.post("/api/identity/personal", json={
        "display_name": "Alex", "armored_private_key": _armor(root),
        "delegate_audited_public_key": public,
    })
    assert response.status_code == 400
    assert identity_routes._personal_member() is None


def test_personal_refuses_plaintext_key(env, root):
    r = env.post("/api/identity/personal",
                 json={"display_name": "Alex",
                       "armored_private_key": root.private_hex})
    assert r.status_code == 400
    assert "I1" in r.json()["error"]


def test_personal_refuses_overwrite(env, root):
    _store_identity(env, root)
    r = env.post("/api/identity/personal",
                 json={"display_name": "Eve",
                       "armored_private_key": _armor(KeyPair.generate())})
    assert r.status_code == 409
    # The original identity survives untouched.
    assert env.get("/api/identity/personal").json()["root_pub"] == root.public_hex


def test_personal_requires_display_name(env, root):
    r = env.post("/api/identity/personal",
                 json={"armored_private_key": _armor(root)})
    assert r.status_code == 400
    assert "display_name" in r.json()["error"]


def test_personal_is_distinct_from_org_key(env, root):
    """Writing the personal identity must not create/replace the org
    key row — the two roots live in different set_ids."""
    _store_identity(env, root)
    org_rows = settings_ops.read_set("autonomy.network.org-key",
                                     org="personal").members
    assert org_rows == []
    personal_rows = settings_ops.read_set(PERSONAL_IDENTITY_SET_ID,
                                          org=None).members
    assert len(personal_rows) == 1


def test_personal_seed_never_touches_disk(env, root, tmp_path):
    """I1 grep-pin: after storing, the raw seed bytes (and their base64
    wrap) are absent from the settings DB file."""
    import os

    _store_identity(env, root)
    db_bytes = open(os.environ["AUTONOMY_ORGS_DIR"] + "/personal.db", "rb").read()
    seed_hex = root.private_hex
    assert seed_hex.encode() not in db_bytes
    assert bytes.fromhex(seed_hex) not in db_bytes
    assert base64.b64encode(bytes.fromhex(seed_hex)) not in db_bytes


def test_personal_org_context_is_ignored(env, root):
    r = env.post("/api/identity/personal",
                 json={"org": "someone-else", "display_name": "Mallory",
                       "delegate_audited_public_key": _audited_public(root),
                       "armored_private_key": _armor(root)},
                 headers={"X-Graph-Org": "someone-else"})
    assert r.status_code == 200
    r2 = env.get("/api/identity/personal", params={"org": "another-org"},
                 headers={"X-Graph-Org": "another-org"})
    assert r2.status_code == 200
    assert r2.json()["display_name"] == "Mallory"


# ── passkey options: RP ID from the request host ──────────────────────


def test_options_require_identity_first(env):
    r = env.post("/api/identity/passkey/register-options", json={})
    assert r.status_code == 409
    assert "identity first" in r.json()["error"]


def test_options_rp_id_localhost(env, root):
    _store_identity(env, root)
    r = env.post("/api/identity/passkey/register-options", json={})
    assert r.status_code == 200
    body = r.json()
    assert body["rp_id"] == "localhost"
    assert body["origin"] == "https://localhost:8080"
    assert body["options"]["rp"]["id"] == "localhost"
    assert body["options"]["user"]["name"] == "Alex"
    sel = body["options"]["authenticatorSelection"]
    assert sel["residentKey"] == "required"
    assert sel["userVerification"] == "required"


def test_options_user_handle_is_fresh_and_not_the_root_key(env, root):
    """Every enrollment gets its own random user handle, never the public
    root key, so no other relying party can register under the same handle."""
    import base64

    _store_identity(env, root)
    handles = []
    for _ in range(2):
        user_id = env.post("/api/identity/passkey/register-options", json={}).json()["options"]["user"]["id"]
        handles.append(base64.urlsafe_b64decode(user_id + "=" * (-len(user_id) % 4)))
    assert len(handles[0]) == 32 and len(handles[1]) == 32
    assert handles[0] != handles[1]
    assert root.public_hex not in {h.hex() for h in handles}


def test_options_user_name_carries_the_device_label(env, root):
    _store_identity(env, root)
    named = env.post("/api/identity/passkey/register-options", json={"label": "SJC"}).json()
    assert named["options"]["user"]["name"] == "Alex (SJC)"
    plain = env.post("/api/identity/passkey/register-options", json={}).json()
    assert plain["options"]["user"]["name"] == "Alex"


def test_options_rp_id_follows_ts_net_host(env, root):
    """The SAME dashboard must mint domain-bound credentials for the
    host the browser is actually on — localhost and the .ts.net name."""
    _store_identity(env, root)
    r = env.post("/api/identity/passkey/register-options", json={},
                 headers={"host": TSNET_HOST})
    assert r.status_code == 200
    body = r.json()
    assert body["rp_id"] == TSNET_HOST
    assert body["origin"] == f"https://{TSNET_HOST}"


def test_options_refuse_ip_hosts(env, root):
    _store_identity(env, root)
    for host in ("127.0.0.1:8080", "192.168.1.7", "[::1]:8080"):
        r = env.post("/api/identity/passkey/register-options", json={},
                     headers={"host": host})
        assert r.status_code == 400, host
        assert "IP address" in r.json()["error"]


def test_options_challenges_are_unique(env, root):
    _store_identity(env, root)
    challenges = set()
    for _ in range(3):
        r = env.post("/api/identity/passkey/register-options", json={})
        challenges.add(r.json()["options"]["challenge"])
    assert len(challenges) == 3


# ── passkey verify: pinned ceremony ───────────────────────────────────


def test_register_happy_path_stores_credential(env, root):
    _store_identity(env, root)
    r = _enroll(env, root, label="This device")
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["rp_id"] == "localhost"
    rows = settings_ops.read_set(PASSKEY_SET_ID,
                                 org="personal").members
    assert len(rows) == 1
    stored = rows[0].payload
    assert stored["credential_id"] == body["credential_id"]
    assert stored["rp_id"] == "localhost"
    assert stored["origin"] == "https://localhost:8080"
    assert stored["label"] == "This device"
    assert stored["sign_count"] == 0
    assert stored["transports"] == ["internal"]
    assert stored["backup_eligible"] is False
    assert stored["backed_up"] is False
    # The stored public key parses as COSE — usable for assertions later.
    cose = cbor2.loads(_b64url_decode(stored["public_key"]))
    assert cose[1] == 2 and cose[3] == -7


PRF_INPUT = "5a" * 32


def test_register_stores_the_passkeys_own_prf_input(env, root):
    """A new passkey evaluates PRF on its own random per-passkey input; the
    signed statement carries it and the row keeps a matching copy."""
    _store_identity(env, root)
    r = _enroll(env, root, prf_input=PRF_INPUT, body_prf_input=PRF_INPUT)
    assert r.status_code == 200, r.text
    stored = settings_ops.read_set(PASSKEY_SET_ID, org="personal").members[0].payload
    assert stored["prf_input"] == PRF_INPUT
    assert stored["statement"]["prf_input"] == PRF_INPUT
    status = env.get("/api/identity/status").json()
    assert [p["prf_input"] for p in status["passkeys"]] == [PRF_INPUT]


def test_a_legacy_registration_stores_no_prf_input(env, root):
    _store_identity(env, root)
    r = _enroll(env, root)
    assert r.status_code == 200, r.text
    stored = settings_ops.read_set(PASSKEY_SET_ID, org="personal").members[0].payload
    assert "prf_input" not in stored
    assert "prf_input" not in stored["statement"]
    status = env.get("/api/identity/status").json()
    assert [p["prf_input"] for p in status["passkeys"]] == [None]


@pytest.mark.parametrize("body_prf_input,signed", [
    ("6b" * 32, PRF_INPUT),   # a different input than the one signed
    (PRF_INPUT, None),        # an input the statement never signed
])
def test_register_refuses_a_prf_input_the_statement_does_not_sign(
    env, root, body_prf_input, signed,
):
    _store_identity(env, root)
    r = _enroll(env, root, prf_input=signed, body_prf_input=body_prf_input)
    assert r.status_code == 400, r.text
    assert "prf_input" in r.json()["error"]
    assert settings_ops.read_set(PASSKEY_SET_ID, org="personal").members == []


def test_a_passkey_row_whose_prf_input_differs_from_its_statement_is_invalid(env, root):
    from tools.graph.schemas.personal_identity import PasskeyCredentialV1
    from tools.graph.schemas.registry import SchemaValidationError

    _store_identity(env, root)
    assert _enroll(env, root, prf_input=PRF_INPUT).status_code == 200
    payload = dict(settings_ops.read_set(PASSKEY_SET_ID, org="personal").members[0].payload)
    PasskeyCredentialV1.validate(payload)
    for bad in ("6b" * 32, None):
        tampered = dict(payload)
        if bad is None:
            del tampered["prf_input"]
        else:
            tampered["prf_input"] = bad
        with pytest.raises(SchemaValidationError, match="prf_input"):
            PasskeyCredentialV1.validate(tampered)


def test_register_ts_net_end_to_end(env, root):
    _store_identity(env, root)
    r = _enroll(env, root, host=TSNET_HOST, cred_id=b"tsnet-credential-01")
    assert r.status_code == 200, r.text
    assert r.json()["rp_id"] == TSNET_HOST


def test_register_records_verified_multidevice_backup_flags(env, root):
    _store_identity(env, root)
    # UP | UV | BE | BS | AT: a sync-capable credential already backed up.
    response = _enroll(env, root, flags=0x5D)
    assert response.status_code == 200, response.text
    stored = settings_ops.read_set(PASSKEY_SET_ID, org="personal").members[0].payload
    assert stored["backup_eligible"] is True
    assert stored["backed_up"] is True


def test_register_refuses_unknown_challenge(env, root):
    _store_identity(env, root)
    credential = _make_attestation(
        _b64url(b"z" * 32), rp_id="localhost", origin="https://localhost:8080")
    r = env.post("/api/identity/passkey/register", json={"credential": credential})
    assert r.status_code == 400
    assert "no pending" in r.json()["error"]


def test_register_challenge_is_single_use(env, root):
    """Replaying the SAME verified response must fail — the pending
    ceremony is consumed on first use."""
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080")
    first = env.post("/api/identity/passkey/register", json={
        "credential": credential, "statement": _statement_for(root, credential, opts)})
    assert first.status_code == 200
    replay = env.post("/api/identity/passkey/register", json={"credential": credential})
    assert replay.status_code == 400
    assert "no pending" in replay.json()["error"]


def test_register_refuses_expired_challenge(env, root, monkeypatch):
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080")
    monkeypatch.setattr(identity_routes, "_now",
                        lambda: __import__("time").time() + 601)
    r = env.post("/api/identity/passkey/register", json={"credential": credential})
    assert r.status_code == 400
    assert "no pending" in r.json()["error"]


def test_register_refuses_wrong_origin(env, root):
    """The origin was frozen at options time; a response minted for a
    different origin (phishing page relaying a real challenge) fails."""
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="localhost",
        origin="https://evil.example")
    r = env.post("/api/identity/passkey/register", json={"credential": credential})
    assert r.status_code == 400
    assert "did not verify" in r.json()["error"]


def test_register_refuses_wrong_rp_id_hash(env, root):
    """The authenticator's rpIdHash must match the RP ID pinned at
    options time — a credential minted for another domain is refused."""
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="evil.example",
        origin="https://localhost:8080")
    r = env.post("/api/identity/passkey/register", json={"credential": credential})
    assert r.status_code == 400
    assert "did not verify" in r.json()["error"]


def test_register_cannot_cross_hosts_mid_ceremony(env, root):
    """Options minted on localhost cannot be completed as a .ts.net
    enrollment: the completion-host check refuses before any
    verification, and the pinned tuple would refuse the attestation
    anyway."""
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={},
                    headers={"host": HOST}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id=TSNET_HOST,
        origin=f"https://{TSNET_HOST}")
    r = env.post("/api/identity/passkey/register", json={"credential": credential},
                 headers={"host": TSNET_HOST})
    assert r.status_code == 400
    assert "must complete on the host" in r.json()["error"]


def test_register_refuses_completion_from_different_host(env, root):
    """Codex finding 1 repro: a VALID attestation for the pinned
    localhost tuple, POSTed with a .ts.net Host header, must refuse —
    otherwise the stored row binds rp_id=localhost while the user is on
    the other host, a credential that can never assert where they sign
    in. The cross-host attempt also burns the ceremony (single-use)."""
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={},
                    headers={"host": HOST}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080")   # valid for the frozen tuple
    r = env.post("/api/identity/passkey/register", json={"credential": credential},
                 headers={"host": TSNET_HOST})
    assert r.status_code == 400
    assert "must complete on the host" in r.json()["error"]
    # Nothing was stored...
    rows = settings_ops.read_set(PASSKEY_SET_ID,
                                 org="personal").members
    assert rows == []
    # ...and the burned ceremony cannot be replayed on the right host.
    retry = env.post("/api/identity/passkey/register",
                     json={"credential": credential}, headers={"host": HOST})
    assert retry.status_code == 400
    assert "no pending" in retry.json()["error"]


def test_two_browsers_can_complete_concurrent_registration_options(env, root):
    """Same-host browsers get independent, single-use challenges."""
    _store_identity(env, root)
    opts1 = env.post("/api/identity/passkey/register-options", json={}).json()
    opts2 = env.post("/api/identity/passkey/register-options", json={}).json()
    first = _make_attestation(
        opts1["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080", cred_id=b"browser-one-credential")
    r = env.post("/api/identity/passkey/register", json={
        "credential": first, "statement": _statement_for(root, first, opts1)})
    assert r.status_code == 200, r.text
    second = _make_attestation(
        opts2["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080", cred_id=b"browser-two-credential")
    r2 = env.post("/api/identity/passkey/register", json={
        "credential": second, "statement": _statement_for(root, second, opts2)})
    assert r2.status_code == 200, r2.text


def test_new_ceremony_leaves_other_hosts_pending(env, root):
    """Different RP IDs also remain independent and complete in parallel."""
    _store_identity(env, root)
    opts_local = env.post("/api/identity/passkey/register-options", json={},
                          headers={"host": HOST}).json()
    env.post("/api/identity/passkey/register-options", json={},
             headers={"host": TSNET_HOST})
    credential = _make_attestation(
        opts_local["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080")
    r = env.post("/api/identity/passkey/register", json={
        "credential": credential,
        "statement": _statement_for(root, credential, opts_local)},
                 headers={"host": HOST})
    assert r.status_code == 200, r.text


def test_registration_pending_fifo_reserves_exact_capacity(env, monkeypatch):
    monkeypatch.setattr(identity_routes, "_now", lambda: 1000.0)
    identity_routes._pending.update({
        f"challenge-{index}": {"expires": 2000.0}
        for index in range(identity_routes.PENDING_MAX)
    })
    identity_routes._prune_pending(reserve=1)
    assert len(identity_routes._pending) == identity_routes.PENDING_MAX - 1
    assert "challenge-0" not in identity_routes._pending
    identity_routes._pending["newest"] = {"expires": 2000.0}
    assert len(identity_routes._pending) == identity_routes.PENDING_MAX


def test_register_requires_user_verification_flag(env, root):
    """UV is required (Face ID / PIN, the Gate-1 factor) — an
    attestation with only user-presence is refused."""
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080", flags=0x41)  # UP | AT, no UV
    r = env.post("/api/identity/passkey/register", json={"credential": credential})
    assert r.status_code == 400
    assert "did not verify" in r.json()["error"]


def test_register_refuses_webauthn_get_type(env, root):
    """A clientDataJSON of type webauthn.get (an assertion) can never
    register a credential."""
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080", cred_type="webauthn.get")
    r = env.post("/api/identity/passkey/register", json={"credential": credential})
    assert r.status_code == 400


def test_register_refuses_duplicate_credential(env, root):
    _store_identity(env, root)
    assert _enroll(env, root).status_code == 200
    r = _enroll(env, root)  # same cred_id, fresh challenge
    assert r.status_code == 409
    assert "already enrolled" in r.json()["error"]


def test_register_malformed_credential_is_400(env, root):
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    r = env.post("/api/identity/passkey/register", json={"credential": {
        "id": "x", "rawId": "x", "type": "public-key",
        "response": {"clientDataJSON": _b64url(json.dumps({
            "type": "webauthn.create",
            "challenge": opts["options"]["challenge"],
            "origin": "https://localhost:8080",
        }).encode()), "attestationObject": "AAAA"},
    }})
    assert r.status_code == 400


def test_register_unknown_transports_are_dropped(env, root):
    _store_identity(env, root)
    opts = env.post("/api/identity/passkey/register-options", json={}).json()
    credential = _make_attestation(
        opts["options"]["challenge"], rp_id="localhost",
        origin="https://localhost:8080")
    credential["response"]["transports"] = ["internal", "telepathy"]
    r = env.post("/api/identity/passkey/register", json={
        "credential": credential, "statement": _statement_for(root, credential, opts)})
    assert r.status_code == 200
    assert r.json()["transports"] == ["internal"]














def test_delete_passkey(env, root):
    _store_identity(env, root)
    assert _enroll(env, root).status_code == 200
    cred = env.get("/api/identity/status").json()["passkeys"][0]["credential_id"]
    assert env.delete(f"/api/identity/passkey/{cred}").status_code == 200
    assert env.get("/api/identity/status").json()["passkeys"] == []


@pytest.mark.parametrize("part, said", [
    ("alone", "still opens your vault"),
    ("the last way", "still opens your vault"),
    ("half", "half of your Multi-Factor lock"),
    ("sign-in only", "still one of your ways to sign in"),
])
def test_a_passkey_the_lock_names_stays_until_the_lock_lets_it_go(env, root, part, said):
    credential_id, _body = _policy_with_enrolled_passkey(env, root)
    passkey, first = _stored_lock()["factors"]                    # sorted by their ids
    word, key = {"op": "factor", "factor_id": "password.one"}, {"op": "factor", "factor_id": "passkey.one"}
    policy = {"alone": {"op": "or", "children": [key, word]}, "the last way": key,
              "half": {"op": "and", "children": [key, word]}, "sign-in only": word}[part]
    kept, access = ([passkey], ["passkey.one"]) if part == "the last way" else ([first, passkey], ["passkey.one", "password.one"])
    operations = [{"op": "set_root_policy", "policy": policy}] if part != "sign-in only" else []
    if part == "the last way":
        operations.append({"op": "remove_factor", "factor_id": "password.one"})
    generation = 2
    if operations:
        done = env.post("/api/identity/factor-policy/commit", json=_policy_commit_body(
            root, 2, operations, _policy_armor(root, 3, kept, access, policy)))
        assert done.status_code == 200, done.text
        generation = 3
    refused = env.delete(f"/api/identity/passkey/{credential_id}")
    assert refused.status_code == 409 and said in refused.json()["error"]
    assert _enrolled(env) == [credential_id]
    if part == "the last way":
        return
    # Taken out of the lock it goes, with its row.
    out = [{"op": "set_root_policy", "policy": word}] if operations else []
    done = env.post("/api/identity/factor-policy/commit", json=_policy_commit_body(
        root, generation, [*out, {"op": "remove_factor", "factor_id": "passkey.one"}],
        _policy_armor(root, generation + 1, [first], ["password.one"], word)))
    assert done.status_code == 200, done.text
    assert _enrolled(env) == []


def _stored_lock():
    from tools.network.idkit.root_factor_policy import parse_armored_envelope
    return parse_armored_envelope(identity_routes._personal_member().payload["armored_private_key"])


@pytest.mark.parametrize("what", ["no person", "not read", "no lock", "no lock's text", "a later form"])
def test_no_passkey_is_removed_while_the_lock_cannot_be_read(env, root, monkeypatch, what):
    _store_identity(env, root)                      # its lock doesn't name the passkey
    assert _enroll(env, root).status_code == 200
    (credential_id,) = _enrolled(env)
    later = "\n".join([ARMOR_BEGIN, base64.b64encode(b'{"v":4}').decode(), ARMOR_END])
    payloads = {"no lock": {}, "no lock's text": {"armored_private_key": "torn"}, "a later form": {"armored_private_key": later}}

    def read():
        if what == "not read":
            raise OSError("the store is away")
        return SimpleNamespace(payload=payloads[what]) if what in payloads else None

    with monkeypatch.context() as away:
        away.setattr(identity_routes, "_personal_member", read)
        refused = env.delete(f"/api/identity/passkey/{credential_id}")
    assert refused.status_code == 503 and "can\u2019t check your lock" in refused.json()["error"]
    assert _enrolled(env) == [credential_id]
    assert env.delete(f"/api/identity/passkey/{credential_id}").status_code == 200
    assert _enrolled(env) == []


def test_delete_unknown_passkey_is_404(env, root):
    _store_identity(env, root)
    assert env.delete("/api/identity/passkey/no-such-cred").status_code == 404


def _kem_for(prf: bytes) -> str:
    from tools.network.idkit.armor import PASSKEY_ARMOR_PURPOSE
    from tools.network.idkit.sealing import derive_encapsulation_keypair
    return derive_encapsulation_keypair(prf, PASSKEY_ARMOR_PURPOSE)[1]
















def test_factor_policy_preview_projects_batch_once_and_derives_roles(env, root):
    first = _password_descriptor(root, "password.old", "old-password")
    _store_policy_identity(
        env, root, [first], ["password.old"],
        {"op": "factor", "factor_id": "password.old"},
    )
    second = _password_descriptor(root, "password.new", "new-password")
    operations = [
        {"op": "remove_factor", "factor_id": "password.old"},
        {"op": "enroll_password", "factor": second, "access": True},
        {"op": "set_root_policy", "policy": {
            "op": "factor", "factor_id": "password.new",
        }},
    ]
    r = env.post("/api/identity/factor-policy/preview", json={
        "base_generation": 1, "operations": operations,
    })
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["generation"] == 2
    assert body["change_count"] == 1
    assert body["roles"] == {
        "password.new": {"access": "enabled", "root_role": "individual"},
    }


def test_factor_policy_commit_is_atomic_generation_cas(env, root):
    first = _password_descriptor(root, "password.one", "one-password")
    _store_policy_identity(
        env, root, [first], ["password.one"],
        {"op": "factor", "factor_id": "password.one"},
    )
    second = _password_descriptor(root, "password.two", "two-password")
    policy = {"op": "or", "children": [
        {"op": "factor", "factor_id": "password.one"},
        {"op": "factor", "factor_id": "password.two"},
    ]}
    operations = [
        {"op": "enroll_password", "factor": second, "access": False},
        {"op": "set_root_policy", "policy": policy},
    ]
    candidate = _policy_armor(
        root, 2, [first, second], ["password.one"], policy,
    )
    request = _policy_commit_body(root, 1, operations, candidate)
    r = env.post("/api/identity/factor-policy/commit", json=request)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["generation"] == 2
    assert {factor["factor_id"]: factor["root_role"] for factor in body["factors"]} == {
        "password.one": "individual", "password.two": "individual",
    }
    stale = env.post("/api/identity/factor-policy/commit", json=request)
    assert stale.status_code == 409


def _password_descriptor(root, factor_id, password):
    from tools.network.idkit.root_factor_policy import create_password_factor
    factor, seed = create_password_factor(
        root.public_hex, factor_id, password, iterations=10_000,
    )
    seed[:] = b"\x00" * len(seed)
    return factor



def _policy_armor(root, generation, factors, access, policy):
    from tools.network.idkit.root_factor_policy import build_envelope, emit_armored_envelope
    return emit_armored_envelope(build_envelope(
        root, generation=generation, factors=factors, access=access, policy=policy,
    ))


def _store_policy_identity(env, root, factors, access, policy, generation=1):
    armor = _policy_armor(root, generation, factors, access, policy)
    r = env.post("/api/identity/personal", json={
        "display_name": "Alex", "armored_private_key": armor,
        "delegate_audited_public_key": _audited_public(root),
    })
    assert r.status_code == 200, r.text
    return armor


def test_factor_policy_commit_binds_operations_and_candidate(env, root):
    first = _password_descriptor(root, "password.one", "one-password")
    _store_policy_identity(
        env, root, [first], ["password.one"],
        {"op": "factor", "factor_id": "password.one"},
    )
    second = _password_descriptor(root, "password.two", "two-password")
    policy = {"op": "or", "children": [
        {"op": "factor", "factor_id": "password.one"},
        {"op": "factor", "factor_id": "password.two"},
    ]}
    operations = [
        {"op": "enroll_password", "factor": second, "access": True},
        {"op": "set_root_policy", "policy": policy},
    ]
    candidate = _policy_armor(
        root, 2, [first, second], ["password.one", "password.two"], policy,
    )
    body = _policy_commit_body(root, 1, operations, candidate)
    body["operations"] = [*operations, {
        "op": "set_access", "factor_id": "password.two", "enabled": False,
    }]
    # Keep the candidate internally root-signed and consistent with the
    # tampered operation list.  The distinct transition signature must still
    # reject it because that one signature binds the original batch + armor.
    body["candidate_armor"] = _policy_armor(
        root, 2, [first, second], ["password.one"], policy,
    )
    r = env.post("/api/identity/factor-policy/commit", json=body)
    assert r.status_code == 403


def test_factor_metadata_rename_does_not_advance_policy(env, root):
    first = _password_descriptor(root, "password.one", "one-password")
    _store_policy_identity(
        env, root, [first], ["password.one"],
        {"op": "factor", "factor_id": "password.one"},
    )
    r = env.patch("/api/identity/factors/password.one/metadata", json={
        "label": "Travel password", "purpose": "Root recovery while away",
    })
    assert r.status_code == 200, r.text
    view = env.get("/api/identity/factor-policy").json()
    assert view["generation"] == 1
    assert view["factors"][0]["label"] == "Travel password"


def test_factor_recipient_metadata_rename_does_not_advance_policy(env, root):
    from tools.network.idkit.root_factor_policy import (
        FACTOR_RECIPIENT_PURPOSE,
        parse_armored_envelope,
        passkey_factor,
    )
    from tools.network.idkit.sealing import derive_encapsulation_keypair

    _private, recipient_public = derive_encapsulation_keypair(
        b"r" * 32, FACTOR_RECIPIENT_PURPOSE,
    )
    factor = passkey_factor(
        "passkey.icloud", "credential-rename", recipient_public,
        recipient_label="MacBook",
        recipient_created_at="2026-08-24T12:00:00Z",
    )
    original_armor = _store_policy_identity(
        env, root, [factor], ["passkey.icloud"],
        {"op": "factor", "factor_id": "passkey.icloud"},
    )

    response = env.patch(
        "/api/identity/factors/passkey.icloud/recipients/"
        f"{recipient_public}/metadata",
        json={"label": "Work laptop"},
    )
    assert response.status_code == 200, response.text
    view = env.get("/api/identity/factor-policy").json()
    assert view["generation"] == 1
    assert view["factors"][0]["recipients"][0]["label"] == "Work laptop"

    stored_armor = env.get("/api/identity/personal").json()["armored_private_key"]
    assert stored_armor == original_armor
    signed = parse_armored_envelope(stored_armor)
    assert signed["factors"][0]["recipients"][0]["label"] == "MacBook"

    unknown = env.patch(
        "/api/identity/factors/passkey.icloud/recipients/"
        f"{'0' * 64}/metadata",
        json={"label": "Unknown device"},
    )
    assert unknown.status_code == 404


def test_passkey_device_recipient_changes_preserve_one_logical_leaf(env, root):
    from tools.network.idkit.root_factor_policy import (
        FACTOR_RECIPIENT_PURPOSE,
        passkey_factor,
    )
    from tools.network.idkit.sealing import derive_encapsulation_keypair

    password = _password_descriptor(root, "password.one", "one-password")
    _store_policy_identity(
        env, root, [password], ["password.one"],
        {"op": "factor", "factor_id": "password.one"},
    )
    assert _enroll(env, root).status_code == 200
    credential_id = env.get("/api/identity/status").json()["passkeys"][0][
        "credential_id"
    ]
    _private, first_public = derive_encapsulation_keypair(
        b"1" * 32, FACTOR_RECIPIENT_PURPOSE,
    )
    passkey = passkey_factor(
        "passkey.icloud", credential_id, first_public,
        recipient_label="iPhone",
        recipient_created_at="2026-08-24T12:00:00Z",
    )
    policy = {"op": "factor", "factor_id": "password.one"}
    enroll_operations = [{
        "op": "enroll_passkey", "factor": passkey, "access": True,
    }]
    candidate = _policy_armor(
        root, 2, [password, passkey], ["password.one", "passkey.icloud"], policy,
    )
    response = env.post("/api/identity/factor-policy/commit", json=
                        _policy_commit_body(root, 1, enroll_operations, candidate))
    assert response.status_code == 200, response.text

    _private, second_public = derive_encapsulation_keypair(
        b"2" * 32, FACTOR_RECIPIENT_PURPOSE,
    )
    second_recipient = {
        "recipient_public_key": second_public,
        "label": "MacBook",
        "created_at": "2026-08-24T12:01:00Z",
    }
    add_operations = [{
        "op": "add_passkey_recipient",
        "factor_id": "passkey.icloud",
        "recipient": second_recipient,
    }]
    passkey_with_two_devices = dict(passkey)
    passkey_with_two_devices["recipients"] = [
        *passkey["recipients"], second_recipient,
    ]
    candidate = _policy_armor(
        root, 3, [password, passkey_with_two_devices],
        ["password.one", "passkey.icloud"], policy,
    )
    response = env.post("/api/identity/factor-policy/commit", json=
                        _policy_commit_body(root, 2, add_operations, candidate))
    assert response.status_code == 200, response.text
    passkey_view = next(
        factor for factor in response.json()["factors"]
        if factor["factor_id"] == "passkey.icloud"
    )
    assert passkey_view["credential_id"] == credential_id
    assert passkey_view["backup_eligible"] is False
    assert passkey_view["backed_up"] is False
    assert {row["label"] for row in passkey_view["recipients"]} == {
        "iPhone", "MacBook",
    }


def _policy_with_enrolled_passkey(env, root):
    """A password plus an enrolled passkey factor, at generation 2."""
    from tools.network.idkit.root_factor_policy import (
        FACTOR_RECIPIENT_PURPOSE,
        passkey_factor,
    )
    from tools.network.idkit.sealing import derive_encapsulation_keypair

    password = _password_descriptor(root, "password.one", "one-password")
    policy = {"op": "factor", "factor_id": "password.one"}
    _store_policy_identity(env, root, [password], ["password.one"], policy)
    assert _enroll(env, root).status_code == 200
    credential_id = env.get("/api/identity/status").json()["passkeys"][0]["credential_id"]
    _private, public = derive_encapsulation_keypair(b"1" * 32, FACTOR_RECIPIENT_PURPOSE)
    passkey = passkey_factor(
        "passkey.one", credential_id, public, recipient_label="Phone",
        recipient_created_at="2026-08-24T12:00:00Z",
    )
    candidate = _policy_armor(
        root, 2, [password, passkey], ["password.one", "passkey.one"], policy)
    response = env.post("/api/identity/factor-policy/commit", json=_policy_commit_body(
        root, 1, [{"op": "enroll_passkey", "factor": passkey, "access": True}], candidate))
    assert response.status_code == 200, response.text
    assert response.json()["removed_passkeys"] == []
    body = _policy_commit_body(
        root, 2, [{"op": "remove_factor", "factor_id": "passkey.one"}],
        _policy_armor(root, 3, [password], ["password.one"], policy))
    return credential_id, body


def _enrolled(env):
    return [k["credential_id"] for k in env.get("/api/identity/status").json()["passkeys"]]


def test_removing_a_passkey_factor_removes_its_enrollment(env, root):
    credential_id, body = _policy_with_enrolled_passkey(env, root)
    assert _enrolled(env) == [credential_id]
    response = env.post("/api/identity/factor-policy/commit", json=body)
    assert response.status_code == 200, response.text
    assert [k["credential_id"] for k in response.json()["removed_passkeys"]] == [credential_id]
    assert response.json()["removed_passkeys"][0]["rp_id"] == "localhost"
    assert response.json()["passkeys_not_removed"] == []
    assert _enrolled(env) == []


def test_a_refused_policy_commit_keeps_the_enrollment(env, root):
    credential_id, body = _policy_with_enrolled_passkey(env, root)
    refused = env.post("/api/identity/factor-policy/commit",
                       json={**body, "root_signature": "00" * 64})
    assert refused.status_code in (400, 403)
    stale = env.post("/api/identity/factor-policy/commit",
                     json={**body, "base_generation": 1})
    assert stale.status_code == 409
    assert _enrolled(env) == [credential_id]


def test_a_failed_enrollment_removal_is_reported(env, root, monkeypatch):
    credential_id, body = _policy_with_enrolled_passkey(env, root)

    def refuse(*_a, **_k):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr("tools.dashboard.identity_routes.settings_ops.exclude_setting", refuse)
    response = env.post("/api/identity/factor-policy/commit", json=body)
    assert response.status_code == 200, response.text
    assert response.json()["generation"] == 3
    assert response.json()["passkeys_not_removed"] == [credential_id]


def _gate_admits():
    from tools.dashboard import passkey_gate
    return [c["credential_id"] for c in passkey_gate.identity_credentials("localhost")]


def test_the_gate_asks_the_policy_not_the_record(env, root, monkeypatch):
    """The policy no longer names the passkey, its record is left behind on
    purpose (a failed removal, a row synced back): the gate has none."""
    credential_id, body = _policy_with_enrolled_passkey(env, root)
    assert _gate_admits() == [credential_id]

    def refuse(*_a, **_k):
        raise RuntimeError("store unavailable")
    monkeypatch.setattr("tools.dashboard.identity_routes.settings_ops.exclude_setting", refuse)
    assert env.post("/api/identity/factor-policy/commit", json=body).status_code == 200
    assert _enrolled(env) == [credential_id]
    assert _gate_admits() == []


def test_a_passkey_without_access_does_not_open_the_gate(env, root, monkeypatch):
    from tools.dashboard import identity_routes
    from tools.network.idkit.root_factor_policy import access_passkey_ids, parse_armored_envelope

    credential_id, _body = _policy_with_enrolled_passkey(env, root)
    member = identity_routes._personal_member()
    envelope = parse_armored_envelope(member.payload["armored_private_key"])
    assert access_passkey_ids(envelope) == {credential_id}
    armor = _policy_armor(root, 3, envelope["factors"], ["password.one"], envelope["policy"])
    monkeypatch.setattr(identity_routes, "_personal_member", lambda: SimpleNamespace(
        key=member.key, payload={**member.payload, "armored_private_key": armor}))
    assert _gate_admits() == []


def test_a_policy_that_cannot_be_read_opens_no_gate(env, root, monkeypatch):
    from tools.dashboard import identity_routes

    _policy_with_enrolled_passkey(env, root)
    member = identity_routes._personal_member()
    broken = member.payload["armored_private_key"][:-40] + "x" * 40
    monkeypatch.setattr(identity_routes, "_personal_member", lambda: SimpleNamespace(
        key=member.key, payload={**member.payload, "armored_private_key": broken}))
    assert _gate_admits() == []


def test_the_gates_copy_follows_a_commit_at_once_and_only_a_stored_one(env, root, monkeypatch):
    from tools.dashboard import passkey_gate

    _credential_id, body = _policy_with_enrolled_passkey(env, root)
    written = []
    monkeypatch.setattr(passkey_gate, "_rematerialize", lambda: written.append(_gate_admits()))
    refused = env.post("/api/identity/factor-policy/commit", json={**body, "root_signature": "00" * 64})
    assert refused.status_code in (400, 403) and written == []
    assert env.post("/api/identity/factor-policy/commit", json=body).status_code == 200
    assert written == [[]]


def test_a_gate_that_cannot_be_written_does_not_undo_the_commit(env, root, monkeypatch):
    from tools.dashboard import passkey_gate

    _credential_id, body = _policy_with_enrolled_passkey(env, root)

    def broken():
        raise OSError("read-only")
    monkeypatch.setattr(passkey_gate, "_rematerialize", broken)
    assert env.post("/api/identity/factor-policy/commit", json=body).json()["generation"] == 3


def test_status_reports_the_session_credential(env, monkeypatch):
    """The exact passkey that opened this session rides on status (null for
    password sessions), so factor UIs can mark "the one you are"."""
    from tools.dashboard import unlock_routes
    from tools.dashboard.dao import identity_sessions

    monkeypatch.setattr(
        unlock_routes, "session_from_request",
        lambda _request: {"sid": "s1", "method": "passkey"},
    )
    monkeypatch.setattr(
        identity_sessions, "get_session",
        lambda sid, *, now: {"sid": sid, "credential_id": "cred-abc"},
    )
    body = env.get("/api/identity/status").json()
    assert body["method"] == "passkey"
    assert body["session_credential_id"] == "cred-abc"


def test_options_exclude_only_passkeys_with_their_own_prf_input(env, root, monkeypatch):
    """A passkey enrolled before per-passkey PRF inputs must not block creating
    its replacement on the same device; a current one is still excluded."""
    import base64
    monkeypatch.setattr(identity_routes, "_entered_passkeys", lambda: None)     # which ones let in isn't known

    _store_identity(env, root)
    assert _enroll(env, root, cred_id=b"legacy-credential-01").status_code == 200
    assert _enroll(env, root, cred_id=b"current-credential-1",
                   prf_input=PRF_INPUT, body_prf_input=PRF_INPUT).status_code == 200
    opts = env.post("/api/identity/passkey/register-options", json={}).json()["options"]
    excluded = {base64.urlsafe_b64decode(c["id"] + "=" * (-len(c["id"]) % 4))
                for c in opts.get("excludeCredentials") or []}
    assert excluded == {b"current-credential-1"}


# ── sessions of passkeys that are let in no more ──────────────────────────


@pytest.fixture
def signed_in(env, root, tmp_path, monkeypatch):
    """An enrolled passkey, and one session each: opened with it, with
    another passkey the policy never named, with a password, and one whose
    record does not say which passkey opened it."""
    from tools.dashboard import unlock_routes
    from tools.dashboard.dao import identity_sessions

    monkeypatch.setenv("DASHBOARD_IDENTITY_SESSION_DB", str(tmp_path / "sessions.db"))
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET_FILE", str(tmp_path / "session.secret"))
    identity_sessions.reset_for_tests()
    monkeypatch.setattr(unlock_routes, "_ended_sids", set())
    credential_id, body = _policy_with_enrolled_passkey(env, root)
    tokens = {
        "passkey": unlock_routes.mint_session_token("passkey", credential_id=credential_id, root_proof=False),
        "password": unlock_routes.mint_session_token("password"),
        "unsaid": unlock_routes.mint_session_token("passkey"),
    }
    yield SimpleNamespace(env=env, credential_id=credential_id, remove=body, tokens=tokens,
                          routes=unlock_routes,
                          alive=lambda: {k for k, t in tokens.items() if unlock_routes.verify_session_token(t)})
    identity_sessions.reset_for_tests()


ALL_IN = {"passkey", "password", "unsaid"}
NOTHING = {"ended": 0, "own": False, "unknown": 0, "before": 0, "failed": 0}


def test_removing_a_passkey_ends_its_sessions_and_no_other(signed_in):
    assert signed_in.routes.end_sessions_not_let_in() == {**NOTHING, "unknown": 1}
    assert signed_in.alive() == ALL_IN
    answer = signed_in.env.post("/api/identity/factor-policy/commit", json=signed_in.remove).json()
    assert (answer["signed_out"], answer["sessions_not_ended"]) == (False, 0)
    assert signed_in.alive() == {"password", "unsaid"}
    assert signed_in.routes.end_sessions_not_let_in() == {**NOTHING, "unknown": 1}  # twice: nothing


def test_the_session_that_removes_its_own_passkey_ends_after_the_answer(signed_in):
    from tools.dashboard import unlock_routes

    signed_in.env.cookies.set(unlock_routes.SESSION_COOKIE, signed_in.tokens["passkey"])
    answer = signed_in.env.post("/api/identity/factor-policy/commit", json=signed_in.remove)
    assert answer.status_code == 200 and answer.json()["signed_out"] is True
    assert signed_in.alive() == {"password", "unsaid"}


def _change_of_password(signed_in, root, new=True):
    """The body that gives the password another value, or takes away a second one."""
    from tools.network.idkit.root_factor_policy import parse_armored_envelope

    envelope = parse_armored_envelope(signed_in.routes._personal_member().payload["armored_private_key"])
    factors = {f["factor_id"]: f for f in envelope["factors"]}
    if new:
        factors["password.one"] = _password_descriptor(root, "password.one", "another-password")
        ops = [{"op": "change_password", "factor_id": "password.one", "factor": factors["password.one"]}]
    else:
        del factors["password.two"]
        ops = [{"op": "remove_factor", "factor_id": "password.two"}]
    generation = envelope["generation"]
    return _policy_commit_body(root, generation, ops, _policy_armor(
        root, generation + 1, list(factors.values()), [f for f in envelope["access"] if f in factors], envelope["policy"]))


@pytest.fixture
def browsers(signed_in):
    """Every other way to be signed in, and the browser that makes the change."""
    from tools.dashboard.dao import identity_sessions

    mint = signed_in.routes.mint_session_token
    for name, method in (("own", "password"), ("combined", "combined"), ("set up here", "bootstrap"),
                         ("approved", "approval")):
        signed_in.tokens[name] = mint(method)
    signed_in.env.cookies.set(signed_in.routes.SESSION_COOKIE, signed_in.tokens["own"])
    signed_in.sid = lambda name: signed_in.routes._verified_session_payload(signed_in.tokens[name])["sid"]
    signed_in.reason = lambda name: identity_sessions.get_session(signed_in.sid(name), now=1)["end_reason"]
    return signed_in


STAY = {"own", "passkey", "unsaid", "approved"}


def test_a_new_password_ends_the_other_sign_ins_of_a_password(browsers, root):
    from tools.dashboard import session_handoff

    link = session_handoff.mint("https://a.example", method="password", session_expires_at=2**40)
    answer = browsers.env.post("/api/identity/factor-policy/commit", json=_change_of_password(browsers, root))
    assert answer.status_code == 200, answer.text
    assert (answer.json()["signed_out"], answer.json()["sessions_not_ended"]) == (False, 0)
    assert answer.json()["old_password"] == {"ended": True, "other_computers": False}
    assert browsers.alive() == STAY and browsers.reason("password") == "password_changed"
    assert session_handoff.redeem(link["token"], "a.example") is None
    # What the ended browser holds open closes; the others' goes on.
    assert browsers.routes.session_ended(browsers.sid("password"))
    assert not browsers.routes.session_ended(browsers.sid("own"))


@pytest.mark.parametrize("others, said", [([], False), ([{"machine_pub": "a", "label": "Studio"}], True), (None, True)])
def test_the_answer_says_whether_there_are_other_computers(browsers, root, monkeypatch, others, said):
    from tools.dashboard import fleet_machines

    def machines():
        if others is None:
            raise LookupError("can't be read")
        return others
    monkeypatch.setattr(fleet_machines, "other_machines", machines)
    answer = browsers.env.post("/api/identity/factor-policy/commit", json=_change_of_password(browsers, root))
    assert answer.json()["old_password"] == {"ended": True, "other_computers": said}


def test_nobody_is_ended_by_a_later_look(browsers, root):
    """A start, or an identity row that arrives, ends no sign-in of a password."""
    browsers.env.post("/api/identity/factor-policy/commit", json=_change_of_password(browsers, root))
    browsers.tokens["with the new one"] = browsers.routes.mint_session_token("password")
    for _ in range(2):
        browsers.routes.end_sessions_not_let_in()
    assert browsers.alive() == STAY | {"with the new one"}


def test_another_password_added_ends_nobody_and_removed_ends_them(browsers, root):
    from tools.network.idkit.root_factor_policy import parse_armored_envelope

    everybody = browsers.alive()
    envelope = parse_armored_envelope(browsers.routes._personal_member().payload["armored_private_key"])
    second = _password_descriptor(root, "password.two", "second-password")
    armor = _policy_armor(root, envelope["generation"] + 1, [*envelope["factors"], second],
                          [*envelope["access"], "password.two"], envelope["policy"])
    added = browsers.env.post("/api/identity/factor-policy/commit", json=_policy_commit_body(
        root, envelope["generation"], [{"op": "enroll_password", "factor": second, "access": True}], armor))
    assert added.status_code == 200, added.text
    assert browsers.alive() == everybody
    gone = browsers.env.post("/api/identity/factor-policy/commit", json=_change_of_password(browsers, root, new=False))
    assert gone.status_code == 200, gone.text
    assert browsers.alive() == STAY


def test_a_removed_passkey_ends_no_sign_in_of_a_password(browsers):
    answer = browsers.env.post("/api/identity/factor-policy/commit", json=browsers.remove)
    assert answer.status_code == 200 and "old_password" not in answer.json()
    assert browsers.alive() == {"own", "password", "combined", "set up here", "unsaid", "approved"}


def test_a_refused_change_of_password_ends_nobody(browsers, root):
    everybody, body = browsers.alive(), _change_of_password(browsers, root)
    body["root_signature"] = "0" * 128
    assert browsers.env.post("/api/identity/factor-policy/commit", json=body).status_code == 403
    assert browsers.alive() == everybody


def test_sign_ins_that_cannot_be_ended_are_said_and_the_password_is_new(browsers, root, monkeypatch):
    from tools.dashboard.dao import identity_sessions

    def busy(*_a, **_k):
        raise identity_sessions.SessionStoreError("busy")
    monkeypatch.setattr(identity_sessions, "revoke_session", busy)
    others = [sid for sid in identity_sessions.active_password_sessions(now=1) if sid != browsers.sid("own")]
    assert {browsers.sid(name) for name in ("password", "combined", "set up here")} <= set(others)
    answer = browsers.env.post("/api/identity/factor-policy/commit", json=_change_of_password(browsers, root))
    assert answer.status_code == 200 and answer.json()["sessions_not_ended"] == len(others)
    assert answer.json()["old_password"]["ended"] is False


def test_say_only_ends_nothing(signed_in, monkeypatch):
    monkeypatch.setattr(signed_in.routes, "passkeys_let_in",
                        lambda: signed_in.routes.LetIn(frozenset(), frozenset()))
    assert signed_in.routes.end_sessions_not_let_in(say_only=True) == {**NOTHING, "ended": 1, "unknown": 1}
    assert signed_in.alive() == ALL_IN


def test_an_unreadable_policy_ends_nobody(signed_in, monkeypatch):
    member = signed_in.routes._personal_member()
    broken = member.payload["armored_private_key"][:-40] + "x" * 40
    monkeypatch.setattr(signed_in.routes, "_personal_member", lambda: SimpleNamespace(
        payload={**member.payload, "armored_private_key": broken}))
    assert signed_in.routes.end_sessions_not_let_in() == {**NOTHING, "failed": 1}
    assert signed_in.alive() == ALL_IN


def test_no_identity_ends_nobody(signed_in, monkeypatch):
    monkeypatch.setattr(signed_in.routes, "_personal_member", lambda: None)
    assert signed_in.routes.end_sessions_not_let_in() == NOTHING
    assert signed_in.alive() == ALL_IN


def test_an_unsigned_list_decides_only_when_it_is_whole(signed_in, monkeypatch, caplog):
    """An identity from before the policy: the enrolled passkeys, but not when
    none is here (not arrived yet), nor when a row could not be used: that
    would end exactly its owner's sessions."""
    from tools.graph.settings_ops import DropAccounting

    routes, member = signed_in.routes, signed_in.routes._personal_member()
    monkeypatch.setattr("tools.network.idkit.armor.armor_version", lambda _armor: 2)
    monkeypatch.setattr(routes, "_personal_member", lambda: member)
    row = lambda payload: SimpleNamespace(payload=payload)  # noqa: E731
    other = row({"credential_id": "another"})

    def enrolled(*members, **dropped):
        monkeypatch.setattr(routes.settings_ops, "read_owned_set", lambda *_a, **_k: SimpleNamespace(
            members=list(members), dropped=DropAccounting(**dropped)))
    for case in (((), {}), ((other,), {"schema_invalid": 1}), ((other,), {"no_upconvert_path": 1}),
                 ((other, row("not an object")), {}), ((other, row({})), {})):
        enrolled(*case[0], **case[1])
        assert routes.end_sessions_not_let_in() == NOTHING, case
    assert signed_in.alive() == ALL_IN and "not known here" in caplog.text
    # Whole, one removed on purpose among it: a decision.
    enrolled(other, deprecated_filtered=1)
    assert routes.end_sessions_not_let_in()["ended"] == 1


def test_a_signed_policy_without_passkeys_ends_them(signed_in, root, monkeypatch):
    from tools.network.idkit.root_factor_policy import parse_armored_envelope

    member = signed_in.routes._personal_member()
    envelope = parse_armored_envelope(member.payload["armored_private_key"])
    password = [f for f in envelope["factors"] if f["type"] == "password"]
    armor = _policy_armor(root, 3, password, ["password.one"], envelope["policy"])
    monkeypatch.setattr(signed_in.routes, "_personal_member", lambda: SimpleNamespace(
        payload={**member.payload, "armored_private_key": armor}))
    assert signed_in.routes.passkeys_let_in() == (frozenset(), frozenset())
    assert signed_in.routes.end_sessions_not_let_in()["ended"] == 1


def test_access_switched_off_for_a_passkey_of_the_root_policy(signed_in, root, monkeypatch):
    """It still enters with a root proof, so a session opened with one goes
    on; the one it opened by its access does not."""
    from tools.network.idkit.root_factor_policy import parse_armored_envelope

    routes, tokens = signed_in.routes, signed_in.tokens
    for name, proof in (("with the root", True), ("from before", None)):
        tokens[name] = routes.mint_session_token("passkey", credential_id=signed_in.credential_id, root_proof=proof)
    member = routes._personal_member()
    envelope = parse_armored_envelope(member.payload["armored_private_key"])
    policy = {"op": "and", "children": [
        {"op": "factor", "factor_id": "passkey.one"}, {"op": "factor", "factor_id": "password.one"}]}
    armor = _policy_armor(root, 3, envelope["factors"], ["password.one"], policy)
    monkeypatch.setattr(routes, "_personal_member", lambda: SimpleNamespace(
        payload={**member.payload, "armored_private_key": armor}))
    let_in = routes.passkeys_let_in()
    assert let_in.access == frozenset() and let_in.entering == {signed_in.credential_id}
    assert routes.end_sessions_not_let_in() == {**NOTHING, "ended": 1, "unknown": 1, "before": 1}
    assert signed_in.alive() == {"password", "unsaid", "with the root", "from before"}


def test_a_sign_in_keeps_how_it_was_opened(signed_in):
    from tools.dashboard.dao import identity_sessions

    said = {credential: proof for _sid, credential, proof in identity_sessions.active_passkey_sessions(now=1)}
    assert said == {signed_in.credential_id: False, None: None}


def test_the_store_stays_readable_for_the_version_before(signed_in, tmp_path):
    """It refuses a store of a newer version: going back would lock everybody out."""
    import sqlite3

    assert sqlite3.connect(tmp_path / "sessions.db").execute("PRAGMA user_version").fetchone() == (2,)


def test_an_ending_that_fails_does_not_undo_the_change(signed_in, monkeypatch):
    from tools.dashboard.dao import identity_sessions

    def busy(*_a, **_k):
        raise identity_sessions.SessionStoreError("busy")
    monkeypatch.setattr(identity_sessions, "revoke_session", busy)
    answer = signed_in.env.post("/api/identity/factor-policy/commit", json=signed_in.remove)
    assert answer.status_code == 200 and answer.json()["generation"] == 3
    assert answer.json()["sessions_not_ended"] == 1


def test_removed_on_one_machine_ended_on_the_other(signed_in, tmp_path, monkeypatch):
    """Each machine has its own sessions; the identity row arrives by sync."""
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB
    from tools.graph.schemas.personal_identity import (
        PERSONAL_IDENTITY_REVISION,
        PERSONAL_IDENTITY_SET_ID,
    )

    def store(member):
        with settings_ops.identity_write_context():
            settings_ops.upsert_by_key(PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION,
                                       member.key, dict(member.payload), org=None)

    def at(machine):
        GraphDB.close_all_pooled()
        monkeypatch.setenv("AUTONOMY_ORGS_DIR", machine)

    here, there = os.environ["AUTONOMY_ORGS_DIR"], tmp_path / "other" / "orgs"
    there.mkdir(parents=True)
    before, end = signed_in.routes._personal_member(), signed_in.routes.end_sessions_not_let_in
    at(str(there))
    store(before)  # the other machine; the sessions of this test are its own
    assert end()["ended"] == 0
    at(here)
    with monkeypatch.context() as elsewhere:
        elsewhere.setattr(signed_in.routes, "end_sessions_not_let_in", lambda **_: dict(NOTHING))
        assert signed_in.env.post("/api/identity/factor-policy/commit", json=signed_in.remove).status_code == 200
    after = signed_in.routes._personal_member()
    at(str(there))
    assert end()["ended"] == 0 and "passkey" in signed_in.alive()
    store(after)  # the row arrives
    assert end()["ended"] == 1
    assert signed_in.alive() == {"password", "unsaid"}


def test_what_such_a_browser_holds_open_closes(signed_in, monkeypatch):
    import asyncio

    from tools.dashboard import terminal_stream

    sid = signed_in.routes._verified_session_payload(signed_in.tokens["passkey"])["sid"]
    assert signed_in.routes.session_ended(sid) is False and signed_in.routes.session_ended(None) is False
    signed_in.env.post("/api/identity/factor-policy/commit", json=signed_in.remove)
    assert signed_in.routes.session_ended(sid) is True

    async def read():
        master, slave = os.openpty()
        os.set_blocking(master, False)
        os.write(slave, b"something secret")
        att = SimpleNamespace(id="a", read_only=False, master_fd=master,
                              proc=SimpleNamespace(poll=lambda: None))
        try:
            return b"".join([event async for event in terminal_stream.events(
                att, ended=lambda: signed_in.routes.session_ended(sid))])
        finally:
            os.close(slave)
    closed = []
    monkeypatch.setattr(terminal_stream, "close", lambda att, wait: closed.append(att.id))
    out = asyncio.run(asyncio.wait_for(read(), 5))
    assert b"event: exit" in out and b"event: data" not in out and closed == ["a"]


def _demote(signed_in, monkeypatch, let_in):
    """The passkey is a device alone: no factor of the root, so the removal
    of its row is let through; *let_in* is what is known of the policy."""
    monkeypatch.setattr(identity_routes, "_personal_member", lambda: SimpleNamespace(
        payload={"armored_private_key": signed_in.remove["candidate_armor"]}))
    monkeypatch.setattr(signed_in.routes, "passkeys_let_in", let_in)


def _unreadable():
    raise ValueError("unreadable")


@pytest.mark.parametrize("let_in", [lambda: None, _unreadable])
def test_a_removed_device_ends_its_sessions_whatever_is_known_of_the_policy(signed_in, monkeypatch, let_in):
    _demote(signed_in, monkeypatch, let_in)
    answer = signed_in.env.delete(f"/api/identity/passkey/{signed_in.credential_id}")
    assert answer.status_code == 200 and answer.json()["signed_out"] is False
    assert signed_in.alive() == {"password", "unsaid"}


def test_the_browser_that_removes_its_own_device_ends_after_the_answer(signed_in, monkeypatch):
    _demote(signed_in, monkeypatch, lambda: None)
    signed_in.env.cookies.set(signed_in.routes.SESSION_COOKIE, signed_in.tokens["passkey"])
    answer = signed_in.env.delete(f"/api/identity/passkey/{signed_in.credential_id}")
    assert answer.status_code == 200 and answer.json()["signed_out"] is True
    assert signed_in.alive() == {"password", "unsaid"}


def test_how_a_session_was_opened_goes_with_the_session(signed_in):
    from tools.dashboard.dao import identity_sessions

    sid = signed_in.routes.verify_session_token(signed_in.tokens["passkey"])["sid"]
    signed_in.routes.mint_session_token("password")
    assert identity_sessions.opened_with_root_proof(sid) is False      # it still runs
    assert signed_in.routes.end_passkey_session(sid)
    signed_in.routes.mint_session_token("password")
    assert identity_sessions.opened_with_root_proof(sid) is None


@pytest.mark.parametrize("way", ["device", "policy"])
def test_removing_a_passkey_ends_the_gates_sessions_first(env, root, monkeypatch, way):
    """Both ways of Credentials. When the sessions can't be ended, nothing is
    removed, and it says so."""
    from tools.dashboard import identity_routes, passkey_gate

    if way == "policy":
        credential_id, body = _policy_with_enrolled_passkey(env, root)
        remove = lambda: env.post("/api/identity/factor-policy/commit", json=body)  # noqa: E731
    else:
        _store_identity(env, root)
        assert _enroll(env, root).status_code == 200
        credential_id = env.get("/api/identity/status").json()["passkeys"][0]["credential_id"]
        remove = lambda: env.delete(f"/api/identity/passkey/{credential_id}")  # noqa: E731
        monkeypatch.setattr(identity_routes, "_ENTERED_WITHIN_S", 0)       # not one that was just made
    seen = []

    def refuse():
        raise OSError("vault")

    monkeypatch.setattr(passkey_gate, "end_sessions", refuse)
    refused = remove()
    assert refused.status_code == 503 and "still on the list; try again" in refused.json()["error"]
    assert _enrolled(env) == [credential_id]
    monkeypatch.setattr(passkey_gate, "end_sessions", lambda: seen.append(
        [row.payload["credential_id"] for row in identity_routes._passkey_rows()]))
    assert remove().status_code == 200
    # Ended while it was still listed, and once more when it was off the list.
    assert seen == [[credential_id], []] and _enrolled(env) == []


# ── a passkey that was made and never entered in the policy ───────────────


@pytest.fixture
def made_and_not_entered(env, root, monkeypatch):
    """Its row is there; the step that names it in the signed policy broke off."""
    from tools.dashboard import passkey_gate

    ended = []
    monkeypatch.setattr(passkey_gate, "end_sessions", lambda: ended.append(True))
    monkeypatch.setattr(passkey_gate, "end_sessions_since", lambda: ended.append(True))
    monkeypatch.setattr(passkey_gate, "_rematerialize", lambda: None)
    entered, _body = _policy_with_enrolled_passkey(env, root)
    ended.clear()
    assert _enroll(env, root, cred_id=b"never-entered-000001", prf_input=PRF_INPUT, body_prf_input=PRF_INPUT).status_code == 200
    (left,) = set(_enrolled(env)) - {entered}
    return entered, left, ended


def test_a_passkey_that_was_not_entered_counts_for_nothing(env, made_and_not_entered):
    entered, left, _ended = made_and_not_entered
    status = env.get("/api/identity/status").json()
    assert {k["credential_id"]: k["lets_in"] for k in status["passkeys"]} == {entered: True, left: False}
    assert status["passkeys_for_host"] == 1
    # The device may make one again; "already enrolled" is said only of one that lets in.
    options = env.post("/api/identity/passkey/register-options", json={}).json()["options"]
    assert left not in {c["id"].rstrip("=") for c in options.get("excludeCredentials") or []}


def test_taking_it_back_throws_nobody_out_at_the_address(env, made_and_not_entered, monkeypatch):
    """The gate's sessions end all at once, so the person in the middle of the
    set-up would stand before a closed door."""
    entered, left, ended = made_and_not_entered
    assert env.delete(f"/api/identity/passkey/{left}").status_code == 200
    assert _enrolled(env) == [entered] and ended == []


def test_an_older_one_ends_them_as_any_other(env, made_and_not_entered, monkeypatch):
    _entered, left, ended = made_and_not_entered
    monkeypatch.setattr(identity_routes, "_ENTERED_WITHIN_S", 0)
    assert env.delete(f"/api/identity/passkey/{left}").status_code == 200
    assert ended
