"""The host service joins an organization (bead auto-yhsbs.2; decision
graph://d8214670-eb6 §10 "Admission"; design graph://11b8d0f1-4b0 §1.5).

An administrator mints a key-bound invite naming the host's persona public
key for that organization, with ``granted_role: host``. The host claims it
with its own key over the invitation's join channel: the same ``context``
and ``submit`` requests a person's node sends (``tools/init/join.py``), with
no personal root, no bearer and no ``kem_credential``. A key-bound invite to
a role whose ``claim_requires`` is ``self`` admits on submit, so the host is
a ledger member as soon as the organization answers.

The claim's ``profile`` carries what a member's dashboard needs to call the
host in the organization's scope: ``{kind: "host", machine_id, serving_pub}``.

Two refusals keep the host to its role (register T3 to T6): the invite must
be key-bound, and it must grant ``host`` and nothing else. A bearer invite,
or an invite to any other role, would admit the host as an ordinary member.

What the host has joined is recorded as one file per organization under
:data:`ORGS_DIR`: a fact about this machine, never replicated.
"""

from __future__ import annotations

import json
import os

from tools.init import join as node_join
from tools.network.invitation import Invitation

#: The ledger role a host holds (decision note §7.2).
HOST_ROLE = "host"
#: The ``profile.kind`` of a host's ``member.claim``.
PROFILE_KIND = "host"
#: One ``<org uuid>.json`` per organization this host has joined.
ORGS_DIR = "/var/lib/autonomy-hostsvc/orgs"

NOT_KEY_BOUND = "invite-not-key-bound"
NOT_HOST_ROLE = "invite-not-host-role"
WRONG_KEY = "invite-names-another-key"
NOT_ADMITTED = "claim-not-admitted"


class HostJoinRefused(Exception):
    """The host will not claim this invitation: ``code`` is the typed reason."""

    def __init__(self, code: str, detail: str):
        super().__init__(detail)
        self.code = code
        self.detail = detail


def profile(machine_id: str, serving_pub: str) -> dict:
    """The claim profile a member's dashboard reads the call target from."""
    return {"kind": PROFILE_KIND, "machine_id": machine_id, "serving_pub": serving_pub}


def join(invitation: Invitation, transport: node_join.JoinTransport, *,
         persona_for, serving_pub_for, machine_id: str) -> node_join.JoinOutcome:
    """Claim *invitation* as this host; the admitted outcome, or a refusal.

    *persona_for* and *serving_pub_for* map the organization's genesis id to
    the host's persona :class:`KeyPair` and its serving public key there
    (``identity.HostIdentity.persona`` and ``.serving(...).public_hex``): the
    genesis id is learned from the join channel, so the keys cannot be made
    before it answers.
    """
    from tools.network.ledger import HLC, make_event
    from tools.network.ledger.claims import build_member_claim_payload

    if not invitation.key_bound:
        raise HostJoinRefused(NOT_KEY_BOUND, "a host claims only a key-bound invitation")
    context = node_join._context(transport, invitation)
    node_join.verify_anchor(context, invitation)
    if context["binding"] != "key":
        raise HostJoinRefused(NOT_KEY_BOUND, "the invite event carries a bearer, not a key")
    if context["granted_role"] != HOST_ROLE:
        raise HostJoinRefused(
            NOT_HOST_ROLE, f"the invite grants {context['granted_role']!r}, not {HOST_ROLE!r}")
    genesis_id = context["genesis_id"]
    persona = persona_for(genesis_id)
    payload = build_member_claim_payload(
        persona.public_hex, invitation.invite_ref,
        profile=profile(machine_id, serving_pub_for(genesis_id)))
    ts, _count = context["max_hlc"]
    # Past the organization's newest head, as a joining node's claim is.
    event = make_event(persona, payload, sorted(context["heads"]), HLC(int(ts) + 1_000, 0))
    reply = transport.request({"v": 1, "op": "submit", "event": event.to_json().decode("utf-8")})
    if reply.get("status") == "rejected" and reply.get("reason") == "claim-wrong-key":
        raise HostJoinRefused(WRONG_KEY, "the invite names a key that is not this host's")
    outcome = node_join._outcome_from_submit(
        invitation, persona.public_hex, HOST_ROLE, reply, genesis_id=genesis_id)
    if outcome.state != node_join.ADMITTED:
        raise HostJoinRefused(NOT_ADMITTED, outcome.detail)
    return outcome


def record(outcome: node_join.JoinOutcome, *, serving_pub: str, directory: str = ORGS_DIR) -> str:
    """Write the joined organization's record; returns its path."""
    os.makedirs(directory, mode=0o700, exist_ok=True)
    path = os.path.join(directory, f"{outcome.org}.json")
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        json.dump({"org": outcome.org, "genesis_id": outcome.genesis_id,
                   "persona_pub": outcome.persona_pub, "serving_pub": serving_pub,
                   "invite_ref": outcome.invite_ref, "role": outcome.granted_role},
                  fh, sort_keys=True)
    os.replace(tmp, path)
    return path


def joined(directory: str = ORGS_DIR) -> list[dict]:
    """The organizations this host has joined, by organization id."""
    try:
        names = sorted(n for n in os.listdir(directory) if n.endswith(".json"))
    except FileNotFoundError:
        return []
    out = []
    for name in names:
        with open(os.path.join(directory, name)) as fh:
            out.append(json.load(fh))
    return out


def run(code: str, *, transport_for=node_join.production_transport,
        identity_dir: str | None = None, orgs_dir: str = ORGS_DIR) -> tuple[int, dict]:
    """``hostsvc join --invitation CODE``: ``(exit code, the object to print)``.

    Decodes the invitation, claims it as this host's identity
    (``identity.ensure``), and records the joined organization. Every refusal
    is typed; the invitation code is never echoed.
    """
    from tools.fleet.hostsvc import identity
    from tools.network.invitation import InvitationError, decode_invitation

    try:
        invitation = decode_invitation(code)
    except InvitationError as e:
        return 1, {"ok": False, "refusal": "invitation-invalid", "detail": str(e)}
    try:
        host = identity.ensure(identity_dir)
        outcome = join(invitation, transport_for(invitation), persona_for=host.persona,
                       serving_pub_for=lambda g: host.serving(g).public_hex,
                       machine_id=host.machine_id)
    except identity.IdentityError as e:
        return 1, {"ok": False, "refusal": e.code, "detail": e.detail}
    except HostJoinRefused as e:
        return 1, {"ok": False, "refusal": e.code, "detail": e.detail}
    except node_join.JoinError as e:
        return 1, {"ok": False, "refusal": "join-failed", "detail": str(e)}
    serving_pub = host.serving(outcome.genesis_id).public_hex
    record(outcome, serving_pub=serving_pub, directory=orgs_dir)
    return 0, {"ok": True, "org": outcome.org, "genesis_id": outcome.genesis_id,
               "persona_pub": outcome.persona_pub, "serving_pub": serving_pub,
               "machine_id": host.machine_id, "role": outcome.granted_role}
