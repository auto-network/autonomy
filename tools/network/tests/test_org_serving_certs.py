"""A member's two serving certificates minted in Python exactly as the
browser mints them, and renewed by the dashboard's own rule (auto-yhsbs.3)."""

from __future__ import annotations

import pytest

from tools.network import org_serving_certs as osc
from tools.network.clock import FLEET_RUNTIME_DELEGATION_TTL_SECONDS
from tools.network.idkit import KeyPair, canonical_json, verify_chain

NOW = 1_800_000_000
GENESIS = "a1" * 32
ORG_UUID = "018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b"


def _signed(cert) -> dict:
    return {k: v for k, v in cert.to_dict().items() if k != "sig"}


def test_fleet_sync_is_the_browsers_and_verifies_on_the_org_hello():
    persona, serving = KeyPair.generate(), KeyPair.generate()
    cert = osc.mint_fleet_sync(persona, serving.public_hex, GENESIS, now=NOW)
    # fleet-enrollment.js mintOrgSyncCerts, field for field.
    assert _signed(cert) == {
        "v": 1, "child_pub": serving.public_hex, "scope": ["fleet:sync"], "org": GENESIS,
        "subject": {"kind": "persona", "id": persona.public_hex},
        "not_before": NOW - 30, "not_after": NOW + FLEET_RUNTIME_DELEGATION_TTL_SECONDS}
    # OrgFleetAuthenticator._verify_peer's check: the chain from the persona,
    # fleet:sync, its leaf the serving key the hello signs with.
    result = verify_chain(cert, persona.public_hex, org=GENESIS, now=NOW,
                          required_scope="fleet:sync")
    assert result.leaf_pub == serving.public_hex and result.depth == 1


def test_tunnel_serve_is_the_browsers_over_a_fresh_delegate():
    persona = KeyPair.generate()
    delegate, cert = osc.mint_tunnel_serve(persona, ORG_UUID, now=NOW)
    # network-signon.mjs _mintServeCredentialPersona (revision 3).
    assert _signed(cert) == {
        "v": 1, "child_pub": delegate.public_hex, "scope": ["tunnel:serve"], "org": ORG_UUID,
        "subject": {"kind": "persona", "id": persona.public_hex},
        "not_before": NOW - 60, "not_after": NOW + 30 * 24 * 3600}
    # registry/relay.py _verify_tunnel_hello: chain from the persona,
    # tunnel:serve exactly, depth 1, a persona subject.
    result = verify_chain(cert, persona.public_hex, org=ORG_UUID, now=NOW,
                          required_scope="tunnel:serve")
    assert result.leaf_pub == delegate.public_hex and result.depth == 1
    assert tuple(cert.scope) == ("tunnel:serve",) and cert.parent_cert is None
    # A new delegate every provisioning, never a reissue over the old one.
    again, _ = osc.mint_tunnel_serve(persona, ORG_UUID, now=NOW)
    assert again.public_hex != delegate.public_hex


def test_the_signature_is_over_canonical_json_as_the_browser_signs():
    """The bytes are idkit's: re-verifying the wire form proves the browser's
    canonicalJson(payload) is what was signed."""
    from tools.network.idkit import DelegationCert

    persona = KeyPair.generate()
    _delegate, cert = osc.mint_tunnel_serve(persona, ORG_UUID, now=NOW)
    wire = canonical_json(cert.to_dict())
    back = DelegationCert.from_json(wire.decode() if isinstance(wire, bytes) else wire)
    verify_chain(back, persona.public_hex, org=ORG_UUID, now=NOW, required_scope="tunnel:serve")


@pytest.mark.parametrize("days_in, due", [(0, False), (9.9, False), (10.1, True),
                                          (29, True), (31, True)])
def test_renewal_is_the_dashboards_rule(days_in, due):
    """Due once fewer than SERVE_CERT_RENEW_BELOW_DAYS (20) of the 30 days
    remain, expired included; the dashboard's serve_cert_requirement uses
    the same function."""
    persona = KeyPair.generate()
    _d, cert = osc.mint_tunnel_serve(persona, ORG_UUID, now=NOW)
    sync = osc.mint_fleet_sync(persona, KeyPair.generate().public_hex, GENESIS, now=NOW)
    at = NOW + int(days_in * 86400)
    assert osc.needs_renewal(cert, now=at) is due
    assert osc.needs_renewal(sync, now=at) is due


def test_the_dashboard_renews_by_the_same_rule():
    from tools.dashboard import link_serving_supervisor as lss

    assert lss.SERVE_CERT_RENEW_BELOW_DAYS is osc.SERVE_CERT_RENEW_BELOW_DAYS
    assert lss.renewal_due is osc.renewal_due
