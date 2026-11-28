"""Where the scheduler's rows live: Settings (:class:`SettingsStore`), or
memory for the tests and the simulator (:class:`MemoryStore`, which runs
the REAL ``validate_payload`` on every write, so a write the schema would
refuse fails there too).

Every read is owned (``peers=[]``) and bounded: a task's runs are a
key-prefix read of a 7-day set; the running runs are an indexed
``status`` read (plan of record §7 rule 2). Expired run rows are dropped
by readers too, since ``read_set`` does not filter ``expires_at``.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from tools.dashboard.plugins.scheduler.entrypoints.schemas import (
    ENABLE_SET_ID,
    FIRE_STATE_SET_ID,
    RUN_SET_ID,
    SCHEMA_REVISION,
    TASK_SET_ID,
)

MACHINE = "machine"

logger = logging.getLogger(__name__)


class EnableRefused(Exception):
    """An enable row the store would not take: its signature is missing,
    invalid or not a member's own persona. ``reason`` names which."""

    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class SettingsStore:
    """The live store: one dashboard's org databases and machine store.

    Enable and run rows are read VERIFIED: only rows whose signature
    resolves to this dashboard's operator (their persona, or this
    dashboard's delegate acting for them) are returned, as jobs.py trusts
    its run rows. Both sets are org-homed and replicate from every member,
    so an unverified row (another member's, or forged) is never acted on,
    counted, or shown as this dashboard's record."""

    def __init__(self, orgs=None) -> None:
        self._orgs = orgs

    # ── reads ──────────────────────────────────────────────────────────

    def orgs(self) -> list[str]:
        if self._orgs is not None:
            return list(self._orgs() if callable(self._orgs) else self._orgs)
        from tools.graph.cross_org import list_org_slugs
        return [o for o in list_org_slugs() if o not in ("personal", MACHINE)]

    def _members(self, set_id: str, org: str, **kw) -> dict[str, dict]:
        from tools.graph import settings_ops
        try:
            members = settings_ops.read_set(set_id, org=org, peers=[], **kw)
        except Exception:
            logger.warning("scheduler: reading %s in %s failed", set_id, org, exc_info=True)
            return {}
        return {m.key: dict(m.payload or {}) for m in members}

    def _verified(self, set_id: str, org: str, clause: str = "1=1",
                  params: tuple = ()) -> dict[str, dict]:
        """``{key: payload}`` of the live rows matching *clause* that
        verify to this dashboard's operator; nothing when the store cannot
        verify (no organization ledger)."""
        from tools.dashboard import jobs
        try:
            genesis, rows = jobs._read_rows(
                org, set_id, "supersedes IS NULL AND excludes IS NULL AND " + clause, params)
        except Exception:
            logger.warning("scheduler: %s rows of %s unverifiable; none used", set_id, org,
                           exc_info=True)
            return {}
        operator = jobs.operator_persona(genesis)
        out: dict[str, dict] = {}
        for row, persona, _by_persona in rows:      # oldest first: newest wins
            if operator is not None and persona == operator:
                out[row["key"]] = jobs._payload(row)
        if set_id == RUN_SET_ID:
            out = {k: v for k, v in out.items() if not run_expired(k)}
        return out

    def tasks(self, org: str) -> dict[str, dict]:
        return self._members(TASK_SET_ID, org)

    def task(self, org: str, task: str) -> dict | None:
        return self._members(TASK_SET_ID, org, key_equals=task).get(task)

    def enables(self, org: str) -> dict[str, dict]:
        return self._verified(ENABLE_SET_ID, org)

    def enable(self, org: str, task: str) -> dict | None:
        return self._verified(ENABLE_SET_ID, org, '"key"=?', (task,)).get(task)

    def fire_state(self, org: str, task: str) -> dict:
        # Machine-homed: written only by this machine, never replicated.
        key = f"{org}:{task}"
        return self._members(FIRE_STATE_SET_ID, MACHINE, key_equals=key).get(key) or {}

    def runs(self, org: str, task: str) -> dict[str, dict]:
        prefix = task.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        return self._verified(RUN_SET_ID, org, "\"key\" LIKE ? ESCAPE '\\'",
                              (prefix + ":%",))

    def running(self, org: str) -> dict[str, dict]:
        return self._verified(RUN_SET_ID, org, "json_extract(payload, '$.status')='running'")

    def all_runs(self, org: str) -> dict[str, dict]:
        return self._verified(RUN_SET_ID, org)

    # ── writes ─────────────────────────────────────────────────────────

    def put_task(self, org: str, task: str, payload: dict) -> None:
        from tools.graph import settings_ops
        settings_ops.upsert_by_key(TASK_SET_ID, SCHEMA_REVISION, task, payload, org=org)

    def remove_task(self, org: str, task: str) -> bool:
        return _remove_exact(TASK_SET_ID, task, org)

    def prepare_enable(self, org: str, task: str, payload: dict):
        """The enable row, validated, and the record the operator's persona
        must sign (``.record``): ``scheduler.enable`` is persona-signed, so
        the dashboard cannot write it alone."""
        from tools.graph import settings_ops
        return settings_ops.prepare_persona_write(ENABLE_SET_ID, SCHEMA_REVISION, task,
                                                  payload, org=org)

    def commit_enable(self, pending, signature: str) -> None:
        from tools.graph import settings_ops
        try:
            settings_ops.commit_persona_write(pending, signature)
        except settings_ops.SettingsSignerRefused as refused:
            raise EnableRefused(refused.reason) from None

    def put_fire_state(self, org: str, task: str, payload: dict) -> None:
        from tools.graph import settings_ops
        settings_ops.upsert_by_key(FIRE_STATE_SET_ID, SCHEMA_REVISION, f"{org}:{task}",
                                   payload, org=MACHINE)

    def put_run(self, org: str, key: str, payload: dict) -> None:
        from tools.graph import settings_ops
        settings_ops.upsert_by_key(RUN_SET_ID, SCHEMA_REVISION, key, payload, org=org)


RUN_TTL_S = 7 * 86400


def run_expired(key: str, now: datetime | None = None) -> bool:
    """A run row past its seven days. ``read_set`` does not filter
    ``expires_at``, and the cache sweep may not have run yet."""
    stamp = str(key).rpartition(":")[2]
    try:
        started = datetime.strptime(stamp, "%Y%m%dT%H%M%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return False
    now = now or datetime.now(timezone.utc)
    return (now - started).total_seconds() > RUN_TTL_S


def _remove_exact(set_id: str, key: str, org: str) -> bool:
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(set_id, key, org=org, peers=[])
    if not row:
        return False
    settings_ops.remove_setting(row["id"], org=org)
    return True


#: What the in-memory store accepts as the operator's persona signature
#: over an enable record (tests and the simulator sign with this).
def memory_signature(record: dict) -> str:
    from tools.dashboard.plugins.scheduler import model
    return "persona-sig:" + model.canonical_sha(record)


class MemoryStore:
    """The same interface over dicts, validating every write. Rows written
    through ``put_foreign_*`` stand for rows another member signed: the
    verified reads leave them out, as SettingsStore's do."""

    def __init__(self, orgs=("autonomy",)) -> None:
        self._orgs = list(orgs)
        self.rows: dict[tuple[str, str], dict[str, dict]] = {}
        self.foreign: set[tuple[str, str, str]] = set()

    def _bucket(self, set_id: str, org: str) -> dict[str, dict]:
        return self.rows.setdefault((set_id, org), {})

    def _put(self, set_id: str, org: str, key: str, payload: dict) -> None:
        from tools.graph import schemas
        schemas.validate_payload(set_id, SCHEMA_REVISION, payload)
        schema = schemas.get_schema(set_id, SCHEMA_REVISION)
        if hasattr(schema, "validate_member_key"):
            schema.validate_member_key(key)
        self.foreign.discard((set_id, org, key))
        self._bucket(set_id, org)[key] = _copy(payload)

    def _verified(self, set_id: str, org: str) -> dict[str, dict]:
        return {k: _copy(v) for k, v in self._bucket(set_id, org).items()
                if (set_id, org, k) not in self.foreign}

    def orgs(self) -> list[str]:
        return list(self._orgs)

    def tasks(self, org):
        return _copy(self._bucket(TASK_SET_ID, org))

    def task(self, org, task):
        return _copy(self._bucket(TASK_SET_ID, org).get(task))

    def enables(self, org):
        return self._verified(ENABLE_SET_ID, org)

    def enable(self, org, task):
        return self.enables(org).get(task)

    def fire_state(self, org, task):
        return _copy(self._bucket(FIRE_STATE_SET_ID, MACHINE).get(f"{org}:{task}") or {})

    def runs(self, org, task):
        return {k: v for k, v in self._verified(RUN_SET_ID, org).items()
                if k.startswith(f"{task}:")}

    def running(self, org):
        return {k: v for k, v in self._verified(RUN_SET_ID, org).items()
                if v.get("status") == "running"}

    def all_runs(self, org):
        return self._verified(RUN_SET_ID, org)

    def put_task(self, org, task, payload):
        self._put(TASK_SET_ID, org, task, payload)

    def remove_task(self, org, task):
        return self._bucket(TASK_SET_ID, org).pop(task, None) is not None

    def prepare_enable(self, org, task, payload):
        from types import SimpleNamespace
        from tools.graph import schemas
        schemas.validate_payload(ENABLE_SET_ID, SCHEMA_REVISION, payload)
        record = {"org": org, "set_id": ENABLE_SET_ID, "key": task, "payload": _copy(payload)}
        return SimpleNamespace(org=org, key=task, record=record)

    def commit_enable(self, pending, signature):
        if signature != memory_signature(pending.record):
            raise EnableRefused("signature_invalid")
        self._put(ENABLE_SET_ID, pending.org, pending.key, pending.record["payload"])

    def put_enable(self, org, task, payload):
        """An enable row already signed by this operator (test setup)."""
        self._put(ENABLE_SET_ID, org, task, payload)

    def put_fire_state(self, org, task, payload):
        self._put(FIRE_STATE_SET_ID, MACHINE, f"{org}:{task}", payload)

    def put_run(self, org, key, payload):
        self._put(RUN_SET_ID, org, key, payload)

    def put_foreign(self, set_id, org, key, payload):
        """A row another member signed: stored, replicated, never trusted."""
        self._put(set_id, org, key, payload)
        self.foreign.add((set_id, org, key))


def _copy(value):
    import copy
    return copy.deepcopy(value)
