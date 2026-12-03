"""One passkey for the gate and the dashboard, scoped to the dashboard's host.

The macOS run (2026-12-03) enrolled a passkey at the passkey gate and was then
asked for another by the dashboard. The gate now admits the identity's
passkeys enrolled for the dashboard's exact hostname, at that hostname only.

Never the shared ``<label>.serve.auto.network`` suffix: identity passkeys
unlock the root through PRF, and any page under a relying party's domain may
request a PRF assertion, so a suffix-wide identity passkey would be reachable
from a session-published app (merge-coordinator review of 0c39a651d).
"""

from __future__ import annotations

from types import SimpleNamespace

from tools.dashboard import identity_routes, passkey_gate
from tools.network import passkey_gate as gate

HOST = "dashboard.alex-0123456789abcdef0123.serve.auto.network"
SUFFIX = "alex-0123456789abcdef0123.serve.auto.network"
APP = "themes.alex-0123456789abcdef0123.serve.auto.network"


def _request(host):
    return SimpleNamespace(headers={"host": host}, url=SimpleNamespace(scheme="https"))


def test_the_dashboard_enrolls_identity_passkeys_for_its_exact_host():
    rp_id, origin, err = identity_routes._rp_from_request(_request(HOST))
    assert err is None and rp_id == HOST and origin == f"https://{HOST}"


def _verified(monkeypatch, rows):
    from tools.network.idkit import enrollment

    monkeypatch.setattr(identity_routes, "_passkey_rows", lambda: rows)
    monkeypatch.setattr(identity_routes, "_personal_member",
                        lambda: SimpleNamespace(payload={"root_pub": "ab" * 32}))

    def verify(statement, *, root_pub):
        if not str(statement).startswith("s-ok-"):
            raise ValueError("bad signature")
        cid, rp = str(statement)[5:].split("|")
        return SimpleNamespace(credential_id=cid, rp_id=rp, credential_public_key="a1" * 8)

    monkeypatch.setattr(enrollment, "verify", verify)


def test_the_gate_admits_statement_verified_identity_passkeys_for_the_dashboard_host(monkeypatch):
    _verified(monkeypatch, [
        SimpleNamespace(payload={"rp_id": HOST, "credential_id": "good", "statement": f"s-ok-good|{HOST}",
                                 "sign_count": 3}),
        SimpleNamespace(payload={"rp_id": HOST, "credential_id": "forged", "statement": "s-forged"}),
        SimpleNamespace(payload={"rp_id": "localhost", "credential_id": "local",
                                 "statement": "s-ok-local|localhost"}),
    ])
    creds = passkey_gate.identity_credentials(HOST)
    assert [c["credential_id"] for c in creds] == ["good"]
    assert creds[0]["public_key"] == gate._b64url(bytes.fromhex("a1" * 8))  # from the signed statement
    assert creds[0]["rp_id"] == HOST


def test_an_identity_passkey_never_opens_a_personal_service(monkeypatch):
    """The gate's relying-party choice: the identity passkey (exact dashboard
    host) covers the dashboard route and nothing beside it."""
    record = {"rp_id": SUFFIX, "credentials": [{"credential_id": "good", "rp_id": HOST}]}
    assert gate.GateApp._rp_for(record, HOST) == HOST
    assert gate.GateApp._rp_for(record, APP) is None


def test_no_identity_passkey_is_ever_projected_for_the_shared_suffix(monkeypatch):
    _verified(monkeypatch, [
        SimpleNamespace(payload={"rp_id": SUFFIX, "credential_id": "wide", "statement": f"s-ok-wide|{SUFFIX}"}),
    ])
    # The projection asks only for the dashboard's exact host.
    assert passkey_gate.identity_credentials(HOST) == []
