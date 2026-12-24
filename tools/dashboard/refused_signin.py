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
    ``ready``: nothing is known to stand in the way of an answer, for a session
    that started at ``since``. ``refused``: with the
    way to the sign-in, and none for a shared account, which whoever shared it
    renews. ``restart``: signed in again, but this session still has the old one."""
    if row.get("blocked") != SIGNED_OUT:
        from tools.dashboard.dao import dashboard_db
        # The page may ask before the monitor has noted a refusal: only a start after the refused line makes an answer possible again.
        return {"state": "ready", "since": dashboard_db.last_launch(row.get("tmux_name") or "")}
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


def here() -> list[dict]:
    """The accounts whose sign-in was refused to sessions that run on this
    computer: ``[{id, name, account, shared, renewed, sessions: [{session,
    title}]}]``. ``account`` is the name its owner gave it."""
    from tools.dashboard.dao import dashboard_db

    found: dict[tuple, dict] = {}
    for row in dashboard_db.get_live_sessions():
        if row.get("blocked") != SIGNED_OUT or row.get("state") != "ACTIVE":
            continue
        a = _account(row)
        one = found.setdefault((a["harness"], a["account"], a["org"], a["renewed"]), {
            "id": a["account"], "harness": a["harness"], "name": a["name"], "account": a["alias"], "shared": bool(a["org"]),
            "renewed": a["renewed"], "sessions": []})
        one["sessions"].append({"session": row["tmux_name"], "title": " ".join(str(row.get("label") or "").split())[:120] or row["tmux_name"]})
    return list(found.values())


def new_ones_too(harness: str, refused: set[str]) -> bool:
    """Whether a session started now with *harness* would run on one of the
    *refused* accounts: there is no other, or the next start takes one of them.
    A pick at random among several isn't told beforehand, so it is no yes."""
    from agents import session_launcher
    from tools.graph import harness_credentials as hv

    if not refused:
        return False
    if not any(a.id not in refused and session_launcher._selectable(harness, a) for a in hv.list_public(harness)):
        return True
    chosen, why = session_launcher.choose(harness)
    return chosen is not None and chosen.id in refused and not str((why or {}).get("method") or "").startswith("random")


def joined(parts: list[tuple[str, list[dict]]]) -> list[dict]:
    """The same of several computers, ``[(its name in an address, here())]``:
    once for each account, with ``ref`` for each session and the way to the
    sign-in where the person can renew it.

    An account is refused while any computer has it so, and then only the
    sessions it is refused to are named: those that have to be started again
    come when the new sign-in has reached every computer."""
    found: dict[tuple, dict[bool, dict]] = {}
    for machine, accounts in parts:
        for x in accounts:
            one = found.setdefault((x["harness"], x["id"], x["shared"]), {}).setdefault(x["renewed"], {**x, "sessions": []})
            one["sessions"] += [{"ref": f"{s['session']}@{machine}" if machine else s["session"], "title": s["title"]} for s in x["sessions"]]
    out = sorted((of.get(False) or of[True] for of in found.values()), key=lambda x: (x["renewed"], x["name"], x["account"], x["id"]))
    return [{**x, "account": x["account"] if len(out) > 1 else "", **({} if x["renewed"] or x["shared"] else {"href": way(x["harness"], x["id"])})} for x in out]
