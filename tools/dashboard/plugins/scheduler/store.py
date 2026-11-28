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


def _write_guard(set_id: str):
    from tools.graph import settings_ops
    return settings_ops.route_owned_write(set_id)


class SettingsStore:
    """The live store: one dashboard's org databases and machine store."""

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
        out = {m.key: dict(m.payload or {}) for m in members}
        if set_id == RUN_SET_ID:
            out = {k: v for k, v in out.items() if not run_expired(k)}
        return out

    def tasks(self, org: str) -> dict[str, dict]:
        return self._members(TASK_SET_ID, org)

    def task(self, org: str, task: str) -> dict | None:
        return self._members(TASK_SET_ID, org, key_equals=task).get(task)

    def enables(self, org: str) -> dict[str, dict]:
        return self._members(ENABLE_SET_ID, org)

    def enable(self, org: str, task: str) -> dict | None:
        return self._members(ENABLE_SET_ID, org, key_equals=task).get(task)

    def trusted_enables(self, org: str) -> dict[str, dict]:
        """The enable rows whose signature verifies to THIS dashboard's
        operator (as jobs.py trusts its run rows): the only ones the engine
        may act on. A row another member wrote is never run here."""
        from tools.dashboard import jobs
        try:
            genesis, rows = jobs._read_rows(
                org, ENABLE_SET_ID, "supersedes IS NULL AND excludes IS NULL", ())
        except Exception:
            logger.warning("scheduler: enable rows of %s unverifiable; none run",
                           org, exc_info=True)
            return {}
        operator = jobs.operator_persona(genesis)
        out: dict[str, dict] = {}
        for row, persona, _by_persona in rows:      # oldest first: newest wins
            if operator is not None and persona == operator:
                out[row["key"]] = jobs._payload(row)
        return out

    def fire_state(self, org: str, task: str) -> dict:
        key = f"{org}:{task}"
        return self._members(FIRE_STATE_SET_ID, MACHINE, key_equals=key).get(key) or {}

    def runs(self, org: str, task: str) -> dict[str, dict]:
        return self._members(RUN_SET_ID, org, key_prefix=f"{task}:")

    def running(self, org: str) -> dict[str, dict]:
        return self._members(RUN_SET_ID, org, where_payload={"status": "running"})

    # ── writes ─────────────────────────────────────────────────────────

    def put_task(self, org: str, task: str, payload: dict) -> None:
        from tools.graph import settings_ops
        settings_ops.upsert_by_key(TASK_SET_ID, SCHEMA_REVISION, task, payload, org=org)

    def remove_task(self, org: str, task: str) -> bool:
        return _remove_exact(TASK_SET_ID, task, org)

    def put_enable(self, org: str, task: str, payload: dict) -> None:
        from tools.graph import settings_ops
        with _write_guard(ENABLE_SET_ID):
            settings_ops.upsert_by_key(ENABLE_SET_ID, SCHEMA_REVISION, task, payload, org=org)

    def put_fire_state(self, org: str, task: str, payload: dict) -> None:
        from tools.graph import settings_ops
        with _write_guard(FIRE_STATE_SET_ID):
            settings_ops.upsert_by_key(FIRE_STATE_SET_ID, SCHEMA_REVISION, f"{org}:{task}",
                                       payload, org=MACHINE)

    def put_run(self, org: str, key: str, payload: dict) -> None:
        from tools.graph import settings_ops
        with _write_guard(RUN_SET_ID):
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


class MemoryStore:
    """The same interface over dicts, validating every write."""

    def __init__(self, orgs=("autonomy",)) -> None:
        self._orgs = list(orgs)
        self.rows: dict[tuple[str, str], dict[str, dict]] = {}

    def _bucket(self, set_id: str, org: str) -> dict[str, dict]:
        return self.rows.setdefault((set_id, org), {})

    def _put(self, set_id: str, org: str, key: str, payload: dict) -> None:
        from tools.graph import schemas
        schemas.validate_payload(set_id, SCHEMA_REVISION, payload)
        schema = schemas.get_schema(set_id, SCHEMA_REVISION)
        if hasattr(schema, "validate_member_key"):
            schema.validate_member_key(key)
        self._bucket(set_id, org)[key] = _copy(payload)

    def orgs(self) -> list[str]:
        return list(self._orgs)

    def tasks(self, org):
        return _copy(self._bucket(TASK_SET_ID, org))

    def task(self, org, task):
        return _copy(self._bucket(TASK_SET_ID, org).get(task))

    def enables(self, org):
        return _copy(self._bucket(ENABLE_SET_ID, org))

    def enable(self, org, task):
        return _copy(self._bucket(ENABLE_SET_ID, org).get(task))

    #: Keys of enable rows "another member" wrote (tests): not trusted.
    foreign: set = set()

    def trusted_enables(self, org):
        return {k: v for k, v in self.enables(org).items() if (org, k) not in self.foreign}

    def put_foreign_enable(self, org, task, payload):
        self.foreign = set(self.foreign) | {(org, task)}
        self._put(ENABLE_SET_ID, org, task, payload)

    def fire_state(self, org, task):
        return _copy(self._bucket(FIRE_STATE_SET_ID, MACHINE).get(f"{org}:{task}") or {})

    def runs(self, org, task):
        return {k: _copy(v) for k, v in self._bucket(RUN_SET_ID, org).items()
                if k.startswith(f"{task}:")}

    def running(self, org):
        return {k: _copy(v) for k, v in self._bucket(RUN_SET_ID, org).items()
                if v.get("status") == "running"}

    def put_task(self, org, task, payload):
        self._put(TASK_SET_ID, org, task, payload)

    def remove_task(self, org, task):
        return self._bucket(TASK_SET_ID, org).pop(task, None) is not None

    def put_enable(self, org, task, payload):
        self._put(ENABLE_SET_ID, org, task, payload)

    def put_fire_state(self, org, task, payload):
        self._put(FIRE_STATE_SET_ID, MACHINE, f"{org}:{task}", payload)

    def put_run(self, org, key, payload):
        self._put(RUN_SET_ID, org, key, payload)


def _copy(value):
    import copy
    return copy.deepcopy(value)
