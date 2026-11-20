"""The launch grant (design graph://11b8d0f1-4b0 §3.4, §10.4 Contract G;
bead auto-is2mz): the record a member's dashboard signs to authorize one
session on one host.

It is signed by the dashboard's per-organization serving key and carries the
certificate from the member's persona to that key, the chain runner-offer
rows carry (org_session_runner). Canonical JSON, Ed25519, domain-separated
with ``autonomy.network.session-grant.v1\\n``. The dashboard builds it
(:func:`build`); the host service checks it on create and on every later
request to that session (:func:`verify`).

Milestone 1 settlements (§10.4): ``image`` is the workspace's image
reference, which the host maps to its golden disk; ``size`` is one of the
two machine types;
``network_profile`` is ``internet``; ``repos`` is empty (the repository
arrives as a bundle in the launch bundle); there is no revocation yet
(``grant-revoked`` arrives with ``POST /api/host/grants/revoke``).
"""

from __future__ import annotations

import re
import secrets
import time
import uuid
from typing import Any

from tools.network.idkit import DelegationCert, IdkitError, KeyPair, canonical_json
from tools.network.idkit.keys import verify_signature
from tools.network.idkit.errors import ScopeError
from tools.network.idkit.verify import verify_chain, walk_chain

DOMAIN = b"autonomy.network.session-grant.v1\n"
VERSION = 1
#: The certificate scope the serving key holds (the fleet:sync certificate
#: the org channel already carries).
SCOPE = "fleet:sync"
#: §3.4: a grant lasts 24 hours; the dashboard renews it while connected.
LIFETIME_S = 24 * 3600
#: The machine types a host offers (R-SIZE, §10.2).
MACHINE_TYPES = ({"vcpu": 16, "mem_mib": 16384}, {"vcpu": 32, "mem_mib": 32768})
NETWORK_PROFILES = ("internet",)

#: §3.4's formats, checked once here so that everything downstream of a
#: verified grant (the host's dataset and file names) can rely on them:
#: ``session`` is the dashboard's session name (its tmux-name rule,
#: ``server._TMUX_NAME_RE``), ``disk.session_disk_id`` a lowercase uuid (as
#: ``microvm_launch`` mints it), ``image`` a Docker image reference.
SESSION_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")
DISK_ID_RE = re.compile(r"^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$")
_IMAGE_COMPONENT = r"[a-z0-9]+(?:(?:[._]|__|-+)[a-z0-9]+)*"
IMAGE_RE = re.compile(rf"^(?:[A-Za-z0-9.-]+(?::[0-9]+)?/)?{_IMAGE_COMPONENT}(?:/{_IMAGE_COMPONENT})*"
                      r"(?::[A-Za-z0-9_][A-Za-z0-9_.-]{0,127})?(?:@sha256:[0-9a-f]{64})?$")

GRANT_INVALID = "grant-invalid"
GRANT_EXPIRED = "grant-expired"

_FIELDS = ("v", "grant_id", "session", "persona_pub", "org", "dashboard_machine_pub",
           "host_machine_pub", "workspace", "image", "size", "disk",
           "network_profile", "repos", "resume_of", "not_before", "not_after",
           "nonce", "cert_chain", "sig")


class GrantRefused(Exception):
    """A grant that does not authorize the request: ``code`` is the typed
    refusal (``grant-invalid`` or ``grant-expired``)."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def _signing_input(grant: dict[str, Any]) -> bytes:
    return DOMAIN + canonical_json({k: v for k, v in grant.items() if k != "sig"})


def build(serving_key: KeyPair, persona_cert: DelegationCert, *, session: str,
          host_machine_pub: str, workspace: str, image: str,
          size: dict,
          disk: dict, network_profile: str = "internet", resume_of: str | None = None,
          grant_id: str | None = None, now: int | None = None) -> dict[str, Any]:
    """A grant for *session* on *host_machine_pub*, signed by *serving_key*
    (this dashboard's serving key in the organization *persona_cert* is
    for, the certificate's leaf). The grant names the dashboard by that
    key, where the session's relays go in the organization's scope (§3.4,
    auto-yhsbs.6): no personal-fleet machine key appears in a grant. Raises
    :class:`GrantRefused` on a shape the host would refuse."""
    if persona_cert.child_pub != serving_key.public_hex:
        raise _invalid("the persona's certificate is not for this serving key")
    at = int(time.time() if now is None else now)
    grant = {
        "v": VERSION,
        "grant_id": grant_id or str(uuid.uuid4()),
        "session": session,
        "persona_pub": str(persona_cert.subject.id),
        "org": str(persona_cert.org),
        "dashboard_machine_pub": serving_key.public_hex,
        "host_machine_pub": host_machine_pub,
        "workspace": workspace,
        "image": image,
        "size": {"vcpu": int(size["vcpu"]), "mem_mib": int(size["mem_mib"])},
        "disk": {"session_gib": int(disk["session_gib"]),
                 "session_disk_id": str(disk["session_disk_id"]),
                 "scratch_gib": int(disk["scratch_gib"])},
        "network_profile": network_profile,
        "repos": [],
        "resume_of": resume_of,
        "not_before": at,
        "not_after": at + LIFETIME_S,
        "nonce": secrets.token_hex(16),
        "cert_chain": [persona_cert.to_dict()],
    }
    _check_shape(grant, signed=False)
    grant["sig"] = serving_key.sign_hex(_signing_input(grant))
    return grant


def _invalid(detail: str) -> GrantRefused:
    return GrantRefused(GRANT_INVALID, detail)


def _check_shape(grant: Any, *, signed: bool = True) -> None:
    if not isinstance(grant, dict):
        raise _invalid("a grant is an object")
    wanted = set(_FIELDS) if signed else set(_FIELDS) - {"sig"}
    if set(grant) != wanted:
        raise _invalid(f"fields differ from v{VERSION}: "
                       f"{sorted(set(grant) ^ wanted)}")
    if grant["v"] != VERSION:
        raise _invalid(f"version {grant['v']!r} is not {VERSION}")
    for name in ("grant_id", "session", "persona_pub", "org", "dashboard_machine_pub",
                 "host_machine_pub", "workspace", "image", "nonce"):
        if not isinstance(grant[name], str) or not grant[name]:
            raise _invalid(f"{name} must be a non-empty string")
    if not SESSION_RE.match(grant["session"]):
        raise _invalid(f"session {grant['session']!r} is not a session name")
    if len(grant["image"]) > 255 or not IMAGE_RE.match(grant["image"]):
        raise _invalid(f"image {grant['image']!r} is not an image reference")
    if grant["size"] not in MACHINE_TYPES:
        raise _invalid(f"size {grant['size']!r} is not a machine type")
    disk = grant["disk"]
    if not isinstance(disk, dict) or set(disk) != {"session_gib", "session_disk_id", "scratch_gib"} \
            or not all(isinstance(disk[k], int) and disk[k] > 0
                       for k in ("session_gib", "scratch_gib")) \
            or not isinstance(disk["session_disk_id"], str) or not disk["session_disk_id"]:
        raise _invalid("disk must be {session_gib, session_disk_id, scratch_gib}")
    if not DISK_ID_RE.match(disk["session_disk_id"]):
        raise _invalid(f"session_disk_id {disk['session_disk_id']!r} is not a lowercase uuid")
    if grant["network_profile"] not in NETWORK_PROFILES:
        raise _invalid(f"network_profile {grant['network_profile']!r} is not offered")
    if grant["repos"] != []:
        raise _invalid("repos must be empty in milestone 1")
    if grant["resume_of"] is not None and not isinstance(grant["resume_of"], str):
        raise _invalid("resume_of must be a string or null")
    if not all(isinstance(grant[k], int) for k in ("not_before", "not_after")) \
            or grant["not_after"] <= grant["not_before"]:
        raise _invalid("not_before and not_after must be integers, in order")
    if not isinstance(grant["cert_chain"], list) or len(grant["cert_chain"]) != 1:
        raise _invalid("cert_chain must hold the persona's certificate")
    if signed and (not isinstance(grant["sig"], str) or not grant["sig"]):
        raise _invalid("sig must be a non-empty string")


def verify(grant: Any, *, host_machine_pub: str, check_expiry: bool,
           now: int | None = None) -> dict[str, Any]:
    """The grant, when it authorizes a request on the host
    *host_machine_pub*; else raises :class:`GrantRefused`.

    *check_expiry*: True for start and resume, which an expired grant may not
    do; False for every other request to a running session (§3.4: expiry does
    not stop a running VM), which then checks neither the grant's dates nor
    those of its certificate chain.

    Who may present it -- the persona the organization hello proved, a
    current member of the organization -- is :func:`check_caller`'s."""
    _check_shape(grant)
    at = int(time.time() if now is None else now)
    if grant["host_machine_pub"] != host_machine_pub:
        raise _invalid("the grant names another host")
    try:
        cert = DelegationCert.from_dict(grant["cert_chain"][0])
    except (IdkitError, ValueError, TypeError, KeyError):
        raise _invalid("the certificate does not parse") from None
    if cert.subject.kind != "persona" or str(cert.subject.id) != grant["persona_pub"] \
            or str(cert.org) != grant["org"]:
        raise _invalid("the certificate is not the named persona's in the named organization")
    try:
        if check_expiry:
            leaf_pub = verify_chain(cert, grant["persona_pub"], org=grant["org"], now=at,
                                    required_scope=SCOPE).leaf_pub
        else:
            # §3.4: the dates stop a start or a resume, never a running VM,
            # so a request to a running session checks every hop's
            # signature, organization, narrowing and scope, not its dates
            # (the 30-day persona certificate may lapse while it runs).
            leaf = walk_chain(cert, grant["persona_pub"], org=grant["org"],
                              check_time=False)[-1]
            if SCOPE not in leaf.scope:
                raise ScopeError(f"leaf scope {sorted(leaf.scope)} does not include {SCOPE!r}")
            leaf_pub = leaf.child_pub
        # The signer is the certificate's leaf, the dashboard's serving key
        # in the organization, which is also how the grant names the
        # dashboard (auto-yhsbs.6).
        verify_signature(leaf_pub, grant["sig"], _signing_input(grant))
    except IdkitError as exc:
        raise _invalid(f"signature or certificate: {type(exc).__name__}") from None
    if grant["dashboard_machine_pub"] != leaf_pub:
        raise _invalid("the grant names the dashboard by another key than the one that signed it")
    # Two clocks meet here: the dashboard's stamped not_before and this host's
    # *at*. A dashboard clock ahead of the host's by up to MAX_CLOCK_SKEW is
    # tolerated on the start side, as the organization hellos tolerate it
    # (auto-9dgsv); not_after is never extended.
    from tools.network.clock import MAX_CLOCK_SKEW

    if check_expiry and not (grant["not_before"] - MAX_CLOCK_SKEW <= at < grant["not_after"]):
        raise GrantRefused(
            GRANT_EXPIRED,
            f"the grant is outside its validity window (not_before {grant['not_before']}, "
            f"not_after {grant['not_after']}, this host's time {at}, tolerated skew "
            f"{MAX_CLOCK_SKEW}s)")
    return grant


def check_caller(grant: dict[str, Any], *, persona: str, is_member=None) -> None:
    """Refuse *grant* (``grant-invalid``) unless it is the caller's own: its
    persona is the *persona* the organization hello proved, and -- when
    *is_member* (``is_member(org, persona) -> bool`` over the host's fold of
    the organization's ledger) is given -- a current member there
    (auto-yhsbs.6, decision note graph://d8214670-eb6 T7, Q9). A key that
    certifies itself is no member, so its grant is refused. Runs after
    :func:`verify`."""
    if not isinstance(persona, str) or grant.get("persona_pub") != persona:
        raise _invalid("the grant's persona is not the caller's")
    if is_member is not None and not is_member(grant["org"], grant["persona_pub"]):
        raise _invalid("the grant's persona is not a current member of the organization")
