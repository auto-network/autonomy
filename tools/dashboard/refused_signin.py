"""An assistant's company that no longer accepts a sign-in (auto-gq26e).

Claude Code writes such an answer into the conversation itself, as if the
assistant had said it, one for each message. The session monitor notes it on
the session's row (``blocked`` = :data:`SIGNED_OUT`); here it becomes one
sentence for a person, and the way to the sign-in of exactly that account.
Known by the kind of the error, never by its words.
"""
from __future__ import annotations

import logging
import time
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

logger = logging.getLogger(__name__)

#: What the monitor notes on the row (session_monitor.blocked_after).
SIGNED_OUT = "signed_out"
#: The error Claude Code names in the line it writes itself.
ERROR = "authentication_failed"
NAMES = {"claude": "Claude"}


def _account(row: dict) -> dict:
    """``{harness, name, account, alias, org, issued, renewed}`` of the account *row*
    runs on; *org* when it is an organization's shared one; *renewed*: signed in
    anew since the session started, which has the old sign-in until it starts
    again. Public rows only, no credential is opened."""
    from tools.dashboard import harness_usage_settings
    from tools.dashboard.dao import dashboard_db
    from tools.graph import harness_credentials as hv

    harness, account = row.get("harness") or "claude", str(row.get("harness_token") or "")
    org = harness_usage_settings.account_source(row)
    found = next((a for a in hv.list_public(harness, org=org) if a.id == account), None) if account else None
    issued, began = found.signed_in_at() if found else None, dashboard_db.last_launch(row.get("tmux_name") or "")
    return {"harness": harness, "name": NAMES.get(harness, harness.capitalize()), "account": account, "org": org,
            "alias": str(found.get("alias") or "") if found else "", "issued": issued, "renewed": issued is not None and began is not None and issued > began}


def kept(row: dict | None) -> dict:
    """``{account_id, account_org?}`` a session starts again with when it was
    refused and its account has been signed in to since: that account, whichever
    has more room. ``{}`` otherwise, then the start chooses as always."""
    if (row or {}).get("blocked") != SIGNED_OUT:
        return {}
    try:
        from agents import session_launcher

        a = _account(row)
        found = session_launcher.choose(a["harness"], account_id=a["account"], org=a["org"])[0] if a["renewed"] else None
        if found is None or found.id != a["account"] or found.refused:
            return {}
    except Exception:  # noqa: BLE001 — then it starts as any other
        logger.warning("the account of a session that starts again could not be read", exc_info=True)
        return {}
    return {"account_id": a["account"], **({"account_org": a["org"]} if a["org"] else {})}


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
        return {"state": "restart", "text": f"Restart this session to use {'the' if a['org'] else 'your'} new sign-in.", "label": "Restart"}
    if a["org"]:
        return {"state": "refused", "text": f"{a['name']} signed out a shared account. Ask the person who shared it to sign in again."}
    return {"state": "refused", "text": f"{a['name']} signed you out.", "label": "Sign in", "href": way(a["harness"], a["account"])}


# ---- the account's own state ------------------------------------------------

#: One refusal can be a disturbance at the company or on the way there. So many
#: in a row, without an answer between, are the account's.
IN_A_ROW = 2
#: An answer ends a refusal; whether there is one is looked up this often.
LOOK_S = 60.0
_in_a_row: dict[tuple, tuple[float | None, int]] = {}       # account -> (which sign-in, how many)
_looked: dict[tuple, float] = {}
_notes = ThreadPoolExecutor(max_workers=1, thread_name_prefix="signin-notes")


def heard(row: dict, entries: list[dict]) -> None:
    """What the new *entries* of the session *row* say about its account's
    sign-in goes where the account's state stands (harness_credentials.note_answer)."""
    from tools.dashboard import harness_usage_settings

    said = [e.get("api_error") == ERROR for e in entries if e.get("type") == "assistant_text" and e.get("api_error") in (None, "", ERROR)]
    harness, account = row.get("harness") or "claude", str(row.get("harness_token") or "")
    if not said or not account:
        return
    key, now = (harness, account, harness_usage_settings.account_source(row)), time.monotonic()
    if any(said) or key in _in_a_row or now - _looked.get(key, float("-inf")) >= LOOK_S:
        _looked[key] = now
        _notes.submit(_take, key, dict(row), said)


def _take(key: tuple, row: dict, said: list[bool]) -> None:
    """*said*: refused or answered, in order. A session from before the
    account's last sign-in isn't counted: what it hears is about the old one.
    What was counted belongs to one sign-in, so a new one begins at nought.

    An account that has only the pair, no setup token, doesn't say when it was
    signed in: there a session from before may still count, until the first answer."""
    from tools.dashboard.dao import dashboard_db
    from tools.graph import harness_credentials as hv
    harness, account, org = key
    try:
        a = _account(row)
        if a["renewed"]:
            return
        for refused in said:
            which, n = _in_a_row.get(key, (a["issued"], 0))
            n = 0 if not refused else n + 1 if which == a["issued"] else 1
            _in_a_row[key] = (a["issued"], n)
            if n >= IN_A_ROW or not refused:
                hv.note_answer(harness, account, refused=refused, began=dashboard_db.last_launch(row.get("tmux_name") or ""), org=org)
        if not _in_a_row[key][1]:
            _in_a_row.pop(key)
    except Exception:  # noqa: BLE001 — a locked vault, or a shared account this computer may not write: the next line tries again
        logger.warning("what a session heard of its sign-in could not be noted on the account", exc_info=True)


def accounts() -> list[dict]:
    """The accounts whose sign-in is refused, from their own rows:
    ``[{id, harness, name, account, shared}]``."""
    from tools.graph import harness_credentials as hv
    return [{"id": a.id, "harness": harness, "name": name, "account": str(a.get("alias") or ""), "shared": a.source != hv.PERSONAL}
            for harness, name in NAMES.items() for a in hv.all_public(harness) if a.refused]


# ---- the front page ---------------------------------------------------------

def here() -> list[dict]:
    """Which sessions on this computer wait for which account's sign-in:
    ``[{id, harness, name, account, shared, renewed, sessions: [{session,
    title}]}]``. *renewed*: they still have the one before."""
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


def joined(refused: list[dict], parts: list[tuple[str, list[dict]]]) -> list[dict]:
    """One line for each account: the *refused* ones (:func:`accounts`) with the
    sessions that wait (a shared one only where any does), and of an account signed in anew those that have to be
    restarted. *parts*: ``[(a computer's name in an address, its here())]``."""
    key = lambda x: (x["harness"], x["id"], x["shared"])  # noqa: E731
    waits: dict[tuple, list] = {}
    known: dict[tuple, dict] = {}
    for machine, groups in parts:
        for x in groups:
            known.setdefault(key(x), x)
            waits.setdefault((*key(x), x["renewed"]), []).extend(
                {"ref": f"{s['session']}@{machine}" if machine else s["session"], "title": s["title"]} for s in x["sessions"])
    out = [{**x, "renewed": False, "sessions": waits.get((*key(x), False), []), **({} if x["shared"] else {"href": way(x["harness"], x["id"])})} for x in refused
           if not x["shared"] or (*key(x), False) in waits]
    no = {key(x) for x in refused}
    out += [{**x, "renewed": True, "sessions": waits[(*k, True)]} for k, x in known.items() if k not in no and (*k, True) in waits]
    out.sort(key=lambda x: (x["renewed"], x["name"], x["account"], x["id"]))
    return [{**x, "account": x["account"] if len(out) > 1 else ""} for x in out]
