"""SQLite persistence for the registry.

Plain ``sqlite3``, one connection, WAL mode. The store holds *state*, not
*authority*: nothing in these tables grants permission — authorization is
re-derived per request from the delegation chain in the envelope (I4).

Tables:

- ``orgs`` — bindings: org UUID → root pub, recovery policy, TTL state.
- ``rebinds`` — key-continuity audit trail (old root → new root), so
  trust history can attach to *UUID + key-continuity chain* (spec §4.3).
- ``links`` — share-link grants; every row records the certificate
  subject that minted it (I6: promptless ≠ traceless).
- ``revocations`` — verified revocation records, retained only until the
  revoked key's natural expiry (I7); ``purge_expired`` is the sweep.
- ``topic_hints`` / ``topic_bundles`` — the F3 ledger-sync broker path
  (spec §6, L6): per-org topics carrying 32-byte head hints and a
  store-and-forward mailbox of ENCRYPTED event bundles. Both tables are
  T0-blind by construction — they hold topic names, event hashes, sizes,
  and opaque ciphertext; plaintext event bytes never reach this store.
- ``listings`` / ``attestations`` — the L1 listing directory
  (``graph://29ff28a8-b39``): signed listing CARDS keyed
  ``(publisher, name)`` — never bundle bytes — and third-party attestation
  records keyed by subject public key. Listing rows record the publisher's
  bound root at accept time (``root_pub``), which is what the
  key-continuity update rule anchors to. Unlike links, listings survive an
  expiry-reclaim of the org UUID: the chain belongs to the key-continuity,
  not the binding, so a reclaimer can neither extend nor revoke it.
- ``witness_log`` — the F4 equivocation witness (spec §6 role 2, L5): a
  per-``(org, topic)`` APPEND-ONLY, hash-chained log of the head-sets
  members publish. Each row commits to the previous (``prev_id``), so the
  served chain is tamper-evident; the store exposes only append + read,
  never update or delete, which is what "append-only" means at this layer.
  T1-blind like the broker tables — hashes, a publisher pubkey, and a
  timestamp only; it composes with L6 because it never needs a plaintext.

Timestamps are unix seconds unless explicitly named ``*_ms``. They are passed
in by the caller — the store never reads the wall clock, which is what makes
TTL behavior testable.
"""

from __future__ import annotations

import functools
import json
import secrets
import sqlite3
import threading
from dataclasses import dataclass
from typing import Optional

from tools.network.idkit import RevocationRecord, RevocationSet
from tools.network import sqlite_defaults

from .domains import member_label_owner
from .witness import (
    WITNESS_TOPICS,
    build_entry,
    build_entry_v2,
    entry_id as _entry_id,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS orgs (
    org_uuid        TEXT PRIMARY KEY,
    root_pub        TEXT NOT NULL,
    recovery_policy TEXT NOT NULL,
    recovery_pub    TEXT,
    created_at      INTEGER NOT NULL,
    expires_at      INTEGER NOT NULL,
    renewed_at      INTEGER,
    endpoint_hints  TEXT,
    -- Monotonic recovery-policy version. Bumped by every root-signed policy
    -- update AND by rebind (one shared counter), compared-and-swapped so an
    -- old policy envelope cannot be replayed (registry policy-update, F1/F2).
    policy_epoch    INTEGER NOT NULL DEFAULT 0,
    binding_generation TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS rebinds (
    org_uuid     TEXT NOT NULL,
    old_root_pub TEXT NOT NULL,
    new_root_pub TEXT NOT NULL,
    rebound_at   INTEGER NOT NULL
);

-- A rebind signed by the recovery key alone, waiting out its window
-- (auto-4zwwg). One per organization; void once the root or the epoch moves.
CREATE TABLE IF NOT EXISTS pending_rebinds (
    org_uuid        TEXT PRIMARY KEY,
    old_root_pub    TEXT NOT NULL,
    new_root_pub    TEXT NOT NULL,
    recovery_policy TEXT NOT NULL,
    recovery_pub    TEXT,
    policy_epoch    INTEGER NOT NULL,
    declared_at     INTEGER NOT NULL,
    completes_at    INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS links (
    token        TEXT PRIMARY KEY,
    org_uuid     TEXT NOT NULL,
    target_uuid  TEXT NOT NULL,
    target_type  TEXT NOT NULL,
    invite_ref   TEXT,
    meta         TEXT NOT NULL,
    created_at   INTEGER NOT NULL,
    expires_at   INTEGER,
    -- Client-supplied absolute unix-ms expiry for org:join grants. Kept
    -- separate from the legacy relative-TTL unix-seconds column so old rows
    -- and non-join grants retain their exact semantics.
    expires_at_ms INTEGER,
    revoked_at   INTEGER,
    -- signer_pub / subject_id are NULL for org-tunnel grants (register
    -- D19): a link minted over the authenticated tunnel is an act of the
    -- tunnel's org, and the registry never sees a persona on that path.
    signer_pub   TEXT,
    subject_kind TEXT NOT NULL,
    subject_id   TEXT,
    operation_id TEXT,
    -- Serving machine key pub (64 hex) of the ONE tunnel machine that may
    -- serve this link; NULL = org-wide (auto-nh1po). Machine-local target
    -- stores (design/present/mission) are not fleet-synced, so the relay
    -- routes such a link only to the tunnel whose authenticated hello
    -- named this machine.
    serving_machine TEXT,
    -- R (auto-xs9hz): JSON {persona pub (64 hex): newest timestamp_ns} of
    -- the author personas of the rows this link serves, plus the grant.
    -- The relay dials only members whose advertised frontiers cover every
    -- entry. NULL = no requirement recorded (pre-frontier link).
    requires TEXT,
    -- Publisher-minted 32-hex id of the grant row and channel key row on the
    -- publisher's side, sent with create-link and handed to the serving member
    -- at every viewer open (O-C, 2026-09-20). NULL = the token is the id.
    grant_id TEXT
);
CREATE INDEX IF NOT EXISTS idx_links_org ON links (org_uuid);

CREATE TABLE IF NOT EXISTS revocations (
    org_uuid       TEXT NOT NULL,
    revoked_key_id TEXT NOT NULL,
    record         TEXT NOT NULL,
    expires_at     INTEGER NOT NULL,
    PRIMARY KEY (org_uuid, revoked_key_id)
);
CREATE INDEX IF NOT EXISTS idx_revocations_expiry ON revocations (expires_at);

CREATE TABLE IF NOT EXISTS topic_hints (
    org_uuid     TEXT NOT NULL,
    topic        TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    heads        TEXT NOT NULL,
    signer_pub   TEXT NOT NULL,
    published_at INTEGER NOT NULL,
    PRIMARY KEY (org_uuid, topic, seq)
);

CREATE TABLE IF NOT EXISTS topic_bundles (
    org_uuid     TEXT NOT NULL,
    topic        TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    v            INTEGER NOT NULL,
    hashes       TEXT NOT NULL,
    size         INTEGER NOT NULL,
    ciphertext   BLOB NOT NULL,
    signer_pub   TEXT NOT NULL,
    deposited_at INTEGER NOT NULL,
    PRIMARY KEY (org_uuid, topic, seq)
);

CREATE TABLE IF NOT EXISTS listings (
    publisher    TEXT NOT NULL,
    name         TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    listing_id   TEXT NOT NULL,
    prev_id      TEXT,
    version      TEXT NOT NULL,
    bundle_hash  TEXT NOT NULL,
    claim        TEXT NOT NULL,
    root_pub     TEXT NOT NULL,
    signer_pub   TEXT NOT NULL,
    subject_kind TEXT NOT NULL,
    subject_id   TEXT NOT NULL,
    created_at   INTEGER NOT NULL,
    revoked_at   INTEGER,
    PRIMARY KEY (publisher, name, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_listings_id ON listings (listing_id);
CREATE INDEX IF NOT EXISTS idx_listings_name ON listings (name);

-- One row per LOGICAL claim (who says what about whom): a refresh with a
-- newer ts replaces its predecessor, so honest re-attestation never grows
-- the table and a single attestor can hold at most one live row per
-- (subject, claim_type, claim_value) — the same keep-the-newer discipline
-- revocations use.
CREATE TABLE IF NOT EXISTS attestations (
    attestor_pub   TEXT NOT NULL,
    subject_pub    TEXT NOT NULL,
    claim_type     TEXT NOT NULL,
    claim_value    TEXT NOT NULL,
    attestation_id TEXT NOT NULL,
    record         TEXT NOT NULL,
    ts             INTEGER NOT NULL,
    expires_at     INTEGER NOT NULL,
    received_at    INTEGER NOT NULL,
    PRIMARY KEY (attestor_pub, subject_pub, claim_type, claim_value)
);
CREATE INDEX IF NOT EXISTS idx_attestations_subject ON attestations (subject_pub);
CREATE INDEX IF NOT EXISTS idx_attestations_expiry ON attestations (expires_at);

CREATE TABLE IF NOT EXISTS witness_log (
    org_uuid     TEXT NOT NULL,
    topic        TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    heads        TEXT NOT NULL,
    prev_id      TEXT,
    entry_id     TEXT NOT NULL,
    publisher    TEXT NOT NULL,
    witnessed_at INTEGER NOT NULL,
    PRIMARY KEY (org_uuid, topic, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_witness_entry
    ON witness_log (org_uuid, topic, entry_id);

-- Witness v2 (auto-jqd9q): one grouped, timestamped chain per org. The v1
-- table above is retained read-only for archived chains.
CREATE TABLE IF NOT EXISTS witness_log_v2 (
    org_uuid     TEXT NOT NULL,
    seq          INTEGER NOT NULL,
    prev_id      TEXT,
    t            INTEGER NOT NULL,
    heads_json   TEXT NOT NULL,
    entry_id     TEXT NOT NULL,
    publisher    TEXT NOT NULL,
    witnessed_at INTEGER NOT NULL,
    PRIMARY KEY (org_uuid, seq)
);
CREATE UNIQUE INDEX IF NOT EXISTS idx_witness_v2_entry
    ON witness_log_v2 (org_uuid, entry_id);

-- G1 node reachability hints (spec §8) --------------------------------------

-- Self-announced connectivity candidates for an org's nodes: direct-dial
-- address candidates (the ICE-style seed for hole-punching) and, when the
-- node offers to relay for its org, the dial URL of its peer relay. The
-- node's identity IS the announcing envelope's signer key; a node can only
-- ever announce itself. Rows expire by TTL (stale hints must die — a
-- reconnecting laptop's old address is worse than none) and are re-upserted
-- by each refresh. Tier B by construction: reads require a signed envelope,
-- so anonymous sessions can never enumerate an org's interior addresses.
CREATE TABLE IF NOT EXISTS node_hints (
    org_uuid     TEXT NOT NULL,
    node_pub     TEXT NOT NULL,
    addrs        TEXT NOT NULL,
    relay_url    TEXT,
    -- The machine-signed reachability descriptor, stored VERBATIM. The
    -- registry is a first-contact cache and never re-signs (contract
    -- graph://7ed8a519-356 §3); the caller verifies the embedded signature.
    descriptor   TEXT,
    announced_at INTEGER NOT NULL,
    expires_at   INTEGER NOT NULL,
    PRIMARY KEY (org_uuid, node_pub)
);
CREATE INDEX IF NOT EXISTS idx_node_hints_expiry ON node_hints (expires_at);

-- auto-0zdky serving hostname ownership --------------------------------------

-- Durable persona-bound hostname ownership: one row per
-- NamespaceReservation (UUIDv5 over persona_pub + app label). The row is
-- the *advertisement* accepted from an authenticated host-register — it
-- carries no session, container, port, grant, or route. The live lease
-- binding a reservation to one connection is deliberately memory-only
-- (it must die with the connection); only the monotonic generation
-- counter persists here so a registry restart can never resurrect a
-- pre-restart generation and un-fence a stale renewal.
CREATE TABLE IF NOT EXISTS serve_hosts (
    reservation_id TEXT PRIMARY KEY,
    org_uuid       TEXT NOT NULL,
    persona_pub    TEXT NOT NULL,
    host           TEXT NOT NULL UNIQUE,
    generation     INTEGER NOT NULL,
    created_at     INTEGER NOT NULL,
    -- The serving machine (hello-authenticated machine key pub) the
    -- publisher declared for this host (auto-nh1po). Once set, a
    -- host-register from any other machine — same persona included — is
    -- refused; only an explicit host-release clears it. NULL: undeclared
    -- (legacy connectors), persona-only ownership.
    machine        TEXT
);

-- DNS-01 challenge TXT values served by the registry's own authoritative
-- responder (auto-g1jxw: the DNS server IS the registry). Every value
-- carries an expiry; reads purge inline, so a crashed ACME client can
-- never strand a challenge. Writes arrive only through the bounded
-- dns_challenges module (later: the auto-bhs3c authenticated control op).
CREATE TABLE IF NOT EXISTS serve_challenges (
    name       TEXT NOT NULL,
    value      TEXT NOT NULL,
    expires_at INTEGER NOT NULL,
    ttl        INTEGER NOT NULL DEFAULT 60,
    order_ref  TEXT NOT NULL DEFAULT '',
    PRIMARY KEY (name, value)
);

-- One immutable serving label per persona (design §3.2: generated once,
-- never renamed). UNIQUE(label) is the registry-side rejection of the
-- astronomically-unlikely same-label/different-key collision — refused,
-- never silently renamed.
CREATE TABLE IF NOT EXISTS serve_labels (
    persona_pub TEXT PRIMARY KEY,
    label       TEXT NOT NULL UNIQUE,
    created_at  INTEGER NOT NULL
);

-- Organization-owned delegated zones (custom domains). A zone is claimed by
-- an org tunnel, verified against the PARENT zone's delegation and binding
-- record, and served authoritatively by the registry's own responder.
-- Services sit directly under it (<app>.<zone>); no persona label layer.
-- added_by: the member (their persona key) who added it and may remove it.
CREATE TABLE IF NOT EXISTS serve_zones (
    zone          TEXT PRIMARY KEY,
    org_uuid      TEXT NOT NULL,
    binding_kind  TEXT NOT NULL,
    binding_value TEXT NOT NULL,
    state         TEXT NOT NULL,
    verified_at   INTEGER,
    created_at    INTEGER NOT NULL,
    updated_at    INTEGER NOT NULL,
    added_by      TEXT
);

-- auto-e2ufw: the per-org allow-set of registered SERVING machine public
-- keys. Onboarding/backfill registers the per-org serving-machine pubkey
-- for each (org, machine); the tunnel hello verify hard-enforces membership
-- once an org's set is non-empty (Option B, graph://a374b260-e4a). A pubkey
-- is public and org-scoped: org A's row never reveals org B's serving key.
CREATE TABLE IF NOT EXISTS serve_machine_keys (
    org_uuid    TEXT NOT NULL,
    machine_pub TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    PRIMARY KEY (org_uuid, machine_pub)
);

-- E1 session linking (spec §4.7, §4.8, §6.8) --------------------------------

-- First-party auto.network viewing sessions. A row is created ANONYMOUS
-- (identified=0, no org/subject) when a browser mints a QR challenge, and
-- UPGRADED in place to identified=1 when an assertion redeems. Identity
-- attaches ONLY through redemption (I12) — never from a bearer-link view.
CREATE TABLE IF NOT EXISTS link_sessions (
    session_id       TEXT PRIMARY KEY,
    org_uuid         TEXT,
    subject_kind     TEXT,
    subject_id       TEXT,
    dashboard_origin TEXT,
    identified       INTEGER NOT NULL,
    created_at       INTEGER NOT NULL,
    expires_at       INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_link_sessions_expiry ON link_sessions (expires_at);

-- QR cross-device challenges (§4.8): an anonymous browser mints a ~60s
-- nonce bound to ITS session; the trusted PWA later redeems it (via §4.7,
-- nonce inside the signed assertion) to upgrade that bound session — not
-- the submitter's. Single-use: redeemed_at is set exactly once.
CREATE TABLE IF NOT EXISTS link_challenges (
    nonce       TEXT PRIMARY KEY,
    session_id  TEXT NOT NULL,
    created_at  INTEGER NOT NULL,
    expires_at  INTEGER NOT NULL,
    redeemed_at INTEGER
);
CREATE INDEX IF NOT EXISTS idx_link_challenges_expiry ON link_challenges (expires_at);

-- Anti-replay for redeemed assertion nonces (§4.7). Retention is bounded
-- by the assertion's own not_after (I7 discipline): once an assertion can
-- no longer be fresh, remembering its nonce buys nothing.
CREATE TABLE IF NOT EXISTS consumed_assertions (
    nonce      TEXT PRIMARY KEY,
    org_uuid   TEXT NOT NULL,
    expires_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_consumed_assertions_expiry ON consumed_assertions (expires_at);

-- I12 witness: identity is recorded against a VIEW only when the grant
-- required auth. This table exists so the invariant is assertable on
-- storage — for a plain bearer (no-auth) grant it stays empty even when
-- the viewing session is identified.
CREATE TABLE IF NOT EXISTS link_view_attributions (
    session_id   TEXT NOT NULL,
    token        TEXT NOT NULL,
    subject_kind TEXT NOT NULL,
    subject_id   TEXT NOT NULL,
    org_uuid     TEXT NOT NULL,
    viewed_at    INTEGER NOT NULL,
    PRIMARY KEY (session_id, token)
);

-- Committed membership (graph://da0dd9fb-e75, auto-1wxet): the registry's
-- ONE verified tuple per org — adopted by checkpoint induction from a
-- root-signed seed, never by folding a ledger. `checkpoint` stores the full
-- signed record so the induction can continue and replay can compare.
CREATE TABLE IF NOT EXISTS membership_state (
    org_uuid           TEXT PRIMARY KEY,
    seq                INTEGER NOT NULL,
    members_root       TEXT NOT NULL,
    checkpointers_root TEXT NOT NULL,
    ledger_head        TEXT NOT NULL,
    checkpoint         TEXT NOT NULL,
    verified_at        INTEGER NOT NULL
);

-- Append-only history of every ACCEPTED checkpoint — the evidence and
-- replay plane. The records are themselves hash-chained and signed, so the
-- table needs no witness envelope; insertion order is adoption order (a
-- root-signed reset may re-anchor at a lower seq than a superseded fork,
-- so seq alone is not the key).
CREATE TABLE IF NOT EXISTS membership_checkpoints (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    org_uuid    TEXT NOT NULL,
    seq         INTEGER NOT NULL,
    record      TEXT NOT NULL,
    accepted_at INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_membership_ckpt_org
    ON membership_checkpoints (org_uuid, id);

-- Relay grants (registry/grants.py): an organization's priority. The relay
-- is the only authority on it; a member asks for the protocol's largest
-- receive window and this row decides how much the relay grants. No row is
-- the default grant. Written by the registry administrator CLI only.
CREATE TABLE IF NOT EXISTS relay_grants (
    org_uuid       TEXT PRIMARY KEY,
    window_bytes   INTEGER NOT NULL,
    window_slots   INTEGER NOT NULL,
    shaping_exempt INTEGER NOT NULL DEFAULT 0,
    note           TEXT NOT NULL DEFAULT '',
    granted_at     INTEGER NOT NULL,
    rate_bytes     INTEGER NOT NULL DEFAULT 67108864
);

-- What each organization sent through a relay on a UTC day (registry/usage.py).
-- Only the organization's own members read it; no member, machine or link.
CREATE TABLE IF NOT EXISTS org_usage_days (
    org_uuid  TEXT NOT NULL,
    day       INTEGER NOT NULL,
    relay     TEXT NOT NULL,
    page      INTEGER NOT NULL DEFAULT 0,
    link      INTEGER NOT NULL DEFAULT 0,
    machine   INTEGER NOT NULL DEFAULT 0,
    PRIMARY KEY (org_uuid, day, relay)
) WITHOUT ROWID;

-- Organizations blocked on this network (registry/blocks.py). A row is the
-- block; removing it is taking the block back. Everything the organization
-- owns here stays as it is meanwhile. Written by the administrator CLI only.
CREATE TABLE IF NOT EXISTS org_blocks (
    org_uuid   TEXT PRIMARY KEY,
    blocked_at INTEGER NOT NULL
);

-- What the people who run the network have switched on (registry/totals.py,
-- registry/retention.py). No row is off. Written by the administrator CLI only.
CREATE TABLE IF NOT EXISTS network_settings (
    name  TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

-- One row an hour and relay, with nobody in it: no organization, machine,
-- address or link. Sums over the hour, except *_registered, *_today (distinct
-- since midnight UTC), *_peak, mailbox_shared (bytes) and disk_used_pct (the
-- highest in the hour).
CREATE TABLE IF NOT EXISTS network_totals (
    hour             INTEGER NOT NULL,
    relay            TEXT NOT NULL,
    orgs_registered  INTEGER NOT NULL DEFAULT 0,
    orgs_today       INTEGER NOT NULL DEFAULT 0,
    machines_today   INTEGER NOT NULL DEFAULT 0,
    orgs_peak        INTEGER NOT NULL DEFAULT 0,
    machines_peak    INTEGER NOT NULL DEFAULT 0,
    people_today     INTEGER NOT NULL DEFAULT 0,
    people_new_today INTEGER NOT NULL DEFAULT 0,
    people_peak      INTEGER NOT NULL DEFAULT 0,
    links_opened     INTEGER NOT NULL DEFAULT 0,
    pages_opened     INTEGER NOT NULL DEFAULT 0,
    bytes_link       INTEGER NOT NULL DEFAULT 0,
    bytes_page       INTEGER NOT NULL DEFAULT 0,
    bytes_machine    INTEGER NOT NULL DEFAULT 0,
    refused_full     INTEGER NOT NULL DEFAULT 0,
    refused_mailbox  INTEGER NOT NULL DEFAULT 0,
    orgs_new         INTEGER NOT NULL DEFAULT 0,
    mailbox_shared   INTEGER NOT NULL DEFAULT 0,
    disk_used_pct    INTEGER NOT NULL DEFAULT 0,
    minutes_up       INTEGER NOT NULL DEFAULT 0,
    visits_peak      INTEGER NOT NULL DEFAULT 0,
    visits_limit     INTEGER NOT NULL DEFAULT 0,
    connections_peak INTEGER,
    memory_available_min_bytes INTEGER,
    domains_active_peak INTEGER,
    PRIMARY KEY (hour, relay)
);

-- Who blocked or unblocked, when and why. Append-only, never shown to the
-- organization or the public.
CREATE TABLE IF NOT EXISTS org_block_log (
    id       INTEGER PRIMARY KEY AUTOINCREMENT,
    org_uuid TEXT NOT NULL,
    action   TEXT NOT NULL,
    by_whom  TEXT NOT NULL,
    reason   TEXT NOT NULL,
    at       INTEGER NOT NULL
);
"""

#: All encrypted bundles one organization may leave here, and one with a
#: relay grant. A bundle is a store-and-forward copy of what its members hold,
#: not a store of record: a member's next push brings back what is missing.
MAX_ORG_BUNDLE_BYTES = 64 * 1024 * 1024
MAX_GRANTED_BUNDLE_BYTES = 1024 * 1024 * 1024
#: Always accepted from each organization, whatever the others hold.
ORG_BUNDLE_SHARE = 4 * 1024 * 1024
#: What all organizations without a grant hold above their shares, together.
MAX_SHARED_BUNDLE_BYTES = 4 * 1024 * 1024 * 1024


#: What a stored bundle takes beside its body and its list of hashes: the row,
#: its keys, its place in the index.
BUNDLE_ROW_BYTES = 200


def bundle_cost(body_bytes: int, hashes_json: str) -> int:
    """What one bundle counts for, everywhere: on the disk, in an
    organization's share, in what all share, and in a fetch answer."""
    return body_bytes + len(hashes_json) + BUNDLE_ROW_BYTES


def _bundle_cost_sql() -> str:
    """:func:`bundle_cost` of a stored row (the hash list is ASCII JSON)."""
    return f"(size + LENGTH(hashes) + {BUNDLE_ROW_BYTES})"


#: Bundles, as bundle_cost counts them, in one fetch answer. The reader goes on from its cursor.
MAX_FETCH_BYTES = 8 * 1024 * 1024


#: Head announcements kept for one organization, over all its topics.
MAX_ORG_HINTS = 300


class BundleStorageFull(Exception):
    """No room for this bundle: the organization's own share of the mailbox is
    used, or what those without a grant share."""


@dataclass(frozen=True)
class OrgBinding:
    org_uuid: str
    root_pub: str
    recovery_policy: str
    recovery_pub: Optional[str]
    created_at: int
    expires_at: int
    renewed_at: Optional[int]
    endpoint_hints: Optional[list]
    policy_epoch: int = 0
    binding_generation: str = ""


@dataclass(frozen=True)
class MembershipState:
    """The registry's verified membership commitment for one org."""

    org_uuid: str
    seq: int
    members_root: str
    checkpointers_root: str
    ledger_head: str
    checkpoint: dict
    verified_at: int


def validate_membership_advance(
    stored_record: Optional[dict], record: object, root_pub: str, *, now: Optional[int] = None,
) -> None:
    """The one adoption rule, shared by the submission route and replay.

    Delegates record validation to
    :func:`tools.network.ledger.membership_commitment.validate_checkpoint`
    (schema, signatures, seq+1 linkage, the signer's inclusion proof under
    the previous ``checkpointers_root``), then adds the registry's two
    adoption rules: a member-signed record needs an adopted state to chain
    from, and a ROOT-SIGNED record must strictly advance the stored seq —
    "valid at any seq" (graph://da0dd9fb-e75) means seed-and-reset, not
    replaying an old captured reset to roll membership back.

    *now* is this verifier's clock (unix seconds) for the delegate-signed
    form's ts and ttl checks; a submission passes it, history replay does
    not (structure and signatures only).

    Raises ``MembershipCommitmentError`` naming the failed rule.
    """
    from tools.network.ledger.membership_commitment import (
        MembershipCommitmentError,
        validate_checkpoint,
    )

    if not isinstance(record, dict):
        raise MembershipCommitmentError("checkpoint must be a JSON object")
    root_signed = record.get("signer") == root_pub
    if root_signed:
        validate_checkpoint(record, root_pub=root_pub)
        if stored_record is not None and record.get("seq") <= stored_record["seq"]:
            raise MembershipCommitmentError(
                "a root-signed checkpoint must advance the stored seq — "
                "an old seed or reset cannot replay")
    else:
        if stored_record is None:
            raise MembershipCommitmentError(
                "no membership state for this org — a root-signed seed "
                "checkpoint must be adopted first")
        validate_checkpoint(record, root_pub=root_pub, prev_record=stored_record, now=now)


@dataclass(frozen=True)
class HostOwnership:
    reservation_id: str
    org: str
    persona_pub: str
    host: str
    generation: int
    created_at: int
    #: Declared serving machine (hello machine key pub) or None.
    machine: Optional[str] = None


@dataclass(frozen=True)
class LinkGrant:
    token: str
    org_uuid: str
    target_uuid: str
    target_type: str
    meta: dict
    created_at: int
    expires_at: Optional[int]
    revoked_at: Optional[int]
    signer_pub: str
    subject_kind: str
    subject_id: str
    invite_ref: Optional[str] = None
    expires_at_ms: Optional[int] = None
    operation_id: Optional[str] = None
    #: Serving machine key pub the link is pinned to; None = org-wide.
    serving_machine: Optional[str] = None
    #: {persona pub: newest timestamp_ns} the serving member must cover
    #: (auto-xs9hz); None = no requirement recorded.
    requires: Optional[dict] = None
    #: Publisher-minted 32-hex id the serving member resolves the grant and
    #: channel key by; None = the token is the id (links from before O-C).
    grant_id: Optional[str] = None

    def is_expired_at(self, now_seconds: int) -> bool:
        if self.expires_at_ms is not None:
            return self.expires_at_ms < now_seconds * 1000
        return self.expires_at is not None and self.expires_at < now_seconds


@dataclass(frozen=True)
class LinkSession:
    session_id: str
    org_uuid: Optional[str]
    subject_kind: Optional[str]
    subject_id: Optional[str]
    dashboard_origin: Optional[str]
    identified: bool
    created_at: int
    expires_at: int


@dataclass(frozen=True)
class LinkChallenge:
    nonce: str
    session_id: str
    created_at: int
    expires_at: int
    redeemed_at: Optional[int]


def _locked(method):
    """Serialize a store method under the instance lock.

    A single ``sqlite3.Connection`` is shared across threads
    (``check_same_thread=False``), and the ASGI server runs handlers in a
    threadpool — so without serialization two requests can drive the same
    connection/cursor at once and provoke SQLite API-misuse errors. Every
    method that touches the connection holds a reentrant lock for its whole
    body, so each method (a possibly multi-statement read-modify-write) is
    atomic against every other. The lock is reentrant so a locked method
    may call another locked method (e.g. ``publish_hint`` → ``latest_hint``)
    without deadlock.
    """

    @functools.wraps(method)
    def wrapper(self, *args, **kwargs):
        with self._lock:
            return method(self, *args, **kwargs)

    return wrapper


class RegistryStore:
    def __init__(self, db_path: str = ":memory:"):
        # RLock, not Lock: locked methods legitimately nest (see _locked).
        self._lock = threading.RLock()
        self._conn = sqlite3.connect(db_path, check_same_thread=False)
        self._conn.row_factory = sqlite3.Row
        self._conn.execute("PRAGMA journal_mode=WAL")
        sqlite_defaults.apply(self._conn)
        self._conn.execute("PRAGMA foreign_keys=ON")
        self._conn.execute("PRAGMA busy_timeout=5000")
        self._conn.executescript(_SCHEMA)
        self._migrate()
        self._conn.commit()

    def _migrate(self) -> None:
        """Idempotent additive migrations for pre-existing registry DBs —
        ``CREATE TABLE IF NOT EXISTS`` never adds a column to an existing
        table. Runs once at construction, before any concurrent access."""
        hint_cols = {
            r["name"] for r in self._conn.execute("PRAGMA table_info(node_hints)")
        }
        if hint_cols and "descriptor" not in hint_cols:
            self._conn.execute("ALTER TABLE node_hints ADD COLUMN descriptor TEXT")
        if "rate_bytes" not in {
            r["name"] for r in self._conn.execute("PRAGMA table_info(relay_grants)")
        }:
            self._conn.execute(
                "ALTER TABLE relay_grants ADD COLUMN rate_bytes INTEGER NOT NULL DEFAULT 67108864")
        counted = {r["name"] for r in self._conn.execute("PRAGMA table_info(network_totals)")}
        for column in ("visits_peak", "visits_limit"):
            if column not in counted:
                self._conn.execute(
                    f"ALTER TABLE network_totals ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0")
        for column in ('connections_peak', 'memory_available_min_bytes', 'domains_active_peak'):
            if column not in counted:
                self._conn.execute(f"ALTER TABLE network_totals ADD COLUMN {column} INTEGER")
        if "added_by" not in {
            r["name"] for r in self._conn.execute("PRAGMA table_info(serve_zones)")
        }:
            self._conn.execute("ALTER TABLE serve_zones ADD COLUMN added_by TEXT")
            # Nobody wrote it down until now: whoever has had a page there longest.
            for row in self._conn.execute(
                    "SELECT org_uuid, persona_pub, host FROM serve_hosts"
                    " ORDER BY created_at DESC, reservation_id DESC").fetchall():
                self._conn.execute(
                    "UPDATE serve_zones SET added_by = ? WHERE zone = ? AND org_uuid = ?",
                    (row["persona_pub"], row["host"].partition(".")[2], row["org_uuid"]))
        cols = {r["name"] for r in self._conn.execute("PRAGMA table_info(orgs)")}
        if "policy_epoch" not in cols:
            self._conn.execute(
                "ALTER TABLE orgs ADD COLUMN policy_epoch INTEGER NOT NULL DEFAULT 0"
            )
        if "binding_generation" not in cols:
            self._conn.execute("ALTER TABLE orgs ADD COLUMN binding_generation TEXT")
        for row in self._conn.execute(
            "SELECT org_uuid FROM orgs WHERE binding_generation IS NULL "
            "OR length(binding_generation) != 64 "
            "OR binding_generation GLOB '*[^0-9a-f]*'"
        ).fetchall():
            self._conn.execute(
                "UPDATE orgs SET binding_generation = ? WHERE org_uuid = ?",
                (secrets.token_hex(32), row["org_uuid"]),
            )
        challenge_cols = {
            r["name"] for r in self._conn.execute(
                "PRAGMA table_info(serve_challenges)")
        }
        if challenge_cols and "ttl" not in challenge_cols:
            self._conn.execute(
                "ALTER TABLE serve_challenges ADD COLUMN"
                " ttl INTEGER NOT NULL DEFAULT 60")
        if challenge_cols and "order_ref" not in challenge_cols:
            self._conn.execute(
                "ALTER TABLE serve_challenges ADD COLUMN"
                " order_ref TEXT NOT NULL DEFAULT ''")
        link_cols = {
            r["name"] for r in self._conn.execute("PRAGMA table_info(links)")
        }
        if "invite_ref" not in link_cols:
            self._conn.execute("ALTER TABLE links ADD COLUMN invite_ref TEXT")
        if "expires_at_ms" not in link_cols:
            self._conn.execute(
                "ALTER TABLE links ADD COLUMN expires_at_ms INTEGER"
            )
        if "operation_id" not in link_cols:
            self._conn.execute("ALTER TABLE links ADD COLUMN operation_id TEXT")
        # D19: org-tunnel grants carry no persona, so signer_pub/subject_id
        # must be nullable. A pre-D19 table has them NOT NULL; SQLite cannot
        # drop a column constraint in place, so rebuild the table when the
        # old constraint is present. Existing rows migrate unchanged.
        link_info = {
            r["name"]: r["notnull"]
            for r in self._conn.execute("PRAGMA table_info(links)")
        }
        if link_info and (link_info.get("signer_pub") or link_info.get("subject_id")):
            self._conn.executescript(
                """
                ALTER TABLE links RENAME TO links_pre_d19;
                CREATE TABLE links (
                    token        TEXT PRIMARY KEY,
                    org_uuid     TEXT NOT NULL,
                    target_uuid  TEXT NOT NULL,
                    target_type  TEXT NOT NULL,
                    invite_ref   TEXT,
                    meta         TEXT NOT NULL,
                    created_at   INTEGER NOT NULL,
                    expires_at   INTEGER,
                    expires_at_ms INTEGER,
                    revoked_at   INTEGER,
                    signer_pub   TEXT,
                    subject_kind TEXT NOT NULL,
                    subject_id   TEXT,
                    operation_id TEXT
                );
                INSERT INTO links (token, org_uuid, target_uuid, target_type,
                    invite_ref, meta, created_at, expires_at, expires_at_ms,
                    revoked_at, signer_pub, subject_kind, subject_id, operation_id)
                SELECT token, org_uuid, target_uuid, target_type,
                    invite_ref, meta, created_at, expires_at, expires_at_ms,
                    revoked_at, signer_pub, subject_kind, subject_id, operation_id
                FROM links_pre_d19;
                DROP TABLE links_pre_d19;
                CREATE INDEX IF NOT EXISTS idx_links_org ON links (org_uuid);
                """
            )
        self._conn.execute(
            "CREATE UNIQUE INDEX IF NOT EXISTS idx_links_org_operation "
            "ON links (org_uuid, operation_id) WHERE operation_id IS NOT NULL"
        )
        # auto-nh1po: machine-pinned links and hosts. Re-read the columns —
        # the D19 rebuild above may have just recreated the table.
        link_cols = {
            r["name"] for r in self._conn.execute("PRAGMA table_info(links)")
        }
        if "serving_machine" not in link_cols:
            self._conn.execute("ALTER TABLE links ADD COLUMN serving_machine TEXT")
        if "requires" not in link_cols:
            self._conn.execute("ALTER TABLE links ADD COLUMN requires TEXT")
        if "grant_id" not in link_cols:
            self._conn.execute("ALTER TABLE links ADD COLUMN grant_id TEXT")
        host_cols = {
            r["name"] for r in self._conn.execute("PRAGMA table_info(serve_hosts)")
        }
        if host_cols and "machine" not in host_cols:
            self._conn.execute("ALTER TABLE serve_hosts ADD COLUMN machine TEXT")

    @_locked
    def close(self) -> None:
        self._conn.close()

    # -- relay grants -------------------------------------------------------

    @_locked
    def relay_grants(self) -> list[dict]:
        rows = self._conn.execute(
            "SELECT * FROM relay_grants ORDER BY org_uuid").fetchall()
        return [dict(row, shaping_exempt=bool(row["shaping_exempt"])) for row in rows]

    @_locked
    def set_relay_grant(self, org_uuid: str, *, window_bytes: int, window_slots: int,
                        shaping_exempt: bool, note: str, now: int,
                        rate_bytes: int = 64 * 1024 * 1024) -> None:
        self._conn.execute(
            "INSERT INTO relay_grants (org_uuid, window_bytes, window_slots,"
            " shaping_exempt, note, granted_at, rate_bytes) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT(org_uuid) DO UPDATE SET window_bytes = excluded.window_bytes,"
            " window_slots = excluded.window_slots,"
            " shaping_exempt = excluded.shaping_exempt, note = excluded.note,"
            " granted_at = excluded.granted_at, rate_bytes = excluded.rate_bytes",
            (org_uuid, int(window_bytes), int(window_slots), int(bool(shaping_exempt)),
             note, int(now), int(rate_bytes)),
        )
        self._conn.commit()

    @_locked
    def remove_relay_grant(self, org_uuid: str) -> bool:
        cur = self._conn.execute("DELETE FROM relay_grants WHERE org_uuid = ?", (org_uuid,))
        self._conn.commit()
        return cur.rowcount > 0

    #: The net below every bound (disk.DiskNet); None holds nothing.
    disk_net = None

    def refuses_new(self, org_uuid: Optional[str]) -> bool:
        """Is the disk too full for anything new from this organization?"""
        return self.disk_net is not None and self.disk_net.refuses(org_uuid)

    # -- blocks -------------------------------------------------------------

    @_locked
    def set_org_block(self, org_uuid: str, blocked: bool, *, by_whom: str,
                      reason: str, now: int) -> bool:
        """Block or unblock; False when that is already so (nothing written)."""
        if blocked:
            cur = self._conn.execute(
                "INSERT OR IGNORE INTO org_blocks (org_uuid, blocked_at) VALUES (?, ?)",
                (org_uuid, int(now)))
        else:
            cur = self._conn.execute("DELETE FROM org_blocks WHERE org_uuid = ?", (org_uuid,))
        if cur.rowcount:
            self._conn.execute(
                "INSERT INTO org_block_log (org_uuid, action, by_whom, reason, at)"
                " VALUES (?, ?, ?, ?, ?)",
                (org_uuid, "block" if blocked else "unblock", by_whom, reason, int(now)))
        self._conn.commit()
        return cur.rowcount > 0

    @_locked
    def log_act(self, org_uuid: str, action: str, *, by_whom: str, reason: str, now: int) -> None:
        """Record an act of the people who run the network ("*": for all)."""
        self._conn.execute(
            "INSERT INTO org_block_log (org_uuid, action, by_whom, reason, at)"
            " VALUES (?, ?, ?, ?, ?)", (org_uuid, action, by_whom, reason, int(now)))
        self._conn.commit()

    @_locked
    def org_is_blocked(self, org_uuid: str) -> bool:
        return self._conn.execute(
            "SELECT 1 FROM org_blocks WHERE org_uuid = ?", (org_uuid,)).fetchone() is not None

    @_locked
    def root_is_blocked(self, root_pub: str) -> bool:
        """Is any blocked organization bound to this root key?"""
        return self._conn.execute(
            "SELECT 1 FROM org_blocks b JOIN orgs o ON o.org_uuid = b.org_uuid"
            " WHERE o.root_pub = ?", (root_pub,)).fetchone() is not None

    @_locked
    def org_blocks(self) -> list[dict]:
        return [dict(row) for row in self._conn.execute(
            "SELECT org_uuid, blocked_at FROM org_blocks ORDER BY blocked_at, org_uuid")]

    @_locked
    def org_block_log(self, org_uuid: Optional[str] = None) -> list[dict]:
        return [dict(row) for row in self._conn.execute(
            "SELECT org_uuid, action, by_whom, reason, at FROM org_block_log"
            " WHERE ? IS NULL OR org_uuid = ? ORDER BY id", (org_uuid, org_uuid))]

    # -- what is switched on, totals, retention ------------------------------

    @_locked
    def network_setting(self, name: str) -> Optional[str]:
        row = self._conn.execute(
            "SELECT value FROM network_settings WHERE name = ?", (name,)).fetchone()
        return None if row is None else row["value"]

    @_locked
    def set_network_setting(self, name: str, value: Optional[str]) -> None:
        if value is None:
            self._conn.execute("DELETE FROM network_settings WHERE name = ?", (name,))
        else:
            self._conn.execute(
                "INSERT INTO network_settings (name, value) VALUES (?, ?)"
                " ON CONFLICT(name) DO UPDATE SET value = excluded.value", (name, value))
        self._conn.commit()

    @_locked
    def orgs_created(self, *, since: int) -> list[tuple[str, int]]:
        return [tuple(row) for row in self._conn.execute(
            "SELECT org_uuid, created_at FROM orgs WHERE created_at >= ?", (since,))]

    @_locked
    def count_serve_labels(self, *, since: int) -> int:
        """How many got an address of their own since then."""
        return self._conn.execute(
            "SELECT COUNT(*) FROM serve_labels WHERE created_at >= ?", (since,)).fetchone()[0]

    @_locked
    def count_registered_orgs(self, *, now: int) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM orgs WHERE expires_at >= ?", (now,)).fetchone()[0]

    @_locked
    def add_network_totals(self, hour: int, relay: str, *, highest: dict, added: dict,
                           lowest: dict | None = None) -> None:
        """Raise *highest* columns to at least the given values and add *added*
        to theirs, in the row of *hour*."""
        lowest = lowest or {}
        columns = [*highest, *added, *lowest]
        updates = [f"{c} = MAX(COALESCE({c}, excluded.{c}), excluded.{c})" for c in highest] \
            + [f"{c} = {c} + excluded.{c}" for c in added]
        updates += [f"{c} = MIN(COALESCE({c}, excluded.{c}), excluded.{c})" for c in lowest]
        self._conn.execute(
            f"INSERT INTO network_totals (hour, relay, {', '.join(columns)})"
            f" VALUES ({', '.join('?' * (len(columns) + 2))})"
            f" ON CONFLICT(hour, relay) DO UPDATE SET {', '.join(updates)}",
            (hour, relay, *highest.values(), *added.values(), *lowest.values()))
        self._conn.commit()

    @_locked
    def network_totals(self, *, since: int, until: int) -> list[dict]:
        return [dict(row) for row in self._conn.execute(
            "SELECT * FROM network_totals WHERE hour >= ? AND hour < ? ORDER BY hour, relay",
            (since, until))]

    @_locked
    def add_org_usage(self, day: int, relay: str, added: dict[str, dict[str, int]]) -> None:
        """Add bytes to each organization's row of *day*: org -> page/link/machine."""
        with self._conn:
            self._conn.executemany(
                "INSERT INTO org_usage_days (org_uuid, day, relay, page, link, machine)"
                " VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(org_uuid, day, relay) DO UPDATE SET"
                " page = page + excluded.page, link = link + excluded.link,"
                " machine = machine + excluded.machine",
                [(org, day, relay, n["page"], n["link"], n["machine"])
                 for org, n in added.items()])

    @_locked
    def org_usage(self, org_uuid: str, *, since: int) -> list[dict]:
        """The organization's days from *since* on, all relays together."""
        return [dict(row) for row in self._conn.execute(
            "SELECT day, SUM(page) AS page, SUM(link) AS link, SUM(machine) AS machine"
            " FROM org_usage_days WHERE org_uuid = ? AND day >= ? GROUP BY day ORDER BY day",
            (org_uuid, since))]

    @_locked
    def delete_org_usage(self, *, before: int) -> int:
        cur = self._conn.execute("DELETE FROM org_usage_days WHERE day < ?", (before,))
        self._conn.commit()
        return cur.rowcount

    _DEAD_LINKS = (
        "(revoked_at IS NOT NULL AND revoked_at < :cut)"
        " OR (expires_at_ms IS NOT NULL AND expires_at_ms < :cut * 1000)"
        " OR (expires_at_ms IS NULL AND expires_at IS NOT NULL AND expires_at < :cut)")

    @_locked
    def count_dead_links(self, *, before: int) -> int:
        """Links revoked or expired before *before*."""
        return self._conn.execute(
            f"SELECT COUNT(*) FROM links WHERE {self._DEAD_LINKS}", {"cut": before}).fetchone()[0]

    @_locked
    def delete_dead_links(self, *, before: int) -> int:
        """Delete them. An address is random, so none comes up again."""
        tokens = [row["token"] for row in self._conn.execute(
            f"SELECT token FROM links WHERE {self._DEAD_LINKS}", {"cut": before})]
        try:
            self._conn.executemany(
                "DELETE FROM link_view_attributions WHERE token = ?", [(t,) for t in tokens])
            self._conn.executemany("DELETE FROM links WHERE token = ?", [(t,) for t in tokens])
        except Exception:
            self._conn.rollback()
            raise
        self._conn.commit()
        return len(tokens)

    @_locked
    def shared_bundle_bytes(self) -> int:
        """What organizations without a grant hold above their own shares."""
        return self._conn.execute(
            "SELECT COALESCE(SUM(held - ?), 0) FROM"
            f" (SELECT SUM({_bundle_cost_sql()}) AS held FROM topic_bundles"
            " WHERE org_uuid NOT IN (SELECT org_uuid FROM relay_grants)"
            " GROUP BY org_uuid) WHERE held > ?", (ORG_BUNDLE_SHARE, ORG_BUNDLE_SHARE)).fetchone()[0]

    @_locked
    def count_old_bundles(self, *, before: int) -> int:
        return self._conn.execute(
            "SELECT COUNT(*) FROM topic_bundles WHERE deposited_at < ?", (before,)).fetchone()[0]

    @_locked
    def delete_old_bundles(self, *, before: int) -> int:
        """All but the newest of each topic, whose row carries the sequence
        on: without it the next deposit would start again at 1 and a reader
        further along would never see it."""
        cur = self._conn.execute(
            "DELETE FROM topic_bundles WHERE deposited_at < ? AND seq < (SELECT MAX(seq)"
            " FROM topic_bundles AS newest WHERE newest.org_uuid = topic_bundles.org_uuid"
            " AND newest.topic = topic_bundles.topic)", (before,))
        self._conn.commit()
        return cur.rowcount

    # -- orgs ---------------------------------------------------------------

    @_locked
    def get_org(self, org_uuid: str) -> Optional[OrgBinding]:
        row = self._conn.execute("SELECT * FROM orgs WHERE org_uuid = ?", (org_uuid,)).fetchone()
        if row is None:
            return None
        return OrgBinding(
            org_uuid=row["org_uuid"],
            root_pub=row["root_pub"],
            recovery_policy=row["recovery_policy"],
            recovery_pub=row["recovery_pub"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            renewed_at=row["renewed_at"],
            endpoint_hints=json.loads(row["endpoint_hints"]) if row["endpoint_hints"] else None,
            policy_epoch=row["policy_epoch"],
            binding_generation=row["binding_generation"],
        )

    @_locked
    def create_org(
        self,
        org_uuid: str,
        root_pub: str,
        recovery_policy: str,
        recovery_pub: Optional[str],
        *,
        now: int,
        expires_at: int,
        endpoint_hints: Optional[list] = None,
    ) -> None:
        self._conn.execute(
            "INSERT INTO orgs (org_uuid, root_pub, recovery_policy, recovery_pub,"
            " created_at, expires_at, renewed_at, endpoint_hints, policy_epoch,"
            " binding_generation) VALUES (?, ?, ?, ?, ?, ?, NULL, ?, 0, ?)",
            (
                org_uuid,
                root_pub,
                recovery_policy,
                recovery_pub,
                now,
                expires_at,
                json.dumps(endpoint_hints) if endpoint_hints is not None else None,
                secrets.token_hex(32),
            ),
        )
        self._conn.commit()

    @_locked
    def renew_org(self, org_uuid: str, *, now: int, expires_at: int) -> None:
        self._conn.execute(
            "UPDATE orgs SET expires_at = ?, renewed_at = ? WHERE org_uuid = ?",
            (expires_at, now, org_uuid),
        )
        self._conn.commit()

    @_locked
    def rebind_with_policy(
        self,
        org_uuid: str,
        old_root_pub: str,
        new_root_pub: str,
        recovery_policy: str,
        recovery_pub: Optional[str],
        *,
        expected_epoch: int,
        now: int,
    ) -> bool:
        """Move the binding to *new_root_pub* with *recovery_policy* in ONE
        transaction, conditioned on the root and the epoch the rebind was
        authorized at, bumping the epoch (auto-my7mb; graph://ddd75894-67c,
        "KNOWN DEFECT - rebind/policy atomicity"). False, with nothing
        written, when a concurrent /policy or rebind moved either."""
        cur = self._conn.execute(
            "UPDATE orgs SET root_pub = ?, recovery_policy = ?, recovery_pub = ?,"
            " policy_epoch = ? WHERE org_uuid = ? AND root_pub = ? AND policy_epoch = ?",
            (new_root_pub, recovery_policy, recovery_pub, expected_epoch + 1,
             org_uuid, old_root_pub, expected_epoch),
        )
        if cur.rowcount != 1:
            self._conn.rollback()
            return False
        self._conn.execute(
            "INSERT INTO rebinds (org_uuid, old_root_pub, new_root_pub, rebound_at)"
            " VALUES (?, ?, ?, ?)",
            (org_uuid, old_root_pub, new_root_pub, now),
        )
        self._conn.execute("DELETE FROM pending_rebinds WHERE org_uuid = ?", (org_uuid,))
        self._conn.commit()
        return True

    @_locked
    def update_recovery_policy(
        self,
        org_uuid: str,
        recovery_policy: str,
        recovery_pub: Optional[str],
        *,
        expected_epoch: int,
        new_epoch: int,
    ) -> bool:
        """Atomic compare-and-swap of the recovery policy on ``policy_epoch``
        (F1). The write only lands if the stored epoch still equals
        ``expected_epoch``; returns ``False`` on mismatch (a concurrent
        update or a stale/replayed request won the race). The epoch is the
        shared monotonic counter across policy-update and rebind, so this
        also serializes policy-vs-rebind."""
        cur = self._conn.execute(
            "UPDATE orgs SET recovery_policy = ?, recovery_pub = ?, policy_epoch = ? "
            "WHERE org_uuid = ? AND policy_epoch = ?",
            (recovery_policy, recovery_pub, new_epoch, org_uuid, expected_epoch),
        )
        self._conn.commit()
        return cur.rowcount > 0

    @_locked
    def claim_org(
        self,
        org_uuid: str,
        root_pub: str,
        recovery_policy: str,
        recovery_pub: Optional[str],
        *,
        now: int,
        expires_at: int,
        endpoint_hints: Optional[list] = None,
    ) -> str:
        """Atomic first-claim (F1/Codex): check existence + expiry and INSERT
        under ONE held lock, so two concurrent claims cannot both pass the
        existence check (the register_org get-then-create TOCTOU). Returns
        ``"already_bound_self"`` (the SAME root re-registering its own live
        binding — idempotent, liveness refreshed, no rebind),
        ``"conflict_live"`` (a DIFFERENT key wants an existing binding — no
        write), ``"reclaimed_expired"`` (the SAME root brought its expired binding
        back; everything the org owns is kept, auto-0ss7w), or ``"claimed"`` (fresh). The RLock is held across the
        whole body, so get_org/create_org here are one atomic transaction."""
        existing = self.get_org(org_uuid)
        # Expiration does not transfer ownership of an organization UUID.
        # A different root must use the authorized recovery path, not register.
        if existing is not None and existing.root_pub != root_pub:
            return "conflict_live"
        if existing is not None and existing.expires_at >= now:
            if existing.root_pub == root_pub:
                # Idempotent re-registration by the root that already holds
                # the binding: the caller proved control of exactly this key
                # (the envelope is self-signed by root_pub and verified), so
                # handing back "you already own this UUID" grants nothing new
                # — it is how a personal identity reliably recovers its own
                # org_uuid without minting a duplicate. Refresh liveness (a
                # self-signed re-registration is strictly stronger auth than
                # a renew heartbeat) but leave the bound root and recovery
                # policy untouched; changing the policy is /policy, rebinding
                # the root is /rebind. A DIFFERENT key on a live UUID still
                # conflicts below — names are not authority (§4.1).
                self.renew_org(org_uuid, now=now, expires_at=expires_at)
                return "already_bound_self"
            return "conflict_live"
        if existing is not None:
            # An expired binding reclaimed by its OWN root (a different root
            # was refused above). It is the same organization coming back, so
            # nothing it owns is deleted: links, revocations, used-assertion
            # nonces (deleting them would reopen replay), checkpoints and the
            # binding generation all stay. The recovery policy stays too:
            # changing or removing a recovery key needs the old recovery
            # key's co-signature on /policy, which a registration does not
            # carry (auto-0ss7w). Only the expiry moves.
            self.renew_org(org_uuid, now=now, expires_at=expires_at)
            return "reclaimed_expired"
        self.create_org(
            org_uuid, root_pub, recovery_policy, recovery_pub,
            now=now, expires_at=expires_at, endpoint_hints=endpoint_hints,
        )
        return "claimed"

    @_locked
    def put_pending_rebind(self, record: dict) -> bool:
        """Record a pending rebind; False when one is already pending."""
        cur = self._conn.execute(
            "INSERT OR IGNORE INTO pending_rebinds (org_uuid, old_root_pub,"
            " new_root_pub, recovery_policy, recovery_pub, policy_epoch,"
            " declared_at, completes_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (record["org_uuid"], record["old_root_pub"], record["new_root_pub"],
             record["recovery_policy"], record["recovery_pub"],
             record["policy_epoch"], record["declared_at"], record["completes_at"]),
        )
        self._conn.commit()
        return cur.rowcount > 0

    @_locked
    def get_pending_rebind(self, org_uuid: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT * FROM pending_rebinds WHERE org_uuid = ?", (org_uuid,)).fetchone()
        return dict(row) if row is not None else None

    @_locked
    def delete_pending_rebind(self, org_uuid: str) -> bool:
        cur = self._conn.execute(
            "DELETE FROM pending_rebinds WHERE org_uuid = ?", (org_uuid,))
        self._conn.commit()
        return cur.rowcount > 0

    @_locked
    def rebind_history(self, org_uuid: str) -> list:
        rows = self._conn.execute(
            "SELECT old_root_pub, new_root_pub, rebound_at FROM rebinds"
            " WHERE org_uuid = ? ORDER BY rebound_at",
            (org_uuid,),
        ).fetchall()
        return [dict(r) for r in rows]

    # -- links --------------------------------------------------------------

    @_locked
    def get_link(self, token: str) -> Optional[LinkGrant]:
        row = self._conn.execute("SELECT * FROM links WHERE token = ?", (token,)).fetchone()
        if row is None:
            return None
        return LinkGrant(
            token=row["token"],
            org_uuid=row["org_uuid"],
            target_uuid=row["target_uuid"],
            target_type=row["target_type"],
            meta=json.loads(row["meta"]),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            revoked_at=row["revoked_at"],
            signer_pub=row["signer_pub"],
            subject_kind=row["subject_kind"],
            subject_id=row["subject_id"],
            invite_ref=row["invite_ref"],
            expires_at_ms=row["expires_at_ms"],
            operation_id=row["operation_id"],
            serving_machine=row["serving_machine"],
            requires=json.loads(row["requires"]) if row["requires"] else None,
            grant_id=row["grant_id"],
        )

    @_locked
    @_locked
    def create_link(self, grant: LinkGrant) -> None:
        self._conn.execute(
            "INSERT INTO links (token, org_uuid, target_uuid, target_type, invite_ref, meta,"
            " created_at, expires_at, expires_at_ms, revoked_at,"
            " signer_pub, subject_kind, subject_id, operation_id, serving_machine,"
            " requires, grant_id)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, ?, ?, ?, ?, ?)",
            (
                grant.token,
                grant.org_uuid,
                grant.target_uuid,
                grant.target_type,
                grant.invite_ref,
                json.dumps(grant.meta),
                grant.created_at,
                grant.expires_at,
                grant.expires_at_ms,
                grant.signer_pub,
                grant.subject_kind,
                grant.subject_id,
                grant.operation_id,
                grant.serving_machine,
                json.dumps(grant.requires, sort_keys=True) if grant.requires else None,
                grant.grant_id,
            ),
        )
        self._conn.commit()

    @_locked
    def revoke_link(self, token: str, *, now: int) -> Optional[int]:
        self._conn.execute(
            "UPDATE links SET revoked_at = ? WHERE token = ? AND revoked_at IS NULL",
            (now, token),
        )
        row = self._conn.execute(
            "SELECT revoked_at FROM links WHERE token = ?", (token,)
        ).fetchone()
        self._conn.commit()
        return row["revoked_at"] if row is not None else None

    # -- revocations ---------------------------------------------------------

    @_locked
    def add_revocation(self, org_uuid: str, record: RevocationRecord) -> None:
        """Store a *verified* record; keep the longer-lived one on conflict."""
        existing = self._conn.execute(
            "SELECT expires_at FROM revocations WHERE org_uuid = ? AND revoked_key_id = ?",
            (org_uuid, record.revoked_key_id),
        ).fetchone()
        if existing is not None and existing["expires_at"] >= record.expires_at:
            return
        self._conn.execute(
            "INSERT INTO revocations (org_uuid, revoked_key_id, record, expires_at)"
            " VALUES (?, ?, ?, ?)"
            " ON CONFLICT (org_uuid, revoked_key_id) DO UPDATE SET"
            " record = excluded.record, expires_at = excluded.expires_at",
            (
                org_uuid,
                record.revoked_key_id,
                record.to_json().decode("ascii"),
                record.expires_at,
            ),
        )
        self._conn.commit()

    @_locked
    def revocation_set(self, org_uuid: str) -> RevocationSet:
        """The org's live denylist, as the object ``verify_chain`` consumes."""
        rows = self._conn.execute(
            "SELECT record FROM revocations WHERE org_uuid = ?", (org_uuid,)
        ).fetchall()
        rset = RevocationSet()
        for row in rows:
            rset.add(RevocationRecord.from_json(row["record"]))
        return rset

    @_locked
    def get_revocation(self, org_uuid: str, revoked_key_id: str) -> Optional[RevocationRecord]:
        row = self._conn.execute(
            "SELECT record FROM revocations WHERE org_uuid = ? AND revoked_key_id = ?",
            (org_uuid, revoked_key_id),
        ).fetchone()
        return RevocationRecord.from_json(row["record"]) if row else None

    @_locked
    def purge_expired_revocations(self, *, now: int) -> int:
        """I7 sweep: drop records past the revoked key's natural expiry."""
        cur = self._conn.execute("DELETE FROM revocations WHERE expires_at < ?", (now,))
        self._conn.commit()
        return cur.rowcount

    # -- topics (F3 broker path — hints + encrypted mailbox, L6) ---------------

    @_locked
    def publish_hint(
        self, org_uuid: str, topic: str, heads: list, signer_pub: str, *, now: int
    ) -> int:
        """Append a head announcement (hashes only); returns its seq.

        Re-announcing the head set already at the tip is a no-op that
        returns the existing seq — periodic heartbeat pushes from a quiet
        org must not grow the hint stream. The newest MAX_ORG_HINTS of the
        organization, over all its topics, are kept: a reader needs only the
        latest heads, and what it missed in between they contain.
        """
        latest = self.latest_hint(org_uuid, topic)
        if latest is not None and latest["heads"] == heads:
            return latest["seq"]
        # One sequence for all topics of the organization: the newest row is
        # never deleted, so a number is never given twice, and a reader's
        # cursor stays right on a topic whose rows are all gone.
        # seq allocation is a single INSERT..SELECT so concurrent writers
        # cannot both observe the same MAX and collide on the PK
        row = self._conn.execute(
            "INSERT INTO topic_hints (org_uuid, topic, seq, heads, signer_pub, published_at)"
            " SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?"
            " FROM topic_hints WHERE org_uuid = ?"
            " RETURNING seq",
            (org_uuid, topic, json.dumps(heads), signer_pub, now, org_uuid),
        ).fetchone()
        self._conn.execute("DELETE FROM topic_hints WHERE org_uuid = ? AND seq <= ?",
                           (org_uuid, row[0] - MAX_ORG_HINTS))
        self._conn.commit()
        return row[0]

    @_locked
    def hints_since(self, org_uuid: str, topic: str, since: int, limit: int = 256) -> list:
        rows = self._conn.execute(
            "SELECT seq, heads, published_at FROM topic_hints"
            " WHERE org_uuid = ? AND topic = ? AND seq > ? ORDER BY seq LIMIT ?",
            (org_uuid, topic, since, limit),
        ).fetchall()
        return [
            {"seq": r["seq"], "heads": json.loads(r["heads"]), "published_at": r["published_at"]}
            for r in rows
        ]

    @_locked
    def latest_hint(self, org_uuid: str, topic: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT seq, heads, published_at FROM topic_hints"
            " WHERE org_uuid = ? AND topic = ? ORDER BY seq DESC LIMIT 1",
            (org_uuid, topic),
        ).fetchone()
        if row is None:
            return None
        return {"seq": row["seq"], "heads": json.loads(row["heads"]), "published_at": row["published_at"]}

    # -- node reachability hints (G1 fabric path, spec §8) ---------------------

    @_locked
    def upsert_node_hint(
        self,
        org_uuid: str,
        node_pub: str,
        addrs: list,
        relay_url: Optional[str],
        *,
        now: int,
        expires_at: int,
        descriptor: Optional[dict] = None,
    ) -> None:
        """Announce/refresh one node's reachability. Last write wins —
        a refresh replaces the previous candidate set entirely, so an
        address the node stopped announcing disappears immediately rather
        than lingering until TTL."""
        self._conn.execute(
            "INSERT INTO node_hints (org_uuid, node_pub, addrs, relay_url,"
            " descriptor, announced_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (org_uuid, node_pub) DO UPDATE SET"
            " addrs = excluded.addrs, relay_url = excluded.relay_url,"
            " descriptor = excluded.descriptor,"
            " announced_at = excluded.announced_at, expires_at = excluded.expires_at",
            (org_uuid, node_pub, json.dumps(addrs), relay_url,
             json.dumps(descriptor) if descriptor is not None else None,
             now, expires_at),
        )
        self._conn.commit()

    @_locked
    def node_hints(
        self, org_uuid: str, *, now: int, node_pub: Optional[str] = None
    ) -> list:
        """Live (non-expired) hints for an org, optionally one node's."""
        query = (
            "SELECT node_pub, addrs, relay_url, descriptor, announced_at,"
            " expires_at FROM node_hints WHERE org_uuid = ? AND expires_at >= ?"
        )
        params: tuple = (org_uuid, now)
        if node_pub is not None:
            query += " AND node_pub = ?"
            params += (node_pub,)
        rows = self._conn.execute(query + " ORDER BY node_pub", params).fetchall()
        return [
            {
                "node": r["node_pub"],
                "addrs": json.loads(r["addrs"]),
                "relay_url": r["relay_url"],
                # Verbatim, exactly as the machine signed it.
                "descriptor": (
                    json.loads(r["descriptor"]) if r["descriptor"] else None
                ),
                "announced_at": r["announced_at"],
                "expires_at": r["expires_at"],
            }
            for r in rows
        ]

    @_locked
    def purge_expired_node_hints(self, *, now: int) -> int:
        cur = self._conn.execute("DELETE FROM node_hints WHERE expires_at < ?", (now,))
        self._conn.commit()
        return cur.rowcount

    # -- serving hostname ownership (auto-0zdky) ---------------------------

    def _host_ownership_row(self, row) -> Optional["HostOwnership"]:
        if row is None:
            return None
        return HostOwnership(
            reservation_id=row["reservation_id"],
            org=row["org_uuid"],
            persona_pub=row["persona_pub"],
            host=row["host"],
            generation=row["generation"],
            created_at=row["created_at"],
            machine=row["machine"],
        )

    @_locked
    def get_host_ownership(
        self, reservation_id: str
    ) -> Optional["HostOwnership"]:
        row = self._conn.execute(
            "SELECT reservation_id, org_uuid, persona_pub, host, generation,"
            " created_at, machine FROM serve_hosts WHERE reservation_id = ?",
            (reservation_id,),
        ).fetchone()
        return self._host_ownership_row(row)

    @_locked
    def get_host_ownership_by_host(
        self, host: str
    ) -> Optional["HostOwnership"]:
        row = self._conn.execute(
            "SELECT reservation_id, org_uuid, persona_pub, host, generation,"
            " created_at, machine FROM serve_hosts WHERE host = ?",
            (host,),
        ).fetchone()
        return self._host_ownership_row(row)

    @_locked
    def clear_host_ownership_machine(self, reservation_id: str) -> None:
        """Forget the declared serving machine on an explicit host-release
        (auto-nh1po), so the persona can re-declare the host from another
        machine. Ownership itself (persona, host) is untouched."""
        self._conn.execute(
            "UPDATE serve_hosts SET machine = NULL WHERE reservation_id = ?",
            (reservation_id,),
        )
        self._conn.commit()

    @_locked
    def upsert_serve_challenge(
        self, name: str, value: str, *, expires_at: int, now: int,
        ttl: int = 60, order_ref: str = "", max_values: int = 8,
    ) -> None:
        """Add/refresh one challenge value; purges expired rows first and
        bounds live values per name (raises ValueError at the cap)."""
        self._conn.execute(
            "DELETE FROM serve_challenges WHERE expires_at < ?", (now,))
        live = self._conn.execute(
            "SELECT COUNT(*) AS n FROM serve_challenges"
            " WHERE name = ? AND value != ?",
            (name, value),
        ).fetchone()["n"]
        if live >= max_values:
            self._conn.rollback()
            raise ValueError(f"{max_values} live values at {name}")
        self._conn.execute(
            "INSERT INTO serve_challenges"
            " (name, value, expires_at, ttl, order_ref)"
            " VALUES (?, ?, ?, ?, ?) ON CONFLICT (name, value)"
            " DO UPDATE SET expires_at = excluded.expires_at,"
            " ttl = excluded.ttl, order_ref = excluded.order_ref",
            (name, value, expires_at, ttl, order_ref),
        )
        self._conn.commit()

    @_locked
    def delete_serve_challenge(
        self, name: str, value: str, *, order_ref: str | None = None,
    ) -> None:
        """Remove one value; with *order_ref*, only the owning order's
        row (a mismatched order removes nothing — bhs3c cleanup scope)."""
        if order_ref is None:
            self._conn.execute(
                "DELETE FROM serve_challenges WHERE name = ? AND value = ?",
                (name, value),
            )
        else:
            self._conn.execute(
                "DELETE FROM serve_challenges WHERE name = ? AND value = ?"
                " AND order_ref = ?",
                (name, value, order_ref),
            )
        self._conn.commit()

    @_locked
    def live_serve_challenges(self, *, now: int) -> dict:
        """{fqdn: {"values": [...], "ttl": min}} of unexpired challenges,
        purging inline. The per-name TTL is the minimum across values."""
        self._conn.execute(
            "DELETE FROM serve_challenges WHERE expires_at < ?", (now,))
        self._conn.commit()
        rows = self._conn.execute(
            "SELECT name, value, ttl FROM serve_challenges"
            " ORDER BY name, value",
        ).fetchall()
        challenges: dict = {}
        for row in rows:
            entry = challenges.setdefault(
                row["name"], {"values": [], "ttl": row["ttl"]})
            entry["values"].append(row["value"])
            entry["ttl"] = min(entry["ttl"], row["ttl"])
        return challenges

    # -- organization-owned delegated zones (custom domains) ---------------
    @_locked
    def reserve_managed_zone(self, zone: str, *, org: str, now: int) -> dict:
        """Administrator-only allocation, serialized across DB connections.

        Never transfer a row. Ordinary org control operations
        must not call this method. The domain library validates its inputs.
        """
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            binding = self.get_org(org)
            if binding is None:
                raise ValueError("organization must be registered")
            if member_label_owner(self, zone) is not None:
                raise ValueError("domain is already assigned to a member")
            current = self.get_serve_zone(zone)
            if current is not None:
                if current["org_uuid"] != org or current["binding_kind"] != "registry":
                    raise ValueError("domain is already reserved; refusing to overwrite")
                if current["state"] != "active":
                    self._conn.execute(
                        "UPDATE serve_zones SET state = 'active', verified_at = ?, updated_at = ?"
                        " WHERE zone = ?", (now, now, zone),
                    )
            else:
                self._conn.execute(
                    "INSERT INTO serve_zones (zone, org_uuid, binding_kind, binding_value,"
                    " state, verified_at, created_at, updated_at) VALUES (?, ?, 'registry', ?,"
                    " 'active', ?, ?, ?)", (zone, org, org, now, now, now),
                )
            result = self.get_serve_zone(zone)
            self._conn.commit()
            return result
        except Exception:
            self._conn.rollback()
            raise

    @_locked
    def names_given(self, *, asked: str = "", ticket: Optional[str] = None,
                    kept_since: int = 0) -> list[tuple[str, str, str]]:
        """(domain, owner's uuid, state) of every allocated domain. One that was
        given back is left out for everybody once that was before *kept_since*,
        and until then only where it is the very domain *asked* for, with its
        own *ticket* (names.ticket_mark)."""
        return [(row["zone"], row["org_uuid"], row["state"])
                for row in self._conn.execute(
                    "SELECT zone, org_uuid, state FROM serve_zones WHERE binding_kind = 'registry'"
                    " AND NOT (state = 'given-back' AND"
                    "          (updated_at < ? OR (zone = ? AND binding_value IS ?)))",
                    (kept_since, asked, ticket))]

    @_locked
    def claim_name(self, zone: str, *, org: str, now: int, refusal,
                   ticket: Optional[str] = None, kept_since: int = 0) -> Optional[str]:
        """Give the free name *zone* to *org*: None, or why not. *refusal*
        judges what is given out, in the same write transaction, so of two who
        ask at once one has it and the other is told."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            why = refusal(self.names_given.__wrapped__(
                self, asked=zone, ticket=ticket, kept_since=kept_since))
            if why is None:
                # Left out above and so not refused: free for this one. The one
                # who gave it back and goes on after all keeps their row, so
                # that its first week isn't begun anew.
                self._conn.execute(
                    "DELETE FROM serve_zones WHERE zone = ? AND state = 'given-back'"
                    " AND org_uuid != ?", (zone, org))
                self._conn.execute(
                    "INSERT INTO serve_zones (zone, org_uuid, binding_kind, binding_value,"
                    " state, verified_at, created_at, updated_at)"
                    " VALUES (?, ?, 'registry', ?, 'active', ?, ?, ?)"
                    " ON CONFLICT (zone) DO UPDATE SET state = 'active',"
                    " binding_value = excluded.binding_value,"
                    " verified_at = excluded.verified_at, updated_at = excluded.updated_at"
                    " WHERE serve_zones.org_uuid = excluded.org_uuid",
                    (zone, org, org, now, now, now))
            self._conn.commit()
            return why
        except Exception:
            self._conn.rollback()
            raise

    @_locked
    def give_name_back(self, zone: str, *, org: str, ticket: Optional[str],
                       claimed_after: int, now: int) -> tuple[Optional[str], list[str]]:
        """Give the name back that *org* claimed after *claimed_after*: why it
        can't be, or None and the reservations under it, which end with it.
        Once more with the same *ticket* gives the same yes, so that a lost
        answer can be asked for again. Without a *ticket* it is only asked. A name in use stays: something
        shared, or more than the one address of a dashboard being set up."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT created_at, state, binding_value FROM serve_zones WHERE zone = ?"
                " AND org_uuid = ? AND binding_kind = 'registry'"
                " AND state IN ('active', 'given-back')", (zone, org)).fetchone()
            if row is not None and row["state"] == "given-back":
                self._conn.rollback()
                return (None if ticket is not None and ticket == row["binding_value"]
                        else "given_back"), []
            hosts = self._conn.execute(
                "SELECT reservation_id, host FROM serve_hosts WHERE org_uuid = ?", (org,)).fetchall()
            under = [r["reservation_id"] for r in hosts if r["host"].endswith("." + zone)]
            why = ("not_yours" if row is None
                   else "too_late" if row["created_at"] <= claimed_after
                   else "in_use" if len(hosts) > 1 or self._conn.execute(
                       "SELECT 1 FROM links WHERE org_uuid = ? LIMIT 1", (org,)).fetchone()
                   else None)
            if why is not None or ticket is None:
                self._conn.rollback()
                return why, []
            self._conn.executemany("DELETE FROM serve_hosts WHERE reservation_id = ?",
                                   [(reservation,) for reservation in under])
            self._conn.execute(
                "UPDATE serve_zones SET state = 'given-back', binding_value = ?, updated_at = ?"
                " WHERE zone = ?", (ticket, now, zone))
            self._conn.commit()
            return None, under
        except Exception:
            self._conn.rollback()
            raise

    @_locked
    def get_serve_zone(self, zone: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT zone, org_uuid, binding_kind, binding_value, state,"
            " verified_at, created_at, updated_at, added_by FROM serve_zones"
            " WHERE zone = ?",
            (zone,),
        ).fetchone()
        return dict(row) if row is not None else None

    @_locked
    def upsert_serve_zone(
        self, zone: str, *, org: str, binding_kind: str, binding_value: str,
        state: str, now: int, verified_at: Optional[int] = None,
    ) -> dict:
        """Claim or refresh a zone for an org. A zone already claimed by a
        DIFFERENT org is refused (ValueError): only prove_serve_zone moves one."""
        current = self._conn.execute(
            "SELECT org_uuid FROM serve_zones WHERE zone = ?", (zone,)
        ).fetchone()
        if current is not None and current["org_uuid"] != org:
            raise ValueError("zone is owned by another organization")
        self._conn.execute(
            "INSERT INTO serve_zones (zone, org_uuid, binding_kind,"
            " binding_value, state, verified_at, created_at, updated_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (zone) DO UPDATE SET binding_kind = excluded.binding_kind,"
            " binding_value = excluded.binding_value, state = excluded.state,"
            " verified_at = excluded.verified_at, updated_at = excluded.updated_at",
            (zone, org, binding_kind, binding_value, state, verified_at, now, now),
        )
        self._conn.commit()
        return self.get_serve_zone.__wrapped__(self, zone)  # type: ignore[attr-defined]

    @_locked
    def prove_serve_zone(
        self, zone: str, *, org: str, instead_of: Optional[str],
        binding_kind: str, binding_value: str, now: int, added_by: Optional[str] = None,
    ) -> tuple[dict, list[str]]:
        """*org* has proven the zone, which *instead_of* held until now (None
        for nobody). Returns the row, and the reservations directly under the
        zone that end with the one before. Refused (ValueError) when somebody
        else has it by now, and for a zone given out here (``registry``).
        *added_by* is the member who asked: kept for a zone that is new to the
        organization or was removed, not for one that is only proven again."""
        self._conn.execute("BEGIN IMMEDIATE")
        try:
            row = self._conn.execute(
                "SELECT org_uuid, binding_kind FROM serve_zones WHERE zone = ?", (zone,)).fetchone()
            holder = row["org_uuid"] if row is not None else None
            if holder not in (None, org) and (
                    holder != instead_of or row["binding_kind"] == "registry"):
                raise ValueError("zone is owned by another organization")
            ended = []
            if holder not in (None, org):
                ended = [r["reservation_id"] for r in self._conn.execute(
                    "SELECT reservation_id, host FROM serve_hosts")
                    if r["host"].partition(".")[2] == zone]
                self._conn.executemany("DELETE FROM serve_hosts WHERE reservation_id = ?",
                                       [(r,) for r in ended])
                self._conn.execute("DELETE FROM serve_challenges WHERE name = ?",
                                   (f"_acme-challenge.{zone}.",))
                self._conn.execute("DELETE FROM serve_zones WHERE zone = ?", (zone,))
            self._conn.execute(
                "INSERT INTO serve_zones (zone, org_uuid, binding_kind,"
                " binding_value, state, verified_at, created_at, updated_at, added_by)"
                " VALUES (?, ?, ?, ?, 'active', ?, ?, ?, ?)"
                " ON CONFLICT (zone) DO UPDATE SET added_by = CASE serve_zones.state"
                "  WHEN 'revoked' THEN excluded.added_by ELSE serve_zones.added_by END,"
                " binding_kind = excluded.binding_kind,"
                " binding_value = excluded.binding_value, state = excluded.state,"
                " verified_at = excluded.verified_at, updated_at = excluded.updated_at",
                (zone, org, binding_kind, binding_value, now, now, now, added_by))
            self._conn.commit()
        except Exception:
            self._conn.rollback()
            raise
        return self.get_serve_zone.__wrapped__(self, zone), ended  # type: ignore[attr-defined]

    @_locked
    def set_serve_zone_state(self, zone: str, state: str, *, now: int,
                             verified_at: Optional[int] = None) -> None:
        self._conn.execute(
            "UPDATE serve_zones SET state = ?, updated_at = ?,"
            " verified_at = COALESCE(?, verified_at) WHERE zone = ?",
            (state, now, verified_at, zone),
        )
        self._conn.commit()

    @_locked
    def pages_under(self, zone: str) -> int:
        """How many published addresses stand directly under *zone*."""
        return sum(row["host"].partition(".")[2] == zone
                   for row in self._conn.execute("SELECT host FROM serve_hosts"))

    def active_serve_zones(self) -> dict:
        """{zone: org_uuid} for every ACTIVE org-owned zone."""
        rows = self._conn.execute(
            "SELECT zone, org_uuid FROM serve_zones WHERE state = 'active'"
        ).fetchall()
        return {row["zone"]: row["org_uuid"] for row in rows}

    def list_serve_zones(self, org: Optional[str] = None) -> list:
        sql = ("SELECT zone, org_uuid, binding_kind, binding_value, state,"
               " verified_at, created_at, updated_at FROM serve_zones")
        params: tuple = ()
        if org is not None:
            sql += " WHERE org_uuid = ?"
            params = (org,)
        return [dict(r) for r in self._conn.execute(sql + " ORDER BY zone", params).fetchall()]

    @_locked
    def get_serving_label_owner(self, label: str) -> Optional[str]:
        row = self._conn.execute("SELECT persona_pub FROM serve_labels WHERE label = ?", (label,)).fetchone()
        return row["persona_pub"] if row is not None else None

    @_locked
    def get_persona_label(self, persona_pub: str) -> Optional[str]:
        row = self._conn.execute(
            "SELECT label FROM serve_labels WHERE persona_pub = ?",
            (persona_pub,),
        ).fetchone()
        return row["label"] if row is not None else None

    def registered_serving_keys(self, org: str) -> set:
        """The org's allow-set of registered serving machine pubkeys
        (auto-e2ufw). Empty until onboarding/backfill registers them."""
        rows = self._conn.execute(
            "SELECT machine_pub FROM serve_machine_keys WHERE org_uuid = ?",
            (org,),
        ).fetchall()
        return {row["machine_pub"] for row in rows}

    def count_orgs_with_serving_keys(self) -> int:
        """How many orgs have at least one registered serving key — the
        complement of the un-backfilled set, for the transitional metric."""
        row = self._conn.execute(
            "SELECT COUNT(DISTINCT org_uuid) AS n FROM serve_machine_keys"
        ).fetchone()
        return int(row["n"]) if row is not None else 0

    @_locked
    def register_serving_machine_key(
        self, org: str, machine_pub: str, *, now: int
    ) -> None:
        """Idempotently add a serving machine pubkey to an org's allow-set
        (onboarding and host-terminal backfill). Re-registration is a
        no-op; it never re-keys or removes anything."""
        self._conn.execute(
            "INSERT OR IGNORE INTO serve_machine_keys"
            " (org_uuid, machine_pub, created_at) VALUES (?, ?, ?)",
            (org, machine_pub, now),
        )
        self._conn.commit()

    @_locked
    def bind_persona_label(
        self, persona_pub: str, label: str, *, now: int
    ) -> bool:
        """Bind a persona's immutable serving label on first registration.
        Returns False when the label is already bound to a different
        persona (refused, never renamed)."""
        try:
            self._conn.execute(
                "INSERT INTO serve_labels (persona_pub, label, created_at)"
                " VALUES (?, ?, ?)",
                (persona_pub, label, now),
            )
            self._conn.commit()
            return True
        except sqlite3.IntegrityError:
            self._conn.rollback()
            return False

    @_locked
    def upsert_host_ownership(
        self,
        *,
        reservation_id: str,
        org: str,
        persona_pub: str,
        host: str,
        now: int,
        machine: Optional[str] = None,
    ) -> int:
        """Record/refresh ownership and advance the lease generation.

        Callers validate persona binding and conflicts BEFORE this write;
        the method itself only enforces row identity. Returns the new
        generation — monotonic across restarts by construction.

        ``machine`` (auto-nh1po) is the declared serving machine; a None
        keeps whatever the row already holds — an undeclared registration
        never erases a declaration."""
        self._conn.execute(
            "INSERT INTO serve_hosts (reservation_id, org_uuid, persona_pub,"
            " host, generation, created_at, machine) VALUES (?, ?, ?, ?, 1, ?, ?)"
            " ON CONFLICT (reservation_id) DO UPDATE SET"
            " generation = serve_hosts.generation + 1,"
            " machine = COALESCE(excluded.machine, serve_hosts.machine)",
            (reservation_id, org, persona_pub, host, now, machine),
        )
        self._conn.commit()
        row = self._conn.execute(
            "SELECT generation FROM serve_hosts WHERE reservation_id = ?",
            (reservation_id,),
        ).fetchone()
        return int(row["generation"])

    @_locked
    def deposit_bundle(
        self,
        org_uuid: str,
        topic: str,
        v: int,
        hashes: list,
        ciphertext: bytes,
        signer_pub: str,
        *,
        now: int,
    ) -> int:
        """Store-and-forward one ENCRYPTED bundle; returns its seq.

        The row is the whole L6 disclosure: bundle version, topic,
        hashes, size, and an opaque blob. The store never sees (and
        cannot check) plaintext. ``v`` is stored verbatim so a future
        format bump can still open (or deliberately migrate) old rows.

        Raises :class:`BundleStorageFull` when the organization's bundles
        would exceed MAX_ORG_BUNDLE_BYTES (MAX_GRANTED_BUNDLE_BYTES with a
        relay grant); nothing is stored then.
        """
        granted = self._conn.execute(
            "SELECT 1 FROM relay_grants WHERE org_uuid = ?", (org_uuid,)).fetchone()
        limit = MAX_GRANTED_BUNDLE_BYTES if granted else MAX_ORG_BUNDLE_BYTES
        listed = json.dumps(hashes)
        held = self._conn.execute(
            f"SELECT COALESCE(SUM({_bundle_cost_sql()}), 0) FROM topic_bundles WHERE org_uuid = ?",
            (org_uuid,)).fetchone()[0]
        after = held + bundle_cost(len(ciphertext), listed)
        if after > limit or (
                not granted and after > ORG_BUNDLE_SHARE
                and self.shared_bundle_bytes() + after - max(held, ORG_BUNDLE_SHARE)
                > MAX_SHARED_BUNDLE_BYTES):
            raise BundleStorageFull(org_uuid)
        row = self._conn.execute(
            "INSERT INTO topic_bundles (org_uuid, topic, seq, v, hashes, size, ciphertext,"
            " signer_pub, deposited_at)"
            " SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ?, ?"
            " FROM topic_bundles WHERE org_uuid = ? AND topic = ?"
            " RETURNING seq",
            (org_uuid, topic, v, listed, len(ciphertext), ciphertext,
             signer_pub, now, org_uuid, topic),
        ).fetchone()
        self._conn.commit()
        return row[0]

    @_locked
    def bundles_since(
        self,
        org_uuid: str,
        topic: str,
        since: int,
        limit: int = 64,
        *,
        meta_only: bool = False,
    ) -> list:
        """In order from *since*, as many as fit MAX_FETCH_BYTES (without
        their bodies when *meta_only*) and always at least one."""
        columns = "seq, v, hashes, size" + ("" if meta_only else ", ciphertext")
        rows = self._conn.execute(
            f"SELECT {columns} FROM topic_bundles"
            " WHERE org_uuid = ? AND topic = ? AND seq > ? ORDER BY seq LIMIT ?",
            (org_uuid, topic, since, limit),
        )
        out, held = [], 0
        for r in rows:
            held += bundle_cost(0 if meta_only else r["size"], r["hashes"])
            if out and held > MAX_FETCH_BYTES:
                break
            entry = {"seq": r["seq"], "v": r["v"], "hashes": json.loads(r["hashes"]),
                     "size": r["size"]}
            if not meta_only:
                entry["ciphertext"] = bytes(r["ciphertext"])
            out.append(entry)
        return out

    @_locked
    def bundles_with(self, org_uuid: str, topic: str, want: list, limit: int = 64) -> list:
        """Fetch-missing-by-hash: bundles containing any wanted event id, as
        many as fit MAX_FETCH_BYTES and always at least one.

        Two-phase so the manifest scan never materializes ciphertext:
        blob pages are read only for the (few) matching rows.
        """
        wanted = set(want)
        matched = []
        for row in self._conn.execute(
            "SELECT seq, hashes FROM topic_bundles"
            " WHERE org_uuid = ? AND topic = ? ORDER BY seq",
            (org_uuid, topic),
        ):
            if wanted & set(json.loads(row["hashes"])):
                matched.append(row["seq"])
                if len(matched) >= limit:
                    break
        out, held = [], 0
        for seq in matched:
            r = self._conn.execute(
                "SELECT seq, v, hashes, size, ciphertext FROM topic_bundles"
                " WHERE org_uuid = ? AND topic = ? AND seq = ?",
                (org_uuid, topic, seq),
            ).fetchone()
            held += bundle_cost(r["size"], r["hashes"])
            if out and held > MAX_FETCH_BYTES:
                break
            out.append(
                {
                    "seq": r["seq"],
                    "v": r["v"],
                    "hashes": json.loads(r["hashes"]),
                    "size": r["size"],
                    "ciphertext": bytes(r["ciphertext"]),
                }
            )
        return out

    # -- listings (L1 listing directory — signed cards + attestations) ----------

    @staticmethod
    def _listing_row(row) -> dict:
        return {
            "publisher": row["publisher"],
            "name": row["name"],
            "seq": row["seq"],
            "listing_id": row["listing_id"],
            "prev_id": row["prev_id"],
            "version": row["version"],
            "bundle_hash": row["bundle_hash"],
            "claim": row["claim"],
            "root_pub": row["root_pub"],
            "created_at": row["created_at"],
            "revoked_at": row["revoked_at"],
        }

    def get_listing(self, listing_id: str) -> Optional[dict]:
        row = self._conn.execute(
            "SELECT * FROM listings WHERE listing_id = ?", (listing_id,)
        ).fetchone()
        return self._listing_row(row) if row is not None else None

    def listing_head(self, publisher: str, name: str) -> Optional[dict]:
        """The newest row for ``(publisher, name)`` — revoked or not."""
        row = self._conn.execute(
            "SELECT * FROM listings WHERE publisher = ? AND name = ?"
            " ORDER BY seq DESC LIMIT 1",
            (publisher, name),
        ).fetchone()
        return self._listing_row(row) if row is not None else None

    def insert_listing(
        self,
        *,
        publisher: str,
        name: str,
        listing_id: str,
        prev_id: Optional[str],
        version: str,
        bundle_hash: str,
        claim: str,
        root_pub: str,
        signer_pub: str,
        subject_kind: str,
        subject_id: str,
        now: int,
    ) -> int:
        """Append one accepted listing claim; returns its chain seq.

        ``root_pub`` is the publisher org's bound root AT ACCEPT TIME —
        the anchor the key-continuity update rule checks against. seq
        allocation is a single INSERT..SELECT so concurrent writers
        cannot both observe the same MAX and collide on the PK.
        """
        row = self._conn.execute(
            "INSERT INTO listings (publisher, name, seq, listing_id, prev_id,"
            " version, bundle_hash, claim, root_pub, signer_pub, subject_kind,"
            " subject_id, created_at, revoked_at)"
            " SELECT ?, ?, COALESCE(MAX(seq), 0) + 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, NULL"
            " FROM listings WHERE publisher = ? AND name = ?"
            " RETURNING seq",
            (publisher, name, listing_id, prev_id, version, bundle_hash, claim,
             root_pub, signer_pub, subject_kind, subject_id, now,
             publisher, name),
        ).fetchone()
        self._conn.commit()
        return row[0]

    def listing_history(self, publisher: str, name: str) -> list:
        """Chain metadata, oldest first — deliberately WITHOUT the claim
        column, so a long chain of icon-heavy cards stays cheap to list;
        any single card is fetched by its head/id."""
        rows = self._conn.execute(
            "SELECT listing_id, seq, prev_id, version, bundle_hash, root_pub,"
            " created_at, revoked_at"
            " FROM listings WHERE publisher = ? AND name = ? ORDER BY seq",
            (publisher, name),
        ).fetchall()
        return [dict(r) for r in rows]

    def list_active_listings(
        self, *, publisher: Optional[str] = None, name: Optional[str] = None,
        limit: int = 256,
    ) -> list:
        """Directory view: the unrevoked head of every listing chain.

        Names are labels, not property — a name filter can return heads
        from several publishers, none privileged over the others.
        """
        query = (
            "SELECT * FROM listings AS l WHERE l.revoked_at IS NULL"
            " AND l.seq = (SELECT MAX(seq) FROM listings"
            "              WHERE publisher = l.publisher AND name = l.name)"
        )
        args: list = []
        if publisher is not None:
            query += " AND l.publisher = ?"
            args.append(publisher)
        if name is not None:
            query += " AND l.name = ?"
            args.append(name)
        query += " ORDER BY l.publisher, l.name LIMIT ?"
        args.append(limit)
        return [self._listing_row(r) for r in self._conn.execute(query, args)]

    def revoke_listing(self, publisher: str, name: str, *, now: int) -> int:
        """Mark every unrevoked row of the chain revoked; returns count."""
        cur = self._conn.execute(
            "UPDATE listings SET revoked_at = ?"
            " WHERE publisher = ? AND name = ? AND revoked_at IS NULL",
            (now, publisher, name),
        )
        self._conn.commit()
        return cur.rowcount

    def root_continuity(self, org_uuid: str, current_root: str) -> set:
        """Roots connected to *current_root* through the org's rebind trail.

        The set of keys the CURRENT binding is a legitimate successor of:
        walk the ``rebinds`` audit edges backwards from the current root.
        A root that got the UUID by expiry-reclaim has no edge into this
        set, which is exactly what "account is never authority" means for
        listing updates.
        """
        predecessors: dict = {}
        for edge in self._conn.execute(
            "SELECT old_root_pub, new_root_pub FROM rebinds WHERE org_uuid = ?",
            (org_uuid,),
        ):
            predecessors.setdefault(edge["new_root_pub"], []).append(edge["old_root_pub"])
        # BFS over the reverse edges — linear in the rebind count, which an
        # org can grow one signed rebind at a time.
        continuity = {current_root}
        frontier = [current_root]
        while frontier:
            for old_root in predecessors.get(frontier.pop(), ()):
                if old_root not in continuity:
                    continuity.add(old_root)
                    frontier.append(old_root)
        return continuity

    # -- attestations ------------------------------------------------------------

    def add_attestation(
        self, attestation_id: str, payload: dict, record: str, *, now: int
    ) -> None:
        """Store a signature-verified attestation record.

        Keyed by the logical claim; a record with a newer ``ts`` replaces
        the row, an older-or-equal one is a no-op (redelivery of the
        identical record therefore idempotent) — so a replayed stale
        attestation can never roll a refreshed claim back.
        """
        existing = self._conn.execute(
            "SELECT ts FROM attestations WHERE attestor_pub = ? AND subject_pub = ?"
            " AND claim_type = ? AND claim_value = ?",
            (payload["attestor"], payload["subject"],
             payload["claim_type"], payload["claim_value"]),
        ).fetchone()
        if existing is not None and existing["ts"] >= payload["ts"]:
            return
        self._conn.execute(
            "INSERT INTO attestations (attestor_pub, subject_pub, claim_type,"
            " claim_value, attestation_id, record, ts, expires_at, received_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (attestor_pub, subject_pub, claim_type, claim_value)"
            " DO UPDATE SET attestation_id = excluded.attestation_id,"
            " record = excluded.record, ts = excluded.ts,"
            " expires_at = excluded.expires_at, received_at = excluded.received_at",
            (payload["attestor"], payload["subject"], payload["claim_type"],
             payload["claim_value"], attestation_id, record,
             payload["ts"], payload["ts"] + payload["ttl"], now),
        )
        self._conn.commit()

    def attestations_for_subject(
        self, subject_pub: str, *, now: int, limit: int = 256
    ) -> list:
        """Live (unexpired) attestation records about *subject_pub*,
        freshest first (the useful end when the page cap bites)."""
        rows = self._conn.execute(
            "SELECT * FROM attestations WHERE subject_pub = ? AND expires_at > ?"
            " ORDER BY ts DESC, attestation_id LIMIT ?",
            (subject_pub, now, limit),
        ).fetchall()
        return [
            {
                "attestation_id": r["attestation_id"],
                "attestor": r["attestor_pub"],
                "subject": r["subject_pub"],
                "claim_type": r["claim_type"],
                "claim_value": r["claim_value"],
                "record": r["record"],
                "ts": r["ts"],
                "expires_at": r["expires_at"],
            }
            for r in rows
        ]

    def purge_expired_attestations(self, *, now: int) -> int:
        """TTL sweep: drop records past their declared expiry."""
        cur = self._conn.execute("DELETE FROM attestations WHERE expires_at <= ?", (now,))
        self._conn.commit()
        return cur.rowcount

    # -- witness (F4 equivocation witness — append-only head-set log, L5) -------

    def _witness_row(self, row) -> dict:
        """A stored row as ``{entry, entry_id}`` — the shape the app signs."""
        return {
            "entry": {
                "org": row["org_uuid"],
                "topic": row["topic"],
                "seq": row["seq"],
                "heads": json.loads(row["heads"]),
                "prev": row["prev_id"],
                "publisher": row["publisher"],
            },
            "entry_id": row["entry_id"],
        }

    # -- committed membership (graph://da0dd9fb-e75, auto-1wxet) ---------------

    @_locked
    def get_membership_state(self, org_uuid: str) -> Optional[MembershipState]:
        row = self._conn.execute(
            "SELECT * FROM membership_state WHERE org_uuid = ?", (org_uuid,)
        ).fetchone()
        if row is None:
            return None
        return MembershipState(
            org_uuid=row["org_uuid"],
            seq=row["seq"],
            members_root=row["members_root"],
            checkpointers_root=row["checkpointers_root"],
            ledger_head=row["ledger_head"],
            checkpoint=json.loads(row["checkpoint"]),
            verified_at=row["verified_at"],
        )

    @_locked
    def advance_membership_state(self, org_uuid: str, record: dict, *, now: int) -> None:
        """Adopt an ALREADY-VALIDATED checkpoint: upsert the verified tuple
        and append the evidence row in one transaction. Callers run
        :func:`validate_membership_advance` first — this method persists,
        it does not judge."""
        self._conn.execute(
            "INSERT INTO membership_state (org_uuid, seq, members_root,"
            " checkpointers_root, ledger_head, checkpoint, verified_at)"
            " VALUES (?, ?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (org_uuid) DO UPDATE SET seq=excluded.seq,"
            " members_root=excluded.members_root,"
            " checkpointers_root=excluded.checkpointers_root,"
            " ledger_head=excluded.ledger_head,"
            " checkpoint=excluded.checkpoint,"
            " verified_at=excluded.verified_at",
            (org_uuid, record["seq"], record["members_root"],
             record["checkpointers_root"], record["ledger_head"],
             json.dumps(record, sort_keys=True, separators=(",", ":")), now),
        )
        self._conn.execute(
            "INSERT INTO membership_checkpoints (org_uuid, seq, record,"
            " accepted_at) VALUES (?, ?, ?, ?)",
            (org_uuid, record["seq"],
             json.dumps(record, sort_keys=True, separators=(",", ":")), now),
        )
        self._conn.commit()

    @_locked
    def membership_checkpoint_history(self, org_uuid: str, limit: int = 100_000) -> list:
        """Every accepted checkpoint record, in adoption order — the replay
        source :meth:`rebuild_membership_state` consumes."""
        rows = self._conn.execute(
            "SELECT record FROM membership_checkpoints WHERE org_uuid = ?"
            " ORDER BY id LIMIT ?",
            (org_uuid, limit),
        ).fetchall()
        return [json.loads(r["record"]) for r in rows]

    def rebuild_membership_state(self, org_uuid: str, root_pub: str) -> Optional[dict]:
        """Replay the accepted-checkpoint history through the SAME adoption
        rule the submission route runs, returning the final record — the
        deploy runbook's recovery check: the result must equal the stored
        ``membership_state`` checkpoint exactly. Raises on a history that no
        longer validates (evidence of tampering, not a recoverable state).
        Read-only: it never writes."""
        state: Optional[dict] = None
        for record in self.membership_checkpoint_history(org_uuid):
            validate_membership_advance(state, record, root_pub)
            state = record
        return state

    @_locked
    def witness_tip(self, org_uuid: str, topic: str) -> Optional[dict]:
        """The current head-set attestation entry, or ``None`` if empty."""
        row = self._conn.execute(
            "SELECT * FROM witness_log WHERE org_uuid = ? AND topic = ?"
            " ORDER BY seq DESC LIMIT 1",
            (org_uuid, topic),
        ).fetchone()
        return self._witness_row(row) if row is not None else None

    @_locked
    def append_witness(
        self, org_uuid: str, topic: str, heads: list, publisher: str, *, now: int
    ) -> dict:
        """Append one head-set to the chain; returns its ``{entry, entry_id}``.

        The new entry is chained to the current tip (``prev`` = tip's
        content address, ``seq`` = tip seq + 1), which is what makes the
        served log tamper-evident: a rewrite of any past entry breaks the
        hash chain the members already hold signed. Re-attesting the head
        set already at the tip is idempotent — it returns the tip unchanged
        so a quiet org's heartbeat never grows the log (matching the hint
        stream's dedup). The store is single-writer; the ``(org, topic,
        seq)`` primary key is the backstop that turns any lost race into a
        loud ``IntegrityError`` rather than a forked chain.
        """
        heads_sorted = sorted(set(heads))
        tip = self.witness_tip(org_uuid, topic)
        if tip is not None and tip["entry"]["heads"] == heads_sorted:
            return tip
        seq = 1 if tip is None else tip["entry"]["seq"] + 1
        prev = None if tip is None else tip["entry_id"]
        entry = build_entry(org_uuid, topic, seq, heads_sorted, prev, publisher)
        eid = _entry_id(entry)
        self._conn.execute(
            "INSERT INTO witness_log (org_uuid, topic, seq, heads, prev_id,"
            " entry_id, publisher, witnessed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (org_uuid, topic, seq, json.dumps(entry["heads"]), prev, eid, publisher, now),
        )
        self._conn.commit()
        return {"entry": entry, "entry_id": eid}

    @_locked
    def witness_since(
        self, org_uuid: str, topic: str, since: int, limit: int = 256
    ) -> list:
        """Chain entries with ``seq > since`` (for the client's chain walk)."""
        rows = self._conn.execute(
            "SELECT * FROM witness_log WHERE org_uuid = ? AND topic = ? AND seq > ?"
            " ORDER BY seq LIMIT ?",
            (org_uuid, topic, since, limit),
        ).fetchall()
        return [self._witness_row(r) for r in rows]

    # -- Witness v2: one grouped, timestamped chain per org (auto-jqd9q) --------

    def _witness_row_v2(self, row) -> dict:
        return {
            "entry": {
                "v": 2,
                "org": row["org_uuid"],
                "seq": row["seq"],
                "prev": row["prev_id"],
                "t": row["t"],
                "heads": json.loads(row["heads_json"]),
                "publisher": row["publisher"],
            },
            "entry_id": row["entry_id"],
        }

    @_locked
    def witness_tip_v2(self, org_uuid: str) -> Optional[dict]:
        """The org's current v2 tip attestation entry, or ``None`` if empty."""
        row = self._conn.execute(
            "SELECT * FROM witness_log_v2 WHERE org_uuid = ? ORDER BY seq DESC LIMIT 1",
            (org_uuid,),
        ).fetchone()
        return self._witness_row_v2(row) if row is not None else None

    def _migrate_v1_to_v2_if_needed(self, org_uuid: str, *, now: int) -> None:
        """One-time, at the first v2 append for an org: if the v2 chain is empty
        and v1 chains exist, seed ``seq 1`` from the v1 topic tips.

        Each v1 topic's tip head set maps to its v2 group — ``storage`` stays
        ``storage``, every other v1 topic (the ledger topic included) maps to
        ``authority``. The archived v1 chain is left in place and fetchable.
        Clients holding a v1 journal treat this first v2 attestation as a fresh
        baseline (the client's v1 re-anchor).
        """
        if self._conn.execute(
            "SELECT 1 FROM witness_log_v2 WHERE org_uuid = ? LIMIT 1", (org_uuid,)
        ).fetchone() is not None:
            return
        v1_topics = [
            r["topic"] for r in self._conn.execute(
                "SELECT DISTINCT topic FROM witness_log WHERE org_uuid = ?", (org_uuid,)
            ).fetchall()
        ]
        if not v1_topics:
            return
        heads_by_group: dict = {}
        for topic in v1_topics:
            tip = self.witness_tip(org_uuid, topic)
            if tip is None:
                continue
            group = "storage" if topic == "storage" else "authority"
            merged = set(heads_by_group.get(group, [])) | set(tip["entry"]["heads"])
            heads_by_group[group] = sorted(merged)
        if not heads_by_group:
            return
        entry = build_entry_v2(org_uuid, 1, heads_by_group, None, now, tip["entry"]["publisher"])
        eid = _entry_id(entry)
        self._conn.execute(
            "INSERT INTO witness_log_v2 (org_uuid, seq, prev_id, t, heads_json,"
            " entry_id, publisher, witnessed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (org_uuid, 1, None, now, json.dumps(entry["heads"]), eid,
             entry["publisher"], now),
        )
        self._conn.commit()

    @_locked
    def append_witness_v2(
        self, org_uuid: str, topic: str, heads: list, publisher: str, *, now: int
    ) -> dict:
        """Append one topic's head set into the org's single grouped chain.

        ``topic`` must be a member of :data:`WITNESS_TOPICS`. The stored entry
        always carries the FULL current head map — every topic seen so far,
        with this publication's topic replaced — so domination and re-serves are
        self-contained. Idempotent when the resulting map equals the tip's.
        ``t = max(now, tip.t)`` so the chain's timestamp is non-decreasing by
        construction and the server never emits a backdated entry. The
        ``(org, seq)`` primary key turns any lost single-writer race into a loud
        ``IntegrityError`` rather than a forked chain.
        """
        if topic not in WITNESS_TOPICS:
            raise ValueError(f"unknown witness topic {topic!r}")
        self._migrate_v1_to_v2_if_needed(org_uuid, now=now)
        tip = self.witness_tip_v2(org_uuid)
        current = dict(tip["entry"]["heads"]) if tip is not None else {}
        current[topic] = sorted(set(heads))
        if tip is not None and current == tip["entry"]["heads"]:
            return tip
        seq = 1 if tip is None else tip["entry"]["seq"] + 1
        prev = None if tip is None else tip["entry_id"]
        t = now if tip is None else max(now, tip["entry"]["t"])
        entry = build_entry_v2(org_uuid, seq, current, prev, t, publisher)
        eid = _entry_id(entry)
        self._conn.execute(
            "INSERT INTO witness_log_v2 (org_uuid, seq, prev_id, t, heads_json,"
            " entry_id, publisher, witnessed_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (org_uuid, seq, prev, t, json.dumps(entry["heads"]), eid, publisher, now),
        )
        self._conn.commit()
        return {"entry": entry, "entry_id": eid}

    @_locked
    def witness_since_v2(self, org_uuid: str, since: int, limit: int = 256) -> list:
        """v2 chain entries with ``seq > since`` (for the client's chain walk)."""
        rows = self._conn.execute(
            "SELECT * FROM witness_log_v2 WHERE org_uuid = ? AND seq > ?"
            " ORDER BY seq LIMIT ?",
            (org_uuid, since, limit),
        ).fetchall()
        return [self._witness_row_v2(r) for r in rows]

    # -- E1 session linking (§4.7, §4.8, §6.8) ---------------------------------

    def _row_to_session(self, row) -> LinkSession:
        return LinkSession(
            session_id=row["session_id"],
            org_uuid=row["org_uuid"],
            subject_kind=row["subject_kind"],
            subject_id=row["subject_id"],
            dashboard_origin=row["dashboard_origin"],
            identified=bool(row["identified"]),
            created_at=row["created_at"],
            expires_at=row["expires_at"],
        )

    @_locked
    def get_session(self, session_id: str) -> Optional[LinkSession]:
        row = self._conn.execute(
            "SELECT * FROM link_sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        return self._row_to_session(row) if row is not None else None

    @_locked
    def create_anonymous_session(self, session_id: str, *, now: int, expires_at: int) -> None:
        """Open a fresh anonymous session (identified=0, no identity)."""
        self._conn.execute(
            "INSERT INTO link_sessions (session_id, org_uuid, subject_kind, subject_id,"
            " dashboard_origin, identified, created_at, expires_at)"
            " VALUES (?, NULL, NULL, NULL, NULL, 0, ?, ?)",
            (session_id, now, expires_at),
        )
        self._conn.commit()

    @_locked
    def purge_expired_sessions(self, *, now: int) -> int:
        cur = self._conn.execute("DELETE FROM link_sessions WHERE expires_at < ?", (now,))
        self._conn.commit()
        return cur.rowcount

    # -- QR challenges ---------------------------------------------------------

    @_locked
    def create_challenge(
        self, nonce: str, session_id: str, *, now: int, expires_at: int
    ) -> None:
        self._conn.execute(
            "INSERT INTO link_challenges (nonce, session_id, created_at, expires_at, redeemed_at)"
            " VALUES (?, ?, ?, ?, NULL)",
            (nonce, session_id, now, expires_at),
        )
        self._conn.commit()

    @_locked
    def get_challenge(self, nonce: str) -> Optional[LinkChallenge]:
        row = self._conn.execute(
            "SELECT * FROM link_challenges WHERE nonce = ?", (nonce,)
        ).fetchone()
        if row is None:
            return None
        return LinkChallenge(
            nonce=row["nonce"],
            session_id=row["session_id"],
            created_at=row["created_at"],
            expires_at=row["expires_at"],
            redeemed_at=row["redeemed_at"],
        )

    @_locked
    def purge_expired_challenges(self, *, now: int) -> int:
        cur = self._conn.execute("DELETE FROM link_challenges WHERE expires_at < ?", (now,))
        self._conn.commit()
        return cur.rowcount

    # -- assertion anti-replay -------------------------------------------------

    @_locked
    def commit_redemption(
        self,
        *,
        nonce: str,
        org_uuid: str,
        assertion_expires_at: int,
        challenge: Optional[str],
        target_session: str,
        subject_kind: str,
        subject_id: str,
        dashboard_origin: str,
        now: int,
        session_expires_at: int,
    ) -> str:
        """Atomically redeem an assertion → identified session.

        The whole state transition — spend the single-use assertion nonce,
        redeem the single-use QR challenge (if any), and upgrade the target
        session to identified — commits as ONE transaction under the store
        lock. So under any level of concurrency the outcome is exactly one
        winner and every loser a clean, deterministic verdict, never a torn
        write or a SQLite API-misuse error. Returns:

        - ``"ok"``        — this call performed the redemption;
        - ``"replay"``    — the assertion nonce was already spent;
        - ``"challenge"`` — the QR challenge was gone / expired / already
          redeemed (a lost race), and NOTHING was committed (the nonce is
          rolled back, so a retry with a fresh challenge is still possible).

        Idempotency of the session upsert lets a QR flow upgrade an existing
        anonymous row in place while a same-browser flow inserts a fresh id.
        """
        try:
            spent = self._conn.execute(
                "INSERT OR IGNORE INTO consumed_assertions (nonce, org_uuid, expires_at)"
                " VALUES (?, ?, ?)",
                (nonce, org_uuid, assertion_expires_at),
            )
            if spent.rowcount != 1:
                self._conn.rollback()
                return "replay"

            if challenge is not None:
                redeemed = self._conn.execute(
                    "UPDATE link_challenges SET redeemed_at = ?"
                    " WHERE nonce = ? AND redeemed_at IS NULL AND expires_at >= ?",
                    (now, challenge, now),
                )
                if redeemed.rowcount != 1:
                    # Lost the single-use challenge race — undo the nonce
                    # spend too, so this whole attempt is a clean no-op.
                    self._conn.rollback()
                    return "challenge"

            self._conn.execute(
                "INSERT INTO link_sessions (session_id, org_uuid, subject_kind, subject_id,"
                " dashboard_origin, identified, created_at, expires_at)"
                " VALUES (?, ?, ?, ?, ?, 1, ?, ?)"
                " ON CONFLICT (session_id) DO UPDATE SET"
                " org_uuid = excluded.org_uuid, subject_kind = excluded.subject_kind,"
                " subject_id = excluded.subject_id, dashboard_origin = excluded.dashboard_origin,"
                " identified = 1, expires_at = excluded.expires_at",
                (target_session, org_uuid, subject_kind, subject_id, dashboard_origin,
                 now, session_expires_at),
            )
            self._conn.commit()
            return "ok"
        except BaseException:
            self._conn.rollback()
            raise

    @_locked
    def assertion_consumed(self, nonce: str) -> bool:
        row = self._conn.execute(
            "SELECT 1 FROM consumed_assertions WHERE nonce = ?", (nonce,)
        ).fetchone()
        return row is not None

    @_locked
    def purge_expired_assertions(self, *, now: int) -> int:
        cur = self._conn.execute("DELETE FROM consumed_assertions WHERE expires_at < ?", (now,))
        self._conn.commit()
        return cur.rowcount

    # -- I12 view attribution --------------------------------------------------

    @_locked
    def record_view_attribution(
        self,
        session_id: str,
        token: str,
        *,
        subject_kind: str,
        subject_id: str,
        org_uuid: str,
        now: int,
    ) -> None:
        """Attribute an identified view to a subject — ONLY ever called for
        a grant that required auth (I12)."""
        self._conn.execute(
            "INSERT INTO link_view_attributions (session_id, token, subject_kind,"
            " subject_id, org_uuid, viewed_at) VALUES (?, ?, ?, ?, ?, ?)"
            " ON CONFLICT (session_id, token) DO UPDATE SET viewed_at = excluded.viewed_at",
            (session_id, token, subject_kind, subject_id, org_uuid, now),
        )
        self._conn.commit()

    @_locked
    def view_attributions(self, token: Optional[str] = None) -> list:
        """All recorded view attributions (optionally for one token).

        The I12 assertion surface: for a no-auth grant this is empty even
        after an identified session fetched the envelope.
        """
        if token is None:
            rows = self._conn.execute(
                "SELECT * FROM link_view_attributions ORDER BY viewed_at"
            ).fetchall()
        else:
            rows = self._conn.execute(
                "SELECT * FROM link_view_attributions WHERE token = ? ORDER BY viewed_at",
                (token,),
            ).fetchall()
        return [dict(r) for r in rows]
