"""Secret subgroups: a group event log folded against the parent roster.

A subgroup is a DERIVED FOLD, never a frozen snapshot (design of record
``graph://fe4499fa-0e9``, operator-ratified 2026-08-22): effective
membership is

    replay(group events)  ∩  domain_member_keys(parent fold)

recomputed at read time. The group log stores persona references plus
add/remove events — never captured credentials — and joins the parent
ledger BY REFERENCE AT FOLD TIME. Three properties follow and are pinned
by tests: temporal independence (a person who joined the organization
after the charter can still be added), cascade for free (removal from
the organization removes the person from every group instantly, because
membership is an intersection, not a copy), and the invariant that a
group member who is not an organization member is unrepresentable.

Write-authority is the admission predicate (design Decision 3): version
one implements ``admin-set`` — only a charter-declared admin's signature
makes a valid add/remove; anyone else's record "is simply not a valid
group event" and is skipped at replay, never applied. Content
decryption is the grant set: a group is an :class:`Audience` like the
organization, so the generation/grant/re-mint machinery is unchanged —
only the recipient set, the storage domain and the domain's loss heads
differ (design Decision 2, the single seam).

The records live on the organization ledger as ``group.charter``,
``group.add`` and ``group.remove`` events (decision note
``graph://52d41773-fb9`` §7.1). The fold verifies them with this module
and adds what a record cannot carry — that its author, and a charter's
admins, are current organization members in the event's causal ancestry
— and exposes each group's membership and loss heads
(``FoldState.groups``, ``FoldState.group_members``).

Version-one boundaries, each deliberate:

- New charters are ``private`` (operator 2026-11-02: "Groups should be
  private from the start"; design graph://912cc9da-fb3 §2a). A private
  group's events never enter the replicated organization ledger: a member
  folds them over an augmented ledger (``private_log.augmented_ledger``),
  so ⊆, cascade, concurrent-revoke-outranks and the loss heads below are
  this same fold run by each member. Public charters still verify until the
  public placement is retired (B10); public ledger ingest refuses a private
  charter (:func:`private_charter_payload`).
- Any current organization member may charter. The delegated
  group-creation capability (charter auditable against an org-root
  cert) is the tightening tracked by auto-tjd1c.
- Persona references intersect on the members' CURRENT keys as the
  parent fold reports them. Following a ``member.rekey`` lineage from a
  charter-era key to its successor is a documented follow-up; nothing
  here stores a credential, so rekey never strands ciphertext.
"""

from __future__ import annotations

from dataclasses import dataclass, fields

from tools.network.idkit import KeyPair, canonical_json
from tools.network.idkit import verify_signature as idkit_verify_signature
from tools.network.idkit.errors import IdkitError

from .credentials import domain_member_keys
from .errors import MalformedRecordError, RecordSignatureError
from .records import record_id, signing_input

GROUP_VERSION = 1
CHARTER_DOMAIN = b"autonomy.group.charter.v1\n"
EVENT_DOMAIN = b"autonomy.group.event.v1\n"

_ID_HEX_LEN = 64
_KEY_HEX_LEN = 64
_OPS = ("add", "remove")
#: ``public`` survives only until the public placement is retired (B10).
_VISIBILITIES = ("private", "public")
# Safety-biased tie: at an identical HLC, a remove replays after an add
# for the same subject and therefore wins — mirroring the parent fold's
# concurrent-revoke-outranks-grant rule.
_OP_RANK = {"add": 0, "remove": 1}


def _require_hex(value: object, length: int, what: str) -> str:
    if not isinstance(value, str) or len(value) != length:
        raise MalformedRecordError(f"{what} must be {length} hex chars")
    try:
        bytes.fromhex(value)
    except ValueError as exc:
        raise MalformedRecordError(f"{what} is not hex") from exc
    return value


def _require_hlc(value: object, what: str) -> tuple:
    if (
        not isinstance(value, (list, tuple))
        or len(value) != 2
        or not all(isinstance(x, int) and x >= 0 for x in value)
    ):
        raise MalformedRecordError(f"{what} must be [ts_ms, count] non-negative ints")
    return (value[0], value[1])


@dataclass(frozen=True)
class GroupCharter:
    """The founding record: who may write, starting from whom."""

    version: int
    name: str
    description: str
    visibility: str
    admission: str
    admins: tuple
    initial_members: tuple
    author: str
    created_hlc: tuple
    signature: str

    def _payload(self, *, signed: bool) -> dict:
        payload = {
            "version": self.version,
            "name": self.name,
            "description": self.description,
            "visibility": self.visibility,
            "admission": self.admission,
            "admins": list(self.admins),
            "initial_members": list(self.initial_members),
            "author": self.author,
            "created_hlc": list(self.created_hlc),
        }
        if signed:
            payload["signature"] = self.signature
        return payload

    def signing_input(self) -> bytes:
        return signing_input(CHARTER_DOMAIN, self._payload(signed=False))

    def wire(self) -> bytes:
        return canonical_json(self._payload(signed=True))

    @property
    def charter_id(self) -> str:
        return record_id(self.wire())

    @property
    def group_id(self) -> str:
        """The group's identity IS its signed charter's record id: a copy
        edited by anyone else is another record, so another group."""
        return self.charter_id


@dataclass(frozen=True)
class GroupEvent:
    """One membership change, valid only under its charter's predicate."""

    version: int
    charter_id: str
    op: str
    subject: str
    author: str
    hlc: tuple
    signature: str

    def _payload(self, *, signed: bool) -> dict:
        payload = {
            "version": self.version,
            "charter_id": self.charter_id,
            "op": self.op,
            "subject": self.subject,
            "author": self.author,
            "hlc": list(self.hlc),
        }
        if signed:
            payload["signature"] = self.signature
        return payload

    def signing_input(self) -> bytes:
        return signing_input(EVENT_DOMAIN, self._payload(signed=False))

    def wire(self) -> bytes:
        return canonical_json(self._payload(signed=True))

    @property
    def event_id(self) -> str:
        return record_id(self.wire())


def create_charter(
    author: KeyPair,
    name: str,
    admins,
    initial_members,
    created_hlc,
    description: str = "",
) -> GroupCharter:
    admins = tuple(admins)
    initial_members = tuple(initial_members)
    if not admins:
        raise MalformedRecordError("charter must declare at least one admin")
    for key in (*admins, *initial_members):
        _require_hex(key, _KEY_HEX_LEN, "persona key")
    if not isinstance(name, str) or not name:
        raise MalformedRecordError("charter name must be a non-empty string")
    if not isinstance(description, str):
        raise MalformedRecordError("charter description must be a string")
    unsigned = GroupCharter(
        version=GROUP_VERSION,
        name=name,
        description=description,
        visibility="private",
        admission="admin-set",
        admins=admins,
        initial_members=initial_members,
        author=author.public_hex,
        created_hlc=_require_hlc(created_hlc, "created_hlc"),
        signature="",
    )
    signature = author.sign(unsigned.signing_input()).hex()
    return GroupCharter(**{**_as_dict(unsigned), "signature": signature})


def make_group_event(
    author: KeyPair,
    charter: GroupCharter,
    op: str,
    subject: str,
    hlc,
) -> GroupEvent:
    if op not in _OPS:
        raise MalformedRecordError(f"op must be one of {_OPS}")
    _require_hex(subject, _KEY_HEX_LEN, "subject")
    unsigned = GroupEvent(
        version=GROUP_VERSION,
        charter_id=charter.charter_id,
        op=op,
        subject=subject,
        author=author.public_hex,
        hlc=_require_hlc(hlc, "hlc"),
        signature="",
    )
    signature = author.sign(unsigned.signing_input()).hex()
    return GroupEvent(**{**_as_dict(unsigned), "signature": signature})


def _as_dict(record) -> dict:
    return {f.name: getattr(record, f.name) for f in fields(record)}


def verify_charter(charter: GroupCharter) -> None:
    """Structural and signature validity; authority is checked separately."""
    if charter.version != GROUP_VERSION:
        raise MalformedRecordError("unsupported charter version")
    if charter.visibility not in _VISIBILITIES:
        raise MalformedRecordError(f"visibility must be one of {_VISIBILITIES}")
    if charter.admission != "admin-set":
        raise MalformedRecordError("version one accepts only the admin-set predicate")
    if not charter.admins:
        raise MalformedRecordError("charter must declare at least one admin")
    try:
        idkit_verify_signature(
            charter.author, charter.signature, charter.signing_input()
        )
    except (IdkitError, ValueError) as exc:
        raise RecordSignatureError("charter signature does not verify") from exc


def event_valid(charter: GroupCharter, event: GroupEvent) -> bool:
    """The admission predicate: is this record a group event at all?

    A failing record is not an error to surface — it is simply not a
    valid group event (design Decision 3) and replay skips it. Malformed
    shapes, wrong-charter records, non-admin authors, and
    bad signatures all land here. That the author is still a current
    organization member is the ledger fold's half of the check: it needs
    the event's causal ancestry, which a record alone does not carry.
    """
    try:
        if event.version != GROUP_VERSION or event.op not in _OPS:
            return False
        if event.charter_id != charter.charter_id:
            return False
        if event.author not in charter.admins:
            return False
        _require_hex(event.subject, _KEY_HEX_LEN, "subject")
        _require_hlc(event.hlc, "hlc")
        idkit_verify_signature(
            event.author, event.signature, event.signing_input()
        )
        return True
    except (IdkitError, MalformedRecordError, ValueError):
        return False


def replay_group(charter: GroupCharter, events) -> frozenset:
    """The group's own half of the fold: referenced personas, pre-intersection.

    Deterministic regardless of arrival order: valid events replay
    sorted by (hlc, op rank, event id), last operation per subject wins,
    and a remove outranks an add at an identical HLC (safety bias).
    """
    verify_charter(charter)
    members = set(charter.initial_members)
    valid = [e for e in events if event_valid(charter, e)]
    valid.sort(key=lambda e: (tuple(e.hlc), _OP_RANK[e.op], e.event_id))
    for event in valid:
        if event.op == "add":
            members.add(event.subject)
        else:
            members.discard(event.subject)
    return frozenset(members)


def group_member_keys(fold, charter: GroupCharter, events) -> frozenset:
    """Effective membership: the derived fold's defining intersection."""
    return replay_group(charter, events) & domain_member_keys(fold)


def group_roster_keys(fold, charter: GroupCharter, events) -> frozenset:
    """Managers ∪ members, each a current organization member: the set a
    private group's roster key is sealed to (fe4499fa ratification
    52e5d3c2 item 2). Managers are the charter's admins and need not be
    members; they cascade like members (ratification a9ba1aa9)."""
    return (set(charter.admins) | replay_group(charter, events)) & domain_member_keys(fold)


def group_content_domain_id(genesis_id: str, group_id: str) -> str:
    """The version-one group-content storage-domain identifier.

    ``SHA-256("autonomy/storage-domain/v1" || genesis_id ||
    "group-content" || group_id)`` — mirroring the organization content
    domain's derivation and anchored the same way: on the genesis event
    id (invariant across a ``key.rotate``) plus the group id — the signed
    charter's record id, fixed at chartering and invariant across
    membership churn (the ratified rule that an audience identifier never
    derives from its current member list).
    """
    import hashlib

    _require_hex(genesis_id, _ID_HEX_LEN, "genesis_id")
    _require_hex(group_id, _ID_HEX_LEN, "group_id")
    return hashlib.sha256(
        b"autonomy/storage-domain/v1"
        + genesis_id.encode("ascii")
        + b"group-content"
        + group_id.encode("ascii")
    ).hexdigest()


# -- the records as ledger events ------------------------------------------------------
#
# Charters and group events are organization ledger events (decision note
# graph://52d41773-fb9 §7.1): ``group.charter``, ``group.add`` and
# ``group.remove``, each carrying the signed record above verbatim under
# ``record``. The ledger validates the shape here at parse time; signature,
# admin and current-membership checks are the fold's, so an invalid group event
# still replicates and is marked invalid with a named reason.

CHARTER_EVENT = "group.charter"
EVENT_TYPE_FOR_OP = {"add": "group.add", "remove": "group.remove"}

_CHARTER_FIELDS = frozenset(f.name for f in fields(GroupCharter))
_EVENT_FIELDS = frozenset(f.name for f in fields(GroupEvent))
_SIG_HEX_LEN = 128


def ledger_payload(record) -> dict:
    """The ledger-event payload carrying *record* (a charter or a group event)."""
    if isinstance(record, GroupCharter):
        kind = CHARTER_EVENT
    elif isinstance(record, GroupEvent):
        kind = EVENT_TYPE_FOR_OP[record.op]
    else:
        raise MalformedRecordError("not a group record")
    return {"type": kind, "record": record._payload(signed=True)}


def private_charter_payload(payload: object) -> bool:
    """Whether a ledger-event *payload* is a private group charter, which the
    replicated organization ledger refuses (design graph://912cc9da-fb3
    §2a): a misrouted write must not leak the group. Shape errors are the
    parser's; anything that is not a well-formed charter is not one."""
    if not isinstance(payload, dict) or payload.get("type") != CHARTER_EVENT:
        return False
    record = payload.get("record")
    return isinstance(record, dict) and record.get("visibility") == "private"


def _require_fields(value: object, expected: frozenset, what: str) -> dict:
    if not isinstance(value, dict) or set(value) != expected:
        raise MalformedRecordError(f"{what} must carry exactly {sorted(expected)}")
    return value


def _require_str(value: object, what: str) -> str:
    if not isinstance(value, str):
        raise MalformedRecordError(f"{what} must be a string")
    return value


def _require_keys(value: object, what: str) -> tuple:
    if not isinstance(value, list):
        raise MalformedRecordError(f"{what} must be a list of persona keys")
    return tuple(_require_hex(key, _KEY_HEX_LEN, what) for key in value)


def _require_version(value: object) -> int:
    if type(value) is not int:
        raise MalformedRecordError("version must be an integer")
    return value


def record_from_ledger_payload(payload: dict):
    """The group record a ``group.*`` ledger payload carries; shape only.

    Raises :class:`MalformedRecordError` for anything that is not a
    well-formed record of the payload's type. Says nothing about the
    signature or the author's authority — the fold decides those.
    """
    kind = payload.get("type")
    if set(payload) != {"type", "record"}:
        raise MalformedRecordError(f"{kind} payload must carry exactly type and record")
    raw = payload["record"]
    if kind == CHARTER_EVENT:
        raw = _require_fields(raw, _CHARTER_FIELDS, "charter")
        name = _require_str(raw["name"], "charter name")
        if not name:
            raise MalformedRecordError("charter name must be a non-empty string")
        return GroupCharter(
            version=_require_version(raw["version"]),
            name=name,
            description=_require_str(raw["description"], "charter description"),
            visibility=_require_str(raw["visibility"], "visibility"),
            admission=_require_str(raw["admission"], "admission"),
            admins=_require_keys(raw["admins"], "admins"),
            initial_members=_require_keys(raw["initial_members"], "initial_members"),
            author=_require_hex(raw["author"], _KEY_HEX_LEN, "author"),
            created_hlc=_require_hlc(raw["created_hlc"], "created_hlc"),
            signature=_require_hex(raw["signature"], _SIG_HEX_LEN, "signature"),
        )
    op = next((op for op, name in EVENT_TYPE_FOR_OP.items() if name == kind), None)
    if op is None:
        raise MalformedRecordError(f"{kind!r} is not a group event type")
    raw = _require_fields(raw, _EVENT_FIELDS, "group event")
    if raw["op"] != op:
        raise MalformedRecordError(f"a {kind} event must carry op {op!r}")
    return GroupEvent(
        version=_require_version(raw["version"]),
        charter_id=_require_hex(raw["charter_id"], _ID_HEX_LEN, "charter_id"),
        op=op,
        subject=_require_hex(raw["subject"], _KEY_HEX_LEN, "subject"),
        author=_require_hex(raw["author"], _KEY_HEX_LEN, "author"),
        hlc=_require_hlc(raw["hlc"], "hlc"),
        signature=_require_hex(raw["signature"], _SIG_HEX_LEN, "signature"),
    )


# -- audiences -------------------------------------------------------------------------


@dataclass(frozen=True)
class Audience:
    """Who an organization secret is for (decision note §5.2).

    Either the organization — the implicit audience, membership the
    roster, the organization content domain — or one secret group —
    membership its replayed events ∩ the roster, its own content domain.
    Every storage path takes one of these and nothing else differs: the
    generation, grant, bridge and lazy re-mint machinery is the same.

    ``members`` are current member keys (``domain_member_keys``'s form).
    ``loss_heads`` are the contractions a write to the domain must cover:
    the organization's, plus — for a group — that group's removals.
    """

    domain_id: str
    members: frozenset
    loss_heads: tuple
    group_id: "str | None" = None


def organization_audience(fold) -> Audience:
    from tools.network.ledger.projections import organization_content_domain_id

    return Audience(
        domain_id=organization_content_domain_id(fold.genesis_id),
        members=domain_member_keys(fold),
        loss_heads=tuple(fold.loss_heads),
    )


def group_audience(fold, group_id: str) -> Audience:
    """The audience of a group chartered in *fold*; KeyError when there is none."""
    view = fold.groups[group_id]
    return Audience(
        domain_id=view.domain_id,
        members=fold.group_members(group_id),
        loss_heads=view.loss_heads,
        group_id=group_id,
    )


def audiences(fold) -> tuple:
    """Every audience of the organization: itself, then each chartered group."""
    return (organization_audience(fold),) + tuple(
        group_audience(fold, group_id) for group_id in sorted(fold.groups)
    )


def audience_for_domain(fold, domain_id: str) -> "Audience | None":
    """The audience whose storage domain is *domain_id*, or None."""
    for audience in audiences(fold):
        if audience.domain_id == domain_id:
            return audience
    return None


def resolve_group(fold, to: str) -> str:
    """The group id *to* names: a group id, or a public group name that
    exactly one chartered group carries (graph://52d41773-fb9 §12 item 5,
    decision 8: names need not be unique). An unknown or ambiguous name is
    refused; an ambiguous one names the candidates' ids, so a member can
    pass one of them."""
    if to in fold.groups:
        return to
    matches = sorted(gid for gid, view in fold.groups.items() if view.charter.name == to)
    if not matches:
        raise MalformedRecordError(f"no secret group is named {to!r}")
    if len(matches) > 1:
        raise MalformedRecordError(
            f"{to!r} names {len(matches)} secret groups; pass one of their ids: "
            + ", ".join(matches)
        )
    return matches[0]


def group_orphaned(fold, group_id: str) -> bool:
    """Whether a chartered group is ORPHANED: its fold ∩ roster is empty
    (graph://52d41773-fb9 §5.7), the same answer on every replica."""
    return not fold.group_members(group_id)
