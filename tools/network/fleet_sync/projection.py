"""Audience projections over the replicated surface (bead auto-cshno).

The projections decide *which* rows a serve emits, over the one policy
inventory every peer already agrees on (the ``compatibility_digest`` never
changes; a projection is a filter, not a new surface).

- :attr:`Projection.FULL` is the whole replicated surface every fleet and org
  peer receives. Every predicate here admits every row, so a FULL serve is
  byte-identical to the engine before this module existed.

- :attr:`Projection.HOST` is the surface a host service's admission receives
  (auto-yhsbs.4; decision note graph://d8214670-eb6 Q7, T4): the
  organization's ledger events, adopted membership checkpoints and shared-folder
  and folder-head rows (the sets whose schema declares ``@host_readable``) -- the
  ``settings`` rows of :func:`host_set_ids` -- and no other table or set.
  The server chooses it when the admitted persona holds the host role in the
  fold (``org_authority.is_host``); the peer cannot ask for it or avoid it.

- :attr:`Projection.MEMBER` is the surface another member's computer receives
  (auto-y6v2v): everything but a person's sessions, that is what was said in
  them, their summaries and files, and what is written to them. A session
  stays on its person's own computers. For a row held back NOTHING is sent,
  never a tombstone: every computer passes on what it holds, so a deletion
  would come back and erase the session at home.

- :attr:`Projection.PUBLIC` is the surface an ``org:follow`` admission
  receives (design of record graph://5f2f5a49-00d §10.2): an organization's
  **published and canonical** ``sources``, the ``thoughts``/``derivations``/
  ``tags``/``attachments`` that name one of those sources, and its published,
  non-deprecated ``settings``. Every other table is excluded -- never emitted
  and never tombstoned, because a follower never held it.

The PUBLIC source predicate reuses
:data:`tools.graph.cross_org.PEER_VISIBLE_STATES`, the same publication ladder
the on-disk cross-org read filter enforces, so the wire projection and the
read filter can never drift apart.

A note on ``tags``. The record names four satellite tables filtered by
``source_id``; three of them (``thoughts``, ``derivations``, ``attachments``)
carry a ``source_id`` column that references a source. The ``tags`` table is a
global name->description registry keyed by ``name`` with no ``source_id``
column (a source's own tags live in ``sources.metadata``, and travel with the
source row). It therefore names no source and is never admitted into the
public surface -- which is exactly the predicate "admitted when their
``source_id`` names an admitted source", read literally, and is safe: no
private row leaks. It is kept in :data:`SATELLITE_TABLES` so the tuple matches
the record, and the SQL / enumeration helpers below never reference a
``source_id`` column it does not have.
"""

from __future__ import annotations

import enum
from typing import Mapping

from tools.graph.cross_org import PEER_VISIBLE_STATES


class Projection(enum.Enum):
    """The audience a serve is projecting for."""

    FULL = "full"
    PUBLIC = "public"
    HOST = "host"
    MEMBER = "member"


#: The dependent tables whose rows belong to the public surface only through a
#: source they name. Fixed by the record §10.2 as exactly these four;
#: ``note_comments`` and ``captures`` are excluded by FR2 and never appear.
SATELLITE_TABLES = ("thoughts", "derivations", "tags", "attachments")

#: The satellite tables that actually carry a ``source_id`` column, and so can
#: name a source. ``tags`` (see the module docstring) does not.
SOURCE_LINKED_SATELLITE_TABLES = ("thoughts", "derivations", "attachments")

#: Every table the PUBLIC projection can emit. Anything not here is excluded.
PROJECTED_TABLES = ("sources", *SATELLITE_TABLES, "settings")

#: ``'published', 'canonical'`` as a SQL value list, built from
#: PEER_VISIBLE_STATES so the states are stated in exactly one place.
PUBLIC_STATES_SQL = ", ".join(f"'{state}'" for state in PEER_VISIBLE_STATES)


def source_row_is_public(row: Mapping[str, object]) -> bool:
    """A ``sources`` row is admitted iff its state is peer-visible."""
    return row.get("publication_state") in PEER_VISIBLE_STATES


#: The settings sets a follower may receive. Publication state alone is not
#: the public surface: members replicate the org ledger, member profiles and
#: fleet reachability at ``published`` so that MEMBERS get them, and the
#: first real follow (2026-09-25, Boatlore <- Autonomy) carried all of it —
#: 21 ledger events that built the members and roles on the follower, two
#: machines' serving keys and addresses, the coordinator action registry.
#: A set crosses a follow only when named here, whatever its rows' state.
#: The org identity row (name, byline, color) is what lets the follower show
#: the org it follows; the primers and capability contracts are what the
#: bootstrap package resolves from the public surface (design of record
#: graph://5f2f5a49-00d FR2, D5). Add a set here deliberately, with the
#: operator's ruling, never by promoting its rows.
FOLLOW_VISIBLE_SET_IDS: frozenset[str] = frozenset({
    "autonomy.org",
    "autonomy.org.primer",
    "autonomy.org.capability.primer",
    "autonomy.capability.contract",
})

#: ``FOLLOW_VISIBLE_SET_IDS`` as a SQL value list.
FOLLOW_VISIBLE_SET_IDS_SQL = ", ".join(
    f"'{set_id}'" for set_id in sorted(FOLLOW_VISIBLE_SET_IDS)
)


def settings_row_is_public(row: Mapping[str, object]) -> bool:
    """A ``settings`` row is admitted iff its set is follower-visible, it is
    peer-visible and it is not deprecated."""
    return (
        row.get("set_id") in FOLLOW_VISIBLE_SET_IDS
        and row.get("publication_state") in PEER_VISIBLE_STATES
        and not row.get("deprecated")
    )


def follower_accepts(mutation) -> bool:
    """Whether a follower takes *mutation* into its mirror.

    The publisher projects what it sends; the follower holds the same line on
    what it receives, so what a mirror can contain never depends on the
    publisher's software. A tombstone is taken for any table a mirror holds.
    """
    table = mutation.table
    if table == "settings":
        if mutation.address[0] not in FOLLOW_VISIBLE_SET_IDS:
            return False
        return mutation.tombstone or settings_row_is_public(
            {"set_id": mutation.address[0], **dict(mutation.values)})
    if table == "sources":
        return mutation.tombstone or source_row_is_public(dict(mutation.values))
    return table in SOURCE_LINKED_SATELLITE_TABLES


def host_set_ids() -> frozenset[str]:
    """The settings sets a host admission receives: those whose schema
    declares ``@host_readable`` (``tools/graph/schemas/registry.py``). Who
    may read a set is declared by its schema, never by a list here
    (graph://d72e25ec-a41). Today: the organization's ledger events and
    adopted membership checkpoints, which a host verifies launches against,
    and the shared-folder and folder-head rows, which it keeps a copy by.
    Nothing else crosses to a host."""
    from tools.graph.schemas import host_readable_set_ids

    return host_readable_set_ids()


#: Every table the HOST projection can emit.
HOST_TABLES = ("settings",)


def host_predicate_sql(table: str) -> str | None:
    """The SQL admittance expression for *table* under HOST, or None when the
    table is excluded entirely."""
    if table == "settings":
        # Set ids are code constants (schema ``set_id`` values), never input.
        listed = ", ".join(f"'{set_id}'" for set_id in sorted(host_set_ids()))
        return f"set_id IN ({listed})" if listed else "0"
    return None


def host_address_admitted(table: str, address: tuple) -> bool:
    """Whether a catalog address belongs to the HOST surface: a ``settings``
    row (whose address leads with its ``set_id``) of a host-readable set.
    Decided on the address alone, so a tombstone of any other set is never
    sent to a host either."""
    return table == "settings" and bool(address) and address[0] in host_set_ids()


def host_address_ranges() -> tuple[tuple[bytes, bytes], ...]:
    """Half-open ``[low, high)`` byte ranges of the catalog's address key
    that together hold exactly the HOST surface: for each host-readable set,
    the settings addresses that lead with its ``set_id``. An address is
    ``encode_value(["settings", [set_id, revision, key, publication, role]])``
    with a sixth item (the signer) on a signed row, and that encoding is
    frozen, so a set's addresses share one prefix per item count."""
    from tools.network.fleet_sync.codec import encode_value
    ranges = []
    for set_id in sorted(host_set_ids()):
        lead = len(encode_value(set_id))
        for items in (5, 6):
            body = [set_id] + [""] * (items - 1)
            whole = encode_value(["settings", body])
            inner = encode_value(body)
            # outer list header + table string, then the inner list header
            # (tag + count) and the set_id string.
            low = whole[: len(whole) - len(inner) + 1 + 4 + lead]
            ranges.append((low, _prefix_end(low)))
    return tuple(ranges)


def _prefix_end(prefix: bytes) -> bytes:
    """The smallest byte string greater than every string with *prefix*."""
    trimmed = prefix.rstrip(b"\xff")
    return trimmed[:-1] + bytes([trimmed[-1] + 1])


#: Tables whose rows hang on the source named in ``source_id``.
SOURCE_BOUND_TABLES = ("thoughts", "derivations", "claims", "captures", "attachments",
                       "note_comments", "note_versions", "note_reads")

#: Of those, what is said in a source, and its files.
WORD_TABLES = ("thoughts", "derivations", "claims", "captures", "attachments")

#: Of those, the ones whose row may name no source and is then the
#: organization's: a file kept for itself. A claim or a captured thought
#: without a source is somebody's words, so it stays.
_GOES_WITHOUT_A_SOURCE = frozenset({"attachments", "note_comments", "note_versions", "note_reads"})

#: Tables that never go: threads collect a person's captured thoughts.
STAYING_TABLES = frozenset({"threads"})

#: What the ends of a link, or what a node refers to, may be besides a source,
#: a thought and a derivation, whose own row decides. These are names of things
#: the organization keeps elsewhere. A kind not named here stays, with the
#: whole row, since its metadata can hold a remark on it.
MEMBER_LINK_KINDS: tuple[str, ...] = ("bead", "mission", "present", "deck", "design", "url")

#: The kinds of source another member's computer receives: what somebody wrote
#: down for the organization. Everything else is said, not written down: a
#: session, an agent's run, a conversation brought in. It stays at home, and so
#: does a kind nobody has thought of here yet. Add one on purpose only.
MEMBER_SOURCE_TYPES: tuple[str, ...] = ("note", "docs", "document", "musing", "url")

_MEMBER_TYPES_SQL = ", ".join(f"'{kind}'" for kind in MEMBER_SOURCE_TYPES)

#: The ids of all sources this store ever had that members aren't given. Such
#: an id stays one: nothing under it goes to a member or is changed by one,
#: whatever a row says later and when the source is deleted. Triggers fill it,
#: whoever writes. It belongs to this store and goes nowhere.
STAYS_HERE_TABLE = "fleet_sync_stays_here"
#: Named so that they don't count as capture triggers.
_STAYS_HERE_TRIGGERS = ("sources_stay_here_insert", "sources_stay_here_update")


def stays_here_kept(conn) -> bool:
    """Whether the triggers are there: a rebuilt table loses them."""
    return conn.execute(
        "SELECT COUNT(*) FROM sqlite_master WHERE type='trigger' AND name IN (?, ?)", _STAYS_HERE_TRIGGERS,
    ).fetchone()[0] == 2


def keep_what_stays_here(conn) -> None:
    """Create the table and its triggers, and enter what is there already."""
    conn.execute(f"CREATE TABLE IF NOT EXISTS {STAYS_HERE_TABLE}(id TEXT PRIMARY KEY) WITHOUT ROWID")
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='sources'").fetchone():
        return
    for name, event in zip(_STAYS_HERE_TRIGGERS, ("INSERT", "UPDATE")):
        conn.execute(
            f"CREATE TRIGGER IF NOT EXISTS {name} AFTER {event} ON sources WHEN NEW.type NOT IN ({_MEMBER_TYPES_SQL}) "
            f"BEGIN INSERT OR IGNORE INTO {STAYS_HERE_TABLE}(id) VALUES(NEW.id); END")
    conn.execute(f"INSERT OR IGNORE INTO {STAYS_HERE_TABLE}(id) SELECT id FROM sources WHERE type NOT IN ({_MEMBER_TYPES_SQL})")
    # What still hangs on a source that was deleted earlier: its kind can't be
    # told any more. One that is only on its way has no deletion.
    there = {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    for table in WORD_TABLES:
        if table not in there or "fleet_sync_catalog" not in there:
            continue
        for (named,) in conn.execute(
                f"SELECT DISTINCT substr(source_id, 1, instr(source_id || '@', '@') - 1) AS named FROM \"{table}\" "
                "WHERE source_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM sources s WHERE s.id = "
                f"substr(\"{table}\".source_id, 1, instr(\"{table}\".source_id || '@', '@') - 1))").fetchall():
            if _ended_by(conn, named) is not None:
                conn.execute(f"INSERT OR IGNORE INTO {STAYS_HERE_TABLE}(id) VALUES(?)", (named,))


#: Whether the row's own source is of such a kind: the one it names in full,
#: perhaps with a version behind an ``@``. One that names a source this store
#: doesn't have may be a session's, so it stays.
_OF_A_SHARED_SOURCE = (
    "(COALESCE((SELECT s.type IN (" + _MEMBER_TYPES_SQL + ") FROM sources s WHERE s.id = {named}), 0) "
    f"AND NOT EXISTS (SELECT 1 FROM {STAYS_HERE_TABLE} k WHERE k.id = " "{named}))")

#: Files and links from earlier may name their source by its first characters
#: (``graph attach --source`` kept what was typed). A name shorter than a whole
#: id counts where nothing that stays here begins with it, and where it is a
#: source's id or the beginning of a single one's.
_BY_ITS_BEGINNING = (
    "CASE WHEN length({named}) >= 36 THEN " + _OF_A_SHARED_SOURCE + " "
    f"ELSE NOT EXISTS (SELECT 1 FROM {STAYS_HERE_TABLE} k WHERE " "k.id >= {named} AND k.id < {named} || '~') "
    "AND (" + _OF_A_SHARED_SOURCE + " OR (length({named}) >= 8 AND (SELECT COUNT(*) FROM "
    "(SELECT 1 FROM sources s WHERE s.id >= {named} AND s.id < {named} || '~' LIMIT 2)) = 1)) END")

#: The tables whose rows may name their source so.
_MAY_SHORTEN = frozenset({"attachments", "edges", "node_refs"})


def _shared_source_sql(column: str, *, shortened: bool = False) -> str:
    named = f"substr({column}, 1, instr({column} || '@', '@') - 1)"
    return "(" + (_BY_ITS_BEGINNING if shortened else _OF_A_SHARED_SOURCE).format(named=named) + ")"


def _end_sql(table: str, id_column: str, kind_column: str) -> str:
    """Whether what this row points to there is something a member may have."""
    named, kind = f'"{table}".{id_column}', f'"{table}".{kind_column}'
    names = ", ".join(f"'{name}'" for name in MEMBER_LINK_KINDS)
    return (
        f"CASE WHEN {kind} IN ('source', 'note') THEN {_shared_source_sql(named, shortened=table in _MAY_SHORTEN)} "
        + " ".join(
            f"WHEN {kind} = '{row}' THEN EXISTS (SELECT 1 FROM {rows} e WHERE e.id = {named} AND {_shared_source_sql('e.source_id')})"
            for row, rows in (("thought", "thoughts"), ("derivation", "derivations")))
        + f" WHEN {kind} IN ({names}) THEN 1 ELSE 0 END")


#: The tables whose rows point to something, and by which columns.
_POINTING = {
    "edges": (("source_id", "source_type"), ("target_id", "target_type")),
    "node_refs": (("ref_id", "ref_type"),),
}


def member_predicate_sql(table: str) -> str:
    """The SQL admittance expression for *table* under MEMBER: the one rule,
    for a whole table and, through :func:`member_admits`, for one row."""
    if table in STAYING_TABLES:
        return "0"
    if table == "sources":
        return (f"(sources.type IN ({_MEMBER_TYPES_SQL}) AND NOT EXISTS "
                f"(SELECT 1 FROM {STAYS_HERE_TABLE} k WHERE k.id = sources.id))")
    if table in SOURCE_BOUND_TABLES:
        column = f'"{table}".source_id'
        without = "1" if table in _GOES_WITHOUT_A_SOURCE else "0"
        return f"(CASE WHEN {column} IS NULL THEN {without} ELSE {_shared_source_sql(column, shortened=table in _MAY_SHORTEN)} END)"
    if table in _POINTING:
        return "(" + " AND ".join(_end_sql(table, *columns) for columns in _POINTING[table]) + ")"
    if table == "settings":
        # Set ids are code constants (schema ``set_id`` values), never input.
        goes = ", ".join(f"'{set_id}'" for set_id in sorted(member_set_ids()))
        return f"set_id IN ({goes})" if goes else "0"
    return "1"


def member_set_ids() -> frozenset[str]:
    """The settings sets another member's computer receives: those declared
    here whose schema isn't marked ``@own_computers_only``. A set nobody has
    declared here stays, like an unknown kind of source.

    Other computers are served by the connector's process, which runs no
    plugin and so knows none of their sets by itself. They are read in here,
    once; a failure ends the reply rather than sending what may be private."""
    kept = kept_from_members()
    from tools.graph.schemas.registry import SCHEMAS

    return frozenset(key.split("#", 1)[0] for key in SCHEMAS) - kept


def kept_from_members() -> frozenset[str]:
    """The settings sets that only a person's own computers exchange. Nothing
    of them goes to another member's computer, and nothing of them is taken
    from one (:func:`member_may_change`)."""
    global _plugin_sets_known
    if not _plugin_sets_known:
        from tools.dashboard.plugin_api.loader import register_all_schemas

        register_all_schemas()
        _plugin_sets_known = True
    from tools.graph.schemas import own_computers_only_set_ids

    return own_computers_only_set_ids()


def _touches_kept_set(conn, mutation) -> bool:
    """Whether *mutation* writes or deletes a row of :func:`kept_from_members`,
    by the set it names or by the id of a row that is stored here."""
    kept = kept_from_members()
    values = dict(mutation.values)
    if mutation.address[0] in kept or values.get("set_id") in kept:
        return True
    if mutation.tombstone:
        row_id = str(mutation.address[4]).rpartition(":")[2] if len(mutation.address) > 4 else None
    else:
        row_id = values.get("id")
    stored = conn.execute("SELECT set_id FROM settings WHERE id=?", (row_id,)).fetchone()
    return stored is not None and stored[0] in kept


_plugin_sets_known = False


#: Tables whose address is one made-up id, or a name every member has: that
#: such a row is gone says nothing. A table not named here is asked about below
#: or its deletions stay. Versions belong to notes alone, never to a session,
#: and the store doesn't take them along with their note: untold, a deleted
#: note's text would stay with the members.
ADDRESS_SAYS_NOTHING = frozenset({
    "sources", "thoughts", "derivations", "claims", "nodes", "note_comments", "note_versions", "attachments", "threads", "captures",
    "tags", "policy_classes", "vault_factors", "root_anchors", "vault_secrets", "vault_content_bodies",
    "vault_content_objects", "keycontrol_state", "keycontrol_grant", "keycontrol_credential", "keycontrol_bridge"})

#: Tables whose address names other things: by position, the ones that must be
#: a source a member may have.
_ADDRESS_NAMES_SOURCES = {"edges": (0, 1), "node_refs": (1,), "note_reads": (0,)}


def member_may_know_of(conn, table: str, address: tuple) -> bool:
    """Whether another member's computer may be told that the row at *address*
    is gone. The row itself can't be asked any more, only what its address
    names. A settings row's names what it was about (a session, a question): of
    a set that stays, not even the end is told. A link's names both its ends.
    In doubt it isn't told; a member then keeps a link to nothing."""
    if table == "settings":
        return bool(address) and address[0] in member_set_ids()
    if table in _ADDRESS_NAMES_SOURCES:
        return all(
            conn.execute(f"SELECT {_shared_source_sql('a.named', shortened=table in _MAY_SHORTEN)} FROM (SELECT ? AS named) a", (address[at],)).fetchone()[0]
            for at in _ADDRESS_NAMES_SOURCES[table])
    return table in ADDRESS_SAYS_NOTHING


def member_admits(conn, table: str, row: Mapping[str, object]) -> bool:
    """:func:`member_predicate_sql` for one row, live or parked."""
    if table in STAYING_TABLES:
        return False
    if table == "sources":
        return row.get("type") in MEMBER_SOURCE_TYPES and not stays_here(conn, row.get("id"))
    if table == "settings":
        return row.get("set_id") in member_set_ids()
    if table in _POINTING or table in SOURCE_BOUND_TABLES:
        # The same SQL, asked of this row alone.
        columns = [name for pair in _POINTING.get(table, (("source_id",),)) for name in pair]
        as_row = ", ".join(f"? AS {name}" for name in columns)
        return bool(conn.execute(
            f'SELECT {member_predicate_sql(table)} FROM (SELECT {as_row}) AS "{table}"',
            tuple(row.get(name) for name in columns)).fetchone()[0])
    return True


def stays_here(conn, named: object, *, shortened: bool = False) -> bool:
    """Whether *named* is the id of a source that no other member is given, or
    with *shortened* the beginning of one."""
    source_id = str(named).partition("@")[0]
    if shortened and 0 < len(source_id) < 36:
        return conn.execute(f"SELECT 1 FROM {STAYS_HERE_TABLE} WHERE id >= ? AND id < ? || '~' LIMIT 1",
                            (source_id, source_id)).fetchone() is not None
    return conn.execute(f"SELECT 1 FROM {STAYS_HERE_TABLE} WHERE id = ?", (source_id,)).fetchone() is not None


def kept_ids_named_by(conn, mutation, told: set) -> list[str]:
    """The ids in :data:`STAYS_HERE_TABLE` that *mutation*'s row hangs on or
    points to. For a beginning, one that has its row still: one is enough for
    :func:`stays_here`. *told* holds the names already asked for."""
    table, values = mutation.table, dict(mutation.values)
    if table in SOURCE_BOUND_TABLES:
        names = [values.get("source_id")]
    elif table in _POINTING:
        names = [values.get(name) for name, _kind in _POINTING[table]]
    else:
        return []
    found = []
    for name in names:
        source_id = str(name or "").partition("@")[0]
        shortened = table in _MAY_SHORTEN and len(source_id) < 36
        if not source_id or (source_id, shortened) in told:
            continue
        told.add((source_id, shortened))
        if shortened:
            found += [row[0] for row in conn.execute(
                f"SELECT k.id FROM {STAYS_HERE_TABLE} k JOIN sources s ON s.id = k.id "
                f"WHERE k.id >= ? AND k.id < ? || '~' AND s.type NOT IN ({_MEMBER_TYPES_SQL}) LIMIT 1",
                (source_id, source_id))]
        elif stays_here(conn, source_id):
            found.append(source_id)
    return found


def member_may_change(conn, mutation) -> bool:
    """Whether another member's computer may write or delete what *mutation*
    names. What belongs to a source that they aren't given (a session: its own
    row, its words, summaries, files and links) is neither changed, added to
    nor ended by them, and neither is a setting of :func:`kept_from_members`.
    What names a source this store doesn't have is taken as before: the source
    may still be on its way."""
    table, address, values = mutation.table, mutation.address, dict(mutation.values)
    if table in STAYING_TABLES:
        return False
    if table == "settings":
        return not _touches_kept_set(conn, mutation)
    if table == "sources":
        if not mutation.tombstone and values.get("type") not in MEMBER_SOURCE_TYPES:
            return False                     # nor do they send one of that kind
        named = [address[0]]
    elif table in _ADDRESS_NAMES_SOURCES:
        named = [address[at] for at in _ADDRESS_NAMES_SOURCES[table]]
    elif table == "note_versions":
        named = [address[0]]
    elif table in SOURCE_BOUND_TABLES:
        held = conn.execute(f'SELECT source_id FROM "{table}" WHERE id = ?', (address[0],)).fetchone()
        named = [values.get("source_id"), held[0] if held else None]
    else:
        return True
    return not any(stays_here(conn, name, shortened=table in _MAY_SHORTEN) for name in named if name is not None)


def _ended_by(conn, source_id: object) -> str | None:
    """The computer that wrote the deletion under which *source_id* is gone."""
    from .codec import encode_value

    row = conn.execute(
        "SELECT o.incarnation FROM fleet_sync_catalog c JOIN fleet_sync_transactions t ON t.id = c.transaction_ref "
        "JOIN fleet_sync_origins o ON o.id = t.origin_id WHERE c.address = ? AND c.tombstone = 1",
        (encode_value(["sources", [source_id]]),)).fetchone()
    return None if row is None else str(row[0])


def taken_in(conn, mutation, origin: str, *, from_member: bool, own: frozenset[str] | None) -> bool | None:
    """Whether *mutation*, written by the computer *origin*, is taken in: False
    not at all, True whichever row is newer, None by the usual order.

    *from_member*: another person's computer delivered it. *own*: the keys of
    this person's computers, or None where that isn't asked. What another
    member wrote may also come by way of one's own computer, which took it for
    a change of something it never had."""
    if from_member and not member_may_change(conn, mutation):
        return False
    if own is None or mutation.table not in ("sources", *SOURCE_BOUND_TABLES, *_POINTING):
        return None
    if mutation.tombstone:
        if from_member:
            # A deletion of one's own comes from one's own computers. A note
            # of one's own is taken from anybody who still has it.
            return False if origin in own else None
        return None if origin in own or member_may_change(conn, mutation) else False
    if mutation.table != "sources":
        return None
    source_id = mutation.address[0]
    if dict(mutation.values).get("type") in MEMBER_SOURCE_TYPES:
        if stays_here(conn, source_id):
            return False
        # What one deleted oneself isn't brought back by another member: which
        # kind it was can't be told where only the deletion arrived.
        return False if from_member and _ended_by(conn, source_id) in own else None
    stored = conn.execute("SELECT type FROM sources WHERE id = ?", (source_id,)).fetchone()
    if stored is not None:
        replaces = stored[0] in MEMBER_SOURCE_TYPES
    else:
        replaces = _ended_by(conn, source_id) not in (None, *own)
    # A session of one's own comes before a note, or the end of one, that
    # another member wrote under its id.
    return True if replaces else None


def predicate_sql(projection: "Projection", table: str) -> str | None:
    """The admittance expression for *table* under a filtering projection
    (PUBLIC, HOST or MEMBER), or None when the table is excluded."""
    if projection is Projection.HOST:
        return host_predicate_sql(table)
    if projection is Projection.MEMBER:
        return member_predicate_sql(table)
    return public_predicate_sql(table)


def projected_tables(projection: "Projection") -> tuple[str, ...]:
    """The tables a filtering projection can emit."""
    return HOST_TABLES if projection is Projection.HOST else PROJECTED_TABLES


def public_predicate_sql(table: str) -> str | None:
    """The SQL admittance expression for *table* under PUBLIC.

    Returns a boolean SQL fragment (no leading ``WHERE``/``AND``) that a base
    walk or sweep can conjoin into its per-table query, or ``None`` when the
    table is excluded from the public surface entirely (the caller skips it).
    Never references a column a table does not have, so it is safe to splice.
    """
    if table == "sources":
        return f"publication_state IN ({PUBLIC_STATES_SQL})"
    if table == "settings":
        return (
            f"set_id IN ({FOLLOW_VISIBLE_SET_IDS_SQL}) AND "
            f"publication_state IN ({PUBLIC_STATES_SQL}) AND deprecated = 0"
        )
    if table in SOURCE_LINKED_SATELLITE_TABLES:
        return (
            f"source_id IN (SELECT id FROM sources "
            f"WHERE publication_state IN ({PUBLIC_STATES_SQL}))"
        )
    if table in SATELLITE_TABLES:
        # A satellite table with no source_id column (``tags``) names no
        # source, so nothing in it is ever admitted.
        return "0"
    return None
