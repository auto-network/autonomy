"""The fold behind a store, cached by ledger depth (auto-qrmlg.6 S3).

Both boundaries — the local write path in ``settings_ops`` and sync apply in
``fleet_sync.materialize`` — need the organization's fold to judge a signing
key. The ledger's events ARE settings rows in the same database (design
graph://53b5bb04-bc0), so the fold is a function of the store the row is
entering, read on the very connection that is writing it: no second file
open, no ledger store hydration per write.

The fold is rebuilt only when the ledger's depth changes. The depth key is
one count query (0.02 ms on SJC-2's autonomy store, 2026-09-29); a rebuild
is ~6 ms at 22 events and happens once per ledger advance per process. The
signer check against a cached fold is microseconds. Measured in
/workspace/output/qrmlg6-sign-latency-sjc2.txt.
"""

from __future__ import annotations

import sqlite3
from typing import Optional

from tools.network.settingskit.boundary import SignerVerdict, check_signer

LEDGER_EVENT_SET_ID = "autonomy.org.ledger-event"

#: Key strategies whose row key IS the member persona: the signing authority
#: must terminate at the row key (design of record, "key_strategy is
#: unchanged"). Every other strategy authorizes the signer by scope.
PERSONA_KEY_STRATEGIES = frozenset({
    "member_public_key", "persona", "persona_pub", "member_persona",
})
#: Key strategies whose row key STARTS with the member persona
#: (``persona_pub:<rest>``): the signer must be that persona, and the rest of
#: the key is the set's own dimensions, so a persona holds many rows.
PERSONA_PREFIX_KEY_STRATEGIES = frozenset({"persona_pub:*"})

#: (store path) -> (depth key, FoldState | None). A fold is reused for writes
#: within clock.SETTINGS_AUTHORITY_FOLD_WINDOW_MS, which bounds how long an
#: expired delegation keeps signing.
_FOLD_CACHE: dict[str, tuple[tuple, object]] = {}


def signing_key_strategy(set_id: str, schema_revision: int) -> str:
    """``"persona"`` when the set's declared key strategy names the member
    persona, else ``"delegate"``. A set with no registered schema, or a
    process without the schema registry, resolves to ``delegate`` — the
    boundary's scope check then decides, which is the stricter branch."""
    try:
        from tools.graph.schemas.registry import SCHEMAS
    except ImportError:   # pragma: no cover - dependency-light callers
        return "delegate"
    cls = SCHEMAS.get(f"{set_id}#{int(schema_revision)}")
    strategy = getattr(cls, "_key_strategy", None) if cls is not None else None
    if strategy in PERSONA_KEY_STRATEGIES:
        return "persona"
    if strategy in PERSONA_PREFIX_KEY_STRATEGIES:
        return "persona_prefix"
    return "delegate"


def _store_path(conn: sqlite3.Connection) -> str:
    for _seq, name, path in conn.execute("PRAGMA database_list"):
        if name == "main":
            return str(path) or f"memory:{id(conn)}"
    return f"memory:{id(conn)}"   # pragma: no cover


def ledger_depth(conn: sqlite3.Connection) -> tuple:
    """The store's ledger depth: (event row count, newest event rowid).
    Changes whenever an event row is added or removed."""
    try:
        row = conn.execute(
            'SELECT COUNT(*), MAX(rowid) FROM settings WHERE set_id=? '
            "AND supersedes IS NULL AND excludes IS NULL AND deprecated=0",
            (LEDGER_EVENT_SET_ID,),
        ).fetchone()
    except sqlite3.Error:
        return (0, None)
    return (int(row[0] or 0), row[1])


def _is_personal_store(conn: sqlite3.Connection) -> bool:
    """Whether *conn*'s store is the operator's personal store, judged by
    the store's own name exactly as ``materialize.store_is_organization``
    judges it — never by a genesis (the personal store still carries the
    leftover rows of the August personal ledger)."""
    from pathlib import Path

    for _seq, name, path in conn.execute("PRAGMA database_list"):
        if name == "main":
            return bool(path) and Path(str(path)).stem == "personal"
    return False   # pragma: no cover


def personal_store_view():
    """The synthesized one-member authority of the personal store, from the
    operator's personal identity row (auto-r2lpw.16), or None when the row
    is absent or carries no persona binding that verifies against its
    ``root_pub``."""
    from tools.dashboard.personal_profile import personal_identity_member
    from tools.network.settingskit.personal import personal_view_from_identity

    member = personal_identity_member()
    return personal_view_from_identity(member.payload if member is not None else None)


def store_fold(conn: sqlite3.Connection):
    """The authority *conn*'s store judges signed rows against, or None.

    For an organization store, the fold of its ledger, None when it holds
    none (unfounded, or the machine store). Rebuilt only when
    :func:`ledger_depth` changes; otherwise the cached state is returned
    untouched. A ledger that cannot be ingested (a malformed or orphaned
    event row) folds as None, so every signed row is parked rather than
    judged against a partial authority.

    For the personal store, which has no ledger, the synthesized one-member
    view of :func:`personal_store_view`, read afresh on every call: it is
    one owned read, and a re-armed identity takes effect at once."""
    from tools.network.ledger import Event, Ledger, fold
    from tools.network.ledger.settings_bridge import read_event_wires

    from tools.network.clock import SETTINGS_AUTHORITY_FOLD_WINDOW_MS, now_ms

    if _is_personal_store(conn):
        return personal_store_view()
    depth = ledger_depth(conn)
    path = _store_path(conn)
    now = now_ms()
    # Grant expiry is judged against ``now``, so a cached fold is reused only
    # within the same minute: a delegation that expires is refused within a
    # minute of its expiry without refolding on every write.
    cache_key = (depth, now // SETTINGS_AUTHORITY_FOLD_WINDOW_MS)
    cached = _FOLD_CACHE.get(path)
    if cached is not None and cached[0] == cache_key:
        return cached[1]
    state = None
    if depth[0]:
        try:
            wires = read_event_wires(conn)
            ledger = Ledger()
            ledger.ingest([Event.from_json(wire.encode("utf-8")) for wire in wires.values()])
            if ledger.genesis_id is not None:
                state = fold(ledger, now=now)
        except Exception:
            state = None
    if len(_FOLD_CACHE) > 64:
        _FOLD_CACHE.clear()
    _FOLD_CACHE[path] = (cache_key, state)
    return state


def forget(conn: Optional[sqlite3.Connection] = None) -> None:
    """Drop the cached fold for *conn*'s store (all stores when None)."""
    if conn is None:
        _FOLD_CACHE.clear()
    else:
        _FOLD_CACHE.pop(_store_path(conn), None)


def judge_row(fold, row, *, key_strategy: Optional[str] = None) -> SignerVerdict:
    """Steps 2 to 5 for a signed settings *row* (any mapping with the
    settings columns) against *fold*."""
    strategy = key_strategy or signing_key_strategy(str(row["set_id"]), int(row["schema_revision"]))
    return check_signer(
        fold, signing_key=str(row["signing_key"]), set_id=str(row["set_id"]),
        key_strategy=strategy, row_key=str(row["key"]),
    )


def persona_signature_required(
    conn: sqlite3.Connection, *, organization_store: bool, set_id: str,
    schema_revision: int, key: str, row_id: Optional[str] = None,
    stored_payload=None,
) -> bool:
    """Whether a write of ``(set_id, key)`` into *conn*'s store needs its
    member's persona signature (auto-r2lpw.15; graph://52d41773-fb9 §5.7,
    graph://21a0da9e-1c2 D8).

    In an organization store, every row of a set declaring
    ``@signer("persona")``. In either store, a write that replaces an
    existing secured secret: a live base row of the same set and key is
    already held (other than *row_id*, the row itself arriving again). In
    either store, a write that replaces a vaulted secret with a different
    ``access`` than the held row's (auto-r2lpw.12; *stored_payload* is the
    incoming row's stored form). The machine store is never asked: its rows
    are written unsigned and cross nothing."""
    import json

    from tools.graph.schemas.registry import declared_signer, declared_vault_tier

    if organization_store and declared_signer(set_id, int(schema_revision)) == "persona":
        return True
    tier = declared_vault_tier(set_id)
    if tier is None:
        return False
    held = conn.execute(
        "SELECT id, payload FROM settings WHERE set_id = ? AND key = ? "
        "AND supersedes IS NULL AND excludes IS NULL AND id IS NOT ?",
        (set_id, key, row_id),
    ).fetchone()
    if held is None:
        return False
    if tier == "secured":
        return True
    if stored_payload is None:
        return False
    from tools.vault.personal_object import row_access

    return row_access(stored_payload) != row_access(json.loads(held[1]))


def persona_signed(fold, signing_key: str) -> bool:
    """Whether *signing_key* is a member's own key in *fold*, not a
    delegate acting for one: the only signature that proves the member was
    present."""
    return fold.persona_for_key(signing_key) is not None
