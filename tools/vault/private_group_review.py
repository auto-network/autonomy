"""Cold-dump review: does a non-member's copy name a private group? (B7, auto-zatod)

graph://912cc9da-fb3 §4 B7 (Q1): a machine outside a private group stores
and forwards its envelope pool and learns only the pool's row count, sizes
and timestamps (D4). This review searches what such a machine holds -- its
database, a backup copy of it, and a sync payload it received -- for every
string that would name the group:

- ``group``: the group's name, description, id, storage domain id and
  epoch ids;
- ``workspace``: the ids of the group's workspaces;
- ``secret``: the names of the group's secrets and definitions;
- ``persona``: its members' personas, their organization KEM key ids and
  their class recipients.

A group, workspace or secret token found anywhere is a leak. A persona is
an organization member, and organization membership is public (ruling Q5,
2026-11-02), so a persona found in an organization roster carrier is not:

- a ledger event that is not a ``group.*`` event (``settings`` rows of
  ``autonomy.org.ledger-event`` and the ``ledger_*`` tables);
- ``keycontrol_credential`` (each member's published KEM credential);
- the organization's member directory (``autonomy.org.member-profile``);
- the organization audience's secured-layer generations, which wrap every
  member (``autonomy.org.vault.class-generation`` keyed by the genesis id);
- the organization audience's key control: ``keycontrol_state`` rows of the
  organization's own storage domain and the ``keycontrol_grant`` rows of
  those states (one per member);
- the authorship columns of any organization row (``signing_key``,
  ``terminal_persona``, ``witness``, ``signature``).

Scanned: every table of the database except the knowledge graph. Excluded
are the knowledge-graph tables (:data:`GRAPH_TABLES`, their FTS indexes and
shadow tables, and any ``fleet_sync_*`` row that names one): by operator
ruling 2026-11-02 the knowledge graph -- sessions, transcripts, notes -- is
the whole organization's, and scoping it is a separate problem, so graph
content is no leak of this review. A table this list does not name is
scanned, so a new table cannot hide. The database's and the backup's free
pages and write-ahead log are scanned raw (they cannot be told apart by
table): a raw hit is reported as ``freelist:`` / ``wal:`` and must be
triaged by hand, since it may be knowledge-graph content.

Each token is searched as its UTF-8 text and, for a hex token, its raw
bytes and their base64 and base64url forms, in every TEXT and BLOB cell;
every base64 or base64url run of a cell (a vault locator, a ledger wire, an
envelope) is decoded and searched in turn, to a fixed depth.

Usage::

    python -m tools.vault.private_group_review --tokens tokens.json \\
        --db replica.db [--backup backup.db] [--payload sync.bin]

``tokens.json`` is ``{"group": [...], "workspace": [...], "secret": [...],
"persona": [...]}``, written by a member (who alone can read them). Prints
one JSON line per hit and a summary; exits 1 on any hit.
"""

from __future__ import annotations

import argparse
import base64
import binascii
import json
import re
import sqlite3
import struct
import sys
from dataclasses import asdict, dataclass
from pathlib import Path

#: The knowledge graph (fleet_sync/policies.py TABLE_POLICIES: sessions,
#: transcripts, notes and what derives from them). Excluded by ruling.
GRAPH_TABLES = frozenset({
    "sources", "thoughts", "derivations", "entities", "claims", "edges",
    "entity_mentions", "nodes", "node_refs", "note_comments", "note_versions",
    "attachments", "note_reads", "tags", "threads", "captures",
})
#: FTS indexes over the knowledge graph and their shadow tables.
GRAPH_TABLE_PREFIXES = ("thoughts_fts", "derivations_fts", "captures_fts", "sources_fts")

KINDS = ("group", "workspace", "secret", "persona")

#: Settings sets that carry the organization roster (personas allowed).
ROSTER_SETS = frozenset({
    "autonomy.org.ledger-event",
    "autonomy.org.member-profile",
})
CLASS_GENERATION_SET = "autonomy.org.vault.class-generation"
LEDGER_TABLE_PREFIX = "ledger_"
AUTHORSHIP_COLUMNS = frozenset({"signing_key", "terminal_persona", "witness", "signature"})

_B64_RUN = re.compile(rb"[A-Za-z0-9+/_-]{16,}={0,2}")
_B64_CHARS = frozenset(b"ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/_-=")
#: A token shorter than this is not matched inside a base64 run. A length-L
#: string occurs by chance about S * 64**-L times in S bytes of random base64:
#: for L=4 over the ~1 MB a review scans that is ~0.06 a scan (the 'pair'
#: false positive of 2026-11-02); for L=8 it is ~3e-9 per MB. A stored name
#: is a whole value or key segment between quotes or separators, never the
#: middle of a ciphertext, and base64 runs are decoded and searched anyway.
_SHORT_TOKEN = 8
_HEX = re.compile(r"[0-9a-fA-F]+")
_DEPTH = 3


@dataclass(frozen=True)
class Hit:
    source: str      # db | backup | payload | freelist:<source>
    table: str
    row: str         # rowid, or the mutation's logical address
    column: str
    kind: str
    token: str


def graph_table(name: str) -> bool:
    return name in GRAPH_TABLES or name.startswith(GRAPH_TABLE_PREFIXES)


def _forms(token: str) -> list:
    """The byte strings *token* may be stored as."""
    forms = [token.encode("utf-8")]
    if len(token) >= 16 and len(token) % 2 == 0 and _HEX.fullmatch(token):
        raw = bytes.fromhex(token)
        forms.append(raw)
        for enc in (base64.b64encode(raw), base64.urlsafe_b64encode(raw)):
            forms.append(enc.rstrip(b"="))
    return forms


def _decodings(data: bytes, depth: int = _DEPTH):
    """*data* and every base64/base64url run in it decoded, recursively."""
    yield data
    if depth == 0:
        return
    for run in _B64_RUN.findall(data):
        body = run.rstrip(b"=")
        for alt in (body, body.replace(b"-", b"+").replace(b"_", b"/")):
            try:
                decoded = base64.b64decode(alt + b"=" * (-len(alt) % 4), validate=True)
            except (binascii.Error, ValueError):
                continue
            if decoded and decoded != data:
                yield from _decodings(decoded, depth - 1)
            break


class Scanner:
    def __init__(self, tokens: dict):
        unknown = set(tokens) - set(KINDS)
        if unknown:
            raise ValueError(f"unknown token kinds: {sorted(unknown)}")
        self.tokens = [(kind, t, _forms(t)) for kind in KINDS
                       for t in sorted(set(tokens.get(kind) or ())) if t]

    def find(self, value) -> list:
        """``(kind, token)`` of every token in *value* (any SQLite value)."""
        if value is None or isinstance(value, (int, float)):
            return []
        data = value if isinstance(value, (bytes, bytearray, memoryview)) else str(value).encode()
        views = list(_decodings(bytes(data)))
        return [(kind, token) for kind, token, forms in self.tokens
                if any(_occurs(form, view, short=len(token) < _SHORT_TOKEN)
                       for view in views for form in forms)]


def _occurs(form: bytes, view: bytes, *, short: bool) -> bool:
    """Whether *form* is in *view*; for a short token, only an occurrence
    that is not part of a base64 run (``_B64_RUN``'s 16 or more characters
    of the alphabet around it)."""
    if not short:
        return form in view
    start = view.find(form)
    while start != -1:
        left, right = start, start + len(form)
        while left > 0 and view[left - 1] in _B64_CHARS:
            left -= 1
        while right < len(view) and view[right] in _B64_CHARS:
            right += 1
        if right - left < 16:
            return True
        start = view.find(form, start + 1)
    return False


def _row_text(row: dict) -> str:
    return " ".join(str(v) for v in row.values() if isinstance(v, str))


def _persona_allowed(table: str, column: str, row: dict) -> bool:
    """Ruling Q5: a persona in an organization roster carrier."""
    if column in AUTHORSHIP_COLUMNS:
        return True
    if table == "keycontrol_credential":
        return True
    if table.startswith(LEDGER_TABLE_PREFIX):
        return '"group.' not in _row_text(row)
    if table == "settings":
        set_id = row.get("set_id")
        if set_id in ROSTER_SETS:
            return '"group.' not in _row_text(row) and not _wire_is_group(row)
        if set_id == CLASS_GENERATION_SET:
            return False                # keyed per audience: judged by the caller
    return False


def _wire_is_group(row: dict) -> bool:
    """Whether a ledger-event row's wire is a ``group.*`` event."""
    try:
        payload = json.loads(row.get("payload") or "null")
        wire = payload.get("wire") if isinstance(payload, dict) else None
        event = json.loads(wire) if isinstance(wire, str) else None
        kind = (event or {}).get("payload", {}).get("type", "")
    except (ValueError, AttributeError):
        return False
    return isinstance(kind, str) and kind.startswith("group.")


def _organization_generation(row: dict, genesis: "str | None") -> bool:
    return (row.get("set_id") == CLASS_GENERATION_SET and genesis is not None
            and str(row.get("key") or "").startswith(genesis + ":"))


def _organization_key_control(table: str, row: dict, org_states: frozenset) -> bool:
    """A key-control state of the organization's own storage domain, or a
    grant of one: the organization audience, granted to every member."""
    if table == "keycontrol_state":
        return row.get("state_id") in org_states
    if table == "keycontrol_grant":
        return row.get("storage_state_id") in org_states
    return False


def organization_states(conn, genesis: "str | None") -> frozenset:
    """The ids of *conn*'s key-control states whose domain is the
    organization's own (``organization_content_domain_id``)."""
    from tools.network.ledger.projections import organization_content_domain_id
    from tools.network.storagekit.state import StorageStateDescriptor

    if genesis is None:
        return frozenset()
    domain = organization_content_domain_id(genesis)
    try:
        rows = conn.execute("SELECT state_id, wire FROM keycontrol_state").fetchall()
    except sqlite3.OperationalError:
        return frozenset()
    out = set()
    for state_id, wire in rows:
        try:
            if StorageStateDescriptor.from_json(bytes(wire)).domain_id == domain:
                out.add(state_id)
        except Exception:  # noqa: BLE001 — an undecodable state is no organization state
            continue
    return frozenset(out)


def _hits(scanner, source, table, rowref, row, genesis, org_states=frozenset()) -> list:
    out = []
    for column, value in row.items():
        for kind, token in scanner.find(value):
            if kind == "persona" and (_persona_allowed(table, column, row)
                                      or _organization_generation(row, genesis)
                                      or _organization_key_control(table, row, org_states)):
                continue
            out.append(Hit(source, table, rowref, column, kind, token))
    return out


def _genesis(conn) -> "str | None":
    try:
        from tools.network.fleet_sync.materialize import store_genesis_id

        return store_genesis_id(conn)
    except Exception:  # noqa: BLE001 — a store with no ledger has no organization audience
        return None


def scanned_tables(conn) -> tuple:
    """``(scanned, excluded)`` table names of *conn*'s database."""
    names = [r[0] for r in conn.execute(
        "SELECT name FROM sqlite_master WHERE type = 'table' "
        "AND name NOT LIKE 'sqlite_%' ORDER BY name")]
    return ([n for n in names if not graph_table(n)], [n for n in names if graph_table(n)])


def _names_graph_table(row: dict) -> bool:
    return any(isinstance(row.get(c), str) and graph_table(row[c])
               for c in ("table_name", "table", "logical_table"))


def scan_db(path, scanner: Scanner, source: str = "db") -> list:
    """Every hit in the database at *path*, and in its free pages."""
    conn = sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True)
    conn.row_factory = sqlite3.Row
    try:
        genesis = _genesis(conn)
        org_states = organization_states(conn, genesis)
        out = []
        for table in scanned_tables(conn)[0]:
            try:
                rows = conn.execute(f'SELECT rowid AS "__rowid", * FROM "{table}"').fetchall()
            except sqlite3.OperationalError:           # WITHOUT ROWID
                rows = conn.execute(f'SELECT NULL AS "__rowid", * FROM "{table}"').fetchall()
            for r in rows:
                row = dict(r)
                rowid = row.pop("__rowid")
                if table.startswith("fleet_sync_") and _names_graph_table(row):
                    continue
                out += _hits(scanner, source, table, str(rowid), row, genesis, org_states)
    finally:
        conn.close()
    return out + scan_freelist(path, scanner, source) + scan_wal(path, scanner, source)


def _freelist_pages(data: bytes) -> list:
    """The page numbers on the SQLite freelist of the file *data*."""
    if len(data) < 100 or not data.startswith(b"SQLite format 3\x00"):
        return []
    page_size = struct.unpack(">H", data[16:18])[0]
    page_size = 65536 if page_size == 1 else page_size
    trunk, pages, seen = struct.unpack(">I", data[32:36])[0], [], set()
    while trunk and trunk not in seen:
        seen.add(trunk)
        start = (trunk - 1) * page_size
        page = data[start:start + page_size]
        if len(page) < 8:
            break
        following, count = struct.unpack(">II", page[:8])
        pages.append(trunk)
        for i in range(min(count, (page_size - 8) // 4)):
            pages.append(struct.unpack(">I", page[8 + 4 * i:12 + 4 * i])[0])
        trunk = following
    return [(p, data[(p - 1) * page_size:p * page_size]) for p in pages]


def scan_freelist(path, scanner: Scanner, source: str) -> list:
    data = Path(path).read_bytes()
    return [Hit(f"freelist:{source}", "", str(page), "", kind, token)
            for page, raw in _freelist_pages(data) for kind, token in scanner.find(raw)]


def scan_wal(path, scanner: Scanner, source: str) -> list:
    """Hits in the raw bytes of the database's write-ahead log, if any: page
    images not yet checkpointed, which no table read distinguishes."""
    wal = Path(f"{path}-wal")
    if not wal.exists():
        return []
    return [Hit(f"wal:{source}", "", "", "", kind, token)
            for kind, token in scanner.find(wal.read_bytes())]


def scan_payload(data: bytes, scanner: Scanner, genesis: "str | None" = None) -> list:
    """Every hit in a captured sync payload (a ``codec`` stream), by
    mutation; mutations of knowledge-graph tables are excluded."""
    from tools.network.fleet_sync.codec import decode_stream
    from tools.network.fleet_sync.materialize import genesis_from_mutations

    mutations = decode_stream(data)
    if genesis is None:
        genesis = genesis_from_mutations([m for m in mutations if m.table == "settings"])
    rows = [(m, {column: (json.dumps(value) if isinstance(value, (dict, list)) else value)
                 for column, value in m.values})
            for m in mutations if not graph_table(m.table)]
    states = sqlite3.connect(":memory:")
    states.execute("CREATE TABLE keycontrol_state (state_id TEXT, wire BLOB)")
    states.executemany("INSERT INTO keycontrol_state VALUES (?, ?)",
                       [(row.get("state_id"), row.get("wire")) for m, row in rows
                        if m.table == "keycontrol_state"])
    org_states = organization_states(states, genesis)
    states.close()
    out = []
    for mutation, row in rows:
        address = mutation.address
        out += _hits(scanner, "payload", mutation.table,
                     address.hex() if isinstance(address, bytes) else str(address),
                     row, genesis, org_states)
    return out


def review(tokens: dict, *, db=None, backup=None, payload=None) -> list:
    scanner = Scanner(tokens)
    hits = []
    genesis = None
    for source, path in (("db", db), ("backup", backup)):
        if path is not None:
            hits += scan_db(path, scanner, source)
            if genesis is None:
                with sqlite3.connect(f"file:{Path(path)}?mode=ro", uri=True) as conn:
                    genesis = _genesis(conn)
    if payload is not None:
        hits += scan_payload(Path(payload).read_bytes(), scanner, genesis)
    return hits


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="private_group_review", description=__doc__.split("\n")[0])
    parser.add_argument("--tokens", required=True, help="JSON file of tokens by kind")
    parser.add_argument("--db", help="the non-member's database")
    parser.add_argument("--backup", help="a backup copy of it")
    parser.add_argument("--payload", help="a captured sync payload (codec stream)")
    args = parser.parse_args(argv)
    if not (args.db or args.backup or args.payload):
        parser.error("name at least one of --db, --backup, --payload")
    tokens = json.loads(Path(args.tokens).read_text())
    hits = review(tokens, db=args.db, backup=args.backup, payload=args.payload)
    for hit in hits:
        print(json.dumps(asdict(hit), sort_keys=True))
    if args.db:
        with sqlite3.connect(f"file:{Path(args.db)}?mode=ro", uri=True) as conn:
            scanned, excluded = scanned_tables(conn)
    else:
        scanned, excluded = [], []
    print(json.dumps({"hits": len(hits), "tokens": {k: len(set(tokens.get(k) or ()))
                                                    for k in KINDS},
                      "scanned_tables": scanned, "excluded_tables": excluded},
                     sort_keys=True))
    return 1 if hits else 0


if __name__ == "__main__":
    sys.exit(main())
