"""Auth DB — SQLite-backed token and message storage for CrossTalk.

Database: data/auth.db
Owned by the dashboard process. Session containers never see it: they get
the repo snapshot and nothing that all sessions share of data/
(agents/session_launcher.py). A host terminal mounts the whole data root
writable, by design -- it also holds the host Docker socket, i.e. the
operator's own machine authority.
Stores SHA-256 hashes of session and service tokens. Raw session tokens live
in container environments; raw service tokens live only with their external
caller.
"""

from __future__ import annotations

import hmac
import json
import logging
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any, Callable

logger = logging.getLogger(__name__)

from tools.data_paths import resolve_store
from tools.network import sqlite_defaults

#: Volume-contract rooted (auto-lr6gu): AUTH_DB, else the volume
#: default. Previously repo-relative here AND in graph/cli.py — a
#: split resolver that rooting could move only halfway.
_DB_PATH = resolve_store("auth")
_conn: sqlite3.Connection | None = None
_conn_owner: int | None = None
#: The connection init_db opened and its file, so other threads can open their
#: own handle to the same store (a connection injected from outside is unknown).
_opened: "tuple[sqlite3.Connection, str] | None" = None
_thread_local = threading.local()

_SCHEMA = """\
CREATE TABLE IF NOT EXISTS session_tokens (
    token_hash      TEXT PRIMARY KEY,
    tmux_name       TEXT NOT NULL,
    created_at      REAL NOT NULL,
    revoked_at      REAL,
    org             TEXT
);

CREATE TABLE IF NOT EXISTS crosstalk_messages (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    sender_session  TEXT NOT NULL,
    sender_label    TEXT NOT NULL DEFAULT '',
    target_session  TEXT NOT NULL,
    source_id       TEXT,
    turn            INTEGER,
    message         TEXT NOT NULL,
    timestamp       REAL NOT NULL,
    delivered       INTEGER DEFAULT 1
);

CREATE INDEX IF NOT EXISTS idx_crosstalk_target
    ON crosstalk_messages(target_session, id);

-- An external device's pending enrollment (auto-fkhq0.26): the hash of the
-- device's poll secret, bound to the public Central approval it opened. The
-- secret itself is held only by the device.
CREATE TABLE IF NOT EXISTS service_enrollments (
    poll_hash       TEXT PRIMARY KEY,
    approval_id     TEXT NOT NULL UNIQUE,
    created_at      REAL NOT NULL
);
"""


def init_db(db_path: Path | None = None) -> None:
    """Initialise auth.db and create schema. Idempotent."""
    global _conn, _conn_owner, _opened
    path = db_path or _DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    _conn = sqlite3.connect(str(path), check_same_thread=False, factory=sqlite_defaults.NothingLeftOpen)
    _conn_owner = threading.get_ident()
    _opened = (_conn, str(path))
    _conn.row_factory = sqlite3.Row
    sqlite_defaults.use_wal(_conn)
    _conn.execute("PRAGMA busy_timeout=5000")
    _conn.executescript(_SCHEMA)
    # Add the org column to a session_tokens table that predates it. The column
    # is only ADDED here; existing rows are deliberately NOT backfilled — a token
    # minted before the column existed reads back org=NULL and, if its session
    # has a workspace, is refused by the caller-org guard (a locked-out stale
    # session is the correct outcome; it re-mints with an org on relaunch).
    cols = {r["name"] for r in _conn.execute(
        "PRAGMA table_info(session_tokens)").fetchall()}
    if "org" not in cols:
        sqlite_defaults.add_column(_conn, "session_tokens", "org", "TEXT")
    # ``kind`` distinguishes an ordinary per-session token (NULL) from a
    # machine-scoped service token (e.g. 'mcp_service'). Only ADDED here; a
    # pre-existing token reads back kind=NULL and stays an ordinary session
    # token, which is correct — a service token is only ever created by an
    # explicit install-time act or an operator-approved enrollment.
    if "kind" not in cols:
        sqlite_defaults.add_column(_conn, "session_tokens", "kind", "TEXT")
    # Service credentials may be operator-approved for a bounded lifetime.
    # NULL means no expiry. Session-token lifetime remains owned by the session
    # lifecycle; this column is intentionally consulted only by the service
    # resolver below.
    if "expires_at" not in cols:
        sqlite_defaults.add_column(_conn, "session_tokens", "expires_at", "REAL")
    # Scope envelope for generic external-service credentials. It is absent on
    # ordinary sessions and legacy fixed-purpose service tokens.
    if "service_scope" not in cols:
        sqlite_defaults.add_column(_conn, "session_tokens", "service_scope", "TEXT")
    _conn.commit()
    logger.info("auth_db: initialised at %s", path)


def get_conn() -> sqlite3.Connection:
    """Return a connection to the active auth store for the calling thread.

    One sqlite3 connection must never serve two threads at once: concurrent
    execute()/fetchone() on a shared handle raises InterfaceError and returns
    other callers' rows — measured 1,059 errors and 1,563 wrong token
    resolutions in 4,800 concurrent lookups (auto-czoc0 acceptance), i.e.
    spurious 401s and mis-attributed tokens. The thread that opened the store
    keeps the module connection; every other thread gets its own handle to the
    same file (init_db puts auth.db in WAL mode, which makes that safe), as
    dashboard_db does. A handle is referenced only by its thread's local
    storage and is closed when the thread exits (no list may hold them).

    A handle is handed out clean: every write here ends its own transaction
    (:func:`_write`), and one that is still open ends here. So what is read is
    the file as it is now.
    """
    if _conn is None:
        init_db()
    assert _conn is not None
    if _opened is None or _opened[0] is not _conn:  # injected from outside init_db (tests)
        return _conn
    if threading.get_ident() == _conn_owner:
        return _clean(_conn)
    path = _opened[1]
    holder = getattr(_thread_local, "holder", None)
    if holder is not None and holder.path == path:
        return _clean(holder.conn)
    if holder is not None:
        holder.close()
    holder = _ThreadConn(path)
    _thread_local.holder = holder
    return holder.conn


def _open(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path, check_same_thread=False, factory=sqlite_defaults.NothingLeftOpen)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def _clean(conn: sqlite3.Connection) -> sqlite3.Connection:
    if conn.in_transaction:
        logger.warning("auth_db: a transaction was left open on this thread's connection; ended")
        conn.rollback()
    return conn


class _ThreadConn:
    """One thread's handle to the auth store, closed when the thread exits.

    threading.local drops a thread's values when the thread ends, but a
    deallocated sqlite3.Connection does not reliably release its file (measured:
    one descriptor left open per exited thread), so the holder closes it
    explicitly. Worker threads come and go under load (auto-bkv3p)."""

    def __init__(self, path: str):
        self.path = path
        self.conn = _open(path)

    def close(self) -> None:
        try:
            self.conn.close()
        except Exception:  # noqa: BLE001 - never raise from thread teardown
            pass

    def __del__(self) -> None:
        # Runs at thread exit; a failing close must not crash or print there.
        self.close()


def _rows(sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    """Everything *sql* finds, as the file is now. Read to the end: a read that
    is left half done holds its connection to the moment it began."""
    return get_conn().execute(sql, params).fetchall()


def _row(sql: str, params: tuple = ()) -> sqlite3.Row | None:
    return next(iter(_rows(sql, params)), None)


def _write(work: Callable[[sqlite3.Connection], Any]) -> Any:
    """``work(conn)`` in one transaction: all of it is in the file, or nothing.

    Every write of this module goes through here. One that is refused is tried
    once more on a new connection of its own, and this thread gives up the one
    it had, so that no thread stays with a connection that can't write.
    """
    conn = get_conn()
    try:
        return _in_one(conn, work)
    except sqlite3.OperationalError as exc:
        opened = _opened
        if opened is None or opened[0] is not _conn:   # injected (tests): there is no file to open
            raise
        logger.warning("auth_db: a write was refused (%s: %s); once more on a new connection",
                       getattr(exc, "sqlite_errorname", "?"), exc)
    holder = getattr(_thread_local, "holder", None)
    if holder is not None and holder.conn is conn:
        _thread_local.holder = None
        holder.close()
    own = _open(opened[1])
    try:
        return _in_one(own, work)
    except sqlite3.OperationalError as exc:
        logger.error("auth_db: the write was refused again (%s: %s)",
                     getattr(exc, "sqlite_errorname", "?"), exc)
        raise
    finally:
        own.close()


def _in_one(conn: sqlite3.Connection, work: Callable[[sqlite3.Connection], Any]) -> Any:
    # The place to write is taken first, so whoever is writing is waited for.
    conn.execute("BEGIN IMMEDIATE")
    try:
        result = work(conn)
        conn.commit()
        return result
    except BaseException:
        conn.rollback()
        raise


def _write_one(sql: str, params: tuple) -> None:
    _write(lambda conn: conn.execute(sql, params) and None)


# -- Token operations ----------------------------------------------------------


def insert_token(token_hash: str, tmux_name: str, org: str | None, *,
                 expires_at: float | None = None) -> None:
    """Store a hashed session token stamped with its owning organization.

    ``org`` is required at the call site (no default) so both minters decide it
    explicitly: the container launcher passes the canonical org and refuses to
    mint without one; the host CLI passes ``None`` (a local caller, unscoped).
    ``None`` is a deliberate value here, never an accidental omission.
    ``expires_at`` (epoch seconds) bounds the token's life: a job's token
    (auto-9grfd); None, every session's, does not expire.
    """
    _write_one(
        "INSERT INTO session_tokens (token_hash, tmux_name, created_at, org, expires_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (token_hash, tmux_name, time.time(), org, expires_at),
    )


def any_session_started() -> bool:
    """Whether this dashboard ever gave a session its token, ended ones too."""
    return _row("SELECT 1 FROM session_tokens WHERE kind IS NULL LIMIT 1") is not None


def sessions_ever_started() -> list[str]:
    """Every session this dashboard ever gave its token, ended ones too."""
    return [name for name, in get_conn().execute(
        "SELECT DISTINCT tmux_name FROM session_tokens WHERE kind IS NULL").fetchall()]


def resolve_token(token_hash: str) -> tuple[str, str | None] | None:
    """Resolve a non-revoked SESSION token hash to ``(tmux_name, org)``.

    ``org`` is the organization stamped at mint: a slug for a container token,
    ``None`` for a host/local token (or for a token minted before the org column
    existed). Returns ``None`` when the token is unknown, revoked or expired. Callers that
    use ``org`` for authority must not treat ``None`` as local without first
    checking the session has no workspace — see the guard in server.py.

    Machine-scoped service tokens (``kind`` set) are deliberately invisible here:
    they are not session tokens and must never resolve through the session-token
    path (a service token presented off its own routes then simply fails to
    authenticate). Resolve fixed-purpose service tokens with
    :func:`resolve_service_token` and generic API-scoped tokens with
    :func:`resolve_scoped_service_token`.
    """
    row = _row(
        "SELECT tmux_name, org FROM session_tokens"
        " WHERE token_hash=? AND revoked_at IS NULL AND kind IS NULL"
        " AND (expires_at IS NULL OR expires_at > ?)",
        (token_hash, time.time()),
    )
    return (row["tmux_name"], row["org"]) if row else None


#: Registered service-token kinds. Their authority is established by the
#: method/path-specific authenticator, never by a general session-token lookup.
MCP_SERVICE_KIND = "mcp_service"
EXTERNAL_SERVICE_KIND = "external_service"


def insert_service_token(
    token_hash: str,
    name: str,
    kind: str = MCP_SERVICE_KIND,
    *,
    expires_at: float | None = None,
    service_scope: dict | None = None,
) -> None:
    """Store a hashed machine-scoped SERVICE token.

    A service token has no organization (``org`` is NULL) and is marked with a
    ``kind`` so it never resolves as an ordinary session token. It is created by
    either an explicit install-time act or an operator-approved enrollment,
    never per session, and is machine-local: auth.db is never synced across
    the fleet and never reaches a session container (see the module note).
    ``name`` is a stable identity label (e.g. ``mcp-relay-service``) used only
    for display and revocation.
    """
    _write_one(
        "INSERT INTO session_tokens "
        "(token_hash, tmux_name, created_at, org, kind, expires_at, service_scope)"
        " VALUES (?, ?, ?, NULL, ?, ?, ?)",
        (
            token_hash, name, time.time(), kind, expires_at,
            json.dumps(service_scope, sort_keys=True, separators=(",", ":"))
            if service_scope is not None else None,
        ),
    )


def resolve_service_token(token_hash: str, kind: str = MCP_SERVICE_KIND) -> str | None:
    """Resolve a non-revoked service token of ``kind`` to its identity label.

    Returns the stored ``name`` (tmux_name column) or ``None`` if unknown,
    revoked, expired, or of a different kind. Fixed-purpose service tokens use
    this lookup; generic external credentials use
    :func:`resolve_scoped_service_token`. :func:`resolve_token` can see neither.
    """
    row = _row(
        "SELECT tmux_name FROM session_tokens"
        " WHERE token_hash=? AND revoked_at IS NULL AND kind=?"
        " AND (expires_at IS NULL OR expires_at > ?)",
        (token_hash, kind, time.time()),
    )
    return row["tmux_name"] if row else None


def _scoped_service_scope(
    capabilities: list[dict[str, str]],
    application_scope: str,
    resource_audience: str,
    source_approval_id: str,
) -> str:
    fields = {
        "application_scope": application_scope,
        "resource_audience": resource_audience,
        "source_approval_id": source_approval_id,
    }
    for field, value in fields.items():
        if not isinstance(value, str) or not value or len(value) > 256:
            raise ValueError(f"{field} must be a non-empty string up to 256 characters")
    return json.dumps({
        "application_scope": application_scope,
        "resource_audience": resource_audience,
        "sourceApprovalId": source_approval_id,
        "capabilities": normalize_api_capabilities(capabilities),
    }, sort_keys=True, separators=(",", ":"))


def insert_scoped_service_token(
    token_hash: str,
    name: str,
    *,
    capabilities: list[dict[str, str]],
    application_scope: str,
    resource_audience: str,
    source_approval_id: str,
    expires_at: float | None = None,
) -> None:
    """Store a generic bearer authorized for exact API method/path pairs.

    Capability records are immutable mint-time authority derived from a
    server-side registration. No wildcard or prefix semantics exist: every
    route is an explicit ``{"method": "POST", "path": "/api/..."}`` pair.
    """
    scope = _scoped_service_scope(capabilities, application_scope, resource_audience,
                                  source_approval_id)
    insert_service_token(
        token_hash,
        name,
        kind=EXTERNAL_SERVICE_KIND,
        expires_at=expires_at,
        service_scope=json.loads(scope),
    )


def rotate_scoped_service_token(
    token_hash: str,
    name: str,
    *,
    capabilities: list[dict[str, str]],
    application_scope: str,
    resource_audience: str,
    source_approval_id: str,
    expires_at: float | None = None,
) -> None:
    """Make ``token_hash`` the only live bearer named exactly ``name``.

    Revoking every live external bearer of that exact name and inserting the
    new one is one IMMEDIATE transaction, so concurrent rotations serialize
    and never leave two live tokens. Nothing is pattern-matched.
    """
    scope = _scoped_service_scope(capabilities, application_scope, resource_audience,
                                  source_approval_id)
    now = time.time()

    def rotate(conn: sqlite3.Connection) -> None:
        conn.execute(
            "UPDATE session_tokens SET revoked_at=?"
            " WHERE tmux_name=? AND kind=? AND revoked_at IS NULL",
            (now, name, EXTERNAL_SERVICE_KIND),
        )
        conn.execute(
            "INSERT INTO session_tokens "
            "(token_hash, tmux_name, created_at, org, kind, expires_at, service_scope)"
            " VALUES (?, ?, ?, NULL, ?, ?, ?)",
            (token_hash, name, now, EXTERNAL_SERVICE_KIND, expires_at, scope),
        )
    _write(rotate)


def scoped_service_token_minted(name: str) -> bool:
    """Whether any external bearer, live or revoked, was ever named ``name``."""
    return _row(
        "SELECT 1 FROM session_tokens WHERE tmux_name=? AND kind=? LIMIT 1",
        (name, EXTERNAL_SERVICE_KIND),
    ) is not None


# -- External service enrollments ----------------------------------------------


def insert_service_enrollment(poll_hash: str, approval_id: str) -> None:
    _write_one(
        "INSERT INTO service_enrollments (poll_hash, approval_id, created_at)"
        " VALUES (?, ?, ?)",
        (poll_hash, approval_id, time.time()),
    )


def service_enrollment_for(poll_hash: str) -> str | None:
    """The approval id a device's poll-secret hash opened, or None."""
    row = _row(
        "SELECT poll_hash, approval_id FROM service_enrollments WHERE poll_hash=?",
        (poll_hash,),
    )
    if row is None or not hmac.compare_digest(row["poll_hash"], poll_hash):
        return None
    return row["approval_id"]


def service_enrollment_approvals() -> list[str]:
    """Every enrollment's approval id (never a poll hash)."""
    return [r["approval_id"] for r in _rows(
        "SELECT approval_id FROM service_enrollments ORDER BY created_at")]


def delete_service_enrollment(approval_id: str) -> None:
    _write_one("DELETE FROM service_enrollments WHERE approval_id=?", (approval_id,))


def normalize_api_capabilities(
    capabilities: list[dict[str, str]],
) -> list[dict[str, str]]:
    """Validate and canonicalize exact API method/path capabilities."""
    if (
        not isinstance(capabilities, list)
        or not capabilities
        or len(capabilities) > 64
    ):
        raise ValueError("scoped service token requires 1 to 64 capabilities")
    normalized = []
    for capability in capabilities:
        if not isinstance(capability, dict) or set(capability) != {"method", "path"}:
            raise ValueError("API capability must be an object")
        method = capability.get("method")
        path = capability.get("path")
        if (
            not isinstance(method, str)
            or method not in {"GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS"}
            or not isinstance(path, str)
            or not path.startswith("/api/")
            or "?" in path
            or "#" in path
        ):
            raise ValueError("API capability requires an uppercase method and exact /api/ path")
        record = {"method": method, "path": path}
        if record not in normalized:
            normalized.append(record)
    return normalized


def resolve_scoped_service_token(
    token_hash: str, *, method: str, path: str,
) -> dict | None:
    """Resolve a generic service bearer only when its exact API scope allows it."""
    row = _row(
        "SELECT tmux_name,service_scope FROM session_tokens"
        " WHERE token_hash=? AND revoked_at IS NULL AND kind=?"
        " AND (expires_at IS NULL OR expires_at > ?)",
        (token_hash, EXTERNAL_SERVICE_KIND, time.time()),
    )
    if row is None or row["service_scope"] is None:
        return None
    try:
        scope = json.loads(row["service_scope"])
        capabilities = scope["capabilities"]
    except (TypeError, ValueError, KeyError):
        return None
    if (
        not isinstance(scope, dict)
        or not isinstance(capabilities, list)
        or any(not isinstance(item, dict) for item in capabilities)
    ):
        return None
    exact = {"method": method.upper(), "path": path}
    if exact not in capabilities:
        return None
    return {"name": row["tmux_name"], **scope}


def org_for_session(tmux_name: str) -> str | None:
    """The org the session's newest token was minted for, or None.

    The authoritative record of which organization a launched session acts
    for: written by the launcher, never by the session (E12)."""
    row = _row(
        "SELECT org FROM session_tokens WHERE tmux_name = ? "
        "ORDER BY created_at DESC LIMIT 1", (tmux_name,),
    )
    return row[0] if row else None


def first_org_for_session(tmux_name: str) -> str | None:
    """The org the session was first launched for. A later start that lost its
    workspace minted a token for no such organization, and that one counts for
    nothing when it goes on."""
    row = _row(
        "SELECT org FROM session_tokens WHERE tmux_name = ? AND kind IS NULL AND org IS NOT NULL "
        "ORDER BY created_at LIMIT 1", (tmux_name,),
    )
    return row[0] if row else None


def revoke_token(tmux_name: str) -> None:
    """Revoke all tokens for a given tmux session."""
    _write_one(
        "UPDATE session_tokens SET revoked_at=? WHERE tmux_name=? AND revoked_at IS NULL",
        (time.time(), tmux_name),
    )


# -- Message operations --------------------------------------------------------


def insert_message(
    sender_session: str,
    sender_label: str,
    target_session: str,
    source_id: str | None,
    turn: int | None,
    message: str,
    timestamp: float,
    delivered: int = 1,
) -> int:
    """Insert a crosstalk message and return the row id.

    `delivered` is 1 for a message pasted into a live tmux target (the historical
    case, still the default) and 0 for one queued for a non-session participant
    (e.g. a ChatGPT chat) that will collect it later. A queued row flips to 1 when
    its owner collects it.
    """
    return _write(lambda conn: conn.execute(
        "INSERT INTO crosstalk_messages"
        " (sender_session, sender_label, target_session, source_id, turn, message,"
        " timestamp, delivered)"
        " VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (sender_session, sender_label, target_session, source_id, turn, message,
         timestamp, delivered),
    ).lastrowid)


def collect_inbox(target_session: str, limit: int = 100) -> list[dict]:
    """Return the undelivered (queued) messages for a non-session participant in
    arrival order and mark them delivered, in one transaction. Idempotent: a
    repeat call returns nothing new because the rows are now delivered. The rows
    are kept (one copy, still visible in the log) — collection sets the flag, it
    does not delete."""
    waiting = ("SELECT * FROM crosstalk_messages"
               " WHERE target_session = ? AND delivered = 0 ORDER BY id ASC LIMIT ?")
    if not _rows(waiting, (target_session, limit)):
        return []

    def collect(conn: sqlite3.Connection) -> list[dict]:
        rows = conn.execute(waiting, (target_session, limit)).fetchall()
        conn.executemany("UPDATE crosstalk_messages SET delivered = 1 WHERE id = ?",
                         [(r["id"],) for r in rows])
        return [dict(r) for r in rows]
    return _write(collect)


def who_wrote_to(session: str) -> set[str]:
    """Every session that sent *session* a message by name, as the log names it."""
    return {row[0] for row in _rows(
        "SELECT DISTINCT sender_session FROM crosstalk_messages WHERE target_session = ?", (session,))}


def get_messages(
    limit: int = 50,
    since: float | None = None,
    session: str | None = None,
) -> list[dict]:
    """Query recent crosstalk messages.

    Args:
        limit: Max messages to return.
        since: Unix epoch — only messages after this time.
        session: Filter to messages sent by or to this session.
    """
    query = "SELECT * FROM crosstalk_messages WHERE 1=1"
    params: list = []
    if since is not None:
        query += " AND timestamp >= ?"
        params.append(since)
    if session:
        query += " AND (sender_session = ? OR target_session = ?)"
        params.extend([session, session])
    query += " ORDER BY timestamp DESC LIMIT ?"
    params.append(limit)
    return [dict(r) for r in _rows(query, tuple(params))]
