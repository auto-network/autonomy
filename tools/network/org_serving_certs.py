"""An organization member's two serving certificates, minted in Python
(auto-yhsbs.3; decision note graph://d8214670-eb6 §7.3 item 4).

Until now only the browser minted them, at a person's sign-on. A host has no
person present, so it mints its own from its organization persona, in exactly
the shape the browser does (both verified by the existing checks):

* ``fleet:sync`` -- :func:`mint_fleet_sync`, as fleet-enrollment.js
  ``mintOrgSyncCerts``: the persona certifies its per-organization SERVING
  machine key; ``org`` is the ledger's genesis id. Checked by
  ``fleet_org_channel.OrgFleetAuthenticator._verify_peer`` on the org hello.
* ``tunnel:serve`` -- :func:`mint_tunnel_serve`, as network-signon.mjs
  ``_mintServeCredentialPersona`` (revision 3): the persona certifies a FRESH
  delegate key per provisioning; ``org`` is the registry's org uuid. Checked
  by ``registry/relay.py _verify_tunnel_hello``. The browser's ``serve:dns-01``
  sibling serves published links, which a host does not make.

Both are issued by idkit's own ``issue_cert``, so their bytes are idkit's.

Renewal is the dashboard's own rule, shared rather than copied:
:func:`renewal_due` is the pure part of ``link_serving_supervisor.
serve_cert_requirement`` (renew once fewer than
:data:`SERVE_CERT_RENEW_BELOW_DAYS` days remain), which the dashboard imports
from here, so a host and a dashboard renew identically.
"""

from __future__ import annotations

import time

from tools.network.clock import FLEET_RUNTIME_DELEGATION_TTL_SECONDS
from tools.network.idkit import DelegationCert, KeyPair, issue_cert
from tools.network.idkit.certs import Subject

FLEET_SYNC_SCOPE = "fleet:sync"
TUNNEL_SERVE_SCOPE = "tunnel:serve"
#: fleet-enrollment.js: ``not_before: Math.max(0, now - 30)``.
FLEET_SYNC_SKEW_S = 30
#: network-signon.mjs ``NOT_BEFORE_SKEW_S``.
TUNNEL_SERVE_SKEW_S = 60
#: network-signon.mjs ``MAX_TTL_S``: the serving credential's 30 days, which
#: the fleet delegation is matched to (clock.py).
TUNNEL_SERVE_TTL_S = 30 * 24 * 3600

#: Renew BEFORE it dies, not after. A credential is replaced once fewer than
#: this many days remain -- half the 30-day lifetime, wide enough that an
#: ordinary irregular unlock falls inside the window, so a renewal never has
#: to begin with an outage. (Moved here from link_serving_supervisor, which
#: imports it, so the host and the dashboard share one rule.)
SERVE_CERT_RENEW_BELOW_DAYS = 20


def _now(now) -> int:
    return int(time.time() if now is None else now)


def mint_fleet_sync(persona: KeyPair, serving_pub: str, genesis_id: str, *,
                    now: int | None = None) -> DelegationCert:
    """The persona's ``fleet:sync`` certificate over its serving machine key
    in the organization whose ledger genesis is *genesis_id*."""
    at = _now(now)
    return issue_cert(persona, serving_pub, scope=[FLEET_SYNC_SCOPE], org=genesis_id,
                      subject=Subject("persona", persona.public_hex),
                      not_before=max(0, at - FLEET_SYNC_SKEW_S),
                      not_after=at + FLEET_RUNTIME_DELEGATION_TTL_SECONDS)


def mint_tunnel_serve(persona: KeyPair, org_uuid: str, *,
                      now: int | None = None) -> tuple[KeyPair, DelegationCert]:
    """A fresh serving delegate and the persona's ``tunnel:serve``
    certificate over it, for the organization the registry knows as
    *org_uuid*. A new delegate every time: a serving child is never
    reissued (network_routes' fresh-key-per-provisioning contract)."""
    at = _now(now)
    delegate = KeyPair.generate()
    cert = issue_cert(persona, delegate.public_hex, scope=[TUNNEL_SERVE_SCOPE], org=org_uuid,
                      subject=Subject("persona", persona.public_hex),
                      not_before=at - TUNNEL_SERVE_SKEW_S,
                      not_after=at + TUNNEL_SERVE_TTL_S)
    return delegate, cert


def renewal_due(not_after: int, *, now: float | None = None) -> bool:
    """Whether a serving credential that expires at *not_after* is due for
    renewal: fewer than :data:`SERVE_CERT_RENEW_BELOW_DAYS` days remain
    (expired included)."""
    now = time.time() if now is None else now
    return (not_after - int(now)) / 86400.0 < SERVE_CERT_RENEW_BELOW_DAYS


def needs_renewal(cert: DelegationCert, *, now: float | None = None) -> bool:
    """:func:`renewal_due` for *cert*."""
    return renewal_due(cert.not_after, now=now)
