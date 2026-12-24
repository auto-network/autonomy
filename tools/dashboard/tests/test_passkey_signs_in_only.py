"""A passkey that can't hold the key (no PRF) signs in and does nothing else.

Credentials has written this entry since August: access on, no recipient, the
root policy untouched. The set-up writes the same one now, so more accounts
have it. Here is what the rest of a life with it looks like.
"""
from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

from tools.dashboard import identity_routes, passkey_gate, unlock_routes
from tools.dashboard.tests.test_unlock_routes import (  # noqa: F401 - fixtures
    PASSWORD,
    _b64url,
    _enroll_passkey,
    _store_identity,
    _unlock_with_passkey,
    _unlock_with_password,
    env,
    root,
)
from tools.network.idkit import root_factor_policy as policy

KEY = b"a-security-key-00001"
PHONE = b"a-phone-with-prf-001"
CEREMONY = Path(identity_routes.__file__).parent / "static/js/ceremony"


def _stored() -> dict:
    return policy.parse_armored_envelope(identity_routes._personal_member().payload["armored_private_key"])


def _commit(client, root, operations):  # noqa: F811
    """One change as the browser makes it: preview, seal, sign, store."""
    now = _stored()
    seen = client.post("/api/identity/factor-policy/preview", json={"base_generation": now["generation"], "operations": operations}).json()
    assert seen["ok"], seen
    armor = policy.emit_armored_envelope(policy.build_envelope(
        root, generation=seen["generation"], factors=seen["factors"], access=seen["access"], policy=seen["root_policy"],
        **({"recovery": seen["recovery"]} if seen.get("recovery") else {})))
    return client.post("/api/identity/factor-policy/commit", json={
        "base_generation": now["generation"], "operations": operations, "candidate_armor": armor,
        "root_signature": root.sign_hex(identity_routes._transition_message(now["generation"], operations, armor))})


@pytest.fixture
def entered(env, root):  # noqa: F811
    """An account whose one passkey signs in only; its P-256 key."""
    _store_identity(env, root)
    assert _unlock_with_password(env, root).status_code == 200
    key = _enroll_passkey(env, root, cred_id=KEY)
    before = _stored()["policy"], _stored()["wraps"]
    said = _commit(env, root, [{"op": "enroll_passkey", "access": True, "factor": {
        "factor_id": "pk.only", "type": "passkey", "credential_id": _b64url(KEY), "recipients": []}}])
    assert said.status_code == 200, said.text
    assert _stored()["policy"] == before[0]
    return key


def _js(script: str, **given):
    done = subprocess.run(["node", "--input-type=module", "-e", script], input=json.dumps(given), capture_output=True, text=True,
                          timeout=60, cwd=CEREMONY)
    assert done.returncode == 0, done.stderr[-1500:]
    return json.loads(done.stdout)


OPENS = """
const given = JSON.parse((await import('node:fs')).readFileSync(0));
const m = await import('./root-factor-policy.js');
const hex = (b) => Buffer.from(b).toString('hex'), said = {};
said.password = hex((await m.openArmorWithPassword(given.armor, given.password)).seed);
if (given.code) said.code = hex((await m.openRootWithRecovery(given.armor, Uint8Array.from(Buffer.from(given.code, 'hex')))).seed);
process.stdout.write(JSON.stringify(said));
"""


def _opens_everywhere(root, code=None):  # noqa: F811
    """What a browser does with the key at a sign-in, and what another computer
    of the same person does with it when it joins or gets it by sync."""
    from tools.graph.schemas import validate_payload
    from tools.graph.schemas.personal_identity import PERSONAL_IDENTITY_REVISION, PERSONAL_IDENTITY_SET_ID

    payload = identity_routes._personal_member().payload
    validate_payload(PERSONAL_IDENTITY_SET_ID, PERSONAL_IDENTITY_REVISION, dict(payload))
    armor = payload["armored_private_key"]
    assert policy.open_armor_with_password(armor, PASSWORD).private_hex == root.private_hex
    said = _js(OPENS, armor=armor, password=PASSWORD, code=code.hex() if code else None)
    assert set(said.values()) == {root.private_hex}
    if code:
        assert policy.open_root_with_recovery(_stored(), code).private_hex == root.private_hex


def test_it_signs_in_and_opens_the_gate(env, entered):  # noqa: F811
    env.cookies.clear()
    said = _unlock_with_passkey(env, entered, cred_id=KEY)
    assert said.status_code == 200 and said.json()["root_released"] is False
    status = env.get("/api/identity/status").json()
    assert [(k["credential_id"], k["lets_in"]) for k in status["passkeys"]] == [(_b64url(KEY), True)]
    assert status["passkeys_for_host"] == 1
    assert [c["credential_id"] for c in passkey_gate.identity_credentials(status["rp_id"])] == [_b64url(KEY)]


def test_the_password_and_the_recovery_code_open_the_key_as_before(env, root, entered):  # noqa: F811
    _opens_everywhere(root)
    from tools.network.idkit.recovery import derive_recovery_factors
    code = bytes(range(32))
    slot = policy.recovery_slot(root_seed=bytes.fromhex(root.private_hex), recovery_recipient_pub=policy.recovery_recipient_public_key(code),
                                recovery_pub=derive_recovery_factors(code)["recovery_pub"], created_at="2026-12-24T20:00:00Z")
    said = _commit(env, root, [{"op": "set_recovery", "recovery": slot}])
    assert said.status_code == 200, said.text
    _opens_everywhere(root, code)


def test_one_that_holds_the_key_can_be_added_and_this_one_removed(env, root, entered, monkeypatch):  # noqa: F811
    ended = []
    monkeypatch.setattr(passkey_gate, "end_sessions", lambda: ended.append(True))
    env.cookies.clear()
    assert _unlock_with_passkey(env, entered, cred_id=KEY).status_code == 200
    its_own = env.cookies.get(unlock_routes.SESSION_COOKIE)
    env.cookies.clear()
    assert _unlock_with_password(env, root).status_code == 200
    _enroll_passkey(env, root, cred_id=PHONE)
    _private, public = policy.derive_encapsulation_keypair(b"1" * 32, policy.FACTOR_RECIPIENT_PURPOSE)
    phone = policy.passkey_factor("pk.phone", _b64url(PHONE), public, recipient_label="Phone", recipient_created_at="2026-12-24T20:00:00Z")
    either = {"op": "or", "children": [{"op": "factor", "factor_id": "password.one"}, {"op": "factor", "factor_id": "pk.phone"}]}
    said = _commit(env, root, [{"op": "enroll_passkey", "factor": phone, "access": True}, {"op": "set_root_policy", "policy": either}])
    assert said.status_code == 200, said.text
    _opens_everywhere(root)
    said = _commit(env, root, [{"op": "remove_factor", "factor_id": "pk.only"}])
    assert said.status_code == 200 and [k["credential_id"] for k in said.json()["removed_passkeys"]] == [_b64url(KEY)]
    assert ended and unlock_routes.verify_session_token(its_own) is None
    env.cookies.clear()
    assert _unlock_with_passkey(env, entered, cred_id=KEY, sign_count=9).status_code == 403
    _opens_everywhere(root)


def test_it_can_never_be_what_opens_the_key(env, root, entered):  # noqa: F811
    """Not alone, not beside the password, and the last password stays."""
    now = _stored()
    either = {"op": "or", "children": [{"op": "factor", "factor_id": "password.one"}, {"op": "factor", "factor_id": "pk.only"}]}
    for operations in ([{"op": "set_root_policy", "policy": {"op": "factor", "factor_id": "pk.only"}}],
                       [{"op": "set_root_policy", "policy": either}], [{"op": "remove_factor", "factor_id": "password.one"}]):
        said = env.post("/api/identity/factor-policy/preview", json={"base_generation": now["generation"], "operations": operations})
        assert said.status_code == 400, operations
    assert _stored() == now
