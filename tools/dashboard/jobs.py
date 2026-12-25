"""Jobs: ``graph job run`` (auto-9grfd, E6.1; graph://5c028ad6-074 §6.1-6.2).

A job is a workspace's deterministic command, not an agent: the dashboard
reads its definition (``autonomy.job.definition``), refuses it unless the row
verifies as signed by the persona of THIS dashboard's operator in that
organization (``org_ops.persona_pub_for_org``: the persona this node holds
the seed for; any other member's signature, persona or delegate, is
refused), writes a run row (``autonomy.job.run``), and launches a container
through the session launch path with the definition's argv in place of the
harness: the workspace's mounts, its environment and an organization token
minted for the run's holder, expiring after :data:`JOB_MAX_RUN_S`. When the
container ends, or that bound passes, the container is removed, the token
revoked, the run's worktrees, session branch and run directory deleted,
and the run row records how it ended. The run row is the record and stays.

A run row counts only when its signature verifies and its signer resolves
to this dashboard's operator (its delegate writes them): a row another
member writes under the same set is never read as one of this dashboard's
runs (:func:`run_for_holder`).

One run of a definition at a time: a start while one is running is refused.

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

#: A job's maximum run time: its token expires then, and a container still
#: running is removed and the run marked failed. A git-mirror refresh (the
#: first job) takes minutes; a seed about 5 minutes (R1).
JOB_MAX_RUN_S = 24 * 3600


class JobRefused(Exception):
    """A job that may not run; the message says why."""


def operator_persona(genesis: str) -> str | None:
    """This dashboard's operator's persona in the organization *genesis*."""
    from tools.graph import org_ops
    return org_ops.persona_pub_for_org(genesis)


def _read_rows(org: str, set_id: str, clause: str, params: tuple) -> tuple[str, list]:
    """``(genesis, [(row, persona, persona_signed)])``: every live
    (undeprecated) row of *set_id* in *org*'s store matching *clause*, oldest
    first, read once. *persona* is the member its signer resolves to when its
    envelope verifies against its signing key and the organization's fold
    accepts the signer, else None; *persona_signed* whether that key is the
    member's own persona key. Raises :class:`JobRefused` when the store holds
    no ledger."""
    from tools.graph import settings_ops
    from tools.network.fleet_sync.materialize import store_genesis_id
    from tools.network.settingskit.authority import judge_row, persona_signed, store_fold
    from tools.network.settingskit.envelope import record_from_row, verify_record

    db = settings_ops._open_read(org, set_id)
    try:
        conn = db.conn
        before, conn.row_factory = conn.row_factory, sqlite3.Row
        try:
            rows = [dict(r) for r in conn.execute(
                "SELECT * FROM settings WHERE set_id=? AND deprecated=0 AND " + clause
                + " ORDER BY created_at ASC, rowid ASC", (set_id, *params)).fetchall()]
        finally:
            conn.row_factory = before
        genesis = store_genesis_id(conn)
        fold = store_fold(conn)
        if genesis is None or fold is None:
            raise JobRefused(f"{org}'s store holds no organization ledger")
        out = []
        for row in rows:
            persona, by_persona = None, False
            if row.get("signature"):
                try:
                    verify_record(record_from_row(row, genesis), str(row["signature"]))
                    verdict = judge_row(fold, row)
                except Exception:
                    verdict = None
                if verdict is not None and verdict.ok:
                    persona = verdict.persona
                    by_persona = persona_signed(fold, str(row["signing_key"]))
            out.append((row, persona, by_persona))
        return genesis, out
    finally:
        db.close()


def _payload(row: dict) -> dict:
    return json.loads(row["payload"]) if isinstance(row["payload"], str) else dict(row["payload"])


def _operator_signed(set_id: str, key: str, org: str, what: str) -> dict:
    """*key* of *set_id* in *org* as the canonical Settings resolver resolves
    it (settings_ops.chain_setting: its base, the overrides it applied, and
    the merged result), only when every one of the rows it used verifies and
    is signed by this dashboard's operator's own persona key (not a
    delegate, not another member). Raises :class:`JobRefused` otherwise."""
    from tools.graph import settings_ops

    chain = settings_ops.chain_setting(set_id, key, org=org, peers=[])
    if not chain or not chain.get("layers"):
        raise JobRefused(f"no {what} {key!r} in {org}")
    ids = [layer["id"] for layer in chain["layers"]]
    genesis, rows = _read_rows(org, set_id, "id IN (" + ",".join("?" * len(ids)) + ")",
                               tuple(ids))
    verified = {row["id"]: (persona, by_persona) for row, persona, by_persona in rows}
    operator = operator_persona(genesis)
    if operator is None:
        raise JobRefused(f"this dashboard holds no persona in {org}")
    for row_id in ids:
        persona, by_persona = verified.get(row_id, (None, False))
        if not by_persona:
            raise JobRefused(f"{what} {key!r} is not signed by a member's persona")
        if persona != operator:
            raise JobRefused(f"{what} {key!r} is not signed by this dashboard's operator")
    return chain["final"]


def signed_definition(key: str, org: str) -> dict:
    """Job definition *key* in *org*, resolved by the canonical resolver,
    every row it used signed by this dashboard's operator
    (:func:`_operator_signed`)."""
    from tools.graph import schemas

    payload = _operator_signed(JOB_DEFINITION_SET_ID, key, org, "job definition")
    schemas.validate_payload(JOB_DEFINITION_SET_ID, JOB_DEFINITION_REVISION, payload)
    return payload


# ── run rows ────────────────────────────────────────────────────────────────

_RUN_LOCK = threading.Lock()


def _own_runs(org: str, clause: str, params: tuple) -> list[tuple[str, dict]]:
    """``[(run key, payload)]``: run rows this dashboard wrote (signed for
    its operator's persona), matching *clause*."""
    genesis, rows = _read_rows(org, JOB_RUN_SET_ID,
                               "supersedes IS NULL AND excludes IS NULL AND " + clause, params)
    operator = operator_persona(genesis)
    return [(row["key"], _payload(row)) for row, persona, _p in rows
            if operator is not None and persona == operator]


def _stored_run(org: str, run_key: str) -> dict | None:
    found = _own_runs(org, '"key"=?', (run_key,))
    return found[0][1] if found else None


def _write_run(org: str, run_key: str, payload: dict) -> None:
    from tools.graph import settings_ops
    settings_ops.upsert_by_key(JOB_RUN_SET_ID, JOB_RUN_REVISION, run_key, payload, org=org)


#: How long a run's thread waits between tries while its row can't be signed
#: (settings_ops.SettingsUnsigned: the vault is locked, or its key could not
#: be read just now), so that a finished run doesn't stay "running". The last
#: one repeats: a vault may stay locked for a night.
SAVE_AGAIN_S = (1, 5, 30, 120, 300)


def _until_saved(save: Callable[[], object]) -> None:
    import itertools
    import time
    from tools.graph import settings_ops

    said = False
    for pause in itertools.chain(SAVE_AGAIN_S, itertools.repeat(SAVE_AGAIN_S[-1])):
        try:
            save()
            return
        except settings_ops.SettingsUnsigned as exc:
            if not said:
                logger.warning("a job's run is not saved yet, it is tried until it is: %s", exc)
            said = True
            time.sleep(pause)


def _update_run(org: str, run_key: str, **fields) -> dict:
    """Set *fields* on run *run_key*, keeping what is stored (its notes)."""
    with _RUN_LOCK:
        payload = {**(_stored_run(org, run_key) or {}), **fields}
        _write_run(org, run_key, payload)
        return payload


def run_for_holder(holder: str, org: str) -> tuple[str, dict] | None:
    """``(run key, payload)`` of this dashboard's run whose holder is
    *holder* in *org*, or None: looked up through ``payload.holder``, never
    parsed, and only among rows this dashboard wrote."""
    found = _own_runs(org, "json_extract(payload, '$.holder')=?", (holder,))
    return found[0] if found else None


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


def _stamp(now: datetime) -> str:
    return now.astimezone(timezone.utc).strftime("%Y%m%dT%H%M%SZ")


_START_LOCK = threading.Lock()


def start_run(key: str, org: str, *, launch: Callable[[dict, str, str], str | None],
              wait: Callable[[str], int], cleanup: Callable[[str], list],
              alive: Callable[[str], bool]) -> dict:
    """Run job *key* of *org*: ``{run, holder}``. The definition must be
    signed by this dashboard's operator (:func:`signed_definition`), and no
    run of it may be running (security review: one run per definition; a
    row marked running counts while its container is being started or
    ``alive(holder)``; one whose container is gone is marked failed). The
    run row is written ``running``; then, in the background, ``launch(
    definition, holder, org)`` starts the container and ``wait(holder)``
    returns its exit code; at the end ``cleanup(holder)`` removes what the
    run made (security review: the container, its token, worktrees, run
    directory; what it could not remove becomes notes) and the row is
    marked ``succeeded`` (exit 0) or ``failed``. A run that ends with no
    exit code (no container started, or none obtained) is ``failed`` with
    no exit_code."""
    from tools.graph import settings_ops

    definition = signed_definition(key, org)
    with _START_LOCK:
        for run_key_, run in _own_runs(org, "json_extract(payload, '$.definition')=? AND "
                                            "json_extract(payload, '$.state')='running'", (key,)):
            if not run.get("container") or alive(run["holder"]):
                raise JobRefused(f"job {key!r} is already running ({run['holder']})")
            # Its container is gone: what that run made is removed as at
            # any run's end, and the row marked failed.
            left = [str(x) for x in (cleanup(run["holder"]) or [])]
            _update_run(org, run_key_, state="failed", ended_at=_stamp(_now()),
                        notes=[*(run.get("notes") or []), *left])
        started_at = _stamp(_now())
        workspace, _sep, name = key.partition(":")
        holder = holder_for(workspace, name, started_at)
        run_key = f"{key}:{started_at}"
        row = {"definition": key, "holder": holder, "state": "running", "notes": []}
        _write_run(org, run_key, row)

    unsaved: dict = {}      # what could not be noted while the run went on

    def finish(exit_code: int | None) -> None:
        left = [str(x) for x in (cleanup(holder) or [])]
        state, ended_at = "succeeded" if exit_code == 0 else "failed", _stamp(_now())

        def save() -> None:
            with _RUN_LOCK:
                ended = {**(_stored_run(org, run_key) or row), **unsaved, "state": state, "ended_at": ended_at}
                if exit_code is not None:
                    ended["exit_code"] = int(exit_code)
                ended["notes"] = [*(ended.get("notes") or []), *left]
                _write_run(org, run_key, ended)
        _until_saved(save)
        logger.info("job %s: run %s ended %s (exit %s)", key, holder, state, exit_code)

    def run() -> None:
        from tools.graph import settings_ops

        code = None
        try:
            container = launch(definition, holder, org)
            if container:
                try:
                    _update_run(org, run_key, container=container)
                except settings_ops.SettingsUnsigned as exc:
                    # The run goes on; its end is saved with everything it is.
                    logger.warning("job %s: run %s: its container was not noted: %s", key, holder, exc)
                    unsaved["container"] = container
                code = wait(holder)
        except Exception:
            logger.exception("job %s: run %s", key, holder)
        finally:
            finish(code)

    threading.Thread(target=run, name=f"job-{holder}", daemon=True).start()
    return {"run": run_key, "holder": holder}


def _now() -> datetime:
    return datetime.now(timezone.utc)



def docker_wait(holder: str) -> int:
    """The exit code of container *holder* once it ends (``docker wait``),
    within :data:`JOB_MAX_RUN_S` (subprocess.TimeoutExpired past it)."""
    import subprocess

    done = subprocess.run(["docker", "wait", holder], capture_output=True, text=True,
                          check=True, timeout=JOB_MAX_RUN_S)
    return int(done.stdout.strip().splitlines()[-1])


def docker_alive(holder: str) -> bool:
    """Whether container *holder* is running."""
    import subprocess

    done = subprocess.run(["docker", "inspect", "-f", "{{.State.Running}}", holder],
                          capture_output=True, text=True)
    return done.returncode == 0 and done.stdout.strip() == "true"
