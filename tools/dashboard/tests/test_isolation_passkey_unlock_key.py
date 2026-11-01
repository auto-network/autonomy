"""Isolation tests for finding R4 (auto-mxg65).

Property under test: a passkey unlock succeeds only with the key that the
root-signed enrollment statement names; a credential row whose ``public_key``
was replaced does not unlock.

The passkey set is ``@home("personal")`` and so replicates across the
operator's fleet. A row arriving that way enters through none of the local
route guards (see ``tools/network/idkit/enrollment.py``). The forged row is
therefore planted directly in the personal store inside the identity write
context -- the stored state a synced row leaves behind -- and the real
``/api/identity/unlock/passkey`` route is then driven against it.
"""

from __future__ import annotations

import pytest
from cryptography.hazmat.primitives.asymmetric import ec

from tools.dashboard import unlock_routes
from tools.dashboard.tests.test_unlock_routes import (  # noqa: F401 (fixtures)
    HOST,
    _b64url,
    _cose_p256,
    _enroll_passkey,
    _store_identity,
    _unlock_with_passkey,
    env,
    root,
)
from tools.graph import settings_ops
from tools.graph.schemas.personal_identity import PASSKEY_REVISION, PASSKEY_SET_ID
from tools.network.idkit import KeyPair, enrollment

CRED = b"test-credential-0001"


def _row():
    rows = settings_ops.read_owned_set(PASSKEY_SET_ID, org=None).members
    (row,) = [r for r in rows if r.payload["credential_id"] == _b64url(CRED)]
    return row


def _plant(row, payload):
    """Write the row as a fleet-synced copy would leave it in the store."""
    with settings_ops.identity_write_context():
        settings_ops.upsert_by_key(
            PASSKEY_SET_ID, PASSKEY_REVISION, row.key, payload, org=None)


@pytest.fixture
def enrolled(env, root):
    """Operator identity with CRED enabled for dashboard access, enrolled
    through the real register route (which mints and checks a statement)."""
    _store_identity(env, root, access_passkeys=[CRED])
    operator_key = _enroll_passkey(env, root, cred_id=CRED)
    env.cookies.clear()
    return operator_key


# ── controls ──────────────────────────────────────────────────────────


def test_row_with_replaced_public_key_does_not_unlock(env, root, enrolled):
    """The row keeps the operator's genuine root-signed statement (which
    still names the operator's key) but its public_key column is swapped for
    the attacker's. The attacker's assertion must not unlock."""
    attacker = ec.generate_private_key(ec.SECP256R1())
    row = _row()
    forged = dict(row.payload)
    forged["public_key"] = _b64url(_cose_p256(attacker))
    _plant(row, forged)
    # the statement is still the operator's, still verifies, still names
    # the operator's key -- only the convenience column changed
    stmt = enrollment.verify(_row().payload["statement"], root_pub=root.public_hex)
    assert stmt.credential_public_key == _cose_p256(enrolled).hex()

    r = _unlock_with_passkey(env, attacker, cred_id=CRED)
    assert r.status_code != 200, (
        "a passkey row whose public_key no longer matches its root-signed "
        f"enrollment statement unlocked the dashboard: {r.text}")
    assert unlock_routes.SESSION_COOKIE not in r.cookies


def test_row_with_replaced_key_and_self_signed_statement_does_not_unlock(
        env, root, enrolled):
    """The forger also replaces the statement with one naming the attacker
    key, signed by a key that is not the operator's root."""
    attacker = ec.generate_private_key(ec.SECP256R1())
    impostor_root = KeyPair.generate()
    row = _row()
    old = row.payload["statement"]
    forged = dict(row.payload)
    forged["public_key"] = _b64url(_cose_p256(attacker))
    forged["statement"] = enrollment.mint(
        root=impostor_root, credential_id=old["credential_id"],
        credential_public_key=_cose_p256(attacker).hex(),
        rp_id=old["rp_id"], origin=old["origin"], nonce=old["nonce"],
        created_hlc=tuple(old["created_hlc"]),
        initial_sign_count=old["initial_sign_count"],
    ).to_dict()
    _plant(row, forged)

    r = _unlock_with_passkey(env, attacker, cred_id=CRED)
    assert r.status_code != 200, (
        "a passkey row carrying a statement not signed by the operator's "
        f"root unlocked the dashboard: {r.text}")
    assert unlock_routes.SESSION_COOKIE not in r.cookies
