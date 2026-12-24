"""SQLite storage for dispatch run metadata.

Stores structured metadata for every agent dispatch in data/dispatch.db.
The dispatcher writes a RUNNING row at launch via insert_launch_run(),
then updates it on completion via insert_run() (upsert).
"""

from __future__ import annotations

import json
import os
import sqlite3
import subprocess
from datetime import datetime, timezone
from pathlib import Path

from tools.data_paths import DATA_ROOT, read_session_file, resolve_store
from tools.network import sqlite_defaults

REPO_ROOT = Path(__file__).resolve().parent.parent
DB_PATH = Path(os.environ.get("DISPATCH_DB", str(DATA_ROOT / "dispatch.db")))

CREATE_TABLE = """\
CREATE TABLE IF NOT EXISTS dispatch_runs (
  id TEXT PRIMARY KEY,
  bead_id TEXT,
  started_at DATETIME,
  completed_at DATETIME,
  duration_secs INTEGER,
  status TEXT,
  reason TEXT,
  failure_category TEXT,
  commit_hash TEXT,
  commit_message TEXT,
  branch TEXT,
  branch_base TEXT,
  image TEXT,
  container_name TEXT,
  exit_code INTEGER,
  lines_added INTEGER,
  lines_removed INTEGER,
  files_changed INTEGER,
  score_tooling INTEGER,
  score_clarity INTEGER,
  score_confidence INTEGER,
  time_research_pct INTEGER,
  time_coding_pct INTEGER,
  time_debugging_pct INTEGER,
  time_tooling_pct INTEGER,
  discovered_beads_count INTEGER,
  has_experience_report BOOLEAN,
  output_dir TEXT,
  last_snippet TEXT,
  token_count INTEGER,
  tool_count INTEGER,
  turn_count INTEGER,
  cpu_pct REAL,
  cpu_usec INTEGER,
  mem_mb INTEGER,
  last_activity DATETIME,
  jsonl_offset INTEGER DEFAULT 0,
  librarian_type TEXT,
  failure_class TEXT,
  kind TEXT,
  agentic_source_id TEXT,
  journal_source_id TEXT,
  journal_compact TEXT,
  org TEXT
)
"""

# Migrations for columns added after initial schema deployment.
# Each entry is (column_name, ALTER TABLE statement).
# init_db() runs these and ignores "duplicate column name" errors.
# ``kind`` distinguishes lifecycle category (bead | librarian | agentic);
# legacy NULLs read back as 'bead' (see DAO COALESCE).
# ``agentic_source_id`` links the row to the graph ``sources`` row of
# ``type='agentic'`` that owns the action's identity (title, target,
# member_key). Bead/librarian rows leave it NULL — readers that JOIN to
# ``beads`` keep doing so via ``bead_id``; ``agentic_source_id`` is the
# typed pointer for ``kind='agentic'`` rows only.
_MIGRATIONS = [
    "ALTER TABLE dispatch_runs ADD COLUMN last_snippet TEXT",
    "ALTER TABLE dispatch_runs ADD COLUMN token_count INTEGER",
    "ALTER TABLE dispatch_runs ADD COLUMN cpu_pct REAL",
    "ALTER TABLE dispatch_runs ADD COLUMN cpu_usec INTEGER",
    "ALTER TABLE dispatch_runs ADD COLUMN mem_mb INTEGER",
    "ALTER TABLE dispatch_runs ADD COLUMN last_activity DATETIME",
    "ALTER TABLE dispatch_runs ADD COLUMN jsonl_offset INTEGER DEFAULT 0",
    "ALTER TABLE dispatch_runs ADD COLUMN tool_count INTEGER",
    "ALTER TABLE dispatch_runs ADD COLUMN turn_count INTEGER",
    "ALTER TABLE dispatch_runs ADD COLUMN librarian_type TEXT",
    "ALTER TABLE dispatch_runs ADD COLUMN failure_class TEXT",
    "ALTER TABLE dispatch_runs ADD COLUMN kind TEXT",
    "ALTER TABLE dispatch_runs ADD COLUMN agentic_source_id TEXT",
    # auto-wvdhs: optional journal entry written by the agent during wrap-up.
    # source_id points at the graph sources row created by `graph journal write`;
    # compact mirrors the entry's compact line so the UI can render it without
    # a follow-up fetch.
    "ALTER TABLE dispatch_runs ADD COLUMN journal_source_id TEXT",
    "ALTER TABLE dispatch_runs ADD COLUMN journal_compact TEXT",
    # auto-b4vpt: the organization the run worked for. A session sees only its
    # own organization's runs; a NULL is shown to the operator alone.
    "ALTER TABLE dispatch_runs ADD COLUMN org TEXT",
]

CREATE_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_dispatch_runs_completed ON dispatch_runs(completed_at DESC)
"""

CREATE_LIBRARIAN_JOBS = """\
CREATE TABLE IF NOT EXISTS librarian_jobs (
    id TEXT PRIMARY KEY,
    job_type TEXT NOT NULL,
    payload TEXT,
    status TEXT DEFAULT 'pending',
    priority INTEGER DEFAULT 1,
    created_at DATETIME DEFAULT (datetime('now')),
    started_at DATETIME,
    completed_at DATETIME,
    librarian_type TEXT,
    session_id TEXT,
    attempts INTEGER DEFAULT 0,
    max_attempts INTEGER DEFAULT 3
)
"""

CREATE_LIBRARIAN_JOBS_INDEX = """\
CREATE INDEX IF NOT EXISTS idx_librarian_jobs_status ON librarian_jobs(status, priority DESC, created_at ASC)
"""

#: What a QUEUED agentic run needs to be started, beside its row: a restart of
#: the dashboard takes it up again. Of its own table, so no reader of the runs
#: hands the prompt on.
CREATE_WAITING_LAUNCHES = """\
CREATE TABLE IF NOT EXISTS waiting_launches (
    run_id TEXT PRIMARY KEY,
    needs TEXT NOT NULL
)
"""

CREATE_DISPATCHER_STATE = """\
CREATE TABLE IF NOT EXISTS dispatcher_state (
    key TEXT PRIMARY KEY,
    value TEXT,
    updated_at DATETIME DEFAULT CURRENT_TIMESTAMP
)
"""


def _ensure_dispatcher_state(conn: sqlite3.Connection) -> None:
    """Create ``dispatcher_state`` lazily for older / uninitialised DBs."""
    conn.execute(CREATE_DISPATCHER_STATE)
    conn.commit()


def _get_conn(db_path: Path | str | None = None) -> sqlite3.Connection:
    path = Path(db_path) if db_path is not None else DB_PATH
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    sqlite_defaults.use_wal(conn)
    return conn


def init_db(db_path: Path | str | None = None) -> None:
    """Create the dispatch_runs table and indexes if they don't exist.

    Also runs column migrations for databases created before new columns
    were added. ALTER TABLE errors from duplicate columns are silently ignored.

    ``db_path`` overrides the module default (``DISPATCH_DB`` env /
    ``data/dispatch.db``) — used by first-run init (``tools/init``) to
    target an explicit deployment root.
    """
    conn = _get_conn(db_path)
    try:
        conn.execute(CREATE_TABLE)
        conn.execute(CREATE_INDEX)
        conn.execute(CREATE_LIBRARIAN_JOBS)
        conn.execute(CREATE_LIBRARIAN_JOBS_INDEX)
        conn.execute(CREATE_DISPATCHER_STATE)
        conn.execute(CREATE_WAITING_LAUNCHES)
        for stmt in _MIGRATIONS:
            try:
                conn.execute(stmt)
            except sqlite3.OperationalError:
                pass  # Column already exists
        conn.commit()
        _fill_missing_orgs(conn)
    finally:
        conn.close()


def org_of_run_dir(output_dir: str | None) -> str | None:
    """The organization a run's own files name: what the launcher wrote for
    its session, else the run record of a run that had no container."""
    if not output_dir:
        return None
    for name in ("sessions/.session_meta.json", "results.json"):
        try:
            org = json.loads(read_session_file(Path(output_dir) / name)).get("org")
        except (OSError, ValueError, AttributeError):
            continue
        if isinstance(org, str) and org.strip():
            return org.strip()
    return None


#: Counts up when the fill learns to read more; each version runs once.
_ORGS_FILLED = "runs_org_filled:2"


def _run_dir_here(run_id: str, output_dir: str | None) -> str | None:
    """Where a run's files are now. Runs recorded before the dashboard moved
    into a container name a folder of the host, which cannot be opened here;
    the same folder is under this node's agent-runs."""
    if output_dir and Path(output_dir).is_dir():
        return output_dir
    runs = resolve_store("agent_runs")
    for name in (Path(output_dir or "").name, run_id):
        if name and (runs / name).is_dir():
            return str(runs / name)
    return None


def _fill_missing_orgs(conn: sqlite3.Connection) -> None:
    """Once per database: give the runs recorded before the ``org`` column
    the organization their files name. A run whose files name none, or are
    gone, stays NULL."""
    if conn.execute("SELECT 1 FROM dispatcher_state WHERE key = ?", (_ORGS_FILLED,)).fetchone():
        return
    if "output_dir" not in {row[1] for row in conn.execute("PRAGMA table_info(dispatch_runs)")}:
        return                  # a table older than output_dir says nothing about its runs
    rows = conn.execute(
        "SELECT id, output_dir FROM dispatch_runs WHERE org IS NULL"
    ).fetchall()
    found = [(org, run_id) for run_id, output_dir in rows
             if (org := org_of_run_dir(_run_dir_here(run_id, output_dir)))]
    conn.executemany("UPDATE dispatch_runs SET org = ? WHERE id = ? AND org IS NULL", found)
    conn.execute("INSERT OR REPLACE INTO dispatcher_state (key, value) VALUES (?, ?)", (_ORGS_FILLED, str(len(found))))
    conn.commit()


def _git_diff_stats(branch_base: str, commit_hash: str) -> tuple[int | None, int | None, int | None]:
    """Compute lines_added, lines_removed, files_changed from git diff --stat.

    Returns (None, None, None) if either ref is missing or the command fails.
    """
    if not branch_base or not commit_hash:
        return None, None, None
    try:
        result = subprocess.run(
            ["git", "diff", "--numstat", f"{branch_base}..{commit_hash}"],
            capture_output=True, text=True, timeout=10,
            cwd=str(REPO_ROOT),
        )
        if result.returncode != 0:
            return None, None, None

        added = 0
        removed = 0
        files = 0
        for line in result.stdout.strip().splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                files += 1
                # Binary files show '-' for added/removed
                if parts[0] != "-":
                    added += int(parts[0])
                if parts[1] != "-":
                    removed += int(parts[1])
        return added, removed, files
    except (subprocess.TimeoutExpired, FileNotFoundError, ValueError):
        return None, None, None


def _git_commit_message(commit_hash: str) -> str | None:
    """Get the commit subject line."""
    if not commit_hash:
        return None
    try:
        result = subprocess.run(
            ["git", "log", "--format=%s", "-1", commit_hash],
            capture_output=True, text=True, timeout=5,
            cwd=str(REPO_ROOT),
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    except (subprocess.TimeoutExpired, FileNotFoundError):
        pass
    return None


def is_bead_claimed(bead_id: str) -> bool:
    """Check if a bead already has a RUNNING row in dispatch_runs.

    Used as a pre-launch guard to prevent double-dispatch.
    """
    conn = _get_conn()
    try:
        row = conn.execute(
            "SELECT 1 FROM dispatch_runs WHERE bead_id = ? AND status = 'RUNNING' LIMIT 1",
            (bead_id,),
        ).fetchone()
        return row is not None
    finally:
        conn.close()


def insert_launch_run(
    *,
    run_id: str,
    bead_id: str,
    started_at: float,
    branch: str,
    branch_base: str,
    image: str,
    container_name: str,
    output_dir: str,
    librarian_type: str | None = None,
    kind: str = "bead",
    agentic_source_id: str | None = None,
    status: str = "RUNNING",
    org: str | None = None,
) -> None:
    """Insert a run row at launch time (or, for agentic accepts, QUEUED).

    ``status`` defaults to RUNNING (the bead path launches synchronously
    before inserting). The agent-actions endpoint inserts QUEUED at
    accept time and promotes the row through PREPARING -> RUNNING via
    :func:`update_run_status` as its background task progresses — the
    row IS the status surface the creator polls.

    Only the fields known at launch are populated. Completion fields
    (decision, commit_hash, exit_code, completed_at, etc.) are left NULL
    and filled in by insert_run() when the agent finishes.

    ``kind`` is the lifecycle category — ``bead`` (default), ``librarian``,
    or ``agentic``. Reads coalesce NULL → ``bead`` for backwards compat.
    ``agentic_source_id`` is set only for ``kind='agentic'`` rows; it
    points at the graph ``sources`` row that owns the action's identity.

    ``org`` is the organization the run works for, which decides who may see
    it. When omitted it is read from what the launcher wrote in *output_dir*.

    Snappier launch broadcast (auto-rh2r5): emit ``dispatch`` on the
    EventBus immediately after the insert so any in-process subscriber
    (the dashboard's ``_dispatch_watcher`` is the safety-net poller, not
    the only path) sees the new RUNNING row in <1s instead of waiting on
    the 5s poll cadence. Best-effort — broadcast failures must not cause
    the insert to roll back or surface to callers.
    """
    started_dt = datetime.fromtimestamp(started_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if started_at else None

    conn = _get_conn()
    try:
        conn.execute(
            """\
            INSERT OR IGNORE INTO dispatch_runs (
                id, bead_id, started_at, status,
                branch, branch_base, image, container_name, output_dir, librarian_type,
                kind, agentic_source_id, org
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                run_id, bead_id, started_dt, status,
                branch or None, branch_base or None,
                image or None, container_name or None, output_dir or None,
                librarian_type,
                kind,
                agentic_source_id,
                org or org_of_run_dir(output_dir),
            ),
        )
        conn.commit()
    finally:
        conn.close()

    _broadcast_launch_event(
        run_id=run_id,
        bead_id=bead_id,
        kind=kind,
        librarian_type=librarian_type,
        container_name=container_name,
        image=image,
    )


def _broadcast_launch_event(
    *,
    run_id: str,
    bead_id: str,
    kind: str,
    librarian_type: str | None,
    container_name: str,
    image: str,
) -> None:
    """Emit a ``dispatch`` EventBus broadcast announcing a RUNNING insert.

    Kept as a separate function so tests can spy on it in isolation. The
    broadcast is best-effort: any import or runtime failure is swallowed
    so a launch-time hiccup never surfaces to the dispatcher caller.
    Each launch is unique, so dedup is disabled — back-to-back launches
    of distinct runs must not be coalesced by the bus.
    """
    try:
        from tools.dashboard.event_bus import event_bus
    except Exception:
        return
    try:
        event_bus.broadcast_sync(
            "dispatch",
            {
                "event": "launch",
                "run_id": run_id,
                "bead_id": bead_id or None,
                "kind": kind,
                "librarian_type": librarian_type,
                "container_name": container_name or None,
                "image": image or None,
            },
            dedup=False,
        )
    except Exception:
        # Never let a broadcast hiccup affect the insert that already
        # succeeded — the watcher will still pick the row up on its
        # 5s safety-net poll.
        pass


def insert_run(
    *,
    run_id: str,
    bead_id: str,
    started_at: float,
    completed_at: float,
    status: str,
    reason: str,
    decision: dict | None,
    commit_hash: str,
    branch: str,
    branch_base: str,
    image: str,
    container_name: str,
    exit_code: int,
    output_dir: str,
    librarian_type: str | None = None,
    failure_class: str | None = None,
    kind: str = "bead",
    agentic_source_id: str | None = None,
    org: str | None = None,
) -> None:
    """Upsert a dispatch run row on completion.

    If a RUNNING row was inserted at launch, this updates it with completion
    data. If no prior row exists (e.g. backfill), it inserts a new one.
    All LLM-produced fields extracted from decision.

    ``agentic_source_id`` must be passed through for ``kind='agentic'`` rows
    so the post-completion INSERT OR REPLACE doesn't NULL the column. The
    completion watcher reads it from the existing RUNNING row's SELECT and
    threads it back here. Bead/librarian rows pass None.

    The organization recorded at launch stands: the run could since have
    changed the files it is otherwise read from.
    """
    duration_secs = int(completed_at - started_at) if started_at and completed_at else None

    # Derive git stats
    lines_added, lines_removed, files_changed = _git_diff_stats(branch_base, commit_hash)
    commit_message = _git_commit_message(commit_hash)

    # Extract decision fields (all optional)
    scores = (decision or {}).get("scores") or {}
    time_breakdown = (decision or {}).get("time_breakdown") or {}
    failure_category = (decision or {}).get("failure_category") if status in ("BLOCKED", "FAILED") else None
    discovered_beads = (decision or {}).get("discovered_beads") or []
    discovered_beads_count = len(discovered_beads)

    # auto-wvdhs: optional ``journal_entry`` written by the agent during
    # wrap-up. Accept dict shape ``{"source_id": "...", "compact": "..."}``
    # and split into flat columns. ``source_id`` is the anchor for the UI
    # link, so a missing / non-string / blank id collapses BOTH columns to
    # NULL — a compact line with no source id is meaningless to the badge.
    journal_entry = (decision or {}).get("journal_entry")
    journal_source_id = None
    journal_compact = None
    if isinstance(journal_entry, dict):
        sid = journal_entry.get("source_id")
        if isinstance(sid, str) and sid.strip():
            journal_source_id = sid.strip()
            compact = journal_entry.get("compact")
            if isinstance(compact, str) and compact.strip():
                journal_compact = compact.strip()

    # Check for experience report
    has_experience_report = (Path(output_dir) / "experience_report.md").exists() if output_dir else False

    # Convert timestamps
    started_dt = datetime.fromtimestamp(started_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if started_at else None
    completed_dt = datetime.fromtimestamp(completed_at, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S") if completed_at else None

    conn = _get_conn()
    try:
        conn.execute(
            """\
            INSERT OR REPLACE INTO dispatch_runs (
                id, bead_id, started_at, completed_at, duration_secs,
                status, reason, failure_category,
                commit_hash, commit_message, branch, branch_base,
                image, container_name, exit_code,
                lines_added, lines_removed, files_changed,
                score_tooling, score_clarity, score_confidence,
                time_research_pct, time_coding_pct, time_debugging_pct, time_tooling_pct,
                discovered_beads_count, has_experience_report, output_dir, librarian_type,
                failure_class, kind, agentic_source_id,
                journal_source_id, journal_compact, org
            ) VALUES (
                ?, ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?, ?,
                ?, ?, ?,
                ?, ?, COALESCE((SELECT org FROM dispatch_runs WHERE id = ?), ?)
            )
            """,
            (
                run_id, bead_id, started_dt, completed_dt, duration_secs,
                status, reason, failure_category,
                commit_hash or None, commit_message, branch or None, branch_base or None,
                image or None, container_name or None, exit_code,
                lines_added, lines_removed, files_changed,
                scores.get("tooling"), scores.get("clarity"), scores.get("confidence"),
                time_breakdown.get("research_pct"), time_breakdown.get("coding_pct"),
                time_breakdown.get("debugging_pct"), time_breakdown.get("tooling_workaround_pct"),
                discovered_beads_count, has_experience_report, output_dir or None, librarian_type,
                failure_class, kind, agentic_source_id,
                journal_source_id, journal_compact,
                run_id, org or org_of_run_dir(output_dir),
            ),
        )
        conn.commit()
    finally:
        conn.close()


def _git_diff_stats_range(
    target_repo: str, commit_hash: str,
) -> tuple[int | None, int | None, int | None]:
    """Compute lines_added, lines_removed, files_changed for a single commit.

    Used by ``record_worktree_merge_run`` to populate stat columns for a
    merged commit; mirrors the ``--numstat`` parsing in
    :func:`_git_diff_stats` but ranges over ``<sha>^..<sha>`` so the
    result reflects only the merged commit.
    """
    if not commit_hash or not target_repo:
        return None, None, None
    try:
        result = subprocess.run(
            ["git", "diff", "--numstat", f"{commit_hash}^..{commit_hash}"],
            capture_output=True, text=True, timeout=10,
            cwd=str(target_repo),
        )
        if result.returncode != 0:
            return None, None, None

        added = 0
        removed = 0
        files = 0
        for line in result.stdout.strip().splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                files += 1
                if parts[0] != "-":
                    added += int(parts[0])
                if parts[1] != "-":
                    removed += int(parts[1])
        return added, removed, files
    except (subprocess.TimeoutExpired, FileNotFoundError, ValueError):
        return None, None, None


def record_worktree_merge_run(
    *,
    commit_hash: str,
    commit_message: str,
    branch: str | None,
    branch_base: str | None,
    container_name: str | None,
    reason: str,
    target_repo: str | None = None,
    completed_at: datetime | None = None,
    org: str | None = None,
) -> str | None:
    """Insert a ``kind='worktree-merge'`` row for a host-side merge.

    Worktree merges performed via the ``/worktrees`` dashboard UI bypass
    the dispatcher's bead lifecycle, so they don't otherwise leave a row
    on the Activity timeline. This helper writes a lean ``DONE`` row so
    the timeline picks them up alongside dispatched bead runs.

    The row id is deterministic (``wt-{commit_hash[:12]}``) so concurrent
    callers race-safe via ``INSERT OR IGNORE``: the second insert is a
    no-op rather than an error or a duplicate row. Returns the run_id on
    success (whether newly inserted or already present) or ``None`` if
    ``commit_hash`` was empty (defensive — the caller should never pass
    a blank SHA, but we'd rather drop a row than crash a merge handler).

    ``reason`` is the merge method string: ``'ff'``, ``'commit-merge'``,
    or ``'cherry-pick'``. Score / time-breakdown / agentic / librarian
    columns stay NULL — worktree merges have no agent decision payload.

    ``completed_at`` defaults to ``datetime.now(timezone.utc)`` (the
    live-merge case). The historical-backfill CLI passes the commit's
    committer time so the timeline row lands at the original merge
    moment instead of the moment the backfill ran (auto-imr2q).
    """
    if not commit_hash:
        return None

    run_id = f"wt-{commit_hash[:12]}"
    moment = completed_at if completed_at is not None else datetime.now(timezone.utc)
    moment_str = moment.strftime("%Y-%m-%d %H:%M:%S")

    lines_added, lines_removed, files_changed = _git_diff_stats_range(
        target_repo or str(REPO_ROOT), commit_hash,
    )

    # auto-24a60: store the FULL commit message (subject + body). Earlier
    # versions truncated to the subject line; the activity-feed worktree-
    # merge card now renders the body as a subtitle, so the body needs to
    # round-trip. Storage is unbounded text; large bodies stay rendering-
    # capped on the client.
    full_message = commit_message or ""

    conn = _get_conn()
    try:
        conn.execute(
            """\
            INSERT OR IGNORE INTO dispatch_runs (
                id, bead_id, started_at, completed_at, duration_secs,
                status, reason,
                commit_hash, commit_message, branch, branch_base,
                container_name,
                lines_added, lines_removed, files_changed,
                output_dir, kind, org
            ) VALUES (
                ?, NULL, ?, ?, 0,
                'DONE', ?,
                ?, ?, ?, ?,
                ?,
                ?, ?, ?,
                '', 'worktree-merge', ?
            )
            """,
            (
                run_id, moment_str, moment_str,
                reason,
                commit_hash, full_message, branch or None, branch_base or None,
                container_name or None,
                lines_added, lines_removed, files_changed,
                org,
            ),
        )
        conn.commit()
    finally:
        conn.close()
    return run_id


def _row_to_dict(row: sqlite3.Row) -> dict:
    """Convert a sqlite3.Row to a plain dict."""
    return {k: row[k] for k in row.keys()}


def list_runs(limit: int = 200, offset: int = 0, *, completed_only: bool = False,
              org: str | None = None) -> list[dict]:
    """List dispatch runs ordered by most recent first.

    With *org*, only that organization's runs, and the limit counts only them.

    When completed_only=True, excludes RUNNING rows (for timeline/stats).
    When completed_only=False (default), returns all rows including RUNNING.
    Orders by started_at DESC so RUNNING rows (NULL completed_at) sort first.
    """
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        if completed_only:
            rows = conn.execute(
                "SELECT * FROM dispatch_runs WHERE status != 'RUNNING' AND (? IS NULL OR org = ?) "
                "ORDER BY completed_at DESC LIMIT ? OFFSET ?",
                (org, org, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM dispatch_runs WHERE (? IS NULL OR org = ?) "
                "ORDER BY COALESCE(completed_at, started_at) DESC LIMIT ? OFFSET ?",
                (org, org, limit, offset),
            ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def get_run(run_id: str) -> dict | None:
    """Get a single dispatch run by its id (directory name)."""
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM dispatch_runs WHERE id = ?", (run_id,)
        ).fetchone()
        return _row_to_dict(row) if row else None
    finally:
        conn.close()


def get_runs_for_bead(bead_id: str) -> list[dict]:
    """Get dispatch runs for a bead, most recent first.

    RUNNING rows (NULL completed_at) sort before completed rows so the
    active run appears first.
    """
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM dispatch_runs WHERE bead_id = ? "
            "ORDER BY COALESCE(completed_at, started_at) DESC",
            (bead_id,),
        ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


def get_currently_running() -> list[dict]:
    """Get runs that are currently in progress (status=RUNNING)."""
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM dispatch_runs WHERE status = 'RUNNING'"
        ).fetchall()
        return [_row_to_dict(r) for r in rows]
    finally:
        conn.close()


# ── Cancellation (auto-je5rv) ─────────────────────────────────────
# The dashboard's cancel endpoint owns the docker socket, so it — not the
# dispatcher — kills a runaway container. The state must move BEFORE the
# side effect: CANCELLING is written while the container still lives, so a
# crash between write and kill leaves an unambiguous intent behind rather than
# a killed-but-RUNNING row. CANCELLED is the terminal outcome, written after
# the kill; it is terminal like DONE/FAILED, so the dispatcher poll loop must
# recognize it and NOT reopen the bead as FAILED.


def mark_run_cancelling(bead_id: str) -> dict | None:
    """Flip the bead's live dispatch row to CANCELLING and return it.

    State-before-side-effect: the caller writes intent here, THEN kills the
    container, THEN calls :func:`record_run_cancelled`. The returned dict
    carries ``id`` and ``container_name`` for the kill. Returns ``None`` when
    the bead has no RUNNING row (nothing to cancel).
    """
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        row = conn.execute(
            "SELECT * FROM dispatch_runs WHERE bead_id = ? AND status = 'RUNNING' "
            "ORDER BY started_at DESC LIMIT 1",
            (bead_id,),
        ).fetchone()
        if row is None:
            return None
        conn.execute(
            "UPDATE dispatch_runs SET status = 'CANCELLING' WHERE id = ?",
            (row["id"],),
        )
        conn.commit()
        return _row_to_dict(row)
    finally:
        conn.close()


def record_run_cancelled(run_id: str, reason: str = "") -> None:
    """Finalize a cancelled dispatch row: CANCELLED terminal with completed_at.

    Written after the container is killed. Terminal like DONE/FAILED — the
    dispatcher poll loop reads this status and does not reopen the bead.
    """
    if not run_id:
        return
    conn = _get_conn()
    try:
        now_str = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        conn.execute(
            "UPDATE dispatch_runs SET status = 'CANCELLED', completed_at = ?, "
            "duration_secs = CAST((julianday(?) - julianday(started_at)) * 86400 "
            "AS INTEGER), reason = ? WHERE id = ?",
            (now_str, now_str, reason or "Cancelled by operator", run_id),
        )
        conn.commit()
    finally:
        conn.close()


def get_consecutive_failures(bead_id: str) -> tuple[int, int]:
    """Count consecutive failures for a bead, stopping at first DONE.

    Scans dispatch_runs in reverse chronological order (most recent first).
    Counts agent failures (FAILED/BLOCKED) and merge failures (MERGE_FAILED)
    separately. Both counters reset at the first DONE.
    RUNNING rows are skipped (in-flight agents don't affect the count).

    Returns (agent_failures, merge_failures).
    """
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        try:
            rows = conn.execute(
                "SELECT status, failure_class FROM dispatch_runs "
                "WHERE bead_id = ? ORDER BY started_at DESC",
                (bead_id,),
            ).fetchall()
        except sqlite3.OperationalError as e:
            if "no such table: dispatch_runs" not in str(e):
                raise
            return 0, 0

        agent_failures = 0
        merge_failures = 0
        for row in rows:
            status = row["status"]
            fc = row["failure_class"]
            if status in ("DONE", "AWAITING_LANDING"):
                break
            elif status == "MERGE_FAILED":
                merge_failures += 1
            elif status == "BLOCKED" and fc == "merge":
                # Stash pop conflict: host-side merge issue, not agent's fault.
                # Counts toward merge failures, not agent failures.
                merge_failures += 1
            elif fc == "setup":
                continue                        # it was never started: not the work's failure
            elif status in ("FAILED", "BLOCKED"):
                agent_failures += 1
            # RUNNING rows are skipped
        return agent_failures, merge_failures
    finally:
        conn.close()


def reset_circuit_breaker(bead_id: str) -> str:
    """Insert a synthetic DONE record to reset the circuit breaker for a bead.

    The circuit breaker in dispatcher.py checks get_consecutive_failures()
    which scans dispatch_runs by started_at DESC and stops at the first DONE.
    Inserting a synthetic DONE record breaks the failure streak.

    Returns the run_id of the inserted record.
    """
    import uuid

    now = datetime.now(timezone.utc)
    now_str = now.strftime("%Y-%m-%d %H:%M:%S")
    run_id = f"reset-{bead_id}-{uuid.uuid4().hex[:8]}"

    conn = _get_conn()
    try:
        conn.execute(
            """\
            INSERT INTO dispatch_runs (
                id, bead_id, started_at, completed_at, duration_secs,
                status, reason
            ) VALUES (?, ?, ?, ?, 0, 'DONE', 'Circuit breaker reset (synthetic)')
            """,
            (run_id, bead_id, now_str, now_str),
        )
        conn.commit()
        return run_id
    finally:
        conn.close()


def update_live_stats(
    *,
    run_id: str,
    last_snippet: str | None = None,
    context_tokens: int = 0,
    tool_delta: int = 0,
    turn_delta: int = 0,
    cpu_pct: float | None = None,
    cpu_usec: int | None = None,
    mem_mb: int | None = None,
    last_activity: str | None = None,
    jsonl_offset: int = 0,
) -> None:
    """Update live monitoring stats on a RUNNING dispatch_runs row.

    Called by the dispatcher's poll cycle for each running agent.
    Best-effort — silently ignores all errors so a stats failure never
    disrupts the dispatch loop.

    context_tokens replaces token_count with the latest context window size.
    tool_delta and turn_delta are added to cumulative counts.
    All other fields replace the previous value when provided.
    Fields left at their default (None / 0) are not touched.
    """
    updates: list[str] = []
    params: list = []

    if last_snippet is not None:
        updates.append("last_snippet = ?")
        params.append(last_snippet)

    if context_tokens > 0:
        updates.append("token_count = ?")
        params.append(context_tokens)

    if tool_delta > 0:
        updates.append("tool_count = COALESCE(tool_count, 0) + ?")
        params.append(tool_delta)

    if turn_delta > 0:
        updates.append("turn_count = COALESCE(turn_count, 0) + ?")
        params.append(turn_delta)

    if cpu_pct is not None:
        updates.append("cpu_pct = ?")
        params.append(cpu_pct)

    if cpu_usec is not None:
        updates.append("cpu_usec = ?")
        params.append(cpu_usec)

    if mem_mb is not None:
        updates.append("mem_mb = ?")
        params.append(mem_mb)

    if last_activity is not None:
        updates.append("last_activity = ?")
        params.append(last_activity)

    if jsonl_offset > 0:
        updates.append("jsonl_offset = ?")
        params.append(jsonl_offset)

    if not updates:
        return

    params.append(run_id)
    try:
        conn = _get_conn()
        try:
            conn.execute(
                f"UPDATE dispatch_runs SET {', '.join(updates)} WHERE id = ?",
                params,
            )
            conn.commit()
        finally:
            conn.close()
    except Exception:
        pass


def update_run_status(run_id: str, status: str) -> None:
    """Promote a pre-launch run row (QUEUED -> PREPARING -> RUNNING).

    Forward-only launch-phase transitions; terminal outcomes go through
    insert_run / record_dispatch_failure, never here.
    """
    if not run_id or status not in ("QUEUED", "PREPARING", "RUNNING"):
        return
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE dispatch_runs SET status = ? WHERE id = ? "
            "AND status IN ('QUEUED', 'PREPARING', 'RUNNING')",
            (status, run_id),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


def claim_queued_run(run_id: str) -> bool:
    """Atomically claim one QUEUED row for launching (-> PREPARING).

    The queue drainer's claim step: the UPDATE's status guard makes two
    concurrent drain passes (or a drain racing the startup sweep) unable
    to double-launch one row — exactly one claimer sees rowcount 1.
    """
    if not run_id:
        return False
    conn = _get_conn()
    try:
        cur = conn.execute(
            "UPDATE dispatch_runs SET status = 'PREPARING' "
            "WHERE id = ? AND status = 'QUEUED'",
            (run_id,),
        )
        conn.commit()
        return (cur.rowcount or 0) == 1
    except Exception:
        return False
    finally:
        conn.close()


def keep_waiting_launch(run_id: str, needs: dict) -> None:
    """Write down what the QUEUED run *run_id* needs to be started."""
    conn = _get_conn()
    try:
        conn.execute(CREATE_WAITING_LAUNCHES)
        conn.execute("INSERT OR REPLACE INTO waiting_launches (run_id, needs) VALUES (?, ?)", (run_id, json.dumps(needs)))
        conn.commit()
    finally:
        conn.close()


def forget_waiting_launch(run_id: str) -> None:
    conn = _get_conn()
    try:
        conn.execute(CREATE_WAITING_LAUNCHES)
        conn.execute("DELETE FROM waiting_launches WHERE run_id = ?", (run_id,))
        conn.commit()
    finally:
        conn.close()


def waiting_launches() -> dict[str, dict]:
    """What the runs that are QUEUED now need, by run."""
    conn = _get_conn()
    try:
        conn.execute(CREATE_WAITING_LAUNCHES)
        rows = conn.execute(
            "SELECT w.run_id, w.needs FROM waiting_launches w JOIN dispatch_runs r ON r.id = w.run_id "
            "WHERE r.status = 'QUEUED'").fetchall()
    finally:
        conn.close()
    return {row[0]: json.loads(row[1]) for row in rows}


def get_active_agentic_runs() -> list[dict]:
    """Agentic rows occupying launch capacity: QUEUED/PREPARING/RUNNING."""
    conn = _get_conn()
    conn.row_factory = sqlite3.Row
    try:
        rows = conn.execute(
            "SELECT * FROM dispatch_runs WHERE kind = 'agentic' "
            "AND status IN ('QUEUED', 'PREPARING', 'RUNNING')"
        ).fetchall()
        return [_row_to_dict(r) for r in rows]
    except sqlite3.OperationalError as e:
        # A fresh DB has no table until init_db: no table, no active runs.
        if "no such table" in str(e):
            return []
        raise
    finally:
        conn.close()


def _container_exists(name: str) -> bool:
    if not name:
        return False
    import subprocess

    try:
        probe = subprocess.run(
            ["docker", "inspect", "--type", "container", "--format", "{{.State.Status}}", name],
            capture_output=True, text=True, timeout=15,
        )
    except Exception:
        # A docker hiccup must not mass-orphan live runs.
        return True
    return probe.returncode == 0


def fail_stale_prelaunch_runs(exclude_run_ids=None, *, container_exists=None) -> int:
    """FAIL agentic rows stranded in QUEUED/PREPARING by a process restart.

    The accept-then-work launch task lives in the dashboard process; a
    restart kills in-flight preps, so once the previous process is gone any
    pre-launch row it accepted that has no container is an orphan. Returns the number of rows failed.

    A run that only waits had nothing begun: the caller takes it up again from
    :func:`waiting_launches` and names it in ``exclude_run_ids``, which also
    names rows the CALLING process accepted itself. Under
    the zero-downtime hand-off the replacement worker takes traffic before its
    predecessor exits, so by the time it sweeps it may hold live launches of
    its own; those are not orphans and must survive the sweep.

    One whose container is there already is running: its row says so from here
    on, and the dispatcher's collector takes in its result as any other's.
    """
    excluded = [rid for rid in (exclude_run_ids or ()) if rid]
    container_exists = container_exists or _container_exists
    try:
        for row in get_active_agentic_runs():
            if row.get("status") == "PREPARING" and row["id"] not in excluded and container_exists(row.get("container_name") or ""):
                update_run_status(row["id"], "RUNNING")
    except sqlite3.Error:
        pass
    conn = _get_conn()
    try:
        sql = (
            "UPDATE dispatch_runs SET status = 'FAILED', "
            "failure_class = 'orphaned-prelaunch', "
            "reason = CASE status WHEN 'QUEUED' "
            "THEN 'Autonomy restarted while this was waiting. Start it again.' "
            "ELSE 'Autonomy restarted while this was starting. Start it again.' END, "
            "completed_at = datetime('now') "
            "WHERE kind = 'agentic' AND status IN ('QUEUED', 'PREPARING')"
        )
        if excluded:
            sql += " AND id NOT IN (" + ",".join("?" for _ in excluded) + ")"
        cur = conn.execute(sql, excluded)
        conn.execute(CREATE_WAITING_LAUNCHES)
        conn.execute("DELETE FROM waiting_launches WHERE run_id NOT IN (SELECT id FROM dispatch_runs WHERE status = 'QUEUED')")
        conn.commit()
        return cur.rowcount or 0
    except Exception:
        return 0
    finally:
        conn.close()


def fail_orphaned_running_agentic(
    *,
    min_age_seconds: float = 600.0,
    container_exists=None,
) -> list[str]:
    """FAIL RUNNING agentic rows whose container no longer exists.

    The dispatcher's collector only finalizes a run when docker inspect
    catches the container in "exited" — a killed container (or one reaped
    by --rm, or one that never started) returns nothing and the row stays
    RUNNING forever (2026-08-28 handoff item 3; four rows hand-finalized
    that night). This sweep is the timer-driven belt the operator asked
    for: any RUNNING agentic row older than ``min_age_seconds`` whose
    container is gone is finalized as orphaned-no-exit, matching the
    hand-applied category. Returns the failed run ids.

    ``container_exists`` is injectable for tests; the default probes
    ``docker inspect`` per candidate (bounded, host-side).
    """
    if container_exists is None:
        container_exists = _container_exists

    now = datetime.now(timezone.utc)
    failed: list[str] = []
    for row in get_active_agentic_runs():
        if row.get("status") != "RUNNING":
            continue
        raw = row.get("started_at")
        try:
            started = datetime.strptime(
                str(raw), "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
            age = (now - started).total_seconds()
        except (TypeError, ValueError):
            age = min_age_seconds + 1
        if age < min_age_seconds:
            continue
        if container_exists(row.get("container_name") or ""):
            continue
        record_dispatch_failure(
            row["id"],
            failure_class="orphaned-no-exit",
            reason=(
                "container gone without an observed exit; finalized by the "
                "orphan sweep"
            ),
        )
        failed.append(row["id"])
    return failed


def record_dispatch_failure(
    run_id: str, *, failure_class: str, reason: str,
) -> None:
    """Mark a dispatch_runs row as failed before/at launch (no decision yet).

    Used by callers that detect a structural failure (e.g. the prompt
    template references undefined placeholders, the workspace can't be
    resolved) and want a persistent record on the run row so post-mortem
    doesn't require digging through logs. Best-effort: silently ignores
    write failures so a record_failure miss never crashes the dispatch
    endpoint.
    """
    if not run_id:
        return
    conn = _get_conn()
    try:
        conn.execute(
            "UPDATE dispatch_runs SET status = ?, failure_class = ?, "
            "reason = ?, completed_at = datetime('now') WHERE id = ?",
            ("FAILED", failure_class, reason[:500], run_id),
        )
        conn.commit()
    except Exception:
        pass
    finally:
        conn.close()


# ── Dispatcher pause/resume ──────────────────────────────────────


def set_dispatcher_paused(reason_json: dict) -> None:
    """Write pause state to dispatcher_state table.

    reason_json should contain: reason, paused_at, bead_id, message.
    """
    conn = _get_conn()
    try:
        try:
            conn.execute(
                "INSERT OR REPLACE INTO dispatcher_state (key, value, updated_at) "
                "VALUES ('paused', ?, datetime('now'))",
                (json.dumps(reason_json),),
            )
            conn.commit()
        except sqlite3.OperationalError as e:
            if "no such table: dispatcher_state" not in str(e):
                raise
            _ensure_dispatcher_state(conn)
            conn.execute(
                "INSERT OR REPLACE INTO dispatcher_state (key, value, updated_at) "
                "VALUES ('paused', ?, datetime('now'))",
                (json.dumps(reason_json),),
            )
            conn.commit()
    finally:
        conn.close()


def clear_paused() -> None:
    """Remove the paused key from dispatcher_state."""
    conn = _get_conn()
    try:
        try:
            conn.execute("DELETE FROM dispatcher_state WHERE key = 'paused'")
            conn.commit()
        except sqlite3.OperationalError as e:
            if "no such table: dispatcher_state" not in str(e):
                raise
            _ensure_dispatcher_state(conn)
    finally:
        conn.close()


def is_paused() -> bool:
    """Return True if the dispatcher is paused."""
    conn = _get_conn()
    try:
        try:
            row = conn.execute(
                "SELECT 1 FROM dispatcher_state WHERE key = 'paused' LIMIT 1"
            ).fetchone()
            return row is not None
        except sqlite3.OperationalError as e:
            if "no such table: dispatcher_state" not in str(e):
                raise
            _ensure_dispatcher_state(conn)
            return False
    finally:
        conn.close()


def get_pause_reason() -> dict | None:
    """Return the pause reason dict, or None if not paused."""
    conn = _get_conn()
    try:
        try:
            row = conn.execute(
                "SELECT value FROM dispatcher_state WHERE key = 'paused' LIMIT 1"
            ).fetchone()
        except sqlite3.OperationalError as e:
            if "no such table: dispatcher_state" not in str(e):
                raise
            _ensure_dispatcher_state(conn)
            return None
        if row is None:
            return None
        return json.loads(row[0])
    except (json.JSONDecodeError, IndexError):
        return None
    finally:
        conn.close()
