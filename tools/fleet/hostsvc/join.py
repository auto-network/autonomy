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

Once admitted, the host asks the same channel for the organization's
``bootstrap`` material (every ledger event, the registry binding, the
sponsor's adopted checkpoint), verifies it exactly as a dashboard's install
does (``tools.network.ledger.install.verify_bootstrap``), and keeps it. That
is the host's first copy of the ledger, and where it learns the registry it
connects to.

What the host has joined is one directory per organization under
:data:`ORGS_DIR`, named by the organization's genesis id (the hash of its
first ledger event, which no other organization can present): ``ledger.db``
(a ``LedgerStore`` of the verified events) and ``org.json`` (the record
:func:`joined` returns). Facts about this machine, never replicated.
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
#: One ``<genesis id>/`` per organization this host has joined.
ORGS_DIR = "/var/lib/autonomy-hostsvc/orgs"
LEDGER_FILE = "ledger.db"
RECORD_FILE = "org.json"
#: The invitation code this host joined with (key-bound: no bearer), kept
#: 0600 and used for one thing only: catching up with the organization's
#: ledger over that join link when the host has no tunnel to pull through
#: (org_serving.HostOrgServing.catch_up_over_link; auto-jydk0). The link
#: answers bootstrap to this host's admitted persona for as long as it lives,
#: which is until its invitation's expiry.
LINK_FILE = "link.json"

NOT_KEY_BOUND = "invite-not-key-bound"
NOT_HOST_ROLE = "invite-not-host-role"
WRONG_KEY = "invite-names-another-key"
NOT_ADMITTED = "claim-not-admitted"
BOOTSTRAP_REFUSED = "bootstrap-refused"
BOOTSTRAP_REJECTED = "bootstrap-rejected"
#: The join channel's code does not import on this machine (an image built
#: without one of its modules): not a network failure, and no retry fixes it.
TRANSPORT_MISSING = "join-transport-missing"
#: A step of the join channel failed (node_join.ChannelFailed: the step and
#: the exception's class).
CHANNEL_FAILED = "join-channel-failed"
#: The invitation was consumed, and not by this host's persona.
CLAIMED_BY_ANOTHER = "invite-claimed-by-another"
#: A module this host image does not carry (the image's build should have
#: failed instead; the smoke check is meant to catch it).
MODULE_MISSING = "host-module-missing"
#: claim_service.context's reason for an invitation already consumed.
_ALREADY_CLAIMED = "invite-already-claimed"


class _Answered:
    """A transport that has already answered: hands *reply* to code that
    asks for it (node_join._context), so the context is requested once."""

    def __init__(self, reply):
        self.reply = reply

    def request(self, _payload: dict) -> dict:
        return self.reply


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
    first = transport.request({"v": 1, "op": "context"})
    if (isinstance(first, dict) and first.get("status") == "gone"
            and first.get("reason") == _ALREADY_CLAIMED):
        return _resume(invitation, transport, first, persona_for=persona_for)
    context = node_join._context(_Answered(first), invitation)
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


def _resume(invitation: Invitation, transport: node_join.JoinTransport, gone: dict, *,
            persona_for) -> node_join.JoinOutcome:
    """An invitation already claimed: this host's own claim when the
    organization says this persona is admitted (an earlier run admitted it
    and stopped before recording, as the third join on SJC-3 did), so the
    join finishes with bootstrap and record. Anyone else's claim is refused.
    The genesis id comes from the consumed invitation's context."""
    genesis_id = gone.get("genesis_id")
    if not isinstance(genesis_id, str):
        raise HostJoinRefused(CLAIMED_BY_ANOTHER, "the invitation was already claimed")
    persona = persona_for(genesis_id)
    status = transport.request({"v": 1, "op": "status", "persona_pub": persona.public_hex})
    if not isinstance(status, dict) or status.get("status") != "admitted":
        raise HostJoinRefused(CLAIMED_BY_ANOTHER,
                              "the invitation was already claimed, and not by this host")
    # The role is checked where it is proved: bootstrap refuses a ledger that
    # gives this persona anything but the host role.
    return node_join.JoinOutcome(
        state=node_join.ADMITTED, org=invitation.org, invite_ref=invitation.invite_ref,
        persona_pub=persona.public_hex, genesis_id=genesis_id, granted_role=HOST_ROLE,
        detail=f"already admitted to {invitation.org}; finishing the install")


def bootstrap(invitation: Invitation, transport: node_join.JoinTransport, *, persona,
              genesis_id: str):
    """The organization's verified install material for the admitted *persona*:
    ``(VerifiedBootstrap, the last reply)``. The reply's ``checkpoint`` is a
    hint the organization served, not verified here.
    """
    from tools.network.ledger import LedgerError
    from tools.network.ledger.install import bootstrap_statement, verify_bootstrap

    statement = bootstrap_statement(genesis_id, invitation.invite_ref, persona.public_hex)
    proof = persona.sign_hex(statement)
    wires: list[str] = []
    while True:
        reply = transport.request({"v": 1, "op": "bootstrap", "persona_pub": persona.public_hex,
                                   "proof": proof, "after": len(wires)})
        if reply.get("status") != "ok" or not isinstance(reply.get("events"), list):
            raise HostJoinRefused(BOOTSTRAP_REFUSED,
                                  f"the organization answered {reply.get('status')!r}")
        wires += reply["events"]
        if not reply.get("more"):
            break
        if not reply["events"]:
            raise HostJoinRefused(BOOTSTRAP_REFUSED, "the organization served an empty page")
    binding = reply.get("binding")
    if not isinstance(binding, dict):
        raise HostJoinRefused(BOOTSTRAP_REJECTED, "the organization served no registry binding")
    try:
        verified = verify_bootstrap(wires, org_uuid=invitation.org, genesis_id=genesis_id,
                                    persona_pub=persona.public_hex, binding=binding)
    except (LedgerError, ValueError, TypeError, KeyError) as e:
        raise HostJoinRefused(BOOTSTRAP_REJECTED, str(e)) from None
    member = verified.state.members.get(persona.public_hex)
    if member is None or set(member.roles) != {HOST_ROLE}:
        raise HostJoinRefused(BOOTSTRAP_REJECTED, "the ledger gives this host another role")
    return verified, reply


def org_dir(genesis_id: str, directory: str = ORGS_DIR) -> str:
    return os.path.join(directory, genesis_id)


def ledger_path(genesis_id: str, directory: str = ORGS_DIR) -> str:
    """The organization's ``LedgerStore`` on this host."""
    return os.path.join(org_dir(genesis_id, directory), LEDGER_FILE)


def store_events(verified, path: str) -> int:
    """Append the verified events the LedgerStore at *path* lacks; returns
    how many."""
    from tools.network.ledger import LedgerStore

    with LedgerStore(path) as store:
        known = {event.event_id for event in store.events()}
        new = [e for e in verified.events if e.event_id not in known]
        if new:
            store.append_bundle(new)
            store.refresh_projections(now=max(e.hlc.ts for e in verified.events))
        return len(new)


def write_link(genesis_id: str, code: str, directory: str = ORGS_DIR) -> None:
    """Keep the join's invitation code (0600; see :data:`LINK_FILE`)."""
    path = os.path.join(org_dir(genesis_id, directory), LINK_FILE)
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as fh:
        json.dump({"invitation": code}, fh)
    os.replace(tmp, path)


def read_link(genesis_id: str, directory: str = ORGS_DIR) -> str | None:
    """The kept invitation code, or None when no link file exists (a host
    joined before links were kept). Any other failure to read it raises:
    an unreadable or malformed file is not an absent one."""
    try:
        with open(os.path.join(org_dir(genesis_id, directory), LINK_FILE)) as fh:
            data = json.load(fh)
    except FileNotFoundError:
        return None
    code = data.get("invitation") if isinstance(data, dict) else None
    if not isinstance(code, str):
        raise ValueError(f"{LINK_FILE} carries no invitation code")
    return code


def record(outcome: node_join.JoinOutcome, verified, reply: dict, *, serving_pub: str,
           machine_id: str, directory: str = ORGS_DIR,
           invitation_code: str | None = None) -> dict:
    """Store the verified ledger, the join link's code when given, and the
    organization's record; returns the record."""
    home = org_dir(outcome.genesis_id, directory)
    os.makedirs(home, mode=0o700, exist_ok=True)
    os.chmod(directory, 0o700)
    store_events(verified, ledger_path(outcome.genesis_id, directory))
    if invitation_code is not None:
        write_link(outcome.genesis_id, invitation_code, directory)
    row = {"org": outcome.org, "stable_id": verified.stable_id,
           "genesis_id": outcome.genesis_id, "root_pub": verified.root_pub,
           "registry_url": verified.registry_url, "persona_pub": outcome.persona_pub,
           "serving_pub": serving_pub, "machine_id": machine_id,
           "invite_ref": outcome.invite_ref, "role": outcome.granted_role,
           "checkpoint": reply.get("checkpoint"),
           # What the organization said of the checkpoint its admission of
           # this host published (the submit reply), kept for diagnosis.
           "submit_checkpoint": outcome.checkpoint}
    path = os.path.join(home, RECORD_FILE)
    tmp = f"{path}.{os.getpid()}.tmp"
    with open(tmp, "w") as fh:
        json.dump(row, fh, sort_keys=True)
    os.replace(tmp, path)
    return row


def joined(directory: str = ORGS_DIR) -> list[dict]:
    """The record of each organization this host has joined, by genesis id."""
    try:
        names = sorted(os.listdir(directory))
    except FileNotFoundError:
        return []
    out = []
    for name in names:
        path = os.path.join(directory, name, RECORD_FILE)
        if os.path.isfile(path):
            with open(path) as fh:
                out.append(json.load(fh))
    return out


def run(code: str, *, transport_for=node_join.production_transport,
        identity_dir: str | None = None, orgs_dir: str = ORGS_DIR) -> tuple[int, dict]:
    """``hostsvc join --invitation CODE``: ``(exit code, the object to print)``.

    Decodes the invitation, claims it as this host's identity
    (``identity.ensure``), fetches and verifies the organization's bootstrap
    material, and stores the ledger and the organization's record. Every refusal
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
        transport = transport_for(invitation)
        outcome = join(invitation, transport, persona_for=host.persona,
                       serving_pub_for=lambda g: host.serving(g).public_hex,
                       machine_id=host.machine_id)
        serving_pub = host.serving(outcome.genesis_id).public_hex
        verified, reply = bootstrap(invitation, transport,
                                    persona=host.persona(outcome.genesis_id),
                                    genesis_id=outcome.genesis_id)
        row = record(outcome, verified, reply, serving_pub=serving_pub,
                     machine_id=host.machine_id, directory=orgs_dir, invitation_code=code)
    except identity.IdentityError as e:
        return 1, {"ok": False, "refusal": e.code, "detail": e.detail}
    except HostJoinRefused as e:
        return 1, {"ok": False, "refusal": e.code, "detail": e.detail}
    except node_join.ChannelFailed as e:
        return 1, {"ok": False, "refusal": CHANNEL_FAILED, "step": e.step, "cause": e.cause,
                   "detail": str(e)}
    except node_join.TransportMissing as e:
        return 1, {"ok": False, "refusal": TRANSPORT_MISSING, "detail": str(e)}
    except node_join.JoinError as e:
        return 1, {"ok": False, "refusal": "join-failed", "detail": str(e)}
    except ImportError as e:
        # Never a raw traceback: the module this image lacks, by name.
        return 1, {"ok": False, "refusal": MODULE_MISSING,
                   "detail": f"this host image has no module {e.name!r}"}
    return 0, {"ok": True, "org": row["org"], "genesis_id": row["genesis_id"],
               "persona_pub": row["persona_pub"], "serving_pub": row["serving_pub"],
               "machine_id": row["machine_id"], "role": row["role"],
               "registry_url": row["registry_url"],
               "submit_checkpoint": row["submit_checkpoint"]}
