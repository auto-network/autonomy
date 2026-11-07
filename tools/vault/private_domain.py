"""A member's private view of the organization: its private groups, held in RAM.

A private group's whole record travels as rows of the org's envelope pool
(``autonomy.org.private-envelope``, B2), and nothing for its storage domain
is written to the replicated ``keycontrol_*`` or ``vault_content_*`` tables
(design of record graph://912cc9da-fb3 §2b). This module is the member-side
end of that: one :class:`PrivateView` per organization per sign-in, built
from the member's org KEM keys and kept beside them for the life of the
process, so no plaintext catalog of the groups is ever written to disk.

A view trial-decrypts the pool (one ``PoolReader`` per held KEM key) and
routes what opens:

- log events join the public ledger in an augmented one
  (``private_log.augmented_ledger``), whose fold carries the private groups;
- key-control records (descriptors, bridges, grants) go into an in-memory
  :class:`KeyControlStore`, descriptors through the real acceptance at the
  augmented seams;
- content objects go into an in-memory content store;
- secured-layer generation rows are kept, signature verified, for
  ``org_secured_layer``.

Every row whose epoch statement verifies is offered; the inner records are
signed and judged by the fold and acceptance (coordinator ruling R3). Epoch
AUTHORITY is applied where it matters: choosing the epoch a write is sealed
under (:meth:`PrivateView.epoch_for_write`).

The sealer, holder, recovery and provisioning paths use a view for private
groups only. The organization's own domain stays on the public seams: an
augmented fold's heads include private event ids, which a non-member could
never fold.
"""

from __future__ import annotations

import base64
import binascii
import functools
import hashlib
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from typing import Callable

from tools.network.idkit import canonical_json
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger.events import Event
from tools.network.storagekit import private_envelope as pe
from tools.network.storagekit import private_pool
from tools.network.storagekit.acceptance import resolve_member_key
from tools.network.storagekit.bridge import ParentBridge
from tools.network.storagekit.capability import CapabilityGrant
from tools.network.storagekit.distribution import provision_missing
from tools.network.storagekit.errors import StorageError
from tools.network.storagekit.groups import group_audience
from tools.network.storagekit.keycontrol import KeyControlStore
from tools.network.storagekit.object_header import ObjectKeyHeader
from tools.network.storagekit.private_log import (
    PRIVATE_EVENT_TYPES,
    augmented_ledger,
    content_entry_payload,
    event_group_id,
    ledger_seams,
)
from tools.network.storagekit.records import parse_canonical, record_id
from tools.network.storagekit.state import StorageStateDescriptor
from tools.vault.db_content_store import DbContentStore, vault_db_path_for
from tools.vault.storage_object import Holdings, parse_locator


def public_ledger(org: str):
    """The organization's replicated ledger, as this machine holds it."""
    with LedgerStore(org_ledger_db_path(org)) as store:
        return store.ledger


def private_groups(fold) -> list:
    """The ids of *fold*'s groups chartered private, sorted."""
    return sorted(gid for gid, view in fold.groups.items()
                  if view.charter.visibility == "private")


def is_private_group(fold, group_id) -> bool:
    view = fold.groups.get(group_id)
    return view is not None and view.charter.visibility == "private"


def _roster_personas(fold, group_id: str) -> frozenset:
    """Managers ∪ members of *group_id* in *fold*, as personas: the set every
    epoch of the group must be sealed to (§2a)."""
    return frozenset(filter(None, map(fold.persona_for_key, fold.group_roster(group_id))))


def content_object_body(header, body: bytes) -> bytes:
    """A CONTENT_OBJECT row's body: the object header and its ciphertext."""
    return canonical_json({"header": header.to_json().decode("utf-8"),
                           "body": base64.b64encode(body).decode("ascii")})


def _advance_items(advance):
    if advance is None:
        return
    yield pe.KEY_CONTROL, advance.descriptor.to_json()
    for bridge in advance.bridges:
        yield pe.KEY_CONTROL, bridge.to_json()
    for grant in advance.grants:
        yield pe.KEY_CONTROL, grant.to_json()


def class_generation_body(record: dict, signature: str) -> bytes:
    """A CLASS_GENERATION row's body: the persona-signed generation record."""
    return canonical_json({"record": record, "signature": signature})


def row_digest(record: dict, signature: str) -> str:
    """What a content entry names a row by: the SHA-256 of its signed
    plaintext ``{record, signature}`` (a content row's and a generation
    row's alike)."""
    import hashlib

    return hashlib.sha256(row_plaintext(record, signature)).hexdigest()


def _key_control_record(wire: bytes):
    """The descriptor, grant or bridge a KEY_CONTROL body carries. The three
    strict parsers accept disjoint field sets, so at most one succeeds."""
    for parse in (StorageStateDescriptor.from_json, CapabilityGrant.from_json,
                  ParentBridge.from_json):
        try:
            return parse(wire)
        except (StorageError, ValueError, TypeError):
            continue
    return None


#: A private row's plaintext under the storage generation: its addressed
#: Settings record and the signature over it (graph://912cc9da-fb3 §2b).
ROW_FIELDS = ("record", "signature")


class ChainMigrationIncomplete(RuntimeError):
    """The migration into the chain cannot be applied: some private content
    row cannot be opened on this dashboard, so its dry run is incomplete."""


class AmbiguousPrivateName(ValueError):
    """A name live in more than one place a reader searches."""


def row_plaintext(record: dict, signature: str) -> bytes:
    return canonical_json({"record": record, "signature": signature})


def stored_form(tier: str, body, *, access=None, policy_class=None):
    """What a VAULTED private row's record carries where an organization row
    carries its locator: the tier, the ``access`` stored on the secret, the
    class a secured body is sealed under, and the body (the value, or the
    secured layer's envelope). A tombstone carries None."""
    if body is None:
        return None
    return {
        "tier": tier,
        "access": access,
        "policy_class_id": policy_class.class_id if policy_class is not None else None,
        "required_policy": policy_class.policy if policy_class is not None else None,
        "body": body,
    }


@dataclass(frozen=True)
class PrivateRow:
    """One opened, signature-verified row of a private group."""

    row_key: str
    group_id: str
    record: dict
    signature: str
    header: object

    set_id = property(lambda self: self.record["set_id"])
    key = property(lambda self: self.record["key"])
    schema_revision = property(lambda self: int(self.record["schema_revision"]))
    payload = property(lambda self: self.record["payload"])
    signing_key = property(lambda self: self.record["signing_key"])
    revision_id = property(lambda self: self.header.revision_id)

    @property
    def tier(self):
        payload = self.payload
        return payload.get("tier") if isinstance(payload, dict) and "body" in payload else None

    def value(self):
        """An audited (or plain) row's payload; a secured row yields its
        ``(SealedContentKey, secured body)`` as an organization locator does."""
        from tools.vault.storage_object import secured_envelope_parts

        payload = self.payload
        if self.tier is None:
            return payload
        if self.tier == "audited":
            return payload["body"]
        return secured_envelope_parts(payload["body"], self.header,
                                     policy_class_id=payload["policy_class_id"],
                                     required_policy=payload["required_policy"])


def causal_heights(events: dict) -> dict:
    """``{event id: causal height}`` of the private events: one more than the
    highest private parent's, 1 for an event no private event precedes. A
    private event's private ancestors are reached only through private
    parents (a public event cites none), so the order this gives extends the
    causal order among private events, and every machine holding the same
    events computes the same heights."""
    heights: dict = {}
    for root in events:
        stack = [root]
        while stack:
            eid = stack[-1]
            if eid in heights:
                stack.pop()
                continue
            parents = [p for p in events[eid].parents if p in events]
            pending = [p for p in parents if p not in heights]
            if pending:
                stack.extend(pending)
                continue
            heights[eid] = 1 + max((heights[p] for p in parents), default=0)
            stack.pop()
    return heights


def entry_rank(heights: dict, eid: str) -> tuple:
    """The sort key of an entry in its slot's order, greatest first:
    greater causal height, then the LOWEST event id (graph://bcb3e06d-a57
    Q3; cf0d6b23 OQ7 = (a)). It extends causality (a descendant is higher)
    and only moves forward as a machine learns entries. No timestamp."""
    return (-heights.get(eid, 0), eid)


class _ContentStores:
    """The holder's content store when a view exists: a private revision is
    found in the view, every other in the scoped database."""

    def __init__(self, private, scoped):
        self._private, self._scoped = private, scoped

    def get_object(self, object_id: str, revision_id: str) -> tuple:
        try:
            return self._private.get_object(object_id, revision_id)
        except StorageError:
            return self._scoped.get_object(object_id, revision_id)

    def object_count(self, storage_state_id: str) -> int:
        return self._scoped.object_count(storage_state_id)


def _locked(method):
    """Run *method* under the view's lock: a view is built at sign-in and
    used by every route's worker thread, and its in-memory stores are one
    connection each."""
    @functools.wraps(method)
    def run(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)
    return run


class PrivateView:
    """One member's private groups in one organization, in RAM.

    *kem_keys* maps the member's org credential ids to their KEM private
    keys (``_VAULT_CACHE["organization_kem_keys"][genesis]``);
    *ledger_provider* returns the organization's public :class:`Ledger`.
    """

    def __init__(self, org: str, kem_keys: dict, *,
                 ledger_provider: "Callable[[], object] | None" = None):
        self.org = org
        self._lock = threading.RLock()
        self._public = ledger_provider or (lambda: public_ledger(org))
        self.readers: dict = {}
        self.add_kem_keys(kem_keys)
        self.key_control = KeyControlStore(":memory:")
        self.content = DbContentStore(":memory:")
        self.events: dict = {}          # event_id -> Event, every private event opened
        self._class_rows: dict = {}     # row key -> (row, signing_key, digest)
        self._arrival: dict = {}        # row key -> position in the pool
        self._key_control_waiting: dict = {}   # row key -> body not yet accepted
        self._key_control_refusals: dict = {}  # row key -> why it was last not accepted
        self._content_rows: dict = {}   # pool row key -> (object_id, revision_id)
        self._row_epochs: dict = {}     # pool row key -> the epoch it is sealed under
        self._invalid: set = set()      # (group_id, digest) of rows that opened but are no row
        # Every content row ever opened, kept after its pool row is deleted: a
        # removal's rewrite re-seals a live value from the view, not the pool
        # (graph://cf0d6b23-7ee R13).
        self._content_seen: dict = {}   # pool row key -> (object_id, revision_id)

    def add_kem_keys(self, kem_keys: dict) -> None:
        for kem_key_id, private in kem_keys.items():
            self.readers.setdefault(kem_key_id, pe.PoolReader(private))

    @property
    def kem_keys(self) -> dict:
        return {kid: reader.kem_private_key for kid, reader in self.readers.items()}

    # -- reading the pool ------------------------------------------------------

    def _pool_rows(self) -> list:
        with closing(sqlite3.connect(vault_db_path_for(self.org))) as conn:
            return private_pool.rows(conn)

    @_locked
    def refresh(self, cache=None, author=None) -> None:
        """Open every pool row that arrived since the last refresh and route
        it. Given the member's key *cache*, also delete the content rows that
        lost their slot (:meth:`delete_superseded`), which removes concurrent
        losers once this view holds the winner's row; given this dashboard's
        storage delegate *author* as well, first rewrite every group with a
        row under a stale epoch (:meth:`rewrite_group`), which finishes an
        interrupted rewrite, moves a late old-epoch row and rewrites a group
        once an organization revoke of its member reaches this view."""
        rows = self._pool_rows()
        self._arrival.update((key, at) for at, (key, _sealed) in enumerate(rows))
        # A content row deleted from the pool (a superseded revision,
        # graph://bcb3e06d-a57 Q6) no longer counts here; its entry stays.
        present = {key for key, _sealed in rows}
        for key in [k for k in self._content_rows if k not in present]:
            del self._content_rows[key]
        opened = {}
        for reader in self.readers.values():
            for item in reader.ingest(rows):
                opened.setdefault(item.row_key, item)
        for item in opened.values():
            self._row_epochs.setdefault(item.row_key, item.epoch_id)
            if item.kind == pe.LOG_EVENT:
                self._open_event(item.body)
            elif item.kind == pe.KEY_CONTROL:
                self._key_control_waiting[item.row_key] = item.body
            elif item.kind == pe.CONTENT_OBJECT:
                self._open_content(item.row_key, item.body)
            elif item.kind == pe.CLASS_GENERATION:
                self._open_generation(item.row_key, item.body)
        seams = self.seams()
        self._seed_credentials(seams[0])
        self._accept_key_control(seams)
        if cache is not None and author is not None:
            for group_id in private_groups(seams[0]):
                if self._holds_group(seams[0], group_id):
                    self.rewrite_group(group_id, author, cache)
        if cache is not None:
            self.delete_superseded(cache)

    def _open_event(self, body: bytes) -> None:
        try:
            event = Event.from_json(body)
        except Exception:  # noqa: BLE001 — a body that is not an event is not one
            return
        if event.type in PRIVATE_EVENT_TYPES:
            self.events[event.event_id] = event

    def _open_content(self, row_key: str, body: bytes) -> None:
        try:
            data = parse_canonical(("header", "body"), body)
            header = ObjectKeyHeader.from_json(str(data["header"]).encode("utf-8"))
            self.content.put_object(header, base64.b64decode(str(data["body"]), validate=True))
        except (StorageError, binascii.Error, ValueError, TypeError):
            return
        self._content_rows[row_key] = (header.object_id, header.revision_id)
        self._content_seen[row_key] = (header.object_id, header.revision_id)

    def _open_generation(self, row_key: str, body: bytes) -> None:
        from tools.network.settingskit.envelope import verify_record

        try:
            data = parse_canonical(("record", "signature"), body)
            record = verify_record(data["record"], data["signature"])
            class_id, gen_id = record["key"].split(":", 1)
        except Exception:  # noqa: BLE001 — an unverified row is no row
            return
        self._class_rows[row_key] = ({**record["payload"], "class_id": class_id, "gen_id": gen_id},
                                    record["signing_key"], row_digest(record, data["signature"]))

    @property
    def class_rows(self) -> dict:
        """The opened generation rows in POOL order. A later row naming the
        same generation is that generation extended, so it must follow the
        row it extends; the order rows OPEN in does not give that, because a
        newcomer opens the newest epoch first and walks back."""
        return dict(sorted(self._class_rows.items(), key=lambda kv: self._arrival[kv[0]]))

    def _seed_credentials(self, frontier) -> None:
        """The published KEM credentials of everyone who ever claimed
        membership, from the organization's key control (public records), so
        recipients and recovery resolve here exactly as in the organization's
        store: a member who has since left still opens what they were granted."""
        with KeyControlStore(vault_db_path_for(self.org)) as org_kc:
            for persona in frontier.claimed_personas:
                for credential in org_kc.credentials_for_persona(persona):
                    self.key_control.accept_credential(credential)

    def _accept_key_control(self, seams) -> None:
        """Accept each waiting key-control record into the in-memory store. A
        descriptor whose cited private heads have not been opened yet cannot
        be judged, so it waits for a later refresh: pool rows arrive in any
        order."""
        _frontier, fold_at, ancestry = seams
        for row_key, wire in list(self._key_control_waiting.items()):
            record = _key_control_record(wire)
            try:
                if isinstance(record, StorageStateDescriptor):
                    self.key_control.accept_state(record, fold_at, ancestry)
                elif isinstance(record, CapabilityGrant):
                    self.key_control.accept_grant(record)
                elif isinstance(record, ParentBridge):
                    self.key_control.accept_bridge(record_id(wire), wire)
            except Exception as exc:  # noqa: BLE001 — judged again at the next refresh
                self._key_control_refusals[row_key] = f"{type(exc).__name__}: {str(exc)[:200]}"
                continue
            del self._key_control_waiting[row_key]
            self._key_control_refusals.pop(row_key, None)

    # -- the augmented fold ------------------------------------------------------

    def _foldable_events(self, public, extra=()) -> list:
        """The private events whose parents are all present, transitively: an
        event citing a head this replica has not received waits."""
        known = set(public.all_ids())
        pending = [*self.events.values(), *extra]
        ready = []
        while True:
            now = [e for e in pending if all(p in known for p in e.parents)]
            if not now:
                return ready
            ready.extend(now)
            known.update(e.event_id for e in now)
            pending = [e for e in pending if e.event_id not in known]

    def group_tips(self, group_id: str) -> list:
        """The private events of *group_id* that no other of its own events
        cites: the group's heads, sorted."""
        mine = {eid for eid, event in self.events.items() if event_group_id(event) == group_id}
        cited = {p for eid in mine for p in self.events[eid].parents}
        return sorted(mine - cited)

    def event_parents(self, group_id: "str | None" = None) -> list:
        """The parents a new private event cites (§2a): the organization's
        heads, plus *group_id*'s own heads for an add or remove. Never
        another group's: a member of only this group could not fold it."""
        heads = set(self._public().heads())
        if group_id is not None:
            heads.update(self.group_tips(group_id))
        return sorted(heads)

    def newest_hlc(self, parents):
        """The newest HLC among *parents* (private or public events): a new
        event citing them must exceed it."""
        from tools.network.ledger import HLC

        public = self._public()
        return max(((self.events[p] if p in self.events else public.get(p)).hlc for p in parents),
                   key=lambda h: (h.ts, h.count), default=HLC(0, 0))

    def ledger(self, extra=()):
        public = self._public()
        return augmented_ledger(public, self._foldable_events(public, extra))

    def seams(self, extra=()) -> tuple:
        """``(frontier, fold_at, ancestry)`` over the augmented ledger."""
        return ledger_seams(self.ledger(extra))

    def recover(self, cache) -> int:
        """Load the generation keys this member's grants in the pool open into
        *cache*: the sign-in recovery, run over the view's store."""
        from tools.vault.unlock import recover_organization_generations

        frontier, fold_at, ancestry = self.seams()
        return recover_organization_generations(
            frontier.genesis_id, self.kem_keys, self.key_control, cache, (fold_at, ancestry),
        )

    # -- epochs -------------------------------------------------------------------

    def _authorized_epochs(self, group_id: str, fold_at) -> dict:
        """``{epoch_id: statement}`` of the group's verified epochs whose
        signer resolves to a manager or member, and whose recipients are
        exactly the managers ∪ members, at the heads the statement cites."""
        statements = {}
        for reader in self.readers.values():
            statements.update(reader.statements)
        out = {}
        for epoch_id, statement in statements.items():
            if statement.group_id != group_id:
                continue
            try:
                fold = fold_at(list(statement.cited_heads))
            except Exception:  # noqa: BLE001 — heads this ledger cannot fold
                continue
            if group_id not in fold.groups:
                continue
            roster = fold.group_roster(group_id)
            if resolve_member_key(fold, statement.signer, roster) is None:
                continue
            if set(statement.recipients) == _roster_personas(fold, group_id):
                out[epoch_id] = statement
        return out

    def _epoch_key(self, epoch_id: str) -> bytes:
        for reader in self.readers.values():
            if epoch_id in reader.epoch_keys:
                return reader.epoch_keys[epoch_id]
        raise KeyError(epoch_id)

    @staticmethod
    def _tips(epochs: dict) -> list:
        cited = {s.prev_epoch_id for s in epochs.values()}
        return sorted(eid for eid in epochs if eid not in cited)

    def epoch_for_write(self, group_id: str, seams, author) -> tuple:
        """``(epoch_id, R_e)`` a write for *group_id* is sealed under.

        The epoch rule (§2a): its recipients equal managers ∪ members at the
        writer's frontier, and it is authorized at the heads it cites. A
        removed member cannot meet both: they would be among the recipients
        at the cited heads. With none such, the writer mints one, signed by
        *author* (its storage delegate), chained to an authorized tip.
        """
        from tools.vault.key_sealer import VaultSealerNotReady, member_credentials

        frontier, fold_at, ancestry = seams
        required = _roster_personas(frontier, group_id)
        epochs = self._authorized_epochs(group_id, fold_at)
        usable = sorted(eid for eid, s in epochs.items() if pe.epoch_matches(s, required))
        if usable:
            return usable[0], self._epoch_key(usable[0])
        credentials = member_credentials(
            frontier, frontier.group_roster(group_id), self.key_control, ancestry)
        if {c.persona for c in credentials} != required:
            raise VaultSealerNotReady(
                f"private group {group_id[:12]} has a manager or member with no "
                "published organization credential; its roster key cannot reach them"
            )
        tips = self._tips(epochs)
        minted = pe.mint_epoch(
            author, group_id=group_id, recipients=credentials,
            cited_heads=frontier.heads,
            prev=(tips[0], self._epoch_key(tips[0])) if tips else None,
        )
        for row in minted.rows:
            # Grants, decoys and the bridge are rows of the new epoch: each is
            # locked from its deletion root (graph://912cc9da-fb3 §2(h)).
            private_pool.append(self.org, row, roster_key=minted.roster_key)
        self.refresh()
        return minted.epoch_id, minted.roster_key

    # -- writing the pool ---------------------------------------------------------

    @_locked
    def emit(self, group_id: str, items, author, seams) -> str:
        """Seal each ``(kind, body)`` of *items* under the group's epoch for
        this write and append it; returns the epoch id."""
        epoch_id, roster_key = self.epoch_for_write(group_id, seams, author)
        for kind, body in items:
            private_pool.append(self.org, pe.seal_under_epoch(kind, epoch_id, roster_key, body),
                                roster_key=roster_key)
        return epoch_id

    def emit_event(self, event: Event, author) -> None:
        """Seal one signed private group event (charter, add, remove) into the
        pool, under the epoch of the roster the event itself produces: a
        charter's first epoch is minted for its own roster."""
        group_id = event_group_id(event)
        self.emit(group_id, [(pe.LOG_EVENT, event.to_json())], author, self.seams([event]))
        self.refresh()

    def content_entry(self, group_id: str, digest: str, signer: str, author,
                      object_id: str) -> tuple:
        """The ``(kind, body)`` of the entry that anchors one row in the
        group's chain (auto-9wy3r.1): a ``group.content`` event naming the
        row by its digest and signer and the slot it writes (*object_id*: the
        row's object id, or a class generation's own digest), signed by *author* (this dashboard's
        storage delegate, acting for the same member as the signer), citing
        the organization heads plus the group's own. A row counts only
        through such an entry."""
        from tools.network.clock import now_ms
        from tools.network.ledger import HLC
        from tools.network.ledger.events import make_event

        parents = self.event_parents(group_id)
        # A ledger event's HLC must advance past every parent's: the newest
        # parent's, ticked by this machine's clock (an ordering hint only;
        # nothing about an entry's validity reads it).
        event = make_event(author, content_entry_payload(group_id, digest, signer, object_id),
                           parents,
                           self.newest_hlc(parents).tick(int(now_ms())))
        return pe.LOG_EVENT, event.to_json()

    def publish_row(self, group_id: str, advance, header, body: bytes, author, seams, *,
                    digest: str, signer: str) -> None:
        """Put what one private row's seal made into the pool: the generation
        it minted, if any (descriptor, bridges, grants), its content object,
        and its entry in the group's chain."""
        items = list(_advance_items(advance))
        items.append((pe.CONTENT_OBJECT, content_object_body(header, body)))
        items.append(self.content_entry(group_id, digest, signer, author, header.object_id))
        self.emit(group_id, items, author, seams)
        self.refresh()

    def publish_advance(self, group_id: str, advance, author, seams) -> None:
        """Put a generation minted ahead of its row into the pool now, so no
        later write is sealed under a generation the pool does not carry."""
        if advance is not None:
            self.emit(group_id, list(_advance_items(advance)), author, seams)
            self.refresh()

    def publish_generation(self, class_id: str, record: dict, signature: str, author) -> str:
        """Put one persona-signed secured-layer generation of a private group
        into the pool."""
        epoch_id = self.emit(class_id, [
            (pe.CLASS_GENERATION, class_generation_body(record, signature)),
            # A generation is its own slot: never superseded (older wraps
            # still open older secured values).
            self.content_entry(class_id, row_digest(record, signature), record["signing_key"],
                               author, row_digest(record, signature)),
        ], author, self.seams())
        self.refresh()
        return epoch_id

    @_locked
    def provision(self, grantor, cache) -> int:
        """Crib §15 for the private groups this member is in: grant every
        unprovisioned current member the group's held heads, into the pool.
        Returns how many storage grants were written."""
        from tools.vault.key_sealer import member_credentials

        self.refresh()
        seams = self.seams()
        frontier, fold_at, ancestry = seams
        persisted = 0
        for group_id in private_groups(frontier):
            audience = group_audience(frontier, group_id)
            if resolve_member_key(frontier, grantor.public_hex, audience.members) is None:
                continue
            credentials = member_credentials(frontier, audience.members, self.key_control,
                                             ancestry)
            holdings = Holdings(secrets=cache.secrets, descriptors=self.key_control.states,
                                bridges=list(self.key_control.accepted_bridges()))
            grants = provision_missing(
                grantor, audience.domain_id, audience.members,
                {c.persona: c for c in credentials},
                holdings.usable_heads(audience.domain_id), cache.secrets,
                self.key_control.accepted_grants(), sorted(frontier.heads),
            )
            if not grants:
                continue
            for grant in grants:
                self.key_control.accept_grant(grant)
            self.emit(group_id, [(pe.KEY_CONTROL, g.to_json()) for g in grants], grantor, seams)
            persisted += len(grants)
        self.refresh()
        return persisted

    # -- the group's rows (B4) ----------------------------------------------------

    def _private_domains(self, frontier) -> dict:
        return {view.domain_id: gid for gid, view in frontier.groups.items()
                if view.charter.visibility == "private"}

    def rows(self, cache, frontier=None) -> list:
        """Every row this member opens, signature verified, NOT yet judged:
        each content object of a private group whose storage generation the
        member holds (a manager who is not a member opens none)."""
        return self._open_rows(cache, frontier)[0]

    def _diagnose_state(self, cache, header, seams) -> dict:
        """Why this dashboard cannot open a content row sealed under
        *header*'s storage state, read only and secret-free: the state's
        descriptor here (accepted, waiting with its last refusal, or absent),
        whether its secret is in *cache*, each grant of it (its recipient key
        id, whether this dashboard holds that key, accepted or waiting, and
        for an accepted grant to a held key the acceptance recovery runs),
        and each bridge reaching it from a child state."""
        from tools.vault.unlock import admission_refusal

        _frontier, fold_at, ancestry = seams
        sid = header.storage_state_id
        ours = set(self.kem_keys)
        refusals = self._key_control_refusals
        waiting = [(key, _key_control_record(wire)) for key, wire in self._key_control_waiting.items()]
        descriptor = self.key_control.states.get(sid)
        if descriptor is not None:
            descriptor_status = "accepted"
        else:
            pending = [key for key, rec in waiting
                       if isinstance(rec, StorageStateDescriptor) and rec.state_id == sid]
            descriptor_status = ("waiting: " + refusals.get(pending[0], "not judged yet")
                                 if pending else "absent")
        grants = []
        for grant in self.key_control.accepted_grants():
            if grant.storage_state_id != sid:
                continue
            item = {"recipient_kem_key_id": grant.recipient_kem_key_id,
                    "recipient_held": grant.recipient_kem_key_id in ours, "status": "accepted"}
            if item["recipient_held"] and descriptor is not None:
                refusal = admission_refusal(grant, descriptor, self.key_control, fold_at, ancestry)
                item["admission"] = "admitted" if refusal is None else "refused: " + refusal
            grants.append(item)
        for key, rec in waiting:
            if isinstance(rec, CapabilityGrant) and rec.storage_state_id == sid:
                grants.append({"recipient_kem_key_id": rec.recipient_kem_key_id,
                               "recipient_held": rec.recipient_kem_key_id in ours,
                               "status": "waiting: " + refusals.get(key, "not judged yet")})
        bridges = [{"child_state_id": bridge.child_state_id, "status": "accepted",
                    "child_secret_held": bridge.child_state_id in cache.secrets}
                   for bridge in self.key_control.accepted_bridges()
                   if bridge.parent_state_id == sid]
        bridges += [{"child_state_id": rec.child_state_id,
                     "status": "waiting: " + refusals.get(key, "not judged yet"),
                     "child_secret_held": rec.child_state_id in cache.secrets}
                    for key, rec in waiting
                    if isinstance(rec, ParentBridge) and rec.parent_state_id == sid]
        return {"storage_state_id": sid, "domain_id": header.domain_id,
                "descriptor": descriptor_status, "secret_held": sid in cache.secrets,
                "held_kem_key_ids": sorted(ours), "grants": grants, "bridges_to": bridges}

    def _open_rows(self, cache, frontier=None, *, seen: bool = False) -> tuple:
        """``(rows, unopened)``: the rows :meth:`rows` returns, and
        ``(group_id, row_key, header)`` of each private group's content row whose
        body this dashboard could not open (its storage generation is not in
        *cache*). A row that opens but does not verify is in neither: it is
        no row of the group at all."""
        from tools.network.settingskit.envelope import verify_record
        from tools.vault.storage_object import open_object

        frontier = frontier if frontier is not None else self.seams()[0]
        domains = self._private_domains(frontier)
        holdings = Holdings(secrets=cache.secrets, descriptors=self.key_control.states,
                            bridges=list(self.key_control.accepted_bridges()))
        out, unopened = [], []
        for row_key, (object_id, revision_id) in (
                self._content_seen if seen else self._content_rows).items():
            try:
                header, body = self.content.get_object(object_id, revision_id)
            except Exception:  # noqa: BLE001 — no object, no row
                continue
            group_id = domains.get(header.domain_id)
            if group_id is None:
                continue
            try:
                plaintext = open_object(header, body, holdings)
            except Exception:  # noqa: BLE001 — not opened here: its key is not held
                unopened.append((group_id, row_key, header))
                continue
            try:
                data = parse_canonical(ROW_FIELDS, plaintext)
                record = verify_record(data["record"], data["signature"])
            except Exception:  # noqa: BLE001 — a row that does not verify is no row
                self._invalid.add((group_id, hashlib.sha256(plaintext).hexdigest()))
                continue
            if record["org"] == frontier.genesis_id:
                out.append(PrivateRow(row_key, group_id, record, data["signature"], header))
            else:
                self._invalid.add((group_id, hashlib.sha256(plaintext).hexdigest()))
        return out, unopened

    def _entries(self, frontier) -> dict:
        """``{(group_id, digest, signer): [entry ids]}`` of the content entries
        in effect at *frontier* (the fold's ``group_contents``)."""
        out: dict = {}
        for eid, (group_id, digest, signer, _member, _object) in frontier.group_contents.items():
            out.setdefault((group_id, digest, signer), []).append(eid)
        return out

    def _slots(self, cache, *, seen: bool = False) -> dict:
        """``{(group_id, set_id, key): [(object_id, entries)]}``, best object
        first, each object's ``entries`` a best-first list of
        ``(rank, entry_id, rows)``: the entries in effect naming the object
        and the rows held of each (empty while its row has not arrived).

        A slot is one object: the first write of a name picks a random object
        id and every later write of it reuses the live row's
        (graph://bcb3e06d-a57 Q3). Its live revision is chosen over ENTRIES,
        deletion markers included: among the entries in effect naming the
        object (the fold's ``group_contents``), the one of greatest causal
        height, then lowest event id (:func:`entry_rank`). A held row the
        signer rules refuse at its entry's ancestry (``private_row_refused``)
        does not count, and nor does its entry; nor does an entry whose row
        opened here but does not verify. Two objects of one name (two
        machines first-writing it concurrently) are merged by the same
        order. An object no held row names is unknown here and absent."""
        from tools.network.settingskit.authority import private_row_refused

        frontier, fold_at, _ancestry = self.seams()
        heights = causal_heights(self.events)
        held: dict = {}
        for row in self._open_rows(cache, frontier, seen=seen)[0]:
            held.setdefault((row.group_id, row_digest(row.record, row.signature),
                             row.signing_key, row.header.object_id), []).append(row)
        folds: dict = {}
        objects: dict = {}
        for eid, (group_id, digest, signer, _member, object_id) in frontier.group_contents.items():
            if (group_id, digest) in self._invalid:
                continue                       # its row is here and is no row: no pending
            rows = held.get((group_id, digest, signer, object_id), [])
            if rows:
                at = tuple(sorted(self.events[eid].parents))
                if at not in folds:
                    folds[at] = fold_at(list(at))
                rows = [r for r in rows if private_row_refused(
                    folds[at], group_id=group_id, set_id=r.set_id,
                    schema_revision=r.schema_revision, key=r.key, signing_key=r.signing_key,
                ) is None]
                if not rows:
                    continue
            objects.setdefault((group_id, object_id), []).append((entry_rank(heights, eid), eid, rows))
        names: dict = {}
        for (group_id, object_id), entries in objects.items():
            entries.sort(key=lambda e: e[0])
            named = [r for _rank, _eid, rows in entries for r in rows]
            if named:
                names.setdefault((group_id, named[0].set_id, named[0].key), []).append(
                    (object_id, entries))
        for ranked in names.values():
            ranked.sort(key=lambda o: o[1][0][0])
        return names

    def judge(self, cache) -> dict:
        """The live revision of every ``(group_id, set_id, key)``, a tombstone
        included, at the member's current augmented fold (auto-9wy3r.1): the
        row of the slot's winning entry (:meth:`_slots`). A slot whose winning
        entry's row has not arrived here is pending and absent: never an
        older row. A row with no entry in effect does not count."""
        out = {}
        for name, ranked in self._slots(cache).items():
            _rank, _eid, rows = ranked[0][1][0]
            if rows:
                out[name] = rows[0]
        return out

    def slot_object(self, cache, group_id: str, set_id: str, key: str) -> "str | None":
        """The object id a new write of ``(set_id, key)`` in *group_id*
        reuses: the winning object of the name, or None for a first write."""
        ranked = self._slots(cache).get((group_id, set_id, key))
        return ranked[0][0] if ranked else None

    @_locked
    def delete_superseded(self, cache) -> int:
        """Delete every held content row that lost its slot, each with its
        own epoch's deletion key (graph://bcb3e06d-a57 Q6, cf0d6b23 R11): only
        where this view holds a row of the slot's winning entry, so a row is
        deleted only by a machine that stores a row of an entry outranking
        it. The losing entries stay, as deletion markers. Returns how many
        rows were deleted."""
        frontier = self.seams()[0]
        doomed = []
        for ranked in self._slots(cache).values():
            (_object, entries), losing_objects = ranked[0], ranked[1:]
            if not entries[0][2]:
                continue                       # the winner's row is not here
            # Only rows whose OWN entry is known and outranked: a row whose
            # entry has not arrived may be a newer write in flight.
            keep = {r.row_key for r in entries[0][2]}
            doomed += [r.row_key for _rank, _eid, rows in entries[1:] for r in rows
                       if r.row_key not in keep]
            doomed += [r.row_key for _obj, others in losing_objects
                       for _rank, _eid, rows in others for r in rows if r.row_key not in keep]
        deleted = private_pool.delete_rows(
            self.org, [(row_key, self._epoch_key(self._row_epochs[row_key]))
                       for row_key in dict.fromkeys(doomed)],
            genesis_id=frontier.genesis_id) if doomed else 0
        if deleted:
            self.refresh()
        return deleted

    # -- the rewrite on removal (graph://cf0d6b23-7ee §8) --------------------------

    def _holds_group(self, frontier, group_id: str) -> bool:
        """Whether this view holds the group's current epoch: it is a
        manager or member there and has opened an epoch of the group."""
        return any(st.group_id == group_id for reader in self.readers.values()
                   for st in reader.statements.values())

    def _group_epochs(self, group_id: str) -> tuple:
        """``(statements, keys, opened)`` of *group_id* across this view's
        readers: ``{epoch_id: statement}``, ``{epoch_id: R_e}``, and
        ``{row key: Opened}`` of every row of the group ever opened."""
        statements, keys, opened = {}, {}, {}
        for reader in self.readers.values():
            for eid, st in reader.statements.items():
                if st.group_id == group_id:
                    statements[eid] = st
                    if eid in reader.epoch_keys:
                        keys[eid] = reader.epoch_keys[eid]
            # An epoch a completed rewrite left without its statement is still
            # known by its key, through the bridge of the epoch after it.
            frontier = [st.prev_epoch_id for st in statements.values() if st.prev_epoch_id]
            while frontier:
                eid = frontier.pop()
                if eid in keys or eid not in reader.epoch_keys:
                    continue
                keys[eid] = reader.epoch_keys[eid]
                if eid in reader.statements and reader.statements[eid].prev_epoch_id:
                    frontier.append(reader.statements[eid].prev_epoch_id)
            for row_key, item in reader.opened.items():
                if item.epoch_id in statements:
                    opened.setdefault(row_key, item)
        return statements, keys, opened

    def _stale_rows(self, group_id: str) -> dict:
        """``{row key: epoch id}`` of every pool row of the group under an
        epoch other than a current one (whose recipients are exactly the
        group's managers and members at this view's frontier), found by its
        lock, so grants this view cannot open and decoys are found too;
        empty unless one of those epochs is STALE: a recipient of it is no
        longer a manager or member (graph://cf0d6b23-7ee §8). An add leaves
        older epochs behind that are not stale, and rewrites nothing."""
        frontier = self.seams()[0]
        required = _roster_personas(frontier, group_id)
        statements, keys, _opened = self._group_epochs(group_id)
        current = {eid for eid, st in statements.items() if pe.epoch_matches(st, required)}

        def stale(eid):
            # A recipient left, or a completed rewrite already deleted its
            # statement (its rows are leftovers: a late or re-injected row).
            st = statements.get(eid)
            return st is None or bool(set(st.recipients) - required)

        old = {eid: private_pool.deletion_root(k) for eid, k in keys.items() if eid not in current}
        if not any(stale(eid) for eid in old):
            return {}
        with closing(sqlite3.connect(vault_db_path_for(self.org))) as conn:
            locks = private_pool.locks(conn)
        found = {}
        for row_key, lock in locks.items():
            for eid, root in old.items():
                if private_pool.lock_under_root(root, row_key) == lock:
                    found[row_key] = eid
                    break
        if not any(stale(eid) for eid in set(found.values())):
            return {}                          # every stale epoch's rows are gone already
        return found

    @_locked
    def rewrite_group(self, group_id: str, author, cache) -> int:
        """Rewrite *group_id* when a row of it lies under a stale epoch, one
        whose recipients include someone no longer a manager or member
        (graph://cf0d6b23-7ee §8 steps 1-4; registry ``group.rewrite``).

        Every item of the group under another epoch is re-sealed, body for
        body, under the current epoch with a fresh row key and a lock from
        that epoch's deletion root, in pool order, skipping one already
        there: every log event, every key-control row, every class
        generation, each slot's live revision (judged over every content row
        this view has opened, so a value whose old row was already deleted is
        still copied) and every content row this view cannot open. Old grants
        and bridges are not copied: the current epoch's replace them. Only
        once every copy is in this store is each row under another epoch
        deleted, with its own lock. Nothing is re-signed. Returns the number
        of rows deleted; 0 when nothing was stale."""
        if not self._stale_rows(group_id):
            return 0
        seams = self.seams()
        epoch_id, roster_key = self.epoch_for_write(group_id, seams, author)
        statements, _keys, opened = self._group_epochs(group_id)
        present = {(item.kind, item.body) for item in opened.values() if item.epoch_id == epoch_id}
        live = {row.row_key for ranked in self._slots(cache, seen=True).values()
                for row in ranked[0][1][0][2]}
        decided = set(self._content_seen) - set(self._unopened_content(cache))
        copies = []
        for row_key, item in sorted(opened.items(),
                                    key=lambda kv: self._arrival.get(kv[0], 0)):
            if item.epoch_id == epoch_id or item.kind in (pe.ROSTER_GRANT, pe.EPOCH_BRIDGE):
                continue
            if item.kind == pe.CONTENT_OBJECT and row_key in decided and row_key not in live:
                continue                       # superseded, or no row: not copied
            if (item.kind, item.body) in present:
                continue
            present.add((item.kind, item.body))
            copies.append(pe.seal_under_epoch(item.kind, epoch_id, roster_key, item.body))
        for sealed in copies:
            private_pool.append(self.org, sealed, roster_key=roster_key)
        self.refresh()
        frontier = self.seams()[0]
        stale = self._stale_rows(group_id)
        _statements, keys, _opened = self._group_epochs(group_id)
        deleted = private_pool.delete_rows(
            self.org, [(row_key, keys[eid]) for row_key, eid in stale.items()],
            genesis_id=frontier.genesis_id)
        self.refresh()
        return deleted

    def _unopened_content(self, cache) -> list:
        """Row keys of content rows this view holds but cannot open."""
        return [row_key for _gid, row_key, _header in self._open_rows(cache, seen=True)[1]]

    def generation_rows(self, frontier) -> list:
        """``(row, author, entry_id)`` for every secured-layer generation row
        an entry in effect at *frontier* names (its digest and signer), in
        pool order: a generation row counts only through its entry, like any
        row of the group."""
        entries = self._entries(frontier)
        out = []
        for row, author, digest in self.class_rows.values():
            for eid in sorted(entries.get((row["class_id"], digest, author), ())):
                out.append((row, author, eid))
                break
        return out

    # -- the one-time migration into the chain (auto-9wy3r.1) ---------------------

    @_locked
    def chain_migration(self, cache, author, *, apply: bool = False) -> dict:
        """Give every live private row written before content entries existed
        its entry in its group's chain, once; with *apply* False, only say
        what would be written.

        A row that already has an entry is left alone. Of the rows without
        one, a content slot's live revision is the one the rule before entries
        chose (its signer a current member, newest ``signed_at``), and a
        generation is its latest row. An entry is written only for a row this
        dashboard's member signed (*author* is its storage delegate, and an
        entry's author must resolve to the row signer's member); a row another
        current member signed is left for that member's dashboard, and a row
        whose signer is no longer a member gets no entry (it could get no
        valid one). Generations go first, oldest first, so the current one is
        the causal maximum as it was the newest before.

        Returns ``{"member", "apply", "rows": [...]}``, one item per row
        without an entry: its group, kind, name, signer persona and
        ``action``: ``write`` (written when applying), ``other_member``,
        ``signer_not_member`` or ``superseded``; and one ``unopened`` item
        (its group and pool row key) per content row this dashboard cannot
        open, whose entry it therefore cannot judge. While any row is
        unopened the plan is incomplete, and *apply* raises
        :class:`ChainMigrationIncomplete` before writing anything."""
        from tools.network.settingskit.authority import private_row_refused
        from tools.network.storagekit.acceptance import resolve_member_key
        from tools.vault.org_secured_layer import generation_valid

        self.refresh()
        frontier, fold_at, _ancestry = self.seams()
        entries = self._entries(frontier)

        def member_in(group_id, key):
            # A current member of THIS group, not only of the organization: a
            # member removed from the group (still in the organization) gets
            # no entry, and their dashboard writes none.
            if key is None or group_id not in frontier.groups:
                return None
            return resolve_member_key(frontier, key, frontier.group_members(group_id))

        mine_key = author.public_hex if author is not None else None

        def persona_of(key):
            # A member key names its persona; a delegate's is reached up its
            # delegation edges (which a removal from a group leaves in place).
            seen, todo = {key}, [key]
            while todo:
                current = todo.pop(0)
                persona = frontier.persona_for_key(current)
                if persona is not None:
                    return persona
                for parent in frontier.delegation_parents.get(current, ()):
                    if parent not in seen:
                        seen.add(parent)
                        todo.append(parent)
            return None

        def item(group_id, kind, name, signer, action):
            return {"group_id": group_id, "kind": kind, "name": name, "signer": signer,
                    "signer_persona": persona_of(signer), "action": action}

        plan, writes = [], []
        # Generations: the latest row of each generation with no entry.
        latest: dict = {}
        for row, signer, digest in self.class_rows.values():
            if (row["class_id"], digest, signer) not in entries:
                latest[(row["class_id"], row["gen_id"])] = (row, signer, digest)
        for (group_id, gen_id), (row, signer, digest) in sorted(
                latest.items(), key=lambda kv: kv[1][0].get("minted_at") or ""):
            member = member_in(group_id, signer)
            if member is None or not generation_valid(row, signer, fold_at):
                action = "signer_not_member"
            elif member != member_in(group_id, mine_key):
                action = "other_member"
            else:
                action = "write"
                writes.append((group_id, digest, signer, digest))   # its own slot
            plan.append(item(group_id, "generation", gen_id, signer, action))
        content_rows, unopened = self._open_rows(cache, frontier)
        seams = self.seams()
        for group_id, row_key, header in unopened:
            plan.append({"group_id": group_id, "kind": "content", "name": None,
                         "row_key": row_key, "signer": None, "signer_persona": None,
                         "action": "unopened",
                         "diagnosis": self._diagnose_state(cache, header, seams)})
        if apply and unopened:
            raise ChainMigrationIncomplete(
                f"{len(unopened)} private content row(s) cannot be opened on this dashboard "
                "(their storage generations are not held): unlock it fully and run the dry "
                "run again; nothing was written")
        # Content: each slot's live revision under the rule before entries; a
        # slot that already has a counted row keeps it, and its rows with no
        # entry are superseded.
        counted = set(self.judge(cache))
        candidates: dict = {}
        for row in content_rows:
            digest = row_digest(row.record, row.signature)
            if (row.group_id, digest, row.signing_key) in entries:
                continue
            slot = (row.group_id, row.set_id, row.key)
            if slot in counted:
                plan.append(item(row.group_id, "content", f"{row.set_id}/{row.key}",
                                 row.signing_key, "superseded"))
                continue
            if private_row_refused(frontier, group_id=row.group_id, set_id=row.set_id,
                                   schema_revision=row.schema_revision, key=row.key,
                                   signing_key=row.signing_key) is not None:
                plan.append(item(row.group_id, "content", f"{row.set_id}/{row.key}",
                                 row.signing_key, "signer_not_member"))
                continue
            candidates.setdefault(slot, []).append((row, digest))
        for slot, rows in sorted(candidates.items()):
            rows.sort(key=lambda rd: (rd[0].record["signed_at"], rd[0].row_key))
            *older, (live, digest) = rows
            for row, _digest in older:
                plan.append(item(row.group_id, "content", f"{row.set_id}/{row.key}",
                                 row.signing_key, "superseded"))
            if member_in(live.group_id, live.signing_key) != member_in(live.group_id, mine_key):
                plan.append(item(live.group_id, "content", f"{live.set_id}/{live.key}",
                                 live.signing_key, "other_member"))
                continue
            plan.append(item(live.group_id, "content", f"{live.set_id}/{live.key}",
                             live.signing_key, "write"))
            writes.append((live.group_id, digest, live.signing_key, live.header.object_id))
        if apply:
            for group_id, digest, signer, object_id in writes:
                # One at a time, each citing the group's heads after the last.
                self.emit(group_id, [self.content_entry(group_id, digest, signer, author,
                                                        object_id)],
                          author, self.seams())
                self.refresh()
        return {"member": persona_of(mine_key) if mine_key else None,
                "apply": apply, "rows": plan}

    def get(self, cache, set_id: str, key: str, group_id: "str | None" = None):
        """The live revision of ``(set_id, key)`` in this member's private
        groups (in *group_id* only, when given), or None; a tombstone is None.
        A key live in two groups is ambiguous and refused."""
        live = self.judge(cache)
        found = [row for (gid, sid, k), row in live.items()
                 if sid == set_id and k == key and group_id in (None, gid)
                 and row.payload is not None]
        if len(found) > 1:
            raise AmbiguousPrivateName(
                f"{key!r} is defined in {len(found)} private groups: "
                + ", ".join(sorted(r.group_id for r in found)))
        return found[0] if found else None

    def list(self, cache, set_id: str, group_id: "str | None" = None) -> list:
        """The live revisions of *set_id*, tombstones dropped, by key."""
        live = self.judge(cache)
        return sorted((row for (gid, sid, _k), row in live.items()
                       if sid == set_id and group_id in (None, gid) and row.payload is not None),
                      key=lambda r: (r.key, r.group_id))

    # -- the holder's view ----------------------------------------------------------

    def holdings_with(self, scoped_kc, cache) -> Holdings:
        """Holdings over the scoped store's records and this view's."""
        return Holdings(
            secrets=cache.secrets,
            descriptors={**scoped_kc.states, **self.key_control.states},
            bridges=[*scoped_kc.accepted_bridges(), *self.key_control.accepted_bridges()],
        )

    def content_with(self, scoped_content):
        return _ContentStores(self.content, scoped_content)
