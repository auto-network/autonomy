"""An assistant's company that no longer accepts a sign-in (auto-gq26e).

Claude Code writes such an answer into the conversation itself, as if the
assistant had said it, one for each message. The session monitor notes it on
the session's row (``blocked`` = :data:`SIGNED_OUT`); here it becomes one
sentence for a person, and the way to the sign-in of exactly that account.
Known by the kind of the error, never by its words.
"""
from __future__ import annotations

import logging
from urllib.parse import quote

logger = logging.getLogger(__name__)

#: What the monitor notes on the row (session_monitor.blocked_after).
SIGNED_OUT = "signed_out"
#: The error Claude Code names in the line it writes itself.
ERROR = "authentication_failed"
NAMES = {"claude": "Claude"}


def _account(row: dict) -> dict:
    """``{harness, name, account, alias, org, renewed}`` of the account *row*
    runs on; *org* when it is an organization's shared one; *renewed*: signed in
    anew since the session started, which has the old sign-in until it starts
    again. Public rows only, no credential is opened."""
    from tools.dashboard import harness_usage_settings
    from tools.dashboard.dao import dashboard_db
    from tools.graph import harness_credentials as hv

    harness, account = row.get("harness") or "claude", str(row.get("harness_token") or "")
    org = harness_usage_settings.account_source(row)
    found = next((a for a in hv.list_public(harness, org=org) if a.id == account), None) if account else None
    ends, began = (found.public.get("setup_expires_at") if found else None), dashboard_db.last_launch(row.get("tmux_name") or "")
    made = ends / 1000 - hv.SETUP_TOKEN_TTL.total_seconds() if isinstance(ends, (int, float)) else None
    return {"harness": harness, "name": NAMES.get(harness, harness.capitalize()), "account": account, "org": org,
            "alias": str(found.public.get("alias") or "") if found else "", "renewed": made is not None and began is not None and made > began}


def way(harness: str, account: str) -> str:
    """Where that account is signed in again (pages/welcome.js)."""
    return "/welcome?assistant=1" + (f"&renew={quote(harness, safe='')}&account={quote(account, safe='')}" if account else "")


def told(row: dict) -> dict:
    """``{state, text?, label?, href?}`` for the page of the session *row*.
    ``ready``: nothing stands in the way of an answer. ``refused``: with the
    way to the sign-in, and none for a shared account, which whoever shared it
    renews. ``restart``: signed in again, but this session still has the old one."""
    if row.get("blocked") != SIGNED_OUT:
        return {"state": "ready"}
    try:
        a = _account(row)
    except Exception:  # noqa: BLE001 — a session's page never fails for a notice
        logger.warning("the refused sign-in of a session could not be described", exc_info=True)
        a = {"harness": "claude", "name": "Claude", "account": "", "org": None, "renewed": False}
    if a["renewed"]:
        return {"state": "restart", "text": f"{'You’re signed in to ' + a['name'] + ' again' if not a['org'] else 'The shared sign-in was renewed'}. "
                                            "This session still uses the old sign-in.", "label": "Start the session again"}
    if a["org"]:
        return {"state": "refused", "text": f"{a['name']} no longer accepts the sign-in shared here, so this session can’t answer. "
                                            "Only whoever shared it can renew it."}
    return {"state": "refused", "text": f"{a['name']} no longer accepts your sign-in, so this session can’t answer.",
            "label": f"Sign in to {a['name']} again", "href": way(a["harness"], a["account"])}
