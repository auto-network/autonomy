"""Whether a session is the person's first, which alone gets the text for one.

The set-up starts a session in the workspace Getting Started, and its primer
says: greet them, and put a first question on their page. The same workspace is
used again later, and nobody is asked twice what could use a hand first.
"""
from __future__ import annotations

import logging

logger = logging.getLogger(__name__)

WORKSPACE = "getting-started"
#: ``launched_by`` of a session started on the front page, which always is with
#: a sentence of theirs; it is sent once the session runs.
FROM_THE_PAGE = "front-page"
#: ``launched_by`` of the very first one, started there with a card or a wish. It gets
#: the text for a first session, which waits for exactly that sentence.
FIRST_WISH = "first-wish"
#: What the set-up calls that session, wherever a person meets it.
AUTO = "Auto"


def _with_words(name: str) -> bool:
    """Whether *name* was started with something to do."""
    from tools.dashboard.dao import dashboard_db

    row = dashboard_db.get_session(name) or {}
    chosen = dashboard_db.launch_choices(row) or {}
    return row.get("launched_by") == FROM_THE_PAGE or bool(chosen.get("primer_text") or chosen.get("primer_url"))


def _launched_by(name: str) -> str:
    try:
        from tools.dashboard.dao import dashboard_db
        return str((dashboard_db.get_session(name) or {}).get("launched_by") or "")
    except Exception:  # noqa: BLE001
        return ""


def harness() -> str | None:
    """The assistant they connected, which the first session runs on; None: the workspace's own."""
    from tools.graph import harness_credentials as hv

    for one in hv.HARNESSES:
        try:
            if hv.list_accounts(one, org=None, strict=True):
                return one
        except Exception:  # noqa: BLE001
            logger.warning("getting started: the accounts of %s can't be read", one, exc_info=True)
    return None


def _wrote_here() -> bool:
    """Whether they wrote in a session on this computer, or started one with a sentence."""
    from tools.dashboard.dao import dashboard_db

    return dashboard_db.get_conn().execute(
        "SELECT 1 FROM tmux_sessions WHERE last_input_at IS NOT NULL OR launched_by = ? LIMIT 1", (FROM_THE_PAGE,)).fetchone() is not None


def _on_their_page() -> bool:
    """Whether they answered a card of their own space or wrote from its page,
    on any of their computers: both are Settings, which reach all of them."""
    from tools.graph import settings_ops

    rows = lambda set_id: [m.payload for m in settings_ops.read_set(set_id, org="personal", peers=[]).members]  # noqa: E731
    return bool(rows("session.message")) or any(
        a.get("option") and a["option"] != "dismissed" and not a.get("dismissal") for a in rows("session.ask.answer"))


def is_first(workspace: str, name: str) -> bool:
    """For the primer of session *name*. Where something can't be read it is
    taken for the first: asking again is better than an empty page for
    somebody new."""
    if workspace != WORKSPACE or _launched_by(name) == FIRST_WISH:
        return True                             # no other workspace has such a text
    for known in (lambda: _with_words(name), _wrote_here, _on_their_page):
        try:
            if known():
                return False
        except Exception:  # noqa: BLE001
            logger.warning("getting started: whether %s is their first session can't be told", name, exc_info=True)
    return True


def auto_here() -> str:
    """The name of the session that is this person's Auto: the one the set-up
    started, the oldest of its workspace on this computer that came to run.
    '' when there is none, or it can't be told."""
    from tools.dashboard.dao import dashboard_db

    try:
        row = dashboard_db.get_conn().execute(
            "SELECT tmux_name FROM tmux_sessions WHERE project = ? AND type = 'container' AND ifnull(state, '') != 'FAILED'"
            " ORDER BY created_at, tmux_name LIMIT 1", (WORKSPACE,)).fetchone()
        return row[0] if row else ""
    except Exception:  # noqa: BLE001 — it goes by its title then
        logger.warning("getting started: which session is Auto can't be told", exc_info=True)
        return ""
