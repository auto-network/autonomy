"""Jobs: ``graph job run`` (auto-9grfd, E6.1; graph://5c028ad6-074 §6.1-6.2).

A job is a workspace's deterministic command, not an agent: the dashboard
reads its definition (``autonomy.job.definition``), refuses it unless the row
verifies as signed by a member's persona, writes a run row
(``autonomy.job.run``), and launches a container through the session launch
path with the definition's argv in place of the harness: the workspace's
mounts, its environment and an organization token minted for the run's
holder. When the container ends the run row records its exit code.

There is no scheduler: a cron line on Home runs ``graph job run
<workspace>:<name> --org <org>`` with the host terminal's credentials; each
job's script documents its own line in its header (the git mirror's, E6.3).

The definition's base row is what runs: its signature covers exactly that
row, so an override (a patch, signed by whoever wrote it) is not applied.
A definition is changed by writing its base again (``graph set add``),
which the operator signs.
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
from datetime import datetime, timezone
from typing import Callable

from tools.graph.schemas.job import (
    JOB_DEFINITION_REVISION,
    JOB_DEFINITION_SET_ID,
    JOB_RUN_REVISION,
    JOB_RUN_SET_ID,
    holder_for,
)

logger = logging.getLogger(__name__)


class JobRefused(Exception):
    """A job that may not run; the message says why."""


def signed_definition(key: str, org: str) -> dict:
    """The payload of job definition *key* in *org*'s store, only when its
    row verifies (its envelope against its signing key, its signer against
    the organization's fold) and that key is a member's own persona key, not
    a delegate acting for one. Raises :class:`JobRefused` otherwise."""
    from tools.graph import schemas, settings_ops
    from tools.network.fleet_sync.materialize import store_genesis_id
    from tools.network.settingskit.authority import judge_row, persona_signed, store_fold
    from tools.network.settingskit.envelope import record_from_row, verify_record

    db = settings_ops._open_read(org, JOB_DEFINITION_SET_ID)
    try:
        conn = db.conn
        before, conn.row_factory = conn.row_factory, sqlite3.Row
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM settings WHERE set_id=? AND key=? AND deprecated=0 "
                "AND supersedes IS NULL AND excludes IS NULL",
                (JOB_DEFINITION_SET_ID, key)).fetchall()]
        finally:
            conn.row_factory = before
        if not rows:
            raise JobRefused(f"no job definition {key!r} in {org}")
        if len(rows) != 1:
            raise JobRefused(f"job definition {key!r} has {len(rows)} live rows in {org}")
        row = rows[0]
        if not row.get("signature"):
            raise JobRefused(f"job definition {key!r} is not signed")
        genesis = store_genesis_id(conn)
        if genesis is None:
            raise JobRefused(f"{org}'s store holds no organization ledger")
        try:
            verify_record(record_from_row(row, genesis), str(row["signature"]))
        except Exception:
            raise JobRefused(f"job definition {key!r}: its signature does not verify") from None
        fold = store_fold(conn)
        if fold is None:
            raise JobRefused(f"{org}'s store holds no organization ledger")
        verdict = judge_row(fold, row)
        if not verdict.ok:
            raise JobRefused(f"job definition {key!r}: {verdict.reason}")
        if not persona_signed(fold, str(row["signing_key"])):
            raise JobRefused(f"job definition {key!r} is not signed by a member's persona")
    finally:
        db.close()
    payload = json.loads(row["payload"]) if isinstance(row["payload"], str) else row["payload"]
    schemas.validate_payload(JOB_DEFINITION_SET_ID, JOB_DEFINITION_REVISION, payload)
    return payload


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


_RUN_LOCK = threading.Lock()


def _stored_run(org: str, run_key: str) -> dict | None:
    from tools.graph import settings_ops
    row = settings_ops.read_set_key(JOB_RUN_SET_ID, run_key, org=org, peers=[])
    return dict(row["payload"]) if row else None


def _write_run(org: str, run_key: str, payload: dict) -> None:
    from tools.graph import settings_ops
    settings_ops.upsert_by_key(JOB_RUN_SET_ID, JOB_RUN_REVISION, run_key, payload, org=org)


def _update_run(org: str, run_key: str, **fields) -> dict:
    """Set *fields* on run *run_key*, keeping what is stored (its notes)."""
    with _RUN_LOCK:
        payload = {**(_stored_run(org, run_key) or {}), **fields}
        _write_run(org, run_key, payload)
        return payload


def run_for_holder(holder: str, org: str) -> tuple[str, dict] | None:
    """``(run key, payload)`` of the run whose holder is *holder* in *org*, or
    None: a holder is looked up through ``payload.holder``, never parsed."""
    from tools.graph import settings_ops
    for member in settings_ops.read_set(JOB_RUN_SET_ID, org=org, peers=[],
                                        where_payload={"holder": holder}):
        return member.key, dict(member.payload)
    return None


def append_note(holder: str, note: str, org: str) -> bool:
    """Append *note* to the notes of the run whose holder is *holder* (the
    job's timings, a pre-approved commit); False when there is no such run."""
    found = run_for_holder(holder, org)
    if found is None:
        return False
    run_key, _payload = found
    with _RUN_LOCK:
        payload = _stored_run(org, run_key) or {}
        payload["notes"] = [*(payload.get("notes") or []), str(note)]
        _write_run(org, run_key, payload)
    return True


def start_run(key: str, org: str, *, launch: Callable[[dict, str, str], str | None],
              wait: Callable[[str], int], now: Callable[[], datetime] | None = None,
              background: bool = True) -> dict:
    """Run job *key* of *org*: ``{run, holder}``. The definition must be
    persona-signed (:func:`signed_definition`). The run row is written
    ``running``; then, in the background, ``launch(definition, holder,
    org)`` starts the container (its id, or None when the launch is
    refused) and ``wait(holder)`` returns its exit code, and the row is
    marked ``succeeded`` (0) or ``failed``."""
    definition = signed_definition(key, org)
    clock = now or (lambda: datetime.now(timezone.utc))
    started_at = _stamp(clock())
    workspace, _sep, name = key.partition(":")
    holder = holder_for(workspace, name, started_at)
    run_key = f"{key}:{started_at}"
    row = {"definition": key, "holder": holder, "state": "running", "notes": []}
    from tools.graph import settings_ops
    try:
        # A second start in the same second would share the run key and the
        # holder, and overwrite a run that is still going: refused, nothing
        # written.
        settings_ops.upsert_by_key(JOB_RUN_SET_ID, JOB_RUN_REVISION, run_key, row, org=org,
                                   if_absent=True)
    except settings_ops.SettingExists:
        raise JobRefused(f"run {run_key} already exists; start it again in a second") from None

    def finish(exit_code: int, note: str | None = None) -> None:
        with _RUN_LOCK:
            ended = {**(_stored_run(org, run_key) or row),
                     "state": "succeeded" if exit_code == 0 else "failed",
                     "exit_code": int(exit_code), "ended_at": _stamp(clock())}
            if note:
                ended["notes"] = [*(ended.get("notes") or []), note]
            _write_run(org, run_key, ended)
        logger.info("job %s: run %s ended %s (exit %s)", key, holder, ended["state"], exit_code)

    def run() -> None:
        try:
            container = launch(definition, holder, org)
        except Exception as exc:
            logger.exception("job %s: the launch of %s failed", key, holder)
            finish(-1, f"launch failed: {type(exc).__name__}: {exc}")
            return
        if not container:
            finish(-1, "launch refused")
            return
        _update_run(org, run_key, container=container)
        try:
            code = wait(holder)
        except Exception as exc:
            finish(-1, f"waiting for the container failed: {type(exc).__name__}: {exc}")
            return
        finish(code)

    if background:
        threading.Thread(target=run, name=f"job-{holder}", daemon=True).start()
    else:
        run()
    return {"run": run_key, "holder": holder}


def docker_wait(holder: str) -> int:
    """The exit code of container *holder*, once it ends (``docker wait``)."""
    import subprocess

    done = subprocess.run(["docker", "wait", holder], capture_output=True, text=True, check=True)
    return int(done.stdout.strip().splitlines()[-1])
