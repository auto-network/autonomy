"""Dashboard Web Push transport: subscriptions, attention latch, and sender.

The rows in this module are delivery machinery only. Approval truth remains in
``approval_requests`` and Activity remains the semantic inbox. The first
registered producer is an approval entering ``pending``; adding another
producer requires an explicit renderer, route, delivery class, and budget.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import random
import re
import sqlite3
import threading
import time
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from cryptography.hazmat.primitives.asymmetric import ec
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from tools.dashboard import api_auth
from tools.dashboard import web_push_routes, web_push_sender
from tools.dashboard.dao import web_push as web_push_dao
from tools.data_paths import resolve_store
from tools.network import sqlite_defaults


logger = logging.getLogger(__name__)

DB_PATH = resolve_store("web_push")
VAPID_DIR = resolve_store("web_push_keys")

_MAX_BODY_BYTES = 12 * 1024
_MAX_ENDPOINT_CHARS = 4096
_GRACE_SECONDS = 20.0
_EVENT_TTL_SECONDS = 6 * 60 * 60
_LEASE_SECONDS = 60.0
_MAX_ATTEMPTS = 10
_IDLE_SECONDS = 3600.0     # nothing due: wake only for the hourly cleanup
_MIN_WAIT_SECONDS = 1.0    # due but unclaimable: do not spin
_B64URL = re.compile(r"^[A-Za-z0-9_-]+$")
_EVENT_ID = re.compile(r"^[A-Za-z0-9:_-]{1,160}$")

# Browser-selected services only. This makes a browser-supplied endpoint
# incapable of selecting a Dashboard/private host. DNS is additionally checked
# for global addresses before publication; redirects and ambient proxies are
# disabled in _send_push.
_PUSH_SERVICE_HOSTS = (
    "push.apple.com",
    "fcm.googleapis.com",
    "push.services.mozilla.com",
    "notify.windows.com",
)

_BUDGET_LIMITS = {
    "operator_approval": 12,  # one attention event, not one device/attempt
    "operator_diagnostic": 3,
    "system_health": 6,       # backup/infrastructure alerts (auto-e4e66):
                              # their own pool, so a failing backup can
                              # neither starve nor spend approval pushes
    "service_outage": 6,      # a watched service: an outage also pauses the
                              # fleet, whose pushes must not use this one up
    "mail_watch": 6,          # reports from outside, which anybody can send
}

SCHEMA = """
CREATE TABLE IF NOT EXISTS web_push_attention_events (
    event_id        TEXT NOT NULL,
    event_version   INTEGER NOT NULL,
    owner_id        TEXT NOT NULL,
    application     TEXT NOT NULL,
    attention_class TEXT NOT NULL,
    route           TEXT NOT NULL,
    coalesce_key    TEXT NOT NULL,
    delivery_class  TEXT NOT NULL,
    budget_class    TEXT NOT NULL,
    created_at      REAL NOT NULL,
    expires_at      REAL NOT NULL,
    acknowledged_at REAL,
    canceled_at     REAL,
    cancel_reason   TEXT,
    budget_reserved_at REAL,
    detail          TEXT,
    PRIMARY KEY(event_id, event_version, owner_id)
);

CREATE TABLE IF NOT EXISTS web_push_outbox (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    event_id        TEXT NOT NULL,
    event_version   INTEGER NOT NULL,
    owner_id        TEXT NOT NULL,
    installation_id TEXT NOT NULL,
    state           TEXT NOT NULL,
    available_at    REAL NOT NULL,
    expires_at      REAL NOT NULL,
    attempt_count   INTEGER NOT NULL DEFAULT 0,
    lease_owner     TEXT,
    lease_until     REAL,
    accepted_at     REAL,
    last_status     INTEGER,
    last_reason     TEXT,
    UNIQUE(event_id, event_version, installation_id)
);
CREATE INDEX IF NOT EXISTS idx_web_push_outbox_due
    ON web_push_outbox(state, available_at, lease_until);

CREATE TABLE IF NOT EXISTS web_push_attempts (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    outbox_id       INTEGER NOT NULL,
    attempted_at    REAL NOT NULL,
    outcome         TEXT NOT NULL,
    status          INTEGER,
    reason          TEXT
);
"""

_vapid_lock = threading.Lock()
_vapid: dict[str, object] = {}
_schema_lock = threading.Lock()
_schema_ready: set[str] = set()
_worker_task: asyncio.Task | None = None
_worker_wake: asyncio.Event | None = None
_worker_stop: asyncio.Event | None = None
_worker_loop_ref: asyncio.AbstractEventLoop | None = None


def _open(path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(str(path), timeout=10)
    connection.row_factory = sqlite3.Row
    sqlite_defaults.use_wal(connection)
    connection.execute("PRAGMA foreign_keys=ON")
    return connection


def _conn(db_path: Path | str | None = None) -> sqlite3.Connection:
    # The schema is checked once per database per process, not on every
    # connection: the per-connection DDL was most of this file's WAL traffic.
    path = Path(db_path) if db_path is not None else DB_PATH
    key = str(path.resolve())
    if key not in _schema_ready:
        with _schema_lock:
            if key not in _schema_ready:
                web_push_dao.WebPushStore(path).connect().close()
                path.parent.mkdir(parents=True, exist_ok=True)
                connection = _open(path)
                try:
                    connection.executescript(SCHEMA)
                    _migrate(connection)
                finally:
                    connection.close()
                _schema_ready.add(key)
    return _open(path)


def _migrate(connection: sqlite3.Connection) -> None:
    """Columns added after a store was first created (CREATE IF NOT EXISTS
    leaves an existing table as it was)."""
    columns = {
        row["name"] for row in
        connection.execute("PRAGMA table_info(web_push_attention_events)")
    }
    if "detail" not in columns:
        # The one line a system_health event says (auto-2a69z); NULL for
        # every other class, whose payload text is fixed.
        connection.execute(
            "ALTER TABLE web_push_attention_events ADD COLUMN detail TEXT"
        )
        connection.commit()


def init_db(db_path: Path | str | None = None) -> None:
    _conn(db_path).close()


def _b64url(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _decode_b64url(value: object, *, name: str, exact_len: int) -> bytes:
    if not isinstance(value, str) or not value or not _B64URL.fullmatch(value):
        raise ValueError(f"{name} must be unpadded base64url")
    try:
        decoded = base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))
    except Exception as exc:
        raise ValueError(f"{name} is not valid base64url") from exc
    if len(decoded) != exact_len:
        raise ValueError(f"{name} must decode to {exact_len} bytes")
    return decoded


def _load_vapid(key_id: str | None = None):
    """Load a custody-verified active/retiring sender key for pywebpush."""

    with _vapid_lock:
        store = web_push_dao.WebPushStore(DB_PATH)
        custody = web_push_dao.VapidKeyCustody(store, key_dir=VAPID_DIR)
        record, _private_key = custody.load(key_id)
        cached = _vapid.get(record.key_id)
        if cached is not None:
            return cached
        try:
            from py_vapid import Vapid
        except ImportError as exc:
            raise RuntimeError(
                "Web Push runtime is unavailable; install deploy/requirements.txt"
            ) from exc
        vapid = Vapid.from_file(str(VAPID_DIR / record.private_key_path))
        _vapid[record.key_id] = vapid
        return vapid


def _application_server_key() -> str:
    store = web_push_dao.WebPushStore(DB_PATH)
    return web_push_dao.VapidKeyCustody(store, key_dir=VAPID_DIR).ensure_active().public_key


def _stable_owner_id() -> str:
    """Derive routing ownership from the stored personal root, never a SID.

    The same subject the device routes bind subscriptions to, so an
    acknowledgement or test can only reach the operator's own devices.
    """
    return web_push_routes.stable_operator_subject()


def _valid_push_host(host: str) -> bool:
    host = host.rstrip(".").lower()
    return any(host == suffix or host.endswith("." + suffix)
               for suffix in _PUSH_SERVICE_HOSTS)


def _validate_subscription(value: object) -> dict:
    if not isinstance(value, dict) or set(value) - {"endpoint", "expirationTime", "keys"}:
        raise ValueError("subscription must contain only endpoint, expirationTime, and keys")
    endpoint = value.get("endpoint")
    if not isinstance(endpoint, str) or not endpoint or len(endpoint) > _MAX_ENDPOINT_CHARS:
        raise ValueError("subscription endpoint is invalid")
    try:
        parsed = urlsplit(endpoint)
        port = parsed.port
    except ValueError as exc:
        raise ValueError("subscription endpoint is invalid") from exc
    host = (parsed.hostname or "").rstrip(".").lower()
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.fragment
        or port not in (None, 443)
        or not _valid_push_host(host)
    ):
        raise ValueError("subscription endpoint is not an allowed browser push service")
    keys = value.get("keys")
    if not isinstance(keys, dict) or set(keys) != {"p256dh", "auth"}:
        raise ValueError("subscription keys must contain p256dh and auth")
    p256dh = _decode_b64url(keys.get("p256dh"), name="p256dh", exact_len=65)
    if p256dh[0] != 0x04:
        raise ValueError("p256dh must be an uncompressed P-256 point")
    try:
        ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), p256dh)
    except ValueError as exc:
        raise ValueError("p256dh must be a valid P-256 point") from exc
    _decode_b64url(keys.get("auth"), name="auth", exact_len=16)
    expiration = value.get("expirationTime")
    if expiration is not None:
        if isinstance(expiration, bool) or not isinstance(expiration, (int, float)):
            raise ValueError("expirationTime must be a finite Unix millisecond value")
        try:
            expiration = float(expiration) / 1000.0
        except OverflowError as exc:
            raise ValueError("expirationTime is out of range") from exc
        if not 0 < expiration < 253402300800:
            raise ValueError("expirationTime is out of range")
    return {
        "endpoint": endpoint,
        "host": host,
        "keys": {"p256dh": keys["p256dh"], "auth": keys["auth"]},
        "expiration_time": expiration,
    }


def _json_request(request: Request, raw: bytes) -> dict:
    content_type = request.headers.get("content-type", "").split(";", 1)[0]
    if content_type.strip().lower() != "application/json":
        raise TypeError("application/json required")
    if len(raw) > _MAX_BODY_BYTES:
        raise OverflowError("request is too large")
    try:
        body = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("body must be valid JSON") from exc
    if not isinstance(body, dict):
        raise ValueError("body must be a JSON object")
    return body


def _register_attention(
    *, event_id: str, event_version: int, application: str,
    attention_class: str, route: str, coalesce_key: str,
    delivery_class: str, budget_class: str, grace_seconds: float,
    created_at: float | None = None,
    detail: str | None = None,
    db_path: Path | str | None = None,
) -> int:
    if not _EVENT_ID.fullmatch(event_id):
        raise ValueError("event_id is invalid")
    owner_id = _stable_owner_id()
    now = time.time()
    event_created_at = float(created_at) if created_at is not None else now
    expires_at = event_created_at + _EVENT_TTL_SECONDS
    if expires_at <= now:
        return 0
    connection = _conn(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        subscriptions = connection.execute(
            "SELECT device_id AS installation_id FROM web_push_subscriptions "
            "WHERE operator_subject=? AND status='active'", (owner_id,),
        ).fetchall()
        if not subscriptions:
            connection.rollback()
            return 0
        connection.execute(
            "INSERT OR IGNORE INTO web_push_attention_events(event_id,event_version,"
            "owner_id,application,attention_class,route,coalesce_key,delivery_class,"
            "budget_class,created_at,expires_at,detail) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                event_id, event_version, owner_id, application, attention_class,
                route, coalesce_key, delivery_class, budget_class,
                event_created_at, expires_at, detail,
            ),
        )
        for subscription in subscriptions:
            connection.execute(
                "INSERT OR IGNORE INTO web_push_outbox(event_id,event_version,owner_id,"
                "installation_id,state,available_at,expires_at) VALUES(?,?,?,?,?,?,?)",
                (
                    event_id, event_version, owner_id,
                    subscription["installation_id"],
                    "fallback_wait" if grace_seconds > 0 else "pending",
                    max(now, event_created_at + max(0.0, grace_seconds)), expires_at,
                ),
            )
        connection.commit()
        return len(subscriptions)
    finally:
        connection.close()


def register_approval_pending_sync(
    approval_id: str, kind: str, *, created_at: float | None = None,
) -> int:
    """Synchronous producer seam for validated non-request worker paths."""
    try:
        count = _register_attention(
            event_id=f"approval:{approval_id}", event_version=1,
            application="approvals", attention_class="approval_pending",
            route=f"/activity?focus=approval&id={approval_id}",
            coalesce_key=f"approval:{approval_id}",
            delivery_class="normal", budget_class="operator_approval",
            grace_seconds=_GRACE_SECONDS, created_at=created_at,
        )
    except RuntimeError as exc:
        if str(exc) == "no personal identity is stored":
            logger.debug(
                "web_push_attention_skipped class=approval_pending reason=no_personal_identity"
            )
            return 0
        logger.exception(
            "web_push_attention_registration_failed class=approval_pending kind=%s",
            kind,
        )
        return 0
    except Exception:
        logger.exception(
            "web_push_attention_registration_failed class=approval_pending kind=%s",
            kind,
        )
        return 0
    if count:
        wake_worker()
    return count


async def register_approval_pending(approval_id: str, kind: str) -> int:
    """Register one approval transition after approval truth commits."""

    return await asyncio.to_thread(
        register_approval_pending_sync, approval_id, kind,
    )


#: The fleet producer (auto-2a69z): a rostered peer's synchronization has
#: paused. Its own budget pool, so it never spends approval pushes.
FLEET_SYNC_PAUSED = "fleet_sync_paused"


def register_fleet_sync_paused_sync(event_id: str, detail: str) -> int:
    """Notify the operator that a peer's synchronization paused.

    ``detail`` is the one line the device shows, naming the machine -- "SJC-2
    synchronization paused — sign in on SJC-2", or "SJC-2 not discoverable
    since 14:56Z" when its reason is unknown. ``event_id`` is stable for one
    pause and one reason, so calling this every poll queues it once.
    """
    count = _register_attention(
        event_id=event_id, event_version=1, application="fleet",
        attention_class=FLEET_SYNC_PAUSED, route="/fleet",
        coalesce_key=event_id, delivery_class="normal",
        budget_class="system_health", grace_seconds=0,
        detail=detail,
    )
    if count:
        wake_worker()
    return count


def cancel_fleet_sync_paused_except(keep: set[str], *, db_path: Path | str | None = None) -> int:
    """Cancel every open fleet-paused event not in *keep* (the pause ended,
    or its reason changed). Read from the store, so it also clears events a
    previous process registered."""
    connection = _conn(db_path)
    try:
        open_ids = [
            row["event_id"] for row in connection.execute(
                "SELECT event_id FROM web_push_attention_events "
                "WHERE attention_class=? AND acknowledged_at IS NULL "
                "AND canceled_at IS NULL", (FLEET_SYNC_PAUSED,),
            )
        ]
    finally:
        connection.close()
    canceled = 0
    for event_id in open_ids:
        if event_id not in keep and _cancel_attention(
            event_id, 1, "fleet_sync_resumed", db_path=db_path,
        ):
            canceled += 1
    if canceled:
        wake_worker()
    return canceled


#: A watched service stopped answering, or answers again (service_watch.py).
SERVICE_WATCH = "service_watch"


def _service_event_id(key: str, since: float, *, back: bool) -> str:
    name = hashlib.sha256(key.encode()).hexdigest()[:16]
    return f"service-watch:{name}:{int(since)}" + (":back" if back else "")


def register_service_watch_sync(key: str, since: float, *, back: bool,
                                title: str, body: str) -> int:
    """Notify that the service *key* stopped answering at *since*, or is back.
    One event for each, whatever the number of calls."""
    if back:
        # A device that never got the first line needs only the second.
        _cancel_attention(_service_event_id(key, since, back=False), 1, "answers_again")
    event_id = _service_event_id(key, since, back=back)
    count = _register_attention(
        event_id=event_id, event_version=1, application="service-watch",
        attention_class=SERVICE_WATCH, route="/activity", coalesce_key=event_id,
        delivery_class="normal", budget_class="service_outage", grace_seconds=0,
        detail=f"{title}\n{body}",
    )
    if count:
        wake_worker()
    return count


#: A message to a watched mailbox needs the operator (mail_watch.py).
MAIL_WATCH = "mail_watch"


def register_mail_watch_sync(card_id: str, *, fault: bool) -> int:
    """Notify the operator of the front page card *card_id*, once for each.
    The number of devices it goes to. A locked screen may show the words, so
    they never say what the message is about. *fault*: it is about the check
    itself, which false reports must not be able to keep quiet."""
    count = _register_attention(
        event_id=f"mail-watch:{card_id}", event_version=1, application="mail-watch",
        attention_class=MAIL_WATCH, route="/summary", coalesce_key=f"mail-watch:{card_id}",
        delivery_class="normal", budget_class="system_health" if fault else "mail_watch", grace_seconds=0,
        detail="Support mail\nSupport mail needs you.",
    )
    if count:
        wake_worker()
    return count


def open_service_outage(key: str, *, db_path: Path | str | None = None) -> float | None:
    """Start of the newest outage of *key* that was notified and has no
    "answers again" yet, or None."""
    prefix = _service_event_id(key, 0, back=False)[:-1]
    connection = _conn(db_path)
    try:
        ids = {row["event_id"] for row in connection.execute(
            "SELECT event_id FROM web_push_attention_events WHERE attention_class=?",
            (SERVICE_WATCH,)) if row["event_id"].startswith(prefix)}
    finally:
        connection.close()
    starts = [int(i[len(prefix):]) for i in ids
              if not i.endswith(":back") and f"{i}:back" not in ids]
    return float(max(starts)) if starts else None


def _reconcile_approval_attention_sync(eligible_kind) -> None:
    """Close the cross-store crash gap without treating outbox as truth."""
    from tools.dashboard.dao import approval_requests as approval_truth

    try:
        owner_id = _stable_owner_id()
    except RuntimeError:
        return
    connection = _conn()
    try:
        has_subscription = connection.execute(
            "SELECT 1 FROM web_push_subscriptions WHERE operator_subject=? "
            "AND status='active' LIMIT 1", (owner_id,),
        ).fetchone() is not None
    finally:
        connection.close()
    if not has_subscription:
        return

    pending = approval_truth.pending_all(limit=500)
    for row in pending:
        if eligible_kind(row["kind"]):
            register_approval_pending_sync(
                row["id"], row["kind"], created_at=row["created_at"],
            )
    connection = _conn()
    try:
        active = connection.execute(
            "SELECT event_id,event_version FROM web_push_attention_events "
            "WHERE attention_class='approval_pending' AND acknowledged_at IS NULL "
            "AND canceled_at IS NULL"
        ).fetchall()
    finally:
        connection.close()
    for event in active:
        approval_id = event["event_id"].removeprefix("approval:")
        truth = approval_truth.get(approval_id)
        if truth is None or truth.get("result") is not None:
            _cancel_attention(
                event["event_id"], event["event_version"],
                "source_no_longer_pending",
            )


async def reconcile_approval_attention(eligible_kind) -> None:
    await asyncio.to_thread(_reconcile_approval_attention_sync, eligible_kind)


def cancel_approval(approval_id: str, reason: str = "approval_decided") -> None:
    _cancel_attention(f"approval:{approval_id}", 1, reason)
    wake_worker()


def _cancel_attention(
    event_id: str, event_version: int, reason: str,
    *, owner_id: str | None = None, db_path: Path | str | None = None,
) -> bool:
    now = time.time()
    connection = _conn(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        owner_clause = " AND owner_id=?" if owner_id else ""
        args = [now, reason, event_id, event_version]
        if owner_id:
            args.append(owner_id)
        changed = connection.execute(
            "UPDATE web_push_attention_events SET canceled_at=?,cancel_reason=? "
            "WHERE event_id=? AND event_version=?" + owner_clause
            + " AND canceled_at IS NULL AND acknowledged_at IS NULL",
            args,
        ).rowcount
        outbox_args = [reason, event_id, event_version]
        if owner_id:
            outbox_args.append(owner_id)
        connection.execute(
            "UPDATE web_push_outbox SET state='canceled',last_reason=? "
            "WHERE event_id=? AND event_version=?" + owner_clause
            + " AND state IN ('fallback_wait','pending','retry_wait','leased')",
            outbox_args,
        )
        connection.commit()
        return bool(changed)
    finally:
        connection.close()


def _ack_attention(
    event_id: str, event_version: int, owner_id: str,
    *, db_path: Path | str | None = None,
) -> bool:
    now = time.time()
    connection = _conn(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        changed = connection.execute(
            "UPDATE web_push_attention_events SET acknowledged_at=? "
            "WHERE event_id=? AND event_version=? AND owner_id=? "
            "AND acknowledged_at IS NULL AND canceled_at IS NULL",
            (now, event_id, event_version, owner_id),
        ).rowcount
        connection.execute(
            "UPDATE web_push_outbox SET state='canceled',last_reason='foreground_applied' "
            "WHERE event_id=? AND event_version=? AND owner_id=? "
            "AND state IN ('fallback_wait','pending','retry_wait','leased')",
            (event_id, event_version, owner_id),
        )
        connection.commit()
        return bool(changed)
    finally:
        connection.close()


def _reserve_budget(connection: sqlite3.Connection, row: sqlite3.Row, now: float) -> bool:
    event = connection.execute(
        "SELECT budget_class,budget_reserved_at FROM web_push_attention_events "
        "WHERE event_id=? AND event_version=? AND owner_id=?",
        (row["event_id"], row["event_version"], row["owner_id"]),
    ).fetchone()
    if event is None:
        return False
    if event["budget_reserved_at"] is not None:
        return True
    limit = _BUDGET_LIMITS.get(event["budget_class"], 6)
    recent = connection.execute(
        "SELECT budget_reserved_at FROM web_push_attention_events "
        "WHERE owner_id=? AND budget_class=? AND budget_reserved_at>? "
        "ORDER BY budget_reserved_at",
        (row["owner_id"], event["budget_class"], now - 3600),
    ).fetchall()
    if len(recent) >= limit:
        next_allowed = float(recent[0]["budget_reserved_at"]) + 3600
        connection.execute(
            "UPDATE web_push_outbox SET state='retry_wait',available_at=?,"
            "last_reason='budget_wait' WHERE event_id=? AND event_version=? "
            "AND owner_id=? AND state IN ('fallback_wait','pending','retry_wait')",
            (next_allowed, row["event_id"], row["event_version"], row["owner_id"]),
        )
        return False
    connection.execute(
        "UPDATE web_push_attention_events SET budget_reserved_at=? "
        "WHERE event_id=? AND event_version=? AND owner_id=? "
        "AND budget_reserved_at IS NULL",
        (now, row["event_id"], row["event_version"], row["owner_id"]),
    )
    return True


def _claim_due(*, db_path: Path | str | None = None) -> dict | None:
    now = time.time()
    lease_owner = uuid.uuid4().hex
    connection = _conn(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        connection.execute(
            "UPDATE web_push_outbox SET state='pending',lease_owner=NULL,lease_until=NULL "
            "WHERE state='leased' AND lease_until<?", (now,),
        )
        row = connection.execute(
            "SELECT o.* FROM web_push_outbox o JOIN web_push_attention_events e "
            "ON e.event_id=o.event_id AND e.event_version=o.event_version "
            "AND e.owner_id=o.owner_id JOIN web_push_subscriptions s "
            "ON s.device_id=o.installation_id "
            "WHERE o.state IN ('fallback_wait','pending','retry_wait') "
            "AND o.available_at<=? AND o.expires_at>? AND e.acknowledged_at IS NULL "
            "AND e.canceled_at IS NULL AND s.status='active' "
            "ORDER BY o.available_at,o.id LIMIT 1",
            (now, now),
        ).fetchone()
        if row is None:
            connection.commit()
            return None
        if not _reserve_budget(connection, row, now):
            connection.commit()
            return None
        changed = connection.execute(
            "UPDATE web_push_outbox SET state='leased',lease_owner=?,lease_until=?,"
            "attempt_count=attempt_count+1 WHERE id=? AND state=?",
            (lease_owner, now + _LEASE_SECONDS, row["id"], row["state"]),
        ).rowcount
        if not changed:
            connection.rollback()
            return None
        claimed = connection.execute(
            "SELECT o.*,s.vapid_subject AS origin,s.endpoint,s.p256dh,s.auth_secret,"
            "s.vapid_key_id,"
            "e.application,e.attention_class,e.route,e.created_at,e.detail "
            "FROM web_push_outbox o JOIN web_push_subscriptions s "
            "ON s.device_id=o.installation_id "
            "JOIN web_push_attention_events e ON e.event_id=o.event_id "
            "AND e.event_version=o.event_version AND e.owner_id=o.owner_id "
            "WHERE o.id=?", (row["id"],),
        ).fetchone()
        connection.commit()
        result = dict(claimed)
        result["lease_owner"] = lease_owner
        return result
    finally:
        connection.close()


def _lease_still_sendable(
    row: dict, *, db_path: Path | str | None = None,
) -> bool:
    """Final source/ack/subscription guard immediately before network I/O."""

    connection = _conn(db_path)
    try:
        current = connection.execute(
            "SELECT o.state,o.lease_owner,o.expires_at,e.acknowledged_at,"
            "e.canceled_at,s.status FROM web_push_outbox o "
            "JOIN web_push_attention_events e ON e.event_id=o.event_id "
            "AND e.event_version=o.event_version AND e.owner_id=o.owner_id "
            "JOIN web_push_subscriptions s ON s.device_id=o.installation_id "
            "WHERE o.id=?", (row["id"],),
        ).fetchone()
        return bool(
            current
            and current["state"] == "leased"
            and current["lease_owner"] == row["lease_owner"]
            and current["expires_at"] > time.time()
            and current["acknowledged_at"] is None
            and current["canceled_at"] is None
            and current["status"] == "active"
        )
    finally:
        connection.close()


def _cancel_stale_lease(
    row: dict, *, db_path: Path | str | None = None,
) -> None:
    connection = _conn(db_path)
    try:
        connection.execute(
            "UPDATE web_push_outbox SET state='canceled',lease_owner=NULL,"
            "lease_until=NULL,last_reason='final_guard' WHERE id=? "
            "AND state='leased' AND lease_owner=?",
            (row["id"], row["lease_owner"]),
        )
        connection.commit()
    finally:
        connection.close()


def _payload_for(row: dict) -> str:
    digest = _b64url(hashlib.sha256(
        f"{row['event_id']}:{row['event_version']}".encode()
    ).digest())[:32]
    if row["attention_class"] == "device_alert_test":
        title = "Autonomy device alerts are ready"
        body = "This installed app can receive background notifications."
    elif row["attention_class"] == FLEET_SYNC_PAUSED and row.get("detail"):
        title = "Fleet synchronization paused"
        body = str(row["detail"])
    elif row["attention_class"] in (SERVICE_WATCH, MAIL_WATCH) and row.get("detail"):
        title, _, body = str(row["detail"]).partition("\n")
    else:
        title = "Autonomy needs your attention"
        body = "Open the dashboard to review."
    payload = {
        "v": 1,
        "event_id": digest,
        "class": row["attention_class"],
        "title": title,
        "body": body,
        "route": row["route"],
        "tag": f"attention:{digest}",
        "issued_at": int(row["created_at"]),
        "expires_at": int(row["expires_at"]),
    }
    wire = json.dumps(payload, separators=(",", ":"))
    if len(wire.encode()) > 2048:
        raise ValueError("Web Push payload exceeds the 2048-byte policy limit")
    return wire


def _send_push(row: dict) -> int:
    topic = _b64url(hashlib.sha256(
        f"{row['event_id']}:{row['event_version']}".encode()
    ).digest())[:32]
    result = web_push_sender.send_encrypted_web_push(
        endpoint=row["endpoint"],
        p256dh=row["p256dh"],
        auth_secret=row["auth_secret"],
        payload=_payload_for(row),
        vapid_key=_load_vapid(row["vapid_key_id"]),
        vapid_subject=row["origin"],
        ttl=max(0, min(int(row["expires_at"] - time.time()), 86400)),
        urgency="normal",
        topic=topic,
    )
    return result.status


def _failure_status(exc: Exception) -> tuple[int | None, str | None, float | None]:
    response = getattr(exc, "response", None)
    status = getattr(response, "status_code", None)
    if not isinstance(status, int) or not 100 <= status <= 599:
        status = None
    reason = None
    try:
        payload = response.json() if response is not None else None
        candidate = payload.get("reason") if isinstance(payload, dict) else None
        if isinstance(candidate, str) and re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{0,63}", candidate):
            reason = candidate
    except Exception:
        pass
    retry_after = None
    if response is not None:
        try:
            retry_after = float(response.headers.get("Retry-After"))
        except (TypeError, ValueError):
            retry_after = None
    return status, reason, retry_after


def _finish_attempt(
    row: dict, *, status: int | None, reason: str | None,
    retry_after: float | None = None, error: Exception | None = None,
    db_path: Path | str | None = None,
) -> None:
    now = time.time()
    accepted = status is not None and 200 <= status < 300
    retired = status in {404, 410}
    retryable = status in {408, 425, 429} or (status is not None and status >= 500)
    if status is None and error is not None and not isinstance(error, (PermissionError, ValueError)):
        retryable = True
    connection = _conn(db_path)
    try:
        connection.execute("BEGIN IMMEDIATE")
        current = connection.execute(
            "SELECT state,lease_owner,attempt_count,expires_at FROM web_push_outbox "
            "WHERE id=?", (row["id"],),
        ).fetchone()
        if current is None or current["state"] != "leased" \
                or current["lease_owner"] != row["lease_owner"]:
            connection.rollback()
            return
        if accepted:
            outcome, state, available_at = "accepted", "accepted", now
        elif retired:
            outcome, state, available_at = "retired", "canceled", now
        elif retryable and current["attempt_count"] < _MAX_ATTEMPTS \
                and current["expires_at"] > now:
            delay = min(3600.0, 5.0 * (2 ** max(0, current["attempt_count"] - 1)))
            delay = random.uniform(0, delay)
            if retry_after is not None:
                delay = max(delay, min(max(0.0, retry_after), 3600.0))
            outcome, state, available_at = "retry", "retry_wait", now + delay
        else:
            outcome, state, available_at = "failed", "failed", now
        safe_reason = reason or (type(error).__name__ if error is not None else None)
        connection.execute(
            "UPDATE web_push_outbox SET state=?,available_at=?,lease_owner=NULL,"
            "lease_until=NULL,accepted_at=?,last_status=?,last_reason=? WHERE id=?",
            (
                state, available_at, now if accepted else None, status,
                safe_reason, row["id"],
            ),
        )
        connection.execute(
            "INSERT INTO web_push_attempts(outbox_id,attempted_at,outcome,status,reason) "
            "VALUES(?,?,?,?,?)", (row["id"], now, outcome, status, safe_reason),
        )
        if retired:
            connection.execute(
                "UPDATE web_push_subscriptions SET status='retired',retired_at=?,"
                "retire_reason='push_service_gone',updated_at=? WHERE device_id=?",
                (now, now, row["installation_id"]),
            )
            connection.execute(
                "UPDATE web_push_outbox SET state='canceled',"
                "last_reason='subscription_retired' WHERE installation_id=? "
                "AND state IN ('fallback_wait','pending','retry_wait','leased')",
                (row["installation_id"],),
            )
        connection.commit()
    finally:
        connection.close()


def _cleanup(*, db_path: Path | str | None = None) -> None:
    cutoff = time.time() - 7 * 86400
    connection = _conn(db_path)
    try:
        connection.execute(
            "DELETE FROM web_push_attempts WHERE attempted_at<?", (cutoff,)
        )
        connection.execute(
            "DELETE FROM web_push_outbox WHERE (accepted_at IS NOT NULL AND accepted_at<?) "
            "OR (expires_at<? AND state IN ('canceled','failed','accepted'))",
            (cutoff, cutoff),
        )
        connection.execute(
            "DELETE FROM web_push_attention_events WHERE expires_at<? AND NOT EXISTS "
            "(SELECT 1 FROM web_push_outbox o WHERE o.event_id=web_push_attention_events.event_id "
            "AND o.event_version=web_push_attention_events.event_version "
            "AND o.owner_id=web_push_attention_events.owner_id)", (cutoff,),
        )
        connection.commit()
    finally:
        connection.close()


def _next_due_delay(*, db_path: Path | str | None = None) -> float | None:
    """Seconds until the earliest sendable row is due, or None when none is.

    Mirrors ``_claim_due``'s conditions so a row the claim would skip
    (acknowledged, canceled, retired device) cannot keep the worker awake.
    """
    now = time.time()
    connection = _conn(db_path)
    try:
        row = connection.execute(
            "SELECT MIN(CASE WHEN o.state='leased' THEN o.lease_until "
            "ELSE o.available_at END) AS due FROM web_push_outbox o "
            "JOIN web_push_attention_events e ON e.event_id=o.event_id "
            "AND e.event_version=o.event_version AND e.owner_id=o.owner_id "
            "JOIN web_push_subscriptions s ON s.device_id=o.installation_id "
            "WHERE o.state IN ('fallback_wait','pending','retry_wait','leased') "
            "AND o.expires_at>? AND e.acknowledged_at IS NULL "
            "AND e.canceled_at IS NULL AND s.status='active'",
            (now,),
        ).fetchone()
    finally:
        connection.close()
    if row is None or row["due"] is None:
        return None
    return float(row["due"]) - now


async def _worker_loop() -> None:
    assert _worker_stop is not None and _worker_wake is not None
    last_cleanup = 0.0
    while not _worker_stop.is_set():
        row = await asyncio.to_thread(_claim_due)
        if row is not None:
            if not await asyncio.to_thread(_lease_still_sendable, row):
                await asyncio.to_thread(_cancel_stale_lease, row)
                continue
            try:
                status = await asyncio.to_thread(_send_push, row)
            except Exception as exc:
                status, reason, retry_after = _failure_status(exc)
                logger.warning(
                    "web_push_send_failed endpoint=%s status=%s reason=%s error_type=%s",
                    hashlib.sha256(row["endpoint"].encode()).hexdigest()[:12],
                    status, reason, type(exc).__name__,
                )
                await asyncio.to_thread(
                    _finish_attempt, row, status=status, reason=reason,
                    retry_after=retry_after, error=exc,
                )
            else:
                await asyncio.to_thread(
                    _finish_attempt, row, status=status, reason=None,
                )
            continue
        if time.time() - last_cleanup > 3600:
            await asyncio.to_thread(_cleanup)
            last_cleanup = time.time()
        # Sleep until the next row is due or a producer wakes us; nothing
        # due means no timer at all beyond the hourly cleanup. A row that is
        # due yet was not claimable is retried after a second, not spun on.
        delay = await asyncio.to_thread(_next_due_delay)
        if delay is None:
            timeout = _IDLE_SECONDS
        elif delay <= 0:
            timeout = _MIN_WAIT_SECONDS
        else:
            timeout = min(delay, _IDLE_SECONDS)
        try:
            await asyncio.wait_for(_worker_wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass
        _worker_wake.clear()


async def start_worker() -> None:
    global _worker_task, _worker_wake, _worker_stop, _worker_loop_ref
    if _worker_task is not None and not _worker_task.done():
        return
    try:
        await asyncio.to_thread(init_db)
        await asyncio.to_thread(_application_server_key)
    except Exception as exc:
        logger.error(
            "web_push_worker_disabled error_type=%s", type(exc).__name__,
        )
        return
    _worker_wake = asyncio.Event()
    _worker_stop = asyncio.Event()
    _worker_loop_ref = asyncio.get_running_loop()
    _worker_task = asyncio.create_task(_worker_loop(), name="web-push-worker")


async def stop_worker() -> None:
    global _worker_task, _worker_wake, _worker_stop, _worker_loop_ref
    if _worker_task is None:
        return
    if _worker_stop is not None:
        _worker_stop.set()
    if _worker_wake is not None:
        _worker_wake.set()
    await _worker_task
    _worker_task = None
    _worker_wake = None
    _worker_stop = None
    _worker_loop_ref = None


def wake_worker() -> None:
    if _worker_wake is not None:
        try:
            same_loop = asyncio.get_running_loop() is _worker_loop_ref
        except RuntimeError:
            same_loop = False
        if same_loop or _worker_loop_ref is None:
            _worker_wake.set()
        else:
            _worker_loop_ref.call_soon_threadsafe(_worker_wake.set)


async def api_ack(request: Request) -> JSONResponse:
    refused = web_push_routes._operator_cookie_only(request)
    if refused is not None:
        return refused
    approval_id = request.path_params["event_id"]
    if not re.fullmatch(r"[A-Za-z0-9_-]{1,128}", approval_id):
        return JSONResponse({"ok": False, "error": "event_id is invalid"}, status_code=422)
    try:
        web_push_routes._same_origin(request)
        body = _json_request(request, await request.body())
        if body != {"event_version": 1, "applied": True}:
            raise ValueError("ack must contain event_version=1 and applied=true")
        owner_id = await asyncio.to_thread(_stable_owner_id)
        acknowledged = await asyncio.to_thread(
            _ack_attention, f"approval:{approval_id}", 1, owner_id,
        )
    except TypeError as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=415)
    except (RuntimeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    wake_worker()
    return JSONResponse({"ok": True, "acknowledged": acknowledged})


async def api_test(request: Request) -> JSONResponse:
    refused = web_push_routes._operator_cookie_only(request)
    if refused is not None:
        return refused
    try:
        web_push_routes._same_origin(request)
        if await request.body() not in (b"", b"{}"):
            raise ValueError("test request body must be empty")
        event_id = f"diagnostic:{uuid.uuid4().hex}"
        count = await asyncio.to_thread(
            _register_attention,
            event_id=event_id, event_version=1, application="dashboard",
            attention_class="device_alert_test", route="/activity",
            coalesce_key="device-alert-test", delivery_class="normal",
            budget_class="operator_diagnostic", grace_seconds=0,
        )
    except (RuntimeError, ValueError) as exc:
        return JSONResponse({"ok": False, "error": str(exc)}, status_code=422)
    if not count:
        return JSONResponse(
            {"ok": False, "error": "no active device-alert subscription"},
            status_code=409,
        )
    wake_worker()
    return JSONResponse({
        "ok": True, "queued_installations": count,
        "meaning": "durably queued; push-service acceptance is not device delivery",
    })


ROUTES = [
    Route(
        "/api/web-push/attention/{event_id}/ack", api_ack, methods=["POST"],
    ),
    Route("/api/web-push/test", api_test, methods=["POST"]),
]
