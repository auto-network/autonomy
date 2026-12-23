"""The worktree rows the event bus carries: a summary, not the full state.

Every consumer of the ``worktrees`` and ``session:remote-worktrees`` topics
(the session cards, the session viewer's changed-code indicator, the board's
refetch trigger) reads only a few per-row fields. The full rows, with their
commit lists, file lists and paths, stay on ``GET /api/worktrees`` for the
pages that render them. On 2026-11-02 the full rows were 1.2 MB (Home) and
0.58 MB (SJC-2) per event, sent uncompressed to every open page on every
connect and on every refresh.

Rows are sorted, so a refresh that only reorders the monitor's cache yields
the same payload and the bus's per-topic dedup drops it (SJC-2 had been
re-broadcasting its full list up to 20 times in 2.5 s for reorders alone).
"""

from __future__ import annotations

from typing import Any, Iterable

#: The fields a bus consumer reads (sessions.js / session-viewer.js
#: ``_applyWorkspaceRows``). Nothing else rides, so a flag no page shows
#: (``clone_stale`` after master advances, say) cannot publish once per row.
#: A field absent from a row stays absent.
SUMMARY_FIELDS = (
    "session_name", "repo_name", "commits_ahead", "is_dirty", "dirty_count",
    "session_live", "unread",
)


def summarize(row: dict[str, Any]) -> dict[str, Any]:
    """One row reduced to :data:`SUMMARY_FIELDS`."""
    return {key: row[key] for key in SUMMARY_FIELDS if key in row}


def summarize_rows(rows: Iterable[Any]) -> list[dict[str, Any]]:
    """Summaries of the dict rows, in a stable order."""
    out = [summarize(row) for row in rows if isinstance(row, dict)]
    out.sort(key=lambda r: (str(r.get("session_name") or ""), str(r.get("repo_name") or "")))
    return out
