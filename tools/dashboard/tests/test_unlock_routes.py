"""The human unlock gate (unlock_routes): sessions, ceremonies, enforcement.

The browser does the visible ceremony (unlock.js); these tests pin the
server half and the gate itself:

* session tokens are signed and tamper-evident: forged payloads, forged
  signatures, expiry, and cross-secret tokens are all rejected;
* fail-open-then-enforce: with NOTHING enrolled every human path is
  open (bootstrap can't lock itself out); the moment a personal
  identity or a passkey exists, page loads redirect to /unlock,
  fragments and websockets are refused — and the AGENT ``/api``
  surface stays open throughout;
* creating the identity mints the bootstrap session (the enrolling
  browser is never locked out mid-onboarding) and gates the passkey
  register endpoints (an open register path would let anyone enroll
  their own credential and walk in);
* passkey ASSERT ceremony discipline matches the register side:
  challenge single-use + TTL + bounded concurrent options, completion
  host-locked, unknown credentials refused, user-verification required,
  sign-count regressions refused and the stored count advances;
* password unlock supports two deliberately separate proofs: a root signature
  when the current policy is satisfied, or a factor-specific access signature
  when that password may enter the dashboard but may not release the root.
"""

from __future__ import annotations
from tools.network.idkit.root_factor_policy import mint_password_armor

import base64
import shutil
import subprocess
from pathlib import Path
import hashlib
import hmac as hmac_mod
import json
import struct

import cbor2
import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.responses import HTMLResponse, JSONResponse
from starlette.routing import Route, WebSocketRoute
from starlette.testclient import TestClient

from tools.dashboard import identity_routes, unlock_routes
from tools.dashboard.dao import identity_sessions
from tools.graph import settings_ops
from tools.network.idkit import KeyPair
from tools.network.idkit.canonical import canonical_json
from tools.network.idkit.root_factor_policy import (
    build_envelope,
    create_password_factor,
    emit_armored_envelope,
    factor_access_keypair,
    passkey_factor,
)
from tools.network.idkit.sealing import derive_encapsulation_keypair

ORG = "unlockorg"
PASSWORD = "week-glacier-thirty-nine"
HOST = "localhost:8080"
TSNET_HOST = "dash.tail1234.ts.net"


# ── app under test: pages + agent api + gate, like the real server ────


async def _page(request):
    return HTMLResponse("<html>dashboard</html>")


async def _fragment(request):
    return HTMLResponse("<div>fragment</div>")


async def _agent_api(request):
    return JSONResponse({"ok": True, "who": "agent"})


async def _unlock_page(request):
    return HTMLResponse("<html>unlock</html>")


async def _ws_echo(websocket):
    await websocket.accept()
    await websocket.send_text("hello")
    await websocket.close()


def _build_app():
    routes = [
        Route("/", _page),
        Route("/beads", _page),
        Route("/pages/beads", _fragment),
        Route("/unlock", _unlock_page),
        Route("/missions/{mission_id}", _page),
        Route("/mission-control", _page),
        Route("/design/{rev}", _page),
        Route("/present/{rev}", _page),
        Route("/presentations", _page),
        Route("/pages/presentations", _fragment),
        Route("/pages/design_studio", _fragment),
        Route("/api/graph/search", _agent_api),
        Route("/api/worktrees", _agent_api, methods=["GET", "POST"]),
        WebSocketRoute("/ws/terminal", _ws_echo),
        *identity_routes.ROUTES,
        *unlock_routes.ROUTES,
    ]
    return Starlette(routes=routes,
                     middleware=[Middleware(unlock_routes.HumanGateMiddleware)])


@pytest.fixture
def root():
    return KeyPair.generate()


@pytest.fixture
def env(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    # NO GRAPH_DB PIN, deliberately. A whole-store pin and an EXPLICIT org are
    # mutually exclusive by design (auto-23d9m): naming both raises
    # OrgResolutionConflict rather than silently discarding one.
    #
    # An earlier recipe here pinned at ORG's own file, reasoning that the pin
    # and explicit-org resolution then converge on one hermetic file. That
    # holds for the tests' own reads at org=ORG and misses the caller that
    # matters: the gate reads enrollment at explicit org='personal', a
    # DIFFERENT explicit org, precisely so it cannot be steered by a request's
    # X-Graph-Org or the ambient GRAPH_ORG. Pinned, that read raised, and
    # `human_auth_enrolled` swallowed it under "storage unreadable, therefore
    # enforce" — so every gated route 401'd before any enrollment existed.
    #
    # AUTONOMY_ORGS_DIR + GRAPH_ORG give the same isolation and COMPOSE with
    # org routing. The dashboard's own conftest already refuses to pin graph.
    monkeypatch.setenv("GRAPH_ORG", ORG)
    # No store is pre-created. Missing-store tests resolve the personal path
    # through the production resolver rather than assuming an organization
    # file; the distinction is the behavior those tests exist to preserve.
    monkeypatch.setenv("DASHBOARD_SESSION_SECRET_FILE",
                       str(tmp_path / "session.secret"))
    monkeypatch.setenv("DASHBOARD_IDENTITY_SESSION_DB",
                       str(tmp_path / "identity-sessions.db"))
    monkeypatch.delenv("DASHBOARD_MOCK", raising=False)
    monkeypatch.delenv("DASHBOARD_AUTH", raising=False)
    identity_routes._pending.clear()
    unlock_routes._assert_pending.clear()
    unlock_routes._pw_pending.clear()
    unlock_routes._secret_cache.update({"path": None, "value": None})
    unlock_routes._enforce_cache.update({"at": 0.0, "value": None})
    identity_sessions.reset_for_tests()
    with TestClient(_build_app(), base_url=f"https://{HOST}") as client:
        yield client
    identity_routes._pending.clear()
    unlock_routes._assert_pending.clear()
    unlock_routes._pw_pending.clear()
    unlock_routes._secret_cache.update({"path": None, "value": None})
    unlock_routes._enforce_cache.update({"at": 0.0, "value": None})
    identity_sessions.reset_for_tests()
    GraphDB.close_all_pooled()


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode("ascii").rstrip("=")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def _armor(root: KeyPair) -> str:
    return mint_password_armor(root, PASSWORD, iterations=10_000)


def _identity_armor(root: KeyPair, access_passkeys=()):
    """A v3 identity armor: one password root factor, plus one access-only
    passkey factor per credential id (recipient=None ⇒ dashboard access, not
    root-opening). access_passkeys are raw credential-id bytes."""
    from tools.network.idkit.root_factor_policy import factor_leaf
    pw_factor, pw_seed = create_password_factor(
        root.public_hex, "password.one", PASSWORD, iterations=10_000)
    pw_seed[:] = b"\x00" * len(pw_seed)
    factors = [pw_factor]
    access = ["password.one"]
    for i, cred in enumerate(access_passkeys):
        fid = f"pk.access.{i}"
        factors.append(passkey_factor(fid, _b64url(cred), None))
        access.append(fid)
    return emit_armored_envelope(build_envelope(
        root, generation=1, factors=factors, access=access,
        policy=factor_leaf("password.one")))


def _store_identity(client, root: KeyPair, name="Alex", access_passkeys=()):
    from tools.vault.personal_object import derive_delegate_audited_recipient
    r = client.post("/api/identity/personal",
                    json={"display_name": name,
                          "delegate_audited_public_key": derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))[1],
                          "armored_private_key": _identity_armor(root, access_passkeys)})
    assert r.status_code == 200, r.text
    return r


# ── authenticator emulation ───────────────────────────────────────────
#
# Same software authenticator as the register-side tests, but the P-256
# key is kept so the SAME credential can later sign assertions.


def _cose_p256(private_key: ec.EllipticCurvePrivateKey) -> bytes:
    nums = private_key.public_key().public_numbers()
    return cbor2.dumps({
        1: 2, 3: -7, -1: 1,
        -2: nums.x.to_bytes(32, "big"),
        -3: nums.y.to_bytes(32, "big"),
    })


def _make_attestation(private_key, challenge_b64url: str, *, rp_id: str,
                      origin: str, cred_id: bytes = b"test-credential-0001",
                      sign_count: int = 0) -> dict:
    cose_key = _cose_p256(private_key)
    auth_data = (
        hashlib.sha256(rp_id.encode()).digest()
        + bytes([0x45])                     # UP | UV | AT
        + struct.pack(">I", sign_count)
        + b"\x00" * 16
        + struct.pack(">H", len(cred_id))
        + cred_id
        + cose_key
    )
    client_data = json.dumps({
        "type": "webauthn.create", "challenge": challenge_b64url,
        "origin": origin, "crossOrigin": False,
    }).encode()
    attestation_object = cbor2.dumps({
        "fmt": "none", "attStmt": {}, "authData": auth_data,
    })
    return {
        "id": _b64url(cred_id), "rawId": _b64url(cred_id),
        "type": "public-key", "authenticatorAttachment": "platform",
        "clientExtensionResults": {},
        "response": {
            "clientDataJSON": _b64url(client_data),
            "attestationObject": _b64url(attestation_object),
            "transports": ["internal"],
        },
    }


def _make_assertion(private_key, challenge_b64url: str, *, rp_id: str,
                    origin: str, cred_id: bytes = b"test-credential-0001",
                    flags: int = 0x05,        # UP | UV
                    sign_count: int = 1,
                    cred_type: str = "webauthn.get") -> dict:
    auth_data = (
        hashlib.sha256(rp_id.encode()).digest()
        + bytes([flags])
        + struct.pack(">I", sign_count)
    )
    client_data = json.dumps({
        "type": cred_type, "challenge": challenge_b64url,
        "origin": origin, "crossOrigin": False,
    }).encode()
    signature = private_key.sign(
        auth_data + hashlib.sha256(client_data).digest(),
        ec.ECDSA(hashes.SHA256()))
    return {
        "id": _b64url(cred_id), "rawId": _b64url(cred_id),
        "type": "public-key", "authenticatorAttachment": "platform",
        "clientExtensionResults": {},
        "response": {
            "clientDataJSON": _b64url(client_data),
            "authenticatorData": _b64url(auth_data),
            "signature": _b64url(signature),
        },
    }


def _statement_for(root, credential, opts):
    """The root-signed enrollment statement the register route requires — the
    test-side mirror of what the browser mints. The tests hold the identity's
    root, so this verifies for real."""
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
    ).to_dict()


def _enroll_passkey(client, root, *, host=HOST, cred_id=b"test-credential-0001",
                    sign_count: int = 0):
    """Register a credential; returns its P-256 key for later assertions."""
    private_key = ec.generate_private_key(ec.SECP256R1())
    opts = client.post("/api/identity/passkey/register-options", json={},
                       headers={"host": host})
    assert opts.status_code == 200, opts.text
    body = opts.json()
    credential = _make_attestation(
        private_key, body["options"]["challenge"], rp_id=body["rp_id"],
        origin=body["origin"], cred_id=cred_id, sign_count=sign_count)
    r = client.post("/api/identity/passkey/register",
                    json={"credential": credential,
                          "statement": _statement_for(root, credential, body)},
                    headers={"host": host})
    assert r.status_code == 200, r.text
    return private_key


def _assert_options(client, *, host=HOST):
    r = client.post("/api/identity/unlock/passkey/options", json={},
                    headers={"host": host})
    assert r.status_code == 200, r.text
    return r.json()


def _unlock_with_passkey(client, private_key, *, host=HOST,
                         cred_id=b"test-credential-0001", sign_count=1):
    minted = _assert_options(client, host=host)
    assertion = _make_assertion(
        private_key, minted["options"]["challenge"], rp_id=minted["rp_id"],
        origin=minted["origin"], cred_id=cred_id, sign_count=sign_count)
    return client.post("/api/identity/unlock/passkey",
                       json={"credential": assertion}, headers={"host": host})


def _pw_sign(root: KeyPair, challenge: str, origin: str) -> str:
    message = unlock_routes.UNLOCK_SIGNING_DOMAIN + canonical_json(
        {"v": 1, "challenge": challenge, "origin": origin})
    return root.sign_hex(message)


def _unlock_with_password(client, root: KeyPair, *, host=HOST):
    minted = client.post("/api/identity/unlock/password/options", json={},
                         headers={"host": host})
    assert minted.status_code == 200, minted.text
    body = minted.json()
    return client.post("/api/identity/unlock/password",
                       json={"challenge": body["challenge"],
                             "signature": _pw_sign(root, body["challenge"],
                                                   body["origin"])},
                       headers={"host": host})


# ── session tokens: signed, tamper-evident ────────────────────────────


def test_session_token_roundtrip(env):
    token = unlock_routes.mint_session_token("passkey")
    payload = unlock_routes.verify_session_token(token)
    assert payload is not None
    assert payload["method"] == "passkey"
    assert payload["exp"] > payload["iat"]


def test_session_token_rejects_tampered_payload(env):
    token = unlock_routes.mint_session_token("passkey")
    body, sig = token.split(".")
    payload = json.loads(_b64url_decode(body))
    payload["exp"] += 10_000_000
    forged = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    assert unlock_routes.verify_session_token(f"{forged}.{sig}") is None


def test_session_token_rejects_tampered_signature(env):
    token = unlock_routes.mint_session_token("passkey")
    body, sig = token.split(".")
    bad = _b64url(bytes(32))
    assert unlock_routes.verify_session_token(f"{body}.{bad}") is None
    assert unlock_routes.verify_session_token(body) is None
    assert unlock_routes.verify_session_token("") is None
    assert unlock_routes.verify_session_token("a.b.c") is None
    assert unlock_routes.verify_session_token("!!!.???") is None


def test_session_token_rejects_expired(env):
    secret = unlock_routes._session_secret()
    payload = {"v": 1, "sid": "x", "method": "passkey",
               "iat": 1000, "exp": 2000}   # long past
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64url(hmac_mod.new(secret, body.encode(), hashlib.sha256).digest())
    identity_sessions.create_session(
        sid="x", method="passkey", created_at=1000, expires_at=2000,
        last_activity=1000,
    )
    assert unlock_routes.verify_session_token(f"{body}.{sig}") is None


def test_signed_cookie_without_server_row_is_rejected(env):
    secret = unlock_routes._session_secret()
    now = int(unlock_routes._now())
    payload = {"v": 1, "sid": "legacy-stateless", "method": "passkey",
               "iat": now, "exp": now + 3600}
    body = _b64url(json.dumps(payload, separators=(",", ":")).encode())
    sig = _b64url(hmac_mod.new(secret, body.encode(), hashlib.sha256).digest())
    assert unlock_routes._verified_session_payload(f"{body}.{sig}") == payload
    assert unlock_routes.verify_session_token(f"{body}.{sig}") is None


def test_session_token_rejects_foreign_secret(env):
    token = unlock_routes.mint_session_token("passkey")
    # Rotate to a different secret: previously minted tokens die with it.
    unlock_routes._secret_cache.update(
        {"path": None, "value": None})
    unlock_routes._secret_path().unlink()
    assert unlock_routes.verify_session_token(token) is None


# ── fail-open-then-enforce ────────────────────────────────────────────


def test_everything_open_before_enrollment(env):
    assert env.get("/beads").status_code == 200
    assert env.get("/pages/beads").status_code == 200
    assert env.get("/api/graph/search").status_code == 200
    r = env.post("/api/identity/passkey/register-options", json={})
    assert r.status_code == 409          # needs an identity — NOT the gate
    with env.websocket_connect("/ws/terminal") as ws:
        assert ws.receive_text() == "hello"


def test_broken_session_store_does_not_brick_unenrolled_bootstrap(
        env, monkeypatch):
    def should_not_run(**_kwargs):
        raise AssertionError("session store must not decide enrollment")

    monkeypatch.setattr(identity_sessions, "check_active", should_not_run)
    assert env.get("/beads").status_code == 200


def test_identity_enrollment_turns_the_gate_on(env, root):
    _store_identity(env, root)
    env.cookies.clear()                  # a browser without the session
    r = env.get("/beads", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("/unlock?next=%2Fbeads")
    assert env.get("/pages/beads").status_code == 401
    # the Unlock page itself and its data endpoints stay reachable
    assert env.get("/unlock").status_code == 200
    assert env.get("/api/identity/status").status_code == 200
    assert env.get("/api/identity/personal").status_code == 200


def test_agent_api_stays_open_under_enforcement(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    # The container/agent surface (graph CLI, dispatcher) is untouched:
    # no cookie, no redirect, plain 200s.
    assert env.get("/api/graph/search").status_code == 200
    assert env.post("/api/worktrees").status_code == 200


def test_mission_site_route_stays_open_under_enforcement(env, root):
    """/missions/<id> — operator-ratified parity with Present's high-entropy
    deck links: the id itself is the access control until P2's identity
    shim, so this route bypasses the gate like the agent /api/ surface."""
    _store_identity(env, root)
    env.cookies.clear()
    assert env.get("/missions/33d6c481-4726-4777-a298-4b2f20398e61").status_code == 200


def test_mission_control_management_page_stays_gated(env, root):
    """The /missions/ exemption must not leak into /mission-control (no
    trailing slash, hyphenated) — that's the plugin's own authenticated
    management page, not a mission-site link."""
    _store_identity(env, root)
    env.cookies.clear()
    r = env.get("/mission-control", follow_redirects=False)
    assert r.status_code == 302
    assert r.headers["location"].startswith("/unlock?next=%2Fmission-control")


def test_websocket_refused_under_enforcement(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    with pytest.raises(Exception):
        with env.websocket_connect("/ws/terminal"):
            pass


# ── DASHBOARD_AUTH kill-switch (env-only recovery hatch) ──────────────


def test_kill_switch_disables_enforcement(env, root, monkeypatch):
    _store_identity(env, root)
    env.cookies.clear()
    assert env.get("/beads", follow_redirects=False).status_code == 302
    for value in ("off", "OFF", " Off ", "0", "false", "False", "no", "NO"):
        monkeypatch.setenv("DASHBOARD_AUTH", value)
        assert env.get("/beads").status_code == 200, value
        assert env.get("/pages/beads").status_code == 200, value
    with env.websocket_connect("/ws/terminal") as ws:
        assert ws.receive_text() == "hello"
    # the gated register endpoints open too — recovery mode is total
    assert env.post("/api/identity/passkey/register-options",
                    json={}).status_code == 200


def test_kill_switch_fails_safe_on_any_other_value(env, root, monkeypatch):
    _store_identity(env, root)
    env.cookies.clear()
    for value in ("", "on", "1", "true", "yes", "enforce", "of", "OFF!",
                  "disable", "none", "null"):
        monkeypatch.setenv("DASHBOARD_AUTH", value)
        r = env.get("/beads", follow_redirects=False)
        assert r.status_code == 302, f"DASHBOARD_AUTH={value!r} must enforce"
    monkeypatch.delenv("DASHBOARD_AUTH")
    assert env.get("/beads", follow_redirects=False).status_code == 302


def test_kill_switch_is_never_request_controllable(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    attempts = [
        {"headers": {"X-Dashboard-Auth": "off"}},
        {"headers": {"DASHBOARD_AUTH": "off"}},
        {"headers": {"Cookie": "DASHBOARD_AUTH=off"}},
        {"params": {"DASHBOARD_AUTH": "off"}},
        {"params": {"dashboard_auth": "off"}},
    ]
    for kw in attempts:
        r = env.get("/beads", follow_redirects=False, **kw)
        assert r.status_code == 302, kw
    r = env.post("/api/identity/passkey/register-options", json={},
                 headers={"X-Dashboard-Auth": "off"})
    assert r.status_code == 401


def test_kill_switch_reenables_the_moment_env_changes(env, root, monkeypatch):
    _store_identity(env, root)
    env.cookies.clear()
    monkeypatch.setenv("DASHBOARD_AUTH", "off")
    assert env.get("/beads").status_code == 200
    monkeypatch.setenv("DASHBOARD_AUTH", "back-on")
    assert env.get("/beads", follow_redirects=False).status_code == 302


def test_kill_switch_beats_wedged_enrollment_read(env, root, monkeypatch):
    """The hatch must work even when the settings-DB read is broken —
    that is exactly the failure it exists to recover from, so it is
    checked BEFORE the enrollment lookup."""
    _store_identity(env, root)
    env.cookies.clear()

    def boom(_org):
        raise RuntimeError("settings DB wedged")

    monkeypatch.setattr(unlock_routes, "_personal_member", boom)
    monkeypatch.setattr(unlock_routes, "_passkey_rows", boom)
    unlock_routes._enforce_cache.update({"at": 0.0, "value": True})
    assert env.get("/beads", follow_redirects=False).status_code == 302
    monkeypatch.setenv("DASHBOARD_AUTH", "off")
    assert env.get("/beads").status_code == 200


class TestGateFailsClosedOnReadError:
    def test_enrolled_cold_cache_fails_closed(self, env, root, monkeypatch):
        _store_identity(env, root)
        unlock_routes._enforce_cache.update({"at": 0.0, "value": None})

        def unavailable():
            raise RuntimeError("settings DB unavailable")

        monkeypatch.setattr(unlock_routes, "_personal_member", unavailable)

        assert unlock_routes.human_auth_enrolled() is True
        # A failure is not cached, so recovery is observed on the next call.
        assert unlock_routes._enforce_cache == {"at": 0.0, "value": None}

    def test_fresh_missing_store_reads_empty_and_stays_open(
            self, env):
        from tools.graph.db import resolve_caller_db_path

        personal_db = resolve_caller_db_path(None)
        assert not personal_db.exists()

        assert unlock_routes.human_auth_enrolled() is False
        assert personal_db.exists()

    def test_dashboard_auth_off_bypasses_unreadable_store(
            self, env, monkeypatch):
        reads = 0

        def unavailable():
            nonlocal reads
            reads += 1
            raise RuntimeError("settings DB unavailable")

        monkeypatch.setattr(unlock_routes, "_personal_member", unavailable)
        unlock_routes._enforce_cache.update({"at": 0.0, "value": None})
        monkeypatch.setenv("DASHBOARD_AUTH", "off")

        assert env.get("/beads").status_code == 200
        assert reads == 0

    def test_short_write_lock_recovers_without_gate_flip(
            self, env, root, monkeypatch):
        import sqlite3
        import threading
        from tools.graph import db as graph_db
        from tools.graph.db import resolve_caller_db_path

        _store_identity(env, root)
        personal_db = resolve_caller_db_path(None)
        with sqlite3.connect(personal_db) as conn:
            conn.execute("PRAGMA user_version = 0")

        holder = sqlite3.connect(personal_db, check_same_thread=False)
        holder.execute("BEGIN IMMEDIATE")
        release = threading.Timer(0.15, holder.rollback)
        release.start()
        monkeypatch.setattr(
            graph_db, "_SQLITE_CONNECT_TIMEOUT_S", 0.01
        )
        unlock_routes._enforce_cache.update({"at": 0.0, "value": None})

        try:
            assert unlock_routes.human_auth_enrolled() is True
            # A cached value proves the read recovered rather than taking
            # the uncached fail-closed branch.
            assert unlock_routes._enforce_cache["value"] is True
        finally:
            release.join(timeout=1)
            if holder.in_transaction:
                holder.rollback()
            holder.close()

    def test_long_write_lock_does_not_block_the_enrollment_read(
            self, env, root, monkeypatch):
        """A writer holding the personal store's lock indefinitely cannot
        make enrollment unverifiable: Settings reads open the store read-only
        (9ebfdef0, c3da9560), take no write lock and run no migration, so the
        gate reads the real value instead of failing closed. Even a store
        still stamped for migration (user_version 0) reads."""
        import sqlite3
        from tools.graph import db as graph_db
        from tools.graph.db import resolve_caller_db_path

        _store_identity(env, root)
        personal_db = resolve_caller_db_path(None)
        with sqlite3.connect(personal_db) as conn:
            conn.execute("PRAGMA user_version = 0")

        holder = sqlite3.connect(personal_db)
        holder.execute("BEGIN IMMEDIATE")
        monkeypatch.setattr(graph_db, "_SQLITE_CONNECT_TIMEOUT_S", 0.0)
        monkeypatch.setattr(
            graph_db, "_RW_OPEN_BACKOFF_S", (0.001, 0.001, 0.001)
        )
        monkeypatch.setattr(
            unlock_routes, "_ENROLLMENT_READ_RETRY_S", 0.001
        )
        unlock_routes._enforce_cache.update({"at": 0.0, "value": None})

        try:
            assert unlock_routes.human_auth_enrolled() is True
            # Cached: the read succeeded under the lock rather than taking
            # the uncached fail-closed branch.
            assert unlock_routes._enforce_cache["value"] is True
        finally:
            holder.rollback()
            holder.close()

    @pytest.mark.parametrize("cached", [False, True])
    def test_warm_cache_is_returned_without_read(
            self, env, monkeypatch, cached):
        now = 10_000.0
        unlock_routes._enforce_cache.update({"at": now, "value": cached})
        monkeypatch.setattr(unlock_routes, "_now", lambda: now + 1.0)

        def unavailable():
            raise AssertionError("warm cache must avoid enrollment read")

        monkeypatch.setattr(unlock_routes, "_personal_member", unavailable)

        assert unlock_routes.human_auth_enrolled() is cached


def test_server_startup_warm_open_prepares_first_gate_read(
        env, monkeypatch):
    import sqlite3
    from tools.dashboard import server
    from tools.graph import db as graph_db
    from tools.graph.db import GraphDB, resolve_caller_db_path

    personal_db = resolve_caller_db_path(None)
    assert not personal_db.exists()

    server._warm_personal_settings_store()

    with sqlite3.connect(personal_db) as conn:
        assert conn.execute(
            "PRAGMA user_version"
        ).fetchone()[0] == graph_db._SCHEMA_USER_VERSION

    def unexpected_schema_init(_self):
        raise AssertionError("first gate read must use the warmed schema")

    monkeypatch.setattr(GraphDB, "_migrate_settings", unexpected_schema_init)
    unlock_routes._enforce_cache.update({"at": 0.0, "value": None})
    assert unlock_routes.human_auth_enrolled() is False


def test_store_failure_is_closed_when_enrolled_but_kill_switch_escapes(
        env, root, monkeypatch):
    _store_identity(env, root)

    def unavailable(**_kwargs):
        raise identity_sessions.SessionStoreError("disk unavailable")

    monkeypatch.setattr(identity_sessions, "check_active", unavailable)
    assert env.get("/beads", follow_redirects=False).status_code == 302
    monkeypatch.setenv("DASHBOARD_AUTH", "off")
    assert env.get("/beads").status_code == 200


def test_status_surfaces_gate_disabled(env, root, monkeypatch):
    _store_identity(env, root)
    assert env.get("/api/identity/status").json()["gate_disabled"] is False
    monkeypatch.setenv("DASHBOARD_AUTH", "off")
    assert env.get("/api/identity/status").json()["gate_disabled"] is True
    monkeypatch.setenv("DASHBOARD_AUTH", "on")
    assert env.get("/api/identity/status").json()["gate_disabled"] is False


def test_session_surfaces_gate_disabled_and_zeroes_enforced(env, root,
                                                            monkeypatch):
    """The chrome's forced-open marker: while the switch is on,
    'enforced' reports what the gate actually does (nothing), not what
    enrollment alone would imply."""
    _store_identity(env, root)
    r = env.get("/api/identity/session").json()
    assert r["enforced"] is True
    assert r["gate_disabled"] is False
    monkeypatch.setenv("DASHBOARD_AUTH", "off")
    r = env.get("/api/identity/session").json()
    assert r["enforced"] is False
    assert r["gate_disabled"] is True
    monkeypatch.setenv("DASHBOARD_AUTH", "definitely-not-off")
    r = env.get("/api/identity/session").json()
    assert r["enforced"] is True
    assert r["gate_disabled"] is False


def test_bootstrap_session_minted_on_identity_creation(env, root):
    r = _store_identity(env, root)
    assert unlock_routes.SESSION_COOKIE in r.cookies
    # The enrolling browser keeps working through the now-closed gate…
    assert env.get("/beads").status_code == 200
    assert env.get("/pages/beads").status_code == 200
    # …including the passkey enrollment step it is about to run.
    assert env.post("/api/identity/passkey/register-options",
                    json={}).status_code == 200


def test_identity_creation_survives_unwritable_session_secret(env, root, monkeypatch):
    """If the session-secret store can't be written, POST /api/identity/
    personal must still succeed (identity is already persisted) — a 500
    here would strand the operator with a 409-on-retry behind a gate they
    can't pass. The bootstrap cookie is best-effort."""
    def boom(_method):
        raise OSError("read-only filesystem")

    real_mint = unlock_routes.mint_session_token
    monkeypatch.setattr(unlock_routes, "mint_session_token", boom)
    r = _store_identity(env, root)
    assert r.status_code == 200
    assert unlock_routes.SESSION_COOKIE not in r.cookies   # no cookie, but no crash
    # The gate is on; the password floor still lets the operator in.
    # Restore only mint (not env — env/test share pytest's monkeypatch).
    monkeypatch.setattr(unlock_routes, "mint_session_token", real_mint)
    env.cookies.clear()
    assert _unlock_with_password(env, root).status_code == 200


def test_session_secret_survives_concurrent_creation(env, tmp_path, monkeypatch):
    """Two workers racing to create the secret must converge on one value
    (O_EXCL winner), not cache divergent per-worker secrets."""
    identity_db = tmp_path / "realm" / "identity.db"
    monkeypatch.setenv("DASHBOARD_IDENTITY_SESSION_DB", str(identity_db))
    monkeypatch.setenv(
        "DASHBOARD_SESSION_SECRET_FILE",
        str(tmp_path / "ignored-independent-secret"),
    )
    unlock_routes._secret_cache.update({"path": None, "value": None})
    first = unlock_routes._session_secret()
    assert unlock_routes._secret_path() == identity_db.with_name(
        "dashboard-session.secret"
    )
    assert not (tmp_path / "ignored-independent-secret").exists()
    # Simulate a second worker with a cold cache reading the same file.
    unlock_routes._secret_cache.update({"path": None, "value": None})
    second = unlock_routes._session_secret()
    assert first == second


def test_gate_401_carries_unlock_header(env, root):
    """The fragment/API 401 must carry X-Autonomy-Unlock so the SPA guard
    can turn it into a navigation to /unlock instead of injecting the body."""
    _store_identity(env, root)
    env.cookies.clear()
    r = env.get("/pages/beads")
    assert r.status_code == 401
    assert r.headers.get("x-autonomy-unlock") == "/unlock"


def test_register_endpoints_gated_once_enforced(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    # An attacker on the network can no longer enroll their own passkey.
    r = env.post("/api/identity/passkey/register-options", json={})
    assert r.status_code == 401
    r = env.post("/api/identity/passkey/register", json={"credential": {}})
    assert r.status_code == 401


def test_redirect_preserves_query(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    r = env.get("/beads?tab=ready&x=1", follow_redirects=False)
    assert r.status_code == 302
    assert "next=%2Fbeads%3Ftab%3Dready%26x%3D1" in r.headers["location"]


def test_sanitize_next():
    ok = unlock_routes.sanitize_next
    assert ok("/beads?tab=1") == "/beads?tab=1"
    assert ok(None) == "/"
    assert ok("") == "/"
    assert ok("https://evil.example") == "/"
    assert ok("//evil.example") == "/"
    assert ok("/\\evil") == "/"
    assert ok("javascript:alert(1)") == "/"


def test_gate_ignores_attacker_caller_org(env, root, monkeypatch):
    """The gate resolves enrollment through explicit personal scope,
    never the request's X-Graph-Org. If it honoured the header, an
    attacker could name an un-enrolled org and fail the lock open (and
    poison the shared cache to False for everyone). The helper takes no org
    argument, so even a bound caller context cannot redirect the lookup."""
    from tools.graph import ops
    _store_identity(env, root)
    unlock_routes.bust_enforce_cache()

    seen = {}
    real = unlock_routes._personal_member

    def spy():
        seen["ctx"] = ops._caller_org_var.get()
        return real()

    monkeypatch.setattr(unlock_routes, "_personal_member", spy)
    # Simulate request middleware having bound an attacker-chosen org.
    token = ops.set_caller_org("attacker-bogus-org")
    try:
        result = unlock_routes.human_auth_enrolled()
    finally:
        ops.reset_caller_org(token)
    assert result is True                # still sees the real enrollment
    assert seen["ctx"] == "attacker-bogus-org"  # context cannot affect helper


def test_gate_enforces_despite_bogus_org_header(env, root):
    """End-to-end: a gated request carrying a bogus X-Graph-Org is still
    redirected, and does not open the gate for a following normal request
    (no cache poisoning)."""
    _store_identity(env, root)
    env.cookies.clear()
    r = env.get("/beads", headers={"X-Graph-Org": "nothing-here"},
                follow_redirects=False)
    assert r.status_code == 302
    # The next plain request is still gated (cache wasn't flipped open).
    assert env.get("/beads", follow_redirects=False).status_code == 302


# ── generic-settings write guard (Codex bypass regressions) ───────────
#
# The unlock gate leaves the /api surface open for agents, but the passkey
# and personal-identity Settings sets ARE dashboard credentials — writing
# them through the generic settings API (add/upsert/override/exclude/
# promote/deprecate/delete/migrate) would defeat the gate. settings_ops
# refuses those set IDs unless the caller carries the identity-route
# capability. These tests drive the ops layer directly (the same functions
# POST /api/graph/setting and friends call).

from tools.graph import settings_ops as _sops
from tools.graph.schemas.personal_identity import (
    PASSKEY_SET_ID as _PASSKEY_SET,
    PERSONAL_IDENTITY_SET_ID as _PERSONAL_SET,
)
from tools.graph.schemas.registry import SchemaValidationError


def _valid_passkey_payload(cred_id="attacker-injected-cred1", *, root=None):
    payload = {
        "credential_id": cred_id,
        "public_key": _b64url(b"\x01" * 64),
        "sign_count": 0,
        "rp_id": "localhost",
        "origin": f"https://{HOST}",
        "label": "attacker device",
        "transports": ["internal"],
        "created_at": "2026-07-19T00:00:00Z",
    }
    # PasskeyCredentialV1 now requires a root-signed enrollment statement. The
    # protection guard fires BEFORE schema validation, so the no-context
    # injection tests need no statement; only a row created inside an
    # authorised write context reaches the schema and must carry one.
    if root is not None:
        from tools.network.idkit import enrollment
        payload["statement"] = enrollment.mint(
            root=root, credential_id=cred_id,
            credential_public_key=(b"\x02" * 64).hex(),
            rp_id="localhost", origin=f"https://{HOST}", nonce="0" * 64,
            created_hlc=(0, 0), initial_sign_count=0,
        ).to_dict()
    return payload


def test_passkey_injection_via_generic_settings_is_refused(env, root):
    """Codex bypass #1: a no-session caller POSTs a valid passkey row via
    the generic settings create path, then unlocks with their own key.
    The write must be refused at the data layer."""
    _store_identity(env, root)
    with pytest.raises(_sops.ProtectedSettingError):
        _sops.add_setting(_PASSKEY_SET, 1, "attacker-injected-cred1",
                          _valid_passkey_payload(), org=ORG)
    # upsert path too (what an attacker might reach for next).
    with pytest.raises(_sops.ProtectedSettingError):
        _sops.upsert_by_key(_PASSKEY_SET, 1, "attacker-injected-cred1",
                            _valid_passkey_payload(), org=ORG)
    assert _sops.read_set(_PASSKEY_SET, org=ORG).members == []


def test_identity_shadow_via_generic_settings_is_refused(env, root):
    """Codex bypass #2: a no-session caller writes a personal-identity row
    with a low-sorting key to SHADOW the operator's 'default', then
    password-unlocks against their own root. The write must be refused,
    and even if one existed the canonical-label pin must ignore it."""
    _store_identity(env, root)
    attacker = KeyPair.generate()
    shadow_payload = {
        "armored_private_key": _armor(attacker),
        "root_pub": attacker.public_hex,
        "display_name": "attacker",
        "created_at": "2026-07-19T00:00:00Z",
    }
    with pytest.raises(_sops.ProtectedSettingError):
        _sops.add_setting(_PERSONAL_SET, 1, "000-attacker-shadows-default",
                          shadow_payload, org=ORG)
    # The operator's identity is still the one that verifies.
    env.cookies.clear()
    assert _unlock_with_password(env, root).status_code == 200
    env.cookies.clear()
    assert _unlock_with_password(env, attacker).status_code == 403


def test_canonical_label_pin_defeats_a_shadow_row(env, root, monkeypatch):
    """Defense-in-depth: even if a shadow row is present, _personal_member
    pins to 'default' so the operator's root — not the low-key attacker row —
    verifies. The schema is a singleton keyed 'default' (eb186d0c), so even a
    write WITH the capability is refused; the shadow is planted in the store
    directly, as a bug below the Settings layer would leave it."""
    import json
    import sqlite3
    import uuid
    from tools.graph.db import GraphDB, resolve_caller_db_path

    _store_identity(env, root)                     # writes key 'default'
    attacker = KeyPair.generate()
    shadow = {
        "armored_private_key": _armor(attacker),
        "root_pub": attacker.public_hex,
        "display_name": "attacker",
        "created_at": "2026-07-19T00:00:00Z",
    }
    with _sops.identity_write_context():
        with pytest.raises(SchemaValidationError):
            _sops.add_setting(_PERSONAL_SET, 1, "000-shadow", shadow, org=None)
    GraphDB.close_all_pooled()
    with sqlite3.connect(resolve_caller_db_path(None)) as conn:
        conn.row_factory = sqlite3.Row
        row = dict(conn.execute(
            "SELECT * FROM settings WHERE set_id = ? AND key = 'default'",
            (_PERSONAL_SET,),
        ).fetchone())
        row.update(id=str(uuid.uuid4()), key="000-shadow",
                   payload=json.dumps(shadow))
        conn.execute(
            f"INSERT INTO settings ({', '.join(row)}) "
            f"VALUES ({', '.join('?' for _ in row)})",
            tuple(row.values()),
        )
    assert {m.key for m in _sops.read_owned_set(_PERSONAL_SET, org=None).members} \
        >= {"default", "000-shadow"}
    member = identity_routes._personal_member()
    assert member.key == "default"
    assert member.payload["root_pub"] == root.public_hex
    env.cookies.clear()
    assert _unlock_with_password(env, attacker).status_code == 403
    env.cookies.clear()
    assert _unlock_with_password(env, root).status_code == 200


def test_every_mutation_path_refuses_protected_identity_sets(env, root):
    """add / upsert / override / exclude / promote / deprecate / delete /
    remove-by-prefix / migrate must ALL refuse the protected sets without
    the capability. Create the target rows WITH the capability first, so
    the id-based paths have something to aim at."""
    _store_identity(env, root)
    # The identity sets are personal-scoped (org=None); an organization
    # argument is refused, so every path is addressed at personal scope.
    with _sops.identity_write_context():
        pk_id = _sops.add_setting(_PASSKEY_SET, 1, "victim-cred",
                                 _valid_passkey_payload("victim-cred", root=root),
                                 org=None)
        personal = identity_routes._personal_member()
    # Resolve the personal row's setting id for the id-based paths.
    personal_rows = _sops.read_set(_PERSONAL_SET, org=None).members
    personal_id = next(m.id for m in personal_rows if m.key == "default")

    # set_id-addressed paths
    for call in (
        lambda: _sops.add_setting(_PASSKEY_SET, 1, "x",
                                  _valid_passkey_payload("x"), org=None),
        lambda: _sops.upsert_by_key(_PERSONAL_SET, 1, "default", {}, org=None),
        lambda: _sops.remove_settings_by_key_prefix(_PASSKEY_SET, prefix="",
                                                    org=None),
        lambda: _sops.migrate_setting_revisions(_PASSKEY_SET, 1, org=None),
    ):
        with pytest.raises(_sops.ProtectedSettingError):
            call()

    # id-addressed paths (resolve the target's set_id, then refuse)
    for call in (
        lambda: _sops.override_setting(pk_id, {"sign_count": 999}, org=None),
        lambda: _sops.exclude_setting(personal_id, org=None),
        lambda: _sops.promote_setting(pk_id, "published", org=None),
        lambda: _sops.deprecate_setting(personal_id, org=None),
        lambda: _sops.remove_setting(personal_id, org=None),
    ):
        with pytest.raises(_sops.ProtectedSettingError):
            call()

    # Nothing was mutated: the victim rows survive, the operator still unlocks.
    assert len(_sops.read_set(_PASSKEY_SET, org=None).members) == 1
    env.cookies.clear()
    assert _unlock_with_password(env, root).status_code == 200


def test_delete_of_enrollment_cannot_disable_the_gate(env, root):
    """The nastiest variant: DELETE the operator's identity to make the
    gate read 'nothing enrolled' → fail-open. Must be refused."""
    _store_identity(env, root)
    unlock_routes.bust_enforce_cache()
    assert unlock_routes.human_auth_enrolled() is True
    # The identity sets are personal-scoped (org=None); they refuse an
    # organization argument, which is exactly where the operator's row lives.
    personal_id = next(m.id for m in _sops.read_set(_PERSONAL_SET, org=None).members
                       if m.key == "default")
    with pytest.raises(_sops.ProtectedSettingError):
        _sops.remove_setting(personal_id, org=None)
    unlock_routes.bust_enforce_cache()
    assert unlock_routes.human_auth_enrolled() is True     # gate still on


def test_non_identity_sets_are_unaffected_by_the_guard(env):
    """The guard is scoped to the identity sets — ordinary settings writes
    through the generic path keep working."""
    from tools.graph import schemas
    # A throwaway schema-less write would fail validation; use an existing
    # benign set if present, else assert the guard only trips on our sets.
    assert "some.other.set" not in _sops.PROTECTED_IDENTITY_SET_IDS
    # Directly: the guard helper is a no-op for non-protected ids.
    _sops._guard_protected_set("some.other.set")           # must not raise


def test_mock_mode_never_enforces(env, root, monkeypatch):
    _store_identity(env, root)
    env.cookies.clear()
    monkeypatch.setenv("DASHBOARD_MOCK", "1")
    unlock_routes.bust_enforce_cache()
    assert env.get("/beads").status_code == 200


# ── passkey unlock (assert ceremony) ──────────────────────────────────


def test_passkey_unlock_happy_path(env, root):
    _store_identity(env, root, access_passkeys=[b"test-credential-0001"])
    key = _enroll_passkey(env, root)
    env.cookies.clear()
    r = _unlock_with_passkey(env, key)
    assert r.status_code == 200, r.text
    assert r.json()["method"] == "passkey"
    assert unlock_routes.SESSION_COOKIE in r.cookies
    token = r.cookies.get(unlock_routes.SESSION_COOKIE)
    payload = unlock_routes._verified_session_payload(token)
    row = identity_sessions.get_session(payload["sid"], now=unlock_routes._now())
    assert row["credential_id"] == _b64url(b"test-credential-0001")
    assert env.get("/beads").status_code == 200        # gate passes now


def test_assert_options_carry_only_this_hosts_credentials(env, root):
    _store_identity(env, root)
    _enroll_passkey(env, root, cred_id=b"local-cred-000000001")
    _enroll_passkey(env, root, host=TSNET_HOST, cred_id=b"tsnet-cred-000000001")
    minted = _assert_options(env)
    ids = {c["id"] for c in minted["options"]["allowCredentials"]}
    assert ids == {_b64url(b"local-cred-000000001")}


def test_assert_options_without_passkey_point_at_password(env, root):
    _store_identity(env, root)
    r = env.post("/api/identity/unlock/passkey/options", json={},
                 headers={"host": HOST})
    assert r.status_code == 409
    assert r.json()["fallback"] == "password"


def test_assert_rejects_unknown_challenge(env, root):
    _store_identity(env, root)
    key = _enroll_passkey(env, root)
    env.cookies.clear()
    minted = _assert_options(env)
    assertion = _make_assertion(key, _b64url(b"not-the-minted-challenge"),
                                rp_id="localhost",
                                origin=minted["origin"])
    r = env.post("/api/identity/unlock/passkey",
                 json={"credential": assertion})
    assert r.status_code == 400
    assert "no pending unlock ceremony" in r.json()["error"]


def test_assert_challenge_is_single_use(env, root):
    _store_identity(env, root, access_passkeys=[b"test-credential-0001"])
    key = _enroll_passkey(env, root)
    env.cookies.clear()
    minted = _assert_options(env)
    assertion = _make_assertion(key, minted["options"]["challenge"],
                                rp_id=minted["rp_id"], origin=minted["origin"])
    assert env.post("/api/identity/unlock/passkey",
                    json={"credential": assertion}).status_code == 200
    env.cookies.clear()
    r = env.post("/api/identity/unlock/passkey", json={"credential": assertion})
    assert r.status_code == 400          # consumed — replay is refused


def test_assert_rejects_expired_challenge(env, root, monkeypatch):
    _store_identity(env, root)
    key = _enroll_passkey(env, root)
    env.cookies.clear()
    minted = _assert_options(env)
    for pending in unlock_routes._assert_pending.values():
        pending["expires"] = 1.0
    assertion = _make_assertion(key, minted["options"]["challenge"],
                                rp_id=minted["rp_id"], origin=minted["origin"])
    r = env.post("/api/identity/unlock/passkey", json={"credential": assertion})
    assert r.status_code == 400


def test_two_browsers_can_complete_concurrent_assert_options(env, root):
    _store_identity(env, root, access_passkeys=[b"test-credential-0001"])
    key = _enroll_passkey(env, root)
    env.cookies.clear()
    first = _assert_options(env)
    _assert_options(env)                 # another browser on the same host
    assertion = _make_assertion(key, first["options"]["challenge"],
                                rp_id=first["rp_id"], origin=first["origin"])
    r = env.post("/api/identity/unlock/passkey", json={"credential": assertion})
    assert r.status_code == 200


def test_two_browsers_can_complete_concurrent_password_options(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    first = env.post("/api/identity/unlock/password/options", json={}).json()
    second = env.post("/api/identity/unlock/password/options", json={}).json()
    assert first["challenge"] != second["challenge"]
    sig = _pw_sign(root, first["challenge"], first["origin"])
    r = env.post("/api/identity/unlock/password", json={
        "challenge": first["challenge"], "signature": sig,
    })
    assert r.status_code == 200


def test_pending_fifo_reserves_exact_capacity(env, monkeypatch):
    monkeypatch.setattr(unlock_routes, "_now", lambda: 1000.0)
    store = {
        f"challenge-{index}": {"expires": 2000.0}
        for index in range(unlock_routes.PENDING_MAX)
    }
    unlock_routes._prune(store, reserve=1)
    assert len(store) == unlock_routes.PENDING_MAX - 1
    assert "challenge-0" not in store
    store["newest"] = {"expires": 2000.0}
    assert len(store) == unlock_routes.PENDING_MAX


def test_assert_cannot_complete_cross_host(env, root):
    _store_identity(env, root)
    key_local = _enroll_passkey(env, root, cred_id=b"local-cred-000000001")
    _enroll_passkey(env, root, host=TSNET_HOST, cred_id=b"tsnet-cred-000000001")
    env.cookies.clear()
    minted = _assert_options(env)        # minted on localhost
    assertion = _make_assertion(key_local, minted["options"]["challenge"],
                                rp_id=minted["rp_id"], origin=minted["origin"],
                                cred_id=b"local-cred-000000001")
    r = env.post("/api/identity/unlock/passkey",
                 json={"credential": assertion},
                 headers={"host": TSNET_HOST})
    assert r.status_code == 400
    assert "completed from" in r.json()["error"]


def test_assert_rejects_unenrolled_credential(env, root):
    _store_identity(env, root)
    _enroll_passkey(env, root)
    env.cookies.clear()
    minted = _assert_options(env)
    stranger = ec.generate_private_key(ec.SECP256R1())
    assertion = _make_assertion(stranger, minted["options"]["challenge"],
                                rp_id=minted["rp_id"], origin=minted["origin"],
                                cred_id=b"never-enrolled-cred1")
    r = env.post("/api/identity/unlock/passkey", json={"credential": assertion})
    assert r.status_code == 403
    assert "not enrolled" in r.json()["error"]


def test_assert_rejects_wrong_key_signature(env, root):
    _store_identity(env, root)
    _enroll_passkey(env, root)                 # stored public key
    env.cookies.clear()
    minted = _assert_options(env)
    imposter = ec.generate_private_key(ec.SECP256R1())
    assertion = _make_assertion(imposter, minted["options"]["challenge"],
                                rp_id=minted["rp_id"], origin=minted["origin"])
    r = env.post("/api/identity/unlock/passkey", json={"credential": assertion})
    assert r.status_code == 403
    assert "did not verify" in r.json()["error"]


def test_assert_requires_user_verification(env, root):
    _store_identity(env, root)
    key = _enroll_passkey(env, root)
    env.cookies.clear()
    minted = _assert_options(env)
    assertion = _make_assertion(key, minted["options"]["challenge"],
                                rp_id=minted["rp_id"], origin=minted["origin"],
                                flags=0x01)              # UP only, no UV
    r = env.post("/api/identity/unlock/passkey", json={"credential": assertion})
    assert r.status_code == 403


def test_assert_rejects_create_type(env, root):
    _store_identity(env, root)
    key = _enroll_passkey(env, root)
    env.cookies.clear()
    minted = _assert_options(env)
    assertion = _make_assertion(key, minted["options"]["challenge"],
                                rp_id=minted["rp_id"], origin=minted["origin"],
                                cred_type="webauthn.create")
    r = env.post("/api/identity/unlock/passkey", json={"credential": assertion})
    assert r.status_code in (400, 403)


def test_assert_rejects_sign_count_regression(env, root):
    _store_identity(env, root)
    key = _enroll_passkey(env, root, sign_count=5)
    env.cookies.clear()
    r = _unlock_with_passkey(env, key, sign_count=3)     # 3 ≤ stored 5
    assert r.status_code == 403
    assert "sign count" in r.json()["error"].lower()


def test_assert_advances_stored_sign_count(env, root):
    _store_identity(env, root, access_passkeys=[b"test-credential-0001"])
    key = _enroll_passkey(env, root, sign_count=5)
    env.cookies.clear()
    assert _unlock_with_passkey(env, key, sign_count=6).status_code == 200
    env.cookies.clear()
    # 6 is now the stored count — replaying it is a clone signal.
    assert _unlock_with_passkey(env, key, sign_count=6).status_code == 403
    env.cookies.clear()
    assert _unlock_with_passkey(env, key, sign_count=7).status_code == 200


def _store_v3_passkey_identity(client, root, *, access):
    credential_id = _b64url(b"test-credential-0001")
    seed = b"p" * 32
    _private, recipient = derive_encapsulation_keypair(
        seed, "autonomy/root-factor-recipient/v1",
    )
    factor = passkey_factor("passkey-device", credential_id, recipient)
    envelope = build_envelope(
        root,
        generation=1,
        factors=[factor],
        access=[factor["factor_id"]] if access else [],
        policy={"op": "factor", "factor_id": factor["factor_id"]},
    )
    from tools.vault.personal_object import derive_delegate_audited_recipient
    response = client.post("/api/identity/personal", json={
        "display_name": "Alex",
        "delegate_audited_public_key": derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))[1],
        "armored_private_key": emit_armored_envelope(envelope),
    })
    assert response.status_code == 200, response.text
    return factor


def _how_opened(env):
    """What the session keeps, and what the page is told."""
    sid = unlock_routes.verify_session_token(env.cookies.get(unlock_routes.SESSION_COOKIE))["sid"]
    kept = identity_sessions.opened_with_root_proof(sid)
    assert env.get("/api/identity/status").json()["session_root_proof"] is kept
    return kept


def test_v3_passkey_access_respects_dashboard_membership(env, root):
    _store_v3_passkey_identity(env, root, access=True)
    private_key = _enroll_passkey(env, root)
    env.cookies.clear()
    response = _unlock_with_passkey(env, private_key)
    assert response.status_code == 200, response.text
    assert response.json()["root_released"] is False
    assert _how_opened(env) is False


def test_v3_passkey_without_dashboard_access_requires_root_proof(env, root):
    _store_v3_passkey_identity(env, root, access=False)
    private_key = _enroll_passkey(env, root)
    env.cookies.clear()
    response = _unlock_with_passkey(env, private_key)
    assert response.status_code == 403
    assert "not enabled for dashboard access" in response.json()["error"]


def test_v3_passkey_root_proof_can_enter_without_dashboard_membership(env, root):
    _store_v3_passkey_identity(env, root, access=False)
    private_key = _enroll_passkey(env, root)
    env.cookies.clear()
    minted = _assert_options(env)
    assertion = _make_assertion(
        private_key,
        minted["options"]["challenge"],
        rp_id=minted["rp_id"],
        origin=minted["origin"],
    )
    message = unlock_routes.UNLOCK_SIGNING_DOMAIN + canonical_json({
        "v": 1,
        "challenge": minted["options"]["challenge"],
        "origin": minted["origin"],
    })
    response = env.post("/api/identity/unlock/passkey", json={
        "credential": assertion,
        "root_signature": root.sign_hex(message),
    })
    assert response.status_code == 200, response.text
    assert response.json()["root_released"] is True
    assert _how_opened(env) is True


# ── password unlock (the floor) ───────────────────────────────────────


def test_password_unlock_happy_path_with_zero_passkeys(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    assert env.get("/beads", follow_redirects=False).status_code == 302
    r = _unlock_with_password(env, root)
    assert r.status_code == 200, r.text
    assert r.json()["method"] == "password"
    assert r.json()["display_name"] == "Alex"
    token = r.cookies.get(unlock_routes.SESSION_COOKIE)
    payload = unlock_routes._verified_session_payload(token)
    row = identity_sessions.get_session(payload["sid"], now=unlock_routes._now())
    assert row["credential_id"] is None
    assert env.get("/beads").status_code == 200


def test_verified_password_proof_fails_closed_if_session_cannot_persist(
        env, root, monkeypatch):
    _store_identity(env, root)
    env.cookies.clear()

    def unavailable(**_kwargs):
        raise identity_sessions.SessionStoreError("disk unavailable")

    monkeypatch.setattr(identity_sessions, "create_session", unavailable)
    r = _unlock_with_password(env, root)
    assert r.status_code == 503
    assert "could not create a revocable session" in r.json()["error"]


def test_password_options_require_an_identity(env):
    r = env.post("/api/identity/unlock/password/options", json={})
    assert r.status_code == 409


def test_password_challenge_is_single_use(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    minted = env.post("/api/identity/unlock/password/options", json={}).json()
    sig = _pw_sign(root, minted["challenge"], minted["origin"])
    body = {"challenge": minted["challenge"], "signature": sig}
    assert env.post("/api/identity/unlock/password",
                    json=body).status_code == 200
    env.cookies.clear()
    assert env.post("/api/identity/unlock/password",
                    json=body).status_code == 400


def test_password_challenge_expires(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    minted = env.post("/api/identity/unlock/password/options", json={}).json()
    for pending in unlock_routes._pw_pending.values():
        pending["expires"] = 1.0
    sig = _pw_sign(root, minted["challenge"], minted["origin"])
    r = env.post("/api/identity/unlock/password",
                 json={"challenge": minted["challenge"], "signature": sig})
    assert r.status_code == 400


def test_password_unlock_rejects_wrong_key(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    minted = env.post("/api/identity/unlock/password/options", json={}).json()
    imposter = KeyPair.generate()        # right protocol, wrong root
    sig = _pw_sign(imposter, minted["challenge"], minted["origin"])
    r = env.post("/api/identity/unlock/password",
                 json={"challenge": minted["challenge"], "signature": sig})
    assert r.status_code == 403
    assert "does not verify" in r.json()["error"]


def _store_v3_access_identity(client, root: KeyPair, *, access=True):
    first, first_seed = create_password_factor(
        root.public_hex, "password-primary", "primary-password", iterations=10_000,
    )
    second, second_seed = create_password_factor(
        root.public_hex, "password-second", "second-password", iterations=10_000,
    )
    try:
        envelope = build_envelope(
            root,
            generation=1,
            factors=[first, second],
            access=[first["factor_id"]] if access else [],
            policy={
                "op": "and",
                "children": [
                    {"op": "factor", "factor_id": first["factor_id"]},
                    {"op": "factor", "factor_id": second["factor_id"]},
                ],
            },
        )
        from tools.vault.personal_object import derive_delegate_audited_recipient
        response = client.post("/api/identity/personal", json={
            "display_name": "Alex",
            "delegate_audited_public_key": derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))[1],
            "armored_private_key": emit_armored_envelope(envelope),
        })
        assert response.status_code == 200, response.text
        return first, bytes(first_seed)
    finally:
        first_seed[:] = b"\x00" * len(first_seed)
        second_seed[:] = b"\x00" * len(second_seed)


def _unlock_with_factor_access(client, factor, seed, *, signer_seed=None):
    minted_response = client.post("/api/identity/unlock/password/options", json={})
    assert minted_response.status_code == 200, minted_response.text
    minted = minted_response.json()
    message = unlock_routes.FACTOR_ACCESS_UNLOCK_DOMAIN + canonical_json({
        "v": 1,
        "challenge": minted["challenge"],
        "factor_id": factor["factor_id"],
        "origin": minted["origin"],
    })
    signer = factor_access_keypair(seed if signer_seed is None else signer_seed)
    return client.post("/api/identity/unlock/password", json={
        "challenge": minted["challenge"],
        "factor_id": factor["factor_id"],
        "access_signature": signer.sign_hex(message),
    })


def test_password_factor_can_access_dashboard_without_releasing_root(env, root):
    factor, seed = _store_v3_access_identity(env, root)
    env.cookies.clear()
    response = _unlock_with_factor_access(env, factor, seed)
    assert response.status_code == 200, response.text
    assert response.json()["method"] == "password"
    assert response.json()["root_released"] is False
    assert env.get("/beads").status_code == 200


def test_password_factor_access_requires_exact_factor_seed(env, root):
    factor, seed = _store_v3_access_identity(env, root)
    env.cookies.clear()
    response = _unlock_with_factor_access(env, factor, seed, signer_seed=b"x" * 32)
    assert response.status_code == 403
    assert "access proof does not verify" in response.json()["error"]


def test_password_factor_without_access_cannot_enter_dashboard(env, root):
    factor, seed = _store_v3_access_identity(env, root, access=False)
    env.cookies.clear()
    response = _unlock_with_factor_access(env, factor, seed)
    assert response.status_code == 403
    assert "not enabled for dashboard access" in response.json()["error"]


def test_password_unlock_rejects_unknown_challenge(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    sig = _pw_sign(root, "ab" * 32, f"https://{HOST}")
    r = env.post("/api/identity/unlock/password",
                 json={"challenge": "ab" * 32, "signature": sig})
    assert r.status_code == 400


def test_password_challenge_is_host_bound(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    minted = env.post("/api/identity/unlock/password/options", json={},
                      headers={"host": HOST}).json()
    sig = _pw_sign(root, minted["challenge"], minted["origin"])
    r = env.post("/api/identity/unlock/password",
                 json={"challenge": minted["challenge"], "signature": sig},
                 headers={"host": TSNET_HOST})
    assert r.status_code == 400
    assert "completed from" in r.json()["error"]


def test_password_signature_is_domain_separated(env, root):
    """A signature over the bare challenge (no domain, no canonical
    envelope) must not verify — cross-protocol replay is structurally
    impossible."""
    _store_identity(env, root)
    env.cookies.clear()
    minted = env.post("/api/identity/unlock/password/options", json={}).json()
    bare = root.sign_hex(minted["challenge"].encode())
    r = env.post("/api/identity/unlock/password",
                 json={"challenge": minted["challenge"], "signature": bare})
    assert r.status_code == 403


# ── session chrome + lock ─────────────────────────────────────────────


def test_session_endpoint_reflects_state(env, root):
    r = env.get("/api/identity/session").json()
    assert r == {"enforced": False, "unlocked": False, "method": None,
                 "expires_at": None, "gate_disabled": False}
    _store_identity(env, root)
    r = env.get("/api/identity/session").json()
    assert r["enforced"] is True
    assert r["unlocked"] is True         # the bootstrap session
    assert r["method"] == "bootstrap"


def test_lock_drops_the_session(env, root):
    created = _store_identity(env, root)
    token = created.cookies.get(unlock_routes.SESSION_COOKIE)
    payload = unlock_routes._verified_session_payload(token)
    other = unlock_routes.mint_session_token("password")
    other_payload = unlock_routes._verified_session_payload(other)
    assert env.get("/beads").status_code == 200
    assert env.post("/api/identity/lock").json() == {"ok": True}
    locked = identity_sessions.get_session(payload["sid"], now=unlock_routes._now())
    assert locked["status"] == "ended"
    assert locked["end_reason"] == "locked"
    assert identity_sessions.get_session(
        other_payload["sid"], now=unlock_routes._now()
    )["status"] == "active"
    assert unlock_routes.verify_session_token(token) is None
    assert unlock_routes.verify_session_token(other) is not None
    r = env.get("/beads", follow_redirects=False)
    assert r.status_code == 302


def test_server_revoke_refuses_a_still_valid_cookie(env, root):
    created = _store_identity(env, root)
    token = created.cookies.get(unlock_routes.SESSION_COOKIE)
    payload = unlock_routes._verified_session_payload(token)
    assert payload["exp"] > unlock_routes._now()
    assert identity_sessions.revoke_session(
        payload["sid"], now=unlock_routes._now(),
    ) is True
    assert env.get("/beads", follow_redirects=False).status_code == 302


def test_session_cookie_is_secure_over_tls(env, root):
    created = _store_identity(env, root)
    assert "secure" in created.headers["set-cookie"].lower()


def _store_identity_at(client, root: KeyPair, origin: str):
    from tools.vault.personal_object import derive_delegate_audited_recipient
    r = client.post(f"{origin}/api/identity/personal",
                    json={"display_name": "Alex",
                          "delegate_audited_public_key": derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))[1],
                          "armored_private_key": _identity_armor(root, ())})
    assert r.status_code == 200, r.text
    return r


def test_the_first_screen_on_http_localhost_keeps_its_session(env, root):
    """Safari drops a Secure cookie on http://localhost (Chrome keeps it): the
    macOS run's identity was created and every later onboarding call was 401.
    On the plain listener at a loopback name the cookie is not Secure, and the
    next gated request carries it. (httpx, like Safari, withholds a Secure
    cookie from plain HTTP, so this test fails with the old rule.)"""
    created = _store_identity_at(env, root, "http://localhost")
    assert "secure" not in created.headers["set-cookie"].lower()
    assert env.get("http://localhost/beads", follow_redirects=False).status_code == 200


def test_plain_http_to_a_non_loopback_name_still_gets_a_secure_cookie(env, root):
    created = _store_identity_at(env, root, "http://dashboard.example")
    assert "secure" in created.headers["set-cookie"].lower()


def test_garbage_cookie_does_not_pass(env, root):
    _store_identity(env, root)
    env.cookies.clear()
    env.cookies.set(unlock_routes.SESSION_COOKIE, "forged.token")
    r = env.get("/beads", follow_redirects=False)
    assert r.status_code == 302


# ── combined (MFA) unlock: BOTH factors, one session ──────────────────────
#
def test_root_releasing_unlock_routes_are_public_exceptions():
    """Every pre-session unlock route must be servable without a session —
    otherwise an operator at the locked screen gets 401. The combined (MFA)
    route was missed once and locked the operator out; assert the whole set."""
    from tools.dashboard import route_policy
    for path in (
        "/api/identity/unlock/password/options",
        "/api/identity/unlock/password",
        "/api/identity/unlock/passkey/options",
        "/api/identity/unlock/passkey",
        "/api/identity/unlock/combined",
    ):
        assert ("POST", path) in route_policy.PUBLIC_EXCEPTIONS, path


# ── Plugin pages declared agent_pages admit a session bearer ──────────────


@pytest.fixture
def agent_pages(monkeypatch):
    """The gate's agent pages as the shipped plugin manifests declare them."""
    from pathlib import Path

    from tools.dashboard.plugin_api import loader as plugin_loader

    plugins_dir = Path(unlock_routes.__file__).parent / "plugins"

    monkeypatch.setattr(unlock_routes, "_agent_page_prefixes", ())
    monkeypatch.setattr(unlock_routes, "_agent_page_paths", frozenset())
    unlock_routes.register_agent_pages(plugin_loader.load_all(plugins_dir=plugins_dir))


_AGENT_PAGES = [
    "/design/rev-1", "/pages/design_studio",
    "/present/deck-1", "/presentations", "/pages/presentations",
]


def test_design_studio_and_present_declare_agent_pages(agent_pages):
    """The two render surfaces an agent opens on its own work, and nothing
    else, are declared in their manifests (no path list in the gate)."""
    assert unlock_routes._agent_page_paths == {
        "/pages/design_studio", "/pages/presentations"}
    assert set(unlock_routes._agent_page_prefixes) == {
        "/design", "/presentations", "/present"}


def test_agent_pages_needs_a_page():
    from tools.dashboard.plugin_api.manifest import PluginManifest

    with pytest.raises(ValueError, match="agent_pages"):
        PluginManifest(id="x", api_version=1, org="personal", agent_pages=True)


@pytest.mark.parametrize("path", _AGENT_PAGES)
def test_design_render_admits_a_valid_agent_bearer(env, root, monkeypatch, agent_pages, path):
    """An authenticated agent bearer (no operator cookie) reaches the /design
    render page — so an agent can view its OWN org's design. The design DATA
    stays org-scoped at the /api layer; the gate only opens the shell."""
    from tools.dashboard.dao import auth_db
    _store_identity(env, root)
    env.cookies.clear()
    monkeypatch.setattr(
        auth_db, "resolve_token", lambda h: ("agent-1", "anchore") if h else None)

    admitted = env.get(
        path, headers={"Authorization": "Bearer good-token"},
        follow_redirects=False)
    assert admitted.status_code == 200

    # No bearer → still bounced to /unlock.
    bounced = env.get(path, follow_redirects=False)
    assert bounced.status_code == (401 if path.startswith("/pages/") else 302)

    # A bearer does NOT open a non-render gated page (an operator surface).
    other = env.get(
        "/mission-control", headers={"Authorization": "Bearer good-token"},
        follow_redirects=False)
    assert other.status_code == 302
    fragment = env.get(
        "/pages/beads", headers={"Authorization": "Bearer good-token"})
    assert fragment.status_code == 401


@pytest.mark.parametrize("path", _AGENT_PAGES)
def test_design_render_rejects_an_invalid_or_revoked_bearer(env, root, monkeypatch, agent_pages, path):
    from tools.dashboard.dao import auth_db
    _store_identity(env, root)
    env.cookies.clear()
    monkeypatch.setattr(auth_db, "resolve_token", lambda h: None)

    bounced = env.get(
        path, headers={"Authorization": "Bearer bad-token"},
        follow_redirects=False)
    assert bounced.status_code == (401 if path.startswith("/pages/") else 302)


# ── the resume carries the URL fragment (invitation hand-off) ──────────


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not on PATH")
def test_unlock_resume_carries_the_fragment():
    """A locked dashboard 302s ``/network/join?…#channel_token=…&k=…&t=…``
    to ``/unlock?next=%2Fnetwork%2Fjoin%3F…``. The gate can only carry the
    path and query in ``next`` (a fragment never reaches the server); the
    browser keeps the original fragment on the unlock page instead. The
    resume must put it back, or the invitation lands on the node's join
    page incomplete. Run the real unlock.js under jsdom at that URL."""
    script = r"""
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { JSDOM } = require('jsdom');
const next = '/network/join?org=2d4b90cb&invite_ref=abc&relay_host=https%3A%2F%2Frelay.example';
const hash = '#channel_token=481d320a&k=yEtVBJQhSxGG4f8wUTa1ZvOWQJdfauLMdLGQD0OhXV0&t=9b78';
const dom = new JSDOM('<!doctype html><html><body></body></html>', {
  url: 'https://node.test/unlock?next=' + encodeURIComponent(next) + hash,
  runScripts: 'outside-only',
});
const w = dom.window;
w.fetch = () => Promise.reject(new Error('offline in test'));
w.eval(fs.readFileSync(process.argv[1], 'utf8'));
const api = w.AutonomyUnlock._internals;
assert.equal(api.nextPath(), next);
assert.equal(api.withFragment(api.nextPath()), next + hash);
assert.equal(api.withFragment('/'), '/');
assert.equal(api.withFragment('/beads#tab'), '/beads#tab');
process.stdout.write('ok');
"""
    unlock_js = Path(__file__).resolve().parents[1] / "static" / "js" / "unlock.js"
    result = subprocess.run(["node", "-e", script, str(unlock_js)],
                            capture_output=True, text=True, timeout=60)
    assert result.returncode == 0, result.stderr
    assert result.stdout == "ok"


def test_client_guards_send_the_fragment_along_with_the_unlock_url():
    """The two client-side redirects to /unlock build ``next`` from path and
    query only (it reaches the server) and append the current fragment to
    the unlock URL itself, where unlock.js restores it on resume."""
    static = Path(__file__).resolve().parents[1] / "static" / "js"
    guard = (static / "unlock-guard.js").read_text(encoding="utf-8")
    indicator = (static / "identity-indicator.js").read_text(encoding="utf-8")
    assert "encodeURIComponent(next) +\n                          (location.hash || '')" in guard
    assert "encodeURIComponent(currentPath()) + hash" in indicator
    # never inside next: the server must not see the credentials
    assert "location.search + location.hash" not in guard
    assert "location.search) + (root.location.hash" not in indicator
