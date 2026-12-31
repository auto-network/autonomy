"""Wiring for asks and the summary page: Settings store, delivery into
sessions, the librarian reviewer, and the page state (summary-view/4)."""
from __future__ import annotations

import asyncio
import concurrent.futures
import contextlib
import contextvars
import functools
import json
import logging
import os
import re
import threading
import time
from typing import Any, Callable
from urllib.parse import quote

from tools.dashboard.plugins.summary import asks, librarian, page_orgs
from tools.dashboard.plugins.summary.entrypoints.schemas import (
    ANSWER_SET_ID, ASK_SET_ID, GENERATION_SET_ID, MESSAGE_REPLY_SET_ID, MESSAGE_SET_ID, PAGE_BACK_SET_ID, PAGE_SET_ID, SAY_SET_ID, SAY_READ_SET_ID, ANSWERING_SET_ID, REQUEST_SET_ID, OVERVIEW_ORG_SET_ID, OVERVIEW_SET_ID, PROJECT_SET_ID, SCHEMA_REVISION, SUCCESSOR_SET_ID, WAITING_SET_ID, WRITER_SET_ID, REVIEW_SET_ID, ATTENTION_SET_ID, AREAS_SET_ID,
)

logger = logging.getLogger(__name__)
MOCK = bool(os.environ.get("DASHBOARD_MOCK"))
MOCK_ORGS = ("autonomy",)          # whose the mock dashboard's data is
DELIVER_TIMEOUT_S = 20
HAND_TIMEOUT_S = 5


# --------------------------------------------------------------------------
# The organizations of the page (page_orgs.py)

def orgs_now() -> page_orgs.Orgs:
    return page_orgs.Orgs(shown=MOCK_ORGS, members=MOCK_ORGS, unattended=MOCK_ORGS) if MOCK else page_orgs.LIST.now()


def shown_orgs() -> tuple[str, ...]:
    """Those the page shows and takes questions from, the operator's own space last."""
    return orgs_now().shown


#: Set while something is looked for that the operator acts on: a store that is
#: busy then raises, where the page would only show less for a moment.
_STRICT: contextvars.ContextVar[bool] = contextvars.ContextVar("summary_read_strictly", default=False)


@contextlib.contextmanager
def reading_strictly():
    token = _STRICT.set(True)
    try:
        yield
    finally:
        _STRICT.reset(token)


def strictly(do):
    with reading_strictly():
        return do()


def org_holding(has, named: str = "") -> str:
    """The organization of the page that has a thing (page_orgs.holding)."""
    with reading_strictly():
        return page_orgs.holding(orgs_now(), has, named)


def _anywhere(find, named: str) -> tuple[str, Any] | None:
    """``(organization, what)`` that *find* knows of an earlier try, in any of
    the operator's organizations, shown or not; None when there was none. Raises
    Unreadable when that can't be told: taken for new, it would be done twice.
    Only for what no organization of the page has: there it is asked alone."""
    got = orgs_now()
    if not got.known or named in got.unreadable:
        raise page_orgs.Unreadable(named or "the list")
    trouble = None if named or got.complete else page_orgs.Unreadable("one of them")
    with reading_strictly():
        for org in (o for o in got.members if not named or o == named):
            try:
                what = find(org)
            except Exception as exc:  # noqa: BLE001
                trouble = page_orgs.Unreadable(org)
                trouble.__cause__ = exc
                continue
            if what:
                return org, what
    if trouble:
        raise trouble
    return None


def card_org(key: str, n: str, named: str = "") -> str:
    """The organization of the card *key*: the one of the page that has it.
    When none has it any more, or two do, the one in which the operator did
    something to it under the number *n* before: that gets its first result."""
    from tools.dashboard.plugins.summary import answers
    svc = ask_service()
    try:
        return org_holding(lambda o: svc.store.get(o, key), named)
    except LookupError:
        found = _anywhere(lambda o: answers.did(svc.answers.get(o, key), n), named) if n else None
        if found:
            return found[0]
        raise


def sent_before(n: str, text: str, named: str = "", messages=None) -> dict | None:
    """The first result of the message their page gave the number *n*, wherever it went."""
    messages = messages or message_service()
    found = _anywhere(lambda o: messages.sent(o, n, text), named) if n else None
    return found[1] if found else None


def why_not(org: str) -> tuple[str, int]:
    """Why a session of *org* can't use the page now, in words, and the status."""
    got = orgs_now()
    if not got.known:
        return "The front page can't read which organizations it shows right now. Try again in a minute.", 503
    if org in got.unreadable:
        return "This organization can't be read right now. Try again in a minute.", 503
    if org in got.not_known_here:
        return "The dashboard doesn't know yet who the operator is in this organization. Ask in your conversation until then.", 403
    if org in got.not_set_up:
        return ("This organization isn't set up yet. A question asked in it could be shown to nobody. The operator finishes setting it up in the "
                "dashboard; ask in your conversation until then.", 403)
    return (f"The front page does not show the {org} organization, so what you send would reach no one. Ask in your conversation as "
            "before; approvals still go through Central.", 403)


def summaries_need() -> str:
    """What is missing before project summaries can be written: ``claude``, the
    sign-in their jobs use, or ''. Accounts that can't be read are not "none":
    then what was read last holds, and before that they count as there."""
    from tools.graph import harness_credentials
    if MOCK:
        return ""
    at, need = _NEEDS[0]
    if time.monotonic() - at >= 60:
        try:
            need = "" if harness_credentials.list_public("claude", strict=True) else "claude"
        except Exception:  # noqa: BLE001 — looked for again at the next asking
            return need
        _NEEDS[0] = (time.monotonic(), need)
    return need


_NEEDS: list[tuple[float, str]] = [(float("-inf"), "")]


_HAD_ONE: set[str] = set()


ASSISTANT_S = 20
_ASSISTANT: tuple[float, bool | None] = (float("-inf"), None)


def assistant_connected(orgs: tuple[str, ...] = ()) -> bool | None:
    """Whether the operator has connected an assistant: an account of one is
    kept in their own store, or shared by one of *orgs*, where a start picks it
    from. None when that can't be told. Nothing else is asked: a sign-in that is
    merely found on the computer isn't connected before they choose it, and
    looking at one goes out to its maker (credential_import)."""
    global _ASSISTANT
    if time.monotonic() - _ASSISTANT[0] >= ASSISTANT_S:
        from tools.graph import harness_credentials as hv
        found: bool | None = bool(os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"))       # a start takes that before any account
        for org in (None, *orgs):
            for harness in hv.HARNESSES:
                try:
                    if found or hv.list_accounts(harness, org=org, strict=True):
                        found = True
                        break
                except Exception:  # noqa: BLE001 — one that can't be read may hold it
                    logger.warning("summary: whether an assistant is connected can't be told", exc_info=True)
                    found = None
        _ASSISTANT = (time.monotonic(), found)
    return _ASSISTANT[1]


#: How soon it is asked again: while a key is missing; while an organization's content is only arriving; some time later still; else.
KEYS_S = {"missing": 3, "arriving": 10, "not here": 60, "": 300}
ARRIVING_S = 600
#: (asked at, the organizations shown then, since when these, what decides the next time, the answer)
_KEYLESS: tuple[float, tuple, float, str, frozenset] = (float("-inf"), (), float("-inf"), "", frozenset())


def without_keys(shown: tuple[str, ...]) -> frozenset:
    """The organizations this computer is in and has no key of its own for yet:
    somebody was let in while they weren't looking, and nothing of the
    organization arrives before one more unlock. The state the profile shows as
    missing; one that is old or due for renewal is not meant. Unknown is none.
    It opens every organization's ledger, so it is asked seldom while nothing is
    missing, and at once when an organization came to the *shown* ones. Then its
    content is often still on its way, and nobody can tell yet whether a key is
    missing: that is asked again soon, and is not "nothing missing"."""
    global _KEYLESS
    if MOCK:
        return frozenset()
    at, before, since, why, known = _KEYLESS
    now = time.monotonic()
    if before != shown:
        since = now
    if before != shown or now - at >= KEYS_S["not here" if why == "arriving" and now - since >= ARRIVING_S else why]:
        try:
            from tools.dashboard import org_storage_delegate
            rows = org_storage_delegate.status(warm=True, now_ms=int(time.time() * 1000))["organizations"]
            known = frozenset(r["org"] for r in rows if r["status"] == "missing")
            why = "missing" if known else "arriving" if any(r["status"] == "unprepared" for r in rows) else ""
        except Exception:  # noqa: BLE001
            logger.warning("summary: which organizations lack a key here can't be told", exc_info=True)
            known, why = frozenset(), "arriving"
        _KEYLESS = (now, shown, since, why, known)
    return known


SIGN_IN_S = {"named": 2, "copying": 10, "": 60}
#: when it was asked, of which organizations, why it is asked again when, the answer
_SIGN_IN: tuple[float, tuple, str, tuple] = (float("-inf"), (), "", ())


def sign_in_again(shown: tuple[str, ...], joining: bool = False) -> tuple[str, ...]:
    """The *shown* organizations that came to this computer after the last
    sign-in here: the person's other computers don't see its sessions until one
    more. Nothing while an organization is still being *joined*, or while one of
    these isn't complete here yet; both are said first. It opens every
    organization's ledger, so the answer is kept: for seconds while something is
    named, so that the line goes by itself, and for a minute otherwise."""
    global _SIGN_IN
    if MOCK or joining:
        return ()
    at, before, why, known = _SIGN_IN
    now = time.monotonic()
    if before != shown or now - at >= SIGN_IN_S[why]:
        try:
            from tools.dashboard import org_first_copy, org_sync_channels
            waiting = org_sync_channels.waiting_for_sign_in()
            known = tuple(o for o in shown if o in waiting)
            why = "named" if known else ""
            if any(org_first_copy.incomplete(o) for o in known):
                known, why = (), "copying"
        except Exception:  # noqa: BLE001 — a line less, never a page less
            logger.warning("summary: which organizations wait for a sign-in can't be told", exc_info=True)
            known, why = (), ""
        _SIGN_IN = (now, shown, why, known)
    return known


def setup_left(orgs: list[dict]) -> dict | None:
    """What the page says of a set-up that isn't through, only where it can
    name what is missing: nobody has ever had a session here, and no assistant
    is connected, so none can start. {open: the set-up was never finished};
    None otherwise.

    A missing finish alone says nothing. No machine from before that record has
    one, nor has one whose owner founded an organization and went to work, and
    neither may be told that something is unfinished."""
    if MOCK or not orgs or any(o.get("sessions") != "none" for o in orgs) \
            or assistant_connected(tuple(o["id"] for o in orgs if o["id"] != PERSONAL)) is not False:
        return None
    try:
        from tools.dashboard import onboarding_state
        return {"open": not onboarding_state.finished()}
    except Exception:  # noqa: BLE001 — that no assistant is connected is true all the same
        logger.warning("summary: the record of the set-up is unreadable", exc_info=True)
        return {"open": False}


def never_a_session(org: str) -> bool:
    """Whether it is known that no session has ever run for *org*. A session
    leaves an entry in the organization's store with its transcript, and a
    record on its machine. A start that failed was none (the rule of
    dao/sessions._failed_start_row's list: FAILED, and no transcript); one that
    is starting, or being cleaned up after it failed, is one for now. Unreadable, or another machine of theirs that
    may have had one, is not "never". One that ran is enough for good, so this
    is asked no more then."""
    if MOCK or org in _HAD_ONE:
        return False
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
    from tools.graph import settings_ops
    from tools.network import fleet_roster
    try:
        # No entry at all is a machine that never joined others. The roster says None to that and to an error alike.
        if fleet_roster.load_entries(org=None) and len(session_presence._active_roster() or ("?", "?")) > 1:
            return False
        db = settings_ops._open_read(org)
        try:
            had = db.conn.execute("SELECT 1 FROM sources WHERE type='session' LIMIT 1").fetchone() is not None
        finally:
            db.close()
        starting = False
        for row in () if had else map(dict, dashboard_db.get_conn().execute("SELECT * FROM tmux_sessions")):
            state, transcript = derive_lifecycle_state(row), row.get("session_uuid") or row.get("jsonl_path")
            if (session_presence.session_org(row) or PERSONAL) != org or state == "FAILED" and not transcript:
                continue
            if transcript or state == "ACTIVE":
                had = True
            else:                               # LAUNCHING, or the STOPPING a failed start goes through: it may be none yet
                starting = True
    except Exception:  # noqa: BLE001
        logger.debug("summary: whether %s ever had a session can't be read", org, exc_info=True)
        return False
    if had:
        _HAD_ONE.add(org)
    return not (had or starting)


def no_project_yet(org: str) -> bool:
    """Whether it is known that *org* has no project: none on record, and no
    group of the session board, which projects are made from, has a session of
    it. A session on the board nobody here knows may be one of its own, so then
    it isn't known; nor when anything can't be read."""
    if MOCK:
        return False
    from tools.dashboard import session_board_settings
    from tools.dashboard.dao import dashboard_db
    try:
        with reading_strictly():
            if status_service().load(org):
                return False
            for member in {m["session"] for g in session_board_settings.list_groups() for m in g.get("members") or [] if m.get("session")}:
                name = session_board_settings.local_name(member)
                if _member_org(org, member) == org or not name or dashboard_db.get_session(name) is None:
                    return False
    except Exception:  # noqa: BLE001
        logger.debug("summary: whether %s has a project can't be read", org, exc_info=True)
        return False
    return True


def own_place() -> str:
    """Where the dashboard files a card about the operator's own account: their
    own space, which no other member reads. Where the page doesn't show that,
    the first it does; '' when it shows none."""
    shown = shown_orgs()
    return PERSONAL if PERSONAL in shown else shown[0] if shown else ""


# --------------------------------------------------------------------------
# Store

#: What one page load has read so far, or None outside one. Every read checks
#: every row's signature, and one load used to read the questions 13 times.
_LOAD: contextvars.ContextVar[dict | None] = contextvars.ContextVar("summary_page_load", default=None)


def one_load(fn):
    """Each set is read once for the whole call, so the page is also built from
    one moment. For building the page only: a caller that writes must read anew."""
    @functools.wraps(fn)
    def wrapped(*args, **kwargs):
        token = _LOAD.set({})
        try:
            return fn(*args, **kwargs)
        finally:
            _LOAD.reset(token)
    return wrapped


#: Fields that repeat the last part of the row's key. The key wins on every
#: read, so the two can never disagree about which question or revision it is.
KEY_FIELDS = {ASK_SET_ID: ("ask_id", str), OVERVIEW_SET_ID: ("rev", int), GENERATION_SET_ID: ("gen", int)}


def key_wins(set_id: str, key: str, payload: dict) -> dict:
    if set_id not in KEY_FIELDS:
        return payload
    name, kind = KEY_FIELDS[set_id]
    try:
        return {**payload, name: kind(key.rsplit(":", 1)[1])}
    except (IndexError, ValueError):
        return payload                      # not a key this plugin writes


PERSONAL = page_orgs.PERSONAL


def _personal_rows(set_id: str, clause: str, params: tuple) -> list[dict]:
    """The rows of *set_id* in the operator's own space, oldest first; for
    :func:`own_rows` and nothing else.

    Rows there are unsigned by design: the store has no ledger and no other
    member, and it syncs between the operator's own machines only. What keeps a
    session from writing one is ``@written_by("dashboard")``, so a set without
    it is refused here. A signed row is not something this dashboard writes
    there, and is left out. This is no rule for an organization's store that
    has no ledger: its rows wait until it is founded."""
    from tools.graph import settings_ops
    from tools.graph.schemas.registry import declared_writer
    if declared_writer(set_id) != "dashboard":
        raise RuntimeError(f"{set_id} is not written by the dashboard alone, so it isn't read from the operator's own space")
    db = settings_ops._open_read(PERSONAL, set_id)
    try:
        cur = db.conn.execute("SELECT * FROM settings WHERE set_id=? AND deprecated=0 AND signature IS NULL AND " + clause
                              + " ORDER BY created_at ASC, rowid ASC", (set_id, *params))
        names = [c[0] for c in cur.description]
        return [dict(zip(names, row)) for row in cur.fetchall()]
    finally:
        db.close()


#: Where a row of a set names a session. The address is read as it is written
#: today (addresses.now), so whoever compares two of them needs no rule for it.
ADDRESSED = {ASK_SET_ID: ("session_ref",), MESSAGE_SET_ID: ("to", "named"), MESSAGE_REPLY_SET_ID: ("to",), SUCCESSOR_SET_ID: ("ref", "to"),
             ANSWERING_SET_ID: ("session",), SAY_SET_ID: ("ref",), REQUEST_SET_ID: ("session_ref", "named_by")}


def _today(set_id: str, row: dict) -> dict:
    from tools.dashboard.plugins.summary import addresses
    for k in ADDRESSED.get(set_id, ()):
        if row.get(k):
            row[k] = addresses.now(row[k])
    if set_id == MESSAGE_SET_ID and row.get("comment"):         # whom it was offered to, and who took it
        c = row["comment"] = dict(row["comment"])
        if c.get("offered"):
            c["offered"] = [{**o, "ref": addresses.now(o["ref"])} for o in c["offered"]]
        if c.get("taken"):
            c["taken"] = {**c["taken"], "ref": addresses.now(c["taken"]["ref"])}
    return row


def _declared(row: dict, payload: dict) -> dict:
    """*payload* as every other read of Settings gives it: with the schema's
    defaults, and without a field this version doesn't declare. A later version
    may have written one; carried along, it had every write of that row refused
    here, so that a message was sent and never noted as sent, and sent again.
    What this version then writes doesn't have that field any more."""
    from tools.graph import settings_ops
    at = row["set_id"], int(row["schema_revision"])
    return settings_ops._drop_undeclared_fields(*at, settings_ops._apply_declared_defaults(*at, payload))


#: The rows whose key begins with a subject and a colon, as a range: the index
#: goes straight to them, where comparing the key's beginning reads the whole set.
_UNDER = '"key" >= ? AND "key" < ?'


def _under(subject: str) -> tuple[str, str]:
    return subject + ":", subject + ";"         # the character after the colon


def own_rows(org: str, set_id: str, key_prefix: str | None = None,
             key: str | None = None, strict: bool = False, only: tuple[str, tuple] | None = None) -> list[tuple[str, dict]]:
    """``[(key, payload)]`` of live base rows of *set_id* in *org* that this
    dashboard's operator signed (its delegate writes them in process).

    Two different protections, against two different writers:

    * A session on THIS dashboard: only ``@written_by("dashboard")`` on the
      sets stops it. A generic Settings write (``graph set add``) is signed
      with this dashboard's own delegate, which resolves to the operator, so
      this filter would NOT drop such a row.
    * Another member's machine: org sync replicates the rows it wrote, signed
      by that member's delegate; this filter drops them (the jobs.py rule),
      so they are never shown or delivered here.

    The operator's own space has no ledger and no other member: see
    :func:`_personal_rows`.

    Fails closed: no ledger, no persona, or a bad signature reads as absent.
    ``only`` (an SQL condition and its values) leaves rows out before their
    signatures are checked, which is what a read costs (about 1 ms each). It
    can only narrow: a row it lets through is checked like any other.

    With ``strict`` an unreadable store raises instead: a caller that counts
    rows against a limit must not take "unreadable" for "none"."""
    strict = strict or _STRICT.get()
    load = _LOAD.get()
    memo = (org, set_id, key_prefix, key, only)
    if load is not None and memo in load:
        return [(k, dict(p)) for k, p in load[memo]]
    from tools.dashboard import jobs
    clause, params = "supersedes IS NULL AND excludes IS NULL", ()
    if key is not None:
        clause, params = clause + ' AND "key"=?', (key,)
    elif key_prefix:
        clause, params = f"{clause} AND {_UNDER}", _under(key_prefix)
    if only is not None:
        clause, params = f"{clause} AND ({only[0]})", (*params, *only[1])
    try:
        if org == PERSONAL:
            ours = _personal_rows(set_id, clause, params)
        else:
            genesis, rows = jobs._read_rows(org, set_id, clause, params)
    except Exception:  # noqa: BLE001 — unreadable or unsigned store: nothing is acted on
        if strict:
            raise
        logger.warning("summary: %s in %s unreadable as signed rows", set_id, org, exc_info=True)
        return []
    if org != PERSONAL:                     # not in the try: who the operator is there, unreadable, must not read as "no cards"
        operator = jobs.operator_persona(genesis)
        if strict and operator is None:
            raise RuntimeError(f"no operator persona to verify {set_id} in {org} against")
        ours = [row for row, persona, _by_persona in rows if operator is not None and persona == operator]
    latest: dict[str, dict] = {}
    for row in ours:
        latest[row["key"]] = _today(set_id, key_wins(set_id, row["key"], _declared(row, jobs._payload(row))))        # oldest first: the last one wins
    out = sorted(latest.items())
    if load is not None:
        load[memo] = out
        return [(k, dict(p)) for k, p in out]
    return out


CLOCK_WAIT_S = 3.0


def write_row(set_id: str, revision: int, key: str, row: dict, *, org: str) -> None:
    """One Settings write, waiting out a clock that is a little behind.

    The sync engine refuses a machine's own write while its clock is behind a
    row it has received (WatermarkError; seen with clocks two seconds apart,
    2026-12-22). For the operator that would read "That didn't send" over a few
    milliseconds, so it is tried again for a moment. Refused for longer, it
    fails and is said so.

    An organization's row that can't be signed now is refused before anything
    is written (settings_ops.SettingsUnsigned): :func:`own_rows` would not see
    it, and it would have taken the place of the signed one."""
    from tools.dashboard import clock_wait
    from tools.graph import settings_ops

    def write() -> None:
        with settings_ops.signed_only():
            settings_ops.write_by_key(set_id, revision, key, row, org=org)
    clock_wait.write(write, wait_s=CLOCK_WAIT_S)


def ready(org: str) -> None:
    """Raises SettingsUnsigned when nothing can be written for *org* now. Asked
    before something leaves this machine that a row has to record: an answer
    delivered and not noted as such is delivered again."""
    from tools.graph import settings_ops
    why = settings_ops.signature_missing(org)
    if why:
        raise settings_ops.SettingsUnsigned(org, "", "", why)


def why_not_saved(exc: Exception) -> str:
    """The word for a refused write: ``locked`` only when it is known that the
    operator's vault is, else ``unsaved``."""
    from tools.graph import settings_ops
    return "locked" if getattr(exc, "reason", "") == "no_signer" and not settings_ops.personal_delegate_audited_is_warm() else "unsaved"


def not_writable(org: str) -> str:
    """"" when *org* can be written now, else why not, for the log."""
    if MOCK:
        return ""
    try:
        ready(org)
        return ""
    except Exception as exc:  # noqa: BLE001 — a store that can't be opened can't be written either
        return why_not_saved(exc) + f" ({getattr(exc, 'reason', '') or type(exc).__name__})"


#: What the page can show and the loop can act on is at most this old, or still
#: open: a week, and a day for clocks and late syncs.
CURRENT_DAYS = 8


def _changed_since(days: float = CURRENT_DAYS) -> str:
    """The oldest time that counts, by the hour, so one load asks one question."""
    return time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(time.time() - days * 86400))


def _among(keys) -> tuple[str, tuple]:
    return '"key" IN (SELECT value FROM json_each(?))', (json.dumps(sorted(keys)),)


class SettingsAskStore:
    def current(self, org: str) -> list[tuple[str, dict]]:
        """The cards that are open, unfinished, or changed within the week on
        either side. The database passes over the finished ones before that, at
        about 10 microseconds each where reading one takes a millisecond. Only
        what is known to be finished: a card in any other shape is read."""
        since = _changed_since()
        return own_rows(org, ASK_SET_ID, only=(
            "updated_at >= ? OR json_extract(payload, '$.state', '$.answer.delivery', '$.answer.work.pending')"
            """ NOT IN ('["answered","delivered",null]', '["withdrawn",null,null]', '["decided",null,null]')"""
            ' OR "key" IN (SELECT "key" FROM settings WHERE set_id = ? AND updated_at >= ?)', (since, ANSWER_SET_ID, since)))

    def rows(self, org: str, prefix: str | None = None) -> list[tuple[str, dict]]:
        return own_rows(org, ASK_SET_ID, key_prefix=prefix)

    def of_session(self, org: str, subject: str, session: str) -> list[tuple[str, dict]]:
        """What the session *subject* asked, and what *session* took over from others."""
        return own_rows(org, ASK_SET_ID, only=(f"({_UNDER}) OR json_extract(payload, '$.adopted_by') = ?", (*_under(subject), session)))

    def get(self, org: str, key: str) -> dict | None:
        found = own_rows(org, ASK_SET_ID, key=key)
        return dict(found[0][1]) if found else None

    def write(self, org: str, key: str, row: dict) -> None:
        write_row(ASK_SET_ID, SCHEMA_REVISION, key, row, org=org)

    def ready(self, org: str) -> None:
        ready(org)


class SettingsAnswers:
    """The operator's side of each card (answers.py)."""

    def all(self, org: str) -> dict[str, dict]:
        return dict(own_rows(org, ANSWER_SET_ID))

    def some(self, org: str, keys) -> dict[str, dict]:
        return dict(own_rows(org, ANSWER_SET_ID, only=_among(keys)))

    def get(self, org: str, key: str) -> dict | None:
        found = own_rows(org, ANSWER_SET_ID, key=key)
        return dict(found[0][1]) if found else None

    def write(self, org: str, key: str, row: dict) -> None:
        write_row(ANSWER_SET_ID, SCHEMA_REVISION, key, row, org=org)


def validate_row(schema: type, row: dict) -> None:
    """What a Settings write checks on a payload: declared fields only, then
    the schema's own validation. In-memory stores call it so they fail where
    Settings would."""
    from tools.graph.schemas.registry import enforce_declared_fields
    enforce_declared_fields(schema, dict(row))
    schema.validate(dict(row))


class MemoryAskStore:
    """In-process store for the mock dashboard and tests. It validates every
    row against the schema exactly as Settings would, so a field the code
    writes but the schema does not declare fails here too (2026-12-22: six
    undeclared fields reached the live dashboard because this store did not)."""

    def __init__(self) -> None:
        self._rows: dict[tuple[str, str], dict] = {}
        self._lock = threading.Lock()

    def rows(self, org, prefix=None):
        with self._lock:
            return [(k, dict(v)) for (o, k), v in sorted(self._rows.items())
                    if o == org and (prefix is None or k.startswith(prefix + ":"))]

    def get(self, org, key):
        with self._lock:
            v = self._rows.get((org, key))
            return dict(v) if v else None

    def write(self, org, key, row):
        from tools.dashboard.plugins.summary.entrypoints.schemas import SessionAskV1
        validate_row(SessionAskV1, row)
        with self._lock:
            self._rows[(org, key)] = dict(row)


# --------------------------------------------------------------------------
# Delivery: the same paths the composer uses

_LOOP: asyncio.AbstractEventLoop | None = None


def bind_loop(loop: asyncio.AbstractEventLoop) -> None:
    global _LOOP
    _LOOP = loop


def _run(coro, timeout: float = DELIVER_TIMEOUT_S):
    if _LOOP is None:
        coro.close()
        raise RuntimeError("summary runtime has no event loop")
    return asyncio.run_coroutine_threadsafe(coro, _LOOP).result(timeout)


def machine_label() -> str:
    """This machine in the address of a session (addresses.py). Not for people:
    vault_open_central.this_machine_label is what an approval shows."""
    try:
        from tools.dashboard.plugins.summary import addresses
        from tools.dashboard.vault_open_central import this_machine_itself
        return addresses.here() or this_machine_itself()
    except Exception:  # noqa: BLE001
        return "local"


async def _deliver_async(session_ref: str, message: str, client_id: str) -> bool:
    from tools.dashboard import remote_api
    from tools.dashboard.plugins.summary import addresses
    name, target = session_ref.partition("@")[0], addresses.at(session_ref)
    if target is None:
        from tools.dashboard import tmux_route
        from tools.dashboard.tmux_send import tmux_send
        try:
            if _starting(name) or not tmux_route.deliverable(name):     # what is typed while it starts is lost
                return False
        except Exception:  # noqa: BLE001
            return False
        await tmux_send(name, message)
        return True
    if target[0] == "unknown":
        return False
    status, _data, _record = await remote_api.call_json(
        target, "POST", "/api/session/send", {"tmux_session": name, "message": message, "client_id": client_id})
    return status is not None and 200 <= status < 300


async def _hand_async(session_ref: str, org: str, key: str, row: dict) -> bool:
    from tools.dashboard import remote_api
    from tools.dashboard.plugins.summary import addresses
    target = addresses.at(session_ref)
    if target is None or target[0] == "unknown":            # its row is in this machine's own store, or nobody is there
        return False
    status, _data, _record = await remote_api.call_json(
        target, "POST", "/api/summary/message/arrived", {"org": org, "key": key, "row": row}, timeout=HAND_TIMEOUT_S)
    return status == 200


def hand(session_ref: str, org: str, key: str, row: dict) -> bool:
    """Give what the operator wrote to the session's machine ahead of its sync,
    so the session can answer as soon as it reads it."""
    return False if MOCK else bool(_run(_hand_async(session_ref, org, key, row)))


def session_ended(name: str) -> bool:
    """True only when this machine knows the session is not running. A
    session this machine cannot see is not assumed to have ended."""
    if MOCK:
        try:
            with open(os.environ.get("SUMMARY_MOCK_LIVE_FILE", "/tmp/summary-mock-live.txt")) as fh:
                return name not in fh.read().split()
        except OSError:
            return True
    try:
        from tools.dashboard import tmux_route
        from tools.dashboard.dao import dashboard_db
        row = dashboard_db.get_session(name)
        if row is None:
            return False
        return not tmux_route.deliverable(name)
    except Exception:  # noqa: BLE001
        return False


def deliver(session_ref: str, message: str, client_id: str) -> bool:
    if MOCK:
        # Mock dashboard only: sessions listed in this file count as running.
        try:
            with open(os.environ.get("SUMMARY_MOCK_LIVE_FILE", "/tmp/summary-mock-live.txt")) as fh:
                return session_ref.partition("@")[0] in fh.read().split()
        except OSError:
            return False
    try:
        return bool(_run(_deliver_async(session_ref, message, client_id)))
    except Exception:  # noqa: BLE001 — unreachable is "not delivered", never a crash
        logger.info("summary: delivery to %s failed", session_ref, exc_info=True)
        return False


def notify(session_ref: str, text: str) -> bool:
    return deliver(session_ref, "[Summary librarian] " + text, "")




def reviewer(org: str):
    """Who reads *org*'s questions before they are shown, by ``review_on``.
    None: the fixed checks alone, first of all while the setting can't be read:
    it may say that the text is not for the default provider. Then, without the
    organization's own key: another's never pays for its questions, and without
    one nothing is sent at all."""
    if MOCK:
        return None
    try:
        cfg = librarian.service().store.config(strict=True)
    except Exception:  # noqa: BLE001
        logger.warning("summary: who reviews questions is unreadable; no model is asked", exc_info=True)
        return None
    try:
        credential = librarian.key_of(org, str(cfg.get("credential") or ""))
        if credential and not librarian._credential_fn(credential)():
            return None
        openrouter = librarian.build_renderer(str(cfg["delta_model"]), str(cfg["delta_endpoint"]), credential)
    except Exception:  # noqa: BLE001 — a key that can't be looked up is like none, for every kind of review
        logger.warning("summary: the key for %s's reviews can't be looked up; no model is asked", org, exc_info=True)
        return None
    on = cfg.get("review_on") or "openrouter"
    if on not in ("compare", "plan"):
        return openrouter
    from tools.dashboard.plugins.summary import activity, plan_review
    if on == "plan":
        return plan_review.PlanRenderer()
    return plan_review.SideBySide(openrouter, plan_review.PlanRenderer(), activity.record_comparison,
                                  on_plan=activity.record_plan_call) if openrouter else None


def _reserve_review(budget):
    """One question review: within the organization's daily budget, and within
    how often reviews may start at all (agents/use_gate.py)."""
    def reserve(org: str, **keep) -> tuple[bool, str]:
        from agents import use_gate
        ok, why = budget.reserve(org, **keep)
        if not ok:
            return ok, why
        admission = use_gate.admit(use_gate.QUESTION_REVIEW_USE, org=org, kind="call")
        return admission.allowed, "" if admission.allowed else f"question reviews are stopped; {admission.reason}"
    return reserve


def _act_on_answer(action: dict, option: str | None) -> dict | None:
    """Carry out the operator's answer to a card the dashboard filed. Returned
    words replace what the option promised."""
    from tools.dashboard.plugins.summary import answering
    if action.get("kind") == answering.KIND:
        return answering_service().on_answer(action, option)
    from tools.dashboard import mail_watch, openrouter_usage, use_control
    if action.get("kind") == openrouter_usage.CARD_ACTION:
        return                                  # done on OpenRouter's site; the next reading shows it
    if action.get("kind") == mail_watch.CARD_ACTION:
        return mail_watch.on_card_answer(action, option)
    use_control.on_card_answer(action, option)


_ASKS: asks.AskService | None = None


def _finder():
    from tools.dashboard.plugins.summary import previews

    def peers() -> dict[str, str]:
        from tools.dashboard import fleet_machines
        mine, roster, names, _last = fleet_machines._context()
        return {fleet_machines._label(pub, roster, names): pub for pub in sorted(roster)
                if mine is None or pub != mine.machine_pub}
    return previews.Finder(here=machine_label, peers=peers, run=lambda coro: _run(coro, timeout=previews.LOOKUP_TIMEOUT_S + 2))


def _file_there(org: str, ref: str, path: str) -> bool | None:
    """A file in the output folder of a session of *org*, on the machine that has it."""
    from tools.dashboard import remote_api, server, session_address
    name, _, machine = ref.partition("@")
    if not server._TMUX_NAME_RE.match(name) or ".." in path.split("/"):
        return False
    if (not machine or machine.lower() == machine_label().lower()) and server._resolve_session_output(name, path) is not None:
        return session_is_of(org, name)
    found = _run(session_address.locate(ref), timeout=previews_timeout())
    for place in found.places:
        if place.here:
            continue                            # looked at above

        async def ask(place=place):
            record, pieces = await remote_api.call((remote_api.FLEET, place.machine_pub), "GET", f"/api/session/{quote(name)}/output/{quote(path)}",
                                                   timeout=previews_timeout() - 2, acting_org=org)
            if pieces is not None:
                await pieces.cancel()           # that it is there is enough
            return int((record.get("result") or {}).get("status") or 0) if record.get("ok") else 0
        status = _run(ask(), timeout=previews_timeout())
        if status in (200, 206):
            return True
        if status != 404:
            return None
    return None if found.unanswered else False


def previews_timeout() -> float:
    from tools.dashboard.plugins.summary import previews
    return previews.LOOKUP_TIMEOUT_S + 2


def _page_there(_org: str, path: str) -> bool:
    from starlette.routing import Match
    from tools.dashboard import server
    scope = {"type": "http", "method": "GET", "path": path, "root_path": "", "headers": [], "query_string": b""}
    return path == "/" or any(r.matches(scope)[0] is Match.FULL for r in server.app.routes)


def _session_there(_org: str, ref: str) -> bool | None:
    from tools.dashboard import session_address
    found = _run(session_address.locate(ref), timeout=previews_timeout())
    return True if found.places else None if found.unanswered else False


def _note_there(org: str, note: str) -> bool:
    from tools.graph import ops
    return bool(ops.get_source(note, org=org))


def _task_there(org: str, task: str) -> bool:
    return task in _read_task_statuses(org, [task])


def _design_there(org: str, design: str, query: str) -> bool:
    from urllib.parse import parse_qs
    return _finder().find(org, {"id": design.lower(), "path": "", "machine": (parse_qs(query).get("machine") or [""])[0]}) is not None


def _attachment_there(org: str, attachment: str) -> bool:
    from tools.graph import ops
    return ops.get_attachment(attachment, org=org) is not None


def link_trouble(org: str, link: Any) -> str:
    """Why the operator can't open the link a session offers for a card; '' when they can, or when it can't be told."""
    href = str(link.get("href") or "").strip() if isinstance(link, dict) else ""
    from tools.dashboard.plugins.summary import openable, updates
    if MOCK or not href or not updates.safe_href(href):         # what isn't an address at all is said where the words are checked
        return ""
    return openable.trouble(org, href, {"file": _file_there, "attachment": _attachment_there, "page": _page_there, "note": _note_there,
                                        "task": _task_there, "session": _session_there, "design": _design_there})


def refresh_previews(org: str) -> None:
    """The designs on every card of the page, whichever machine owns it: each
    dashboard looks for itself and writes nothing."""
    import time as _time
    now = _time.time()
    ask_service().refresh_previews(org, wanted=lambda r: on_page(r, now))


def owner_target(key: str, row: dict) -> tuple[str, str] | None:
    """The other machine that writes this card, as a remote API target."""
    from tools.dashboard import remote_api, session_presence
    tag = row.get("owner") or key.partition(":")[0].rpartition("@")[2]
    pub = next((p for p, mid in (session_presence._active_roster() or {}).items() if tag and mid.startswith(tag)), None)
    return (remote_api.FLEET, pub) if pub else None


async def tell_owner(org: str, key: str, op: dict) -> bool:
    """Hand what the operator just did to the machine that owns the card, so it
    acts now instead of when the row syncs. Best effort: the row is saved, and
    that machine carries it out when it arrives either way."""
    from tools.dashboard import remote_api
    try:
        row = await asyncio.to_thread(ask_service().store.get, org, key)
        target = await asyncio.to_thread(owner_target, key, row or {})
        if target is None:
            return False
        status, _data, _record = await remote_api.call_json(
            target, "POST", "/api/summary/answer/arrived", {"org": org, "ask": key, "op": op}, timeout=DELIVER_TIMEOUT_S)
        return status == 200
    except Exception:  # noqa: BLE001
        logger.info("summary: %s not told now; it syncs", key, exc_info=True)
        return False


def ask_service() -> asks.AskService:
    global _ASKS
    if _ASKS is None:
        store = MemoryAskStore() if MOCK else SettingsAskStore()
        from tools.dashboard.plugins.summary import activity
        _ASKS = asks.AskService(store, notify=notify, deliver=deliver, reviewer=reviewer,
                                on_review=(lambda **kw: None) if MOCK else activity.record_review,
                                on_call=None if MOCK else activity.record_call,
                                reserve=_reserve_review(activity.ReviewBudget(asks.REVIEWS_PER_DAY)),
                                act=_act_on_answer,
                                designs=None if MOCK else _finder().find, here=machine_label,
                                answers=None if MOCK else SettingsAnswers(),
                                tag=None if MOCK else lambda: librarian.machine_tag())
        from tools.dashboard.plugins.summary import better
        _ASKS.remark = _remark
        _ASKS.better_asked = lambda org, key: [r["id"] for r in better.requests(message_service(), org).get(key, [])]
    return _ASKS


def _remark(org: str, key: str, row: dict, op: dict) -> None:
    """Their own words, taken back as an answer, stay on the card as a message
    (AskService.revert). Its number is the answer's own time: whatever sends it
    again finds the first."""
    from tools.dashboard.plugins.summary import attached, updates
    text, files = op.get("text") or "", op.get("files")
    message_service().send(org, to=row["session_ref"], text="" if files and text == attached.words(files) else text, files=files, by=op.get("by") or "operator",
                           machine_tag=librarian.machine_tag(), n=f"taken back {key} {op['at']}",
                           place={"kind": "card", "ref": key, "about": updates.clip(op.get("asked") or row["ask"], 118), "taken_back": op["at"],
                                  **({"withdrawn": True} if row.get("state") == "withdrawn" else {})})


_RECHECKS = None


def rechecks_on() -> bool:
    """The operator's switch. Read here and not through the store's config(),
    which answers with the defaults when it can't be read: a switch that is
    off must not count as on then. Unreadable = nobody is messaged."""
    from tools.dashboard.plugins.summary.entrypoints.schemas import CONFIG_KEY, CONFIG_SET_ID
    from tools.graph import settings_ops
    try:
        row = settings_ops.read_set_key(CONFIG_SET_ID, CONFIG_KEY, org="personal", peers=[])
    except Exception:  # noqa: BLE001
        logger.warning("summary: the switch of the rechecks is unreadable; nobody is asked", exc_info=True)
        return False
    return ((row or {}).get("payload") or {}).get("rechecks") is not False


def rechecks():
    """Asks the sessions of this machine whether their open questions still need an answer."""
    global _RECHECKS
    if _RECHECKS is None:
        from tools.dashboard.plugins.summary import recheck
        _RECHECKS = recheck.Rechecks(ask_service(), look=_recheck_look,
                                     on=rechecks_on)
    return _RECHECKS


_SEEN = None


def seen_book():
    global _SEEN
    if _SEEN is None:
        from tools.dashboard.plugins.summary import seen
        _SEEN = seen.SeenBook(seen.MemorySeenStore() if MOCK else seen.SettingsSeenStore())
    return _SEEN


def on_page(row: dict, now: float) -> bool:
    """Open questions, and answered ones until dismissed or a week old."""
    from tools.dashboard.plugins.summary import better
    return (row.get("state") in ("shown", "answered") or better.being_read(row)) and not asks.gone(row, now, RECEIPT_DAYS)


def _newest(org: str, key: str) -> str:
    """When *key* last changed in *org*; '' when it isn't on the page there."""
    import time as _time
    if key.startswith("msg:"):
        row = message_service().message(org, key[4:])
        return row["replies"][-1]["at"] if row and row.get("replies") else ""
    if key.startswith("say:"):
        session, _, on = key[4:].partition(":")
        row = say_service().store.get(org, session) or {}
        place = "overview" if on == "overview" else on.partition("/")[2]
        return next((x["at"] for x in reversed(row.get("lines") or []) if x["on"] == place), "")
    if key.startswith(STATUS_SEEN):
        return (page_projects(org).get(key[len(STATUS_SEEN):]) or {}).get("status_at") or ""
    row = ask_service().card(org, key)
    return asks.updated_at(row) if row and on_page(row, _time.time()) else ""


def mark_seen(key: str, at: str, named: str = "") -> bool:
    """The operator saw *key* as it was at *at*. False for a card that is not
    on the page; Unclear when two organizations have it. Never later than the
    card's newest change, so a wrong clock or a made-up time cannot hide what
    comes next."""
    try:
        org = org_holding(lambda o: _newest(o, key), named)
    except LookupError as exc:
        if type(exc) is not LookupError:        # not "it isn't there": two have it, or it can't be told
            raise
        return False
    if asks._ts(at):
        seen_book().mark(section_mark(key, org) if key.startswith("status:") else key, min(at, _newest(org, key)))
    return True


LOOKED = "looked:"                      # + the mark of a card: when it last lay on top before the operator's eyes


def mark_looked(key: str, named: str = "") -> bool:
    """A card lay on top, in view, long enough to be looked at: the order of the
    cards goes by it, on every device. The time is this machine's, not the
    page's. A section's list of what was asked for has no row of its own, so it
    counts for the organization the page names."""
    if key.startswith("asked:"):
        if not named or named not in orgs_now().members or len(key) > 120:
            return False
        org = named
    elif key.startswith(("msg:", "say:")):
        return False
    else:
        try:
            org = org_holding(lambda o: _newest(o, key), named)
        except LookupError as exc:
            if type(exc) is not LookupError:
                raise
            return False
    seen_book().mark(LOOKED + (section_mark(key, org) if key.startswith(("status:", "asked:")) else key), asks.now_iso())
    return True


def section_mark(key: str, org: str) -> str:
    """The mark of a section's card. "Other work", and a project two
    organizations take part in, have the same key in each."""
    return f"{key}@{org}"


def section_seen(seen: dict[str, str] | None, key: str, org: str) -> str:
    """The mark as it is written now, or as it was before it named the organization."""
    return max((seen or {}).get(section_mark(key, org)) or "", (seen or {}).get(key) or "")


LIVE_CARDS_S = 8
_LIVE_CARDS: tuple[float, list[dict]] = (float("-inf"), [])


def live_cards_recent() -> list[dict]:
    """live_cards(), read at most every few seconds: the page asks every two
    while something runs, and each read verifies every row's signature."""
    global _LIVE_CARDS
    import time as _time
    if _time.monotonic() - _LIVE_CARDS[0] >= LIVE_CARDS_S:
        _LIVE_CARDS = (_time.monotonic(), live_cards())
    return _LIVE_CARDS[1]


def live_cards(now: float | None = None) -> list[dict]:
    """``[{key, org, session_ref, live_from}]``: the cards a ring may light.

    Only a card that is ``working``. One that names a source is lit by that.
    A session's test run says nothing about which answer it is for, so without
    a named source it lights only the card the session last reported on."""
    import time as _time
    now = _time.time() if now is None else now
    out: list[dict] = []
    latest: dict[str, tuple[str, str, dict]] = {}
    for org in shown_orgs():
        for key, row in ask_service().current(org):
            if not row.get("session_ref") or not on_page(row, now) or asks.card_state(row) != "working":
                continue
            card = {"key": key, "org": org, "session_ref": row["session_ref"],
                    "live_from": row["answer"]["work"].get("live_from") or {}}
            if card["live_from"]:
                out.append(card)
            mark = (row["answer"].get("reported_at") or "", key, card)
            if mark[:2] > latest.get(row["session_ref"], ("", "", {}))[:2]:
                latest[row["session_ref"]] = mark
    out += [{**card, "live_from": {"source": "tests", "ref": {}}} for _at, _k, card in latest.values() if not card["live_from"]]
    return out


def live_here() -> dict[str, dict]:
    """``{card: {kind, done, total, label}}`` of the cards whose session runs on
    this machine, each read from its source here, where its data is."""
    from tools.dashboard import live_sources
    out = {}
    for c in live_cards_recent():
        name = _here(c["session_ref"])
        if not name:
            continue
        got = live_sources.reader.read(c["live_from"], c["org"], name)
        if got:
            out[c["key"]] = got
    return out


# --------------------------------------------------------------------------
# Projects and their status cards (projects.py); off until switched on

STATUS_SEEN = "status:p-"              # the page's id for a project's status card
_STATUS = None


def status_mode() -> str:
    """off | manual | on. "on" (unattended) also needs the start limits every
    kind of unattended work shares (agents.use_gate, auto-mxvol); without
    them it means "manual"."""
    import importlib.util
    mode = str(librarian.service().store.config().get("status_mode") or "off")
    if mode == "on" and importlib.util.find_spec("agents.use_gate") is None:
        return "manual"
    return mode if mode in ("manual", "on") else "off"


def _records(set_id: str):
    """(load, save) of one of the status librarian's sets."""
    def load(org: str) -> dict[str, dict]:
        return {k: dict(p) for k, p in own_rows(org, set_id, strict=True)}

    def save(org: str, key: str, rec: dict) -> None:
        write_row(set_id, SCHEMA_REVISION, key, rec, org=org)
    return load, save


_projects_load, _projects_save = _records(PROJECT_SET_ID)
_overview_load, _overview_save = _records(OVERVIEW_ORG_SET_ID)
_areas_load, _areas_save = _records(AREAS_SET_ID)


_OWNER_SAID: tuple[bool, str] | None = None


def _is_status_owner() -> bool:
    """One machine of the fleet writes the status cards: the one elected for
    work that must not run twice. Unsure is no."""
    try:
        from tools.network import fleet_tunnel_server
        st = fleet_tunnel_server.state()
    except Exception:  # noqa: BLE001
        logger.warning("summary: cannot tell which machine writes status cards", exc_info=True)
        return False
    global _OWNER_SAID
    if _OWNER_SAID != (st.allowed, st.reason):              # once per change: a page nobody writes must say why
        _OWNER_SAID = (st.allowed, st.reason)
        logger.warning("summary: this machine %s project status cards (%s)",
                       "writes" if st.allowed else "does not write", st.reason)
    return bool(st.allowed)


PRESENCE_S = 30
_PRESENT: dict[str, tuple[float, set[tuple[str, str]]]] = {}


def _present_sessions(org: str) -> set[tuple[str, str]]:
    """``{(session, machine id)}`` of *org*'s live sessions on any of the
    operator's machines: the presence row each machine writes into the
    organization's own store, kept only when signed for this operator."""
    import time as _time

    if org == PERSONAL:
        return set()                        # machines say it to organizations only
    from tools.graph.schemas.org_session_presence import ORG_SESSION_PRESENCE_SET_ID
    at, found = _PRESENT.get(org, (float("-inf"), set()))
    if _time.monotonic() - at >= PRESENCE_S:
        found = {(k.partition(":")[2], str(p.get("machine_id") or ""))
                 for k, p in own_rows(org, ORG_SESSION_PRESENCE_SET_ID)}
        _PRESENT[org] = (_time.monotonic(), found)
    return found


def _member_org(org: str, member: str) -> str | None:
    """*org* when the board's session (``name@machine_pub``) works for it.
    The board mixes every organization's sessions, so each is placed by what
    is known about that session on that machine, never by its name alone:

    * on this machine, by this dashboard's own record of it;
    * elsewhere, by its presence row in the organization's store, or by a
      question it asked there.

    Unknown is not a member: no other organization's session may enter this
    one's project record."""
    from tools.dashboard import session_board_settings, session_presence
    name, _, pub = member.partition("@")
    if session_board_settings.local_name(member):
        from tools.dashboard.dao import dashboard_db
        row = dashboard_db.get_session(name)
        return session_presence.session_org(row) if row else None
    machine_id = (session_presence._active_roster() or {}).get(pub)
    if not machine_id:
        return None
    if (name, machine_id) in _present_sessions(org):
        return org
    prefix = f"{name}@{machine_id[:12]}:"                 # librarian.subject of that machine
    return org if any(k.startswith(prefix) for k, _r in ask_service().store.rows(org, prefix[:-1])) else None


def newest_revisions(org: str, set_id: str, subject: str | None = None) -> list[tuple[str, dict]]:
    """The last row of each subject of a set keyed ``<subject>:<number>``, or of
    the one *subject*. The older ones are passed over by their keys alone. For
    each signer the last, so that nobody else's row hides one of ours."""
    where, params = (f" AND {_UNDER}", _under(subject)) if subject else ("", ())
    return own_rows(org, set_id, key_prefix=subject, only=(
        """("key", ifnull(terminal_persona, '')) IN (SELECT max("key"), ifnull(terminal_persona, '') FROM settings WHERE set_id = ?"""
        f""" AND deprecated = 0 AND supersedes IS NULL AND excludes IS NULL{where} GROUP BY substr("key", 1, instr("key", ':')), ifnull(terminal_persona, ''))""",
        (set_id, *params)))


def newest_overviews(org: str, names: set[str] | None = None) -> dict[str, dict]:
    """Each session's newest overview, of *names* or of all."""
    found: dict[str, dict] = {}
    for _k, o in newest_revisions(org, OVERVIEW_SET_ID):
        s = o.get("session")
        if s and (names is None or s in names) and int(o.get("rev") or 0) > int(found.get(s, {}).get("rev") or 0):
            found[s] = o
    return found


def tried_in(org: str, names: set[str] | None = None) -> dict[str, list[str]]:
    """What sessions say somebody tried (updates.tried_lines), by session."""
    from tools.dashboard.plugins.summary import updates
    lines = {s: updates.tried_lines(o.get("markdown") or "") for s, o in newest_overviews(org, names).items()}
    return {s: x for s, x in lines.items() if x}


def _status_inputs(org: str, key: str, rec: dict) -> tuple[dict, str]:
    from tools.dashboard.plugins.summary import projects
    from tools.dashboard import server
    names = projects.member_names(rec)
    seen = seen_book().all() or {}
    return projects.material(org, key, rec, rows=ask_service().view(org),
                             commits=projects.landed_commits(server._org_marks(org), names), overviews=newest_overviews(org, names),
                             seen_at=section_seen(seen, STATUS_SEEN + key, org) or None)


def _check_status(raw, *, org: str, asks: set[str], sessions: set[str]):
    from tools.dashboard.plugins.summary import projects
    return projects.check_status(raw, org=org, asks=asks, sessions=sessions, tried=tried_in(org, sessions))


FINGERPRINT_S = 60
_FINGERPRINTS: dict[tuple[str, str], tuple[float, str]] = {}
_RENEWING: set[tuple[str, str]] = set()


def _recent_fingerprint(org: str, key: str, rec: dict, svc) -> str:
    """The project's fingerprint, about a minute old: the page asks often, and
    each one reads the commit log and every question there ever was. So the page
    takes the last one, and a new one is made beside it. A start always
    computes its own."""
    import time as _time
    memo = (org, f"{type(svc).__name__}:{key}")
    kept = _FINGERPRINTS.get(memo)

    def anew() -> str:
        value = svc.inputs(org, key, rec)[1]
        _FINGERPRINTS[memo] = (_time.monotonic(), value)
        return value
    if kept is None:
        return anew()
    if _time.monotonic() - kept[0] >= FINGERPRINT_S and memo not in _RENEWING:
        def renew():
            try:
                anew()
            except Exception:  # noqa: BLE001 — the next load tries again
                logger.warning("summary: inputs of %s unreadable", key, exc_info=True)
            finally:
                _RENEWING.discard(memo)
        _RENEWING.add(memo)
        threading.Thread(target=renew, name="summary-fingerprint", daemon=True).start()
    return kept[1]


def run_info(org: str, records: dict[str, dict], key: str, svc=None) -> dict | None:
    """status.run for the page; None when there is nothing to say yet."""
    svc = svc or status_service()
    try:
        fp = _recent_fingerprint(org, key, records[key], svc)
    except Exception:  # noqa: BLE001
        logger.warning("summary: inputs of project %s unreadable", key, exc_info=True)
        return {"state": "idle", "why": "Its work can't be read right now"}
    return svc.run_info(records, key, fp) if fp or records[key].get("status") else None


def status_owner_target() -> tuple[str, str] | None:
    """The other machine that writes status cards, as a remote API target;
    None when it is this one or cannot be told."""
    from tools.dashboard import remote_api, session_presence
    from tools.network import fleet_tunnel_server
    st = fleet_tunnel_server.state()
    if st.allowed or not st.selected_machine_id:
        return None
    roster = session_presence._active_roster() or {}
    pub = next((p for p, mid in roster.items() if mid == st.selected_machine_id), None)
    return (remote_api.FLEET, pub) if pub else None


async def _launch_status_async(org: str, text: str, action: dict) -> str:
    from tools.dashboard import server
    status, body = await server.dispatch_scheduled_agent_action(
        target_org=org, member_key=action["use"], custom_input=text, dispatched_by_session="", account="pool",
        action=action)
    if status != 202 or not body.get("run_id"):
        raise RuntimeError(str(body.get("error") or f"HTTP {status}"))
    return body["run_id"]


def _run_state(run_id: str) -> str:
    from agents import dispatch_db
    return str((dispatch_db.get_run(run_id) or {}).get("status") or "")


def status_service():
    global _STATUS
    if _STATUS is None:
        from tools.dashboard import session_board_settings
        from tools.dashboard.plugins.summary import activity, projects
        _STATUS = projects.StatusService(
            load=_projects_load, save=_projects_save, mode=status_mode, groups=session_board_settings.list_groups,
            org_of=_member_org, inputs=_status_inputs,
            launch=lambda org, text: _run(_launch_status_async(org, text, projects.ACTION), timeout=60),
            run_state=_run_state, owner=_is_status_owner, on_limit=activity.record_status_limit, check=_check_status)
        from tools.dashboard.plugins.tokens import running
        running.report_delays("project status", _STATUS.delayed)
    return _STATUS


# ---- messages to a session (messages.py)

_MESSAGES = None
AWAY = "away:msg:"


class _SetStore:
    """rows / get / write of one organization set, read only as signed."""

    def __init__(self, set_id: str) -> None:
        self.set_id = set_id

    def rows(self, org: str) -> list[tuple[str, dict]]:
        return own_rows(org, self.set_id)

    def some(self, org: str, keys) -> list[tuple[str, dict]]:
        return own_rows(org, self.set_id, only=_among(keys))

    def with_ids(self, org: str, ids) -> list[tuple[str, dict]]:
        """The rows of any session whose key ends in one of *ids*."""
        return own_rows(org, self.set_id, only=(
            """substr("key", instr("key", ':') + 1) IN (SELECT value FROM json_each(?))""", (json.dumps(sorted(ids)),)))

    def changed(self, org: str, beside: str) -> list[tuple[str, dict]]:
        """Rows changed within the week, here or under the same key in *beside*."""
        since = _changed_since()
        return own_rows(org, self.set_id, only=(
            'updated_at >= ? OR "key" IN (SELECT "key" FROM settings WHERE set_id = ? AND updated_at >= ?)', (since, beside, since)))

    def get(self, org: str, key: str) -> dict | None:
        found = own_rows(org, self.set_id, key=key)
        return dict(found[0][1]) if found else None

    def write(self, org: str, key: str, row: dict) -> None:
        write_row(self.set_id, SCHEMA_REVISION, key, row, org=org)

    def ready(self, org: str) -> None:
        ready(org)


class _RequestStore(_SetStore):
    """The lines of "You asked for". What each read leaves out, the database
    passes over; MemorySetStore, which has none of these, gives every row."""

    def with_tasks(self, org: str) -> list[tuple[str, dict]]:
        return own_rows(org, self.set_id, only=("ifnull(json_extract(payload, '$.bead'), '') != ''", ()))

    def current(self, org: str, before: str, landed) -> list[tuple[str, dict]]:
        """Without the lines that repeat another, and without those that were
        named and finished before *before*: declined, done, or by commits that
        are all among *landed*, the patches live since before then. One with a
        task or only begun may still change, so it is read."""
        old = "max(ifnull(json_extract(payload, '$.said_at'), ''), json_extract(payload, '$.at')) < ?"
        def none(name):
            return f"ifnull(json_extract(payload, '$.{name}'), '') = ''"
        return own_rows(org, self.set_id, only=(
            f"{none('same_as')} AND NOT ({old} AND CASE WHEN {none('declined')} AND {none('result')} THEN {none('bead')} AND {none('begun')}"
            " AND ifnull(json_array_length(payload, '$.commits'), 0) > 0"
            " AND NOT EXISTS (SELECT 1 FROM json_each(payload, '$.commits') c WHERE json_extract(c.value, '$.patch') NOT IN (SELECT value FROM json_each(?)))"
            " ELSE json_extract(payload, '$.updated_at') < ? END)", (before, json.dumps(sorted(landed)), before)))


class MemorySetStore:
    def __init__(self, schema: str) -> None:
        self._rows: dict[tuple[str, str], dict] = {}
        self._schema = schema

    def rows(self, org):
        return [(k, dict(v)) for (o, k), v in sorted(self._rows.items()) if o == org]

    def get(self, org, key):
        v = self._rows.get((org, key))
        return dict(v) if v else None

    def write(self, org, key, row):
        from tools.dashboard.plugins.summary.entrypoints import schemas
        validate_row(getattr(schemas, self._schema), row)
        self._rows[(org, key)] = dict(row)


def message_service():
    global _MESSAGES
    if _MESSAGES is None:
        from tools.dashboard.plugins.summary import better, documents, lines, messages, page_words as pw
        _MESSAGES = messages.MessageService(
            MemorySetStore("SessionMessageV1") if MOCK else _SetStore(MESSAGE_SET_ID),
            MemorySetStore("SessionMessageReplyV1") if MOCK else _SetStore(MESSAGE_REPLY_SET_ID),
            deliver=deliver, tag=None if MOCK else lambda: librarian.machine_tag(),
            follow=lambda org, ref: succession().follow(org, ref), follow_named=lambda org, ref: succession().follow_named(org, ref), hand=hand,
            follows=lambda org: succession().follows(org))
        # Here and not where documents are opened: the loop sends again what
        # waited, also after a restart, before anybody has opened one.
        _MESSAGES.section_name = section_name
        _MESSAGES.compose["passage"] = documents.compose
        _MESSAGES.compose[better.KIND] = better.compose(ask_service())
        _MESSAGES.compose[messages.TOLD] = lambda row, mid: row["text"]
        _MESSAGES.compose[lines.CHECK] = lines.compose_check(asked_service, message_service)
        _MESSAGES.compose[lines.CLOSED] = lines.compose_closed(asked_service)
        _MESSAGES.compose[pw.KIND] = pw.compose(page_words)
        _MESSAGES.remind[better.KIND] = (better.REMIND_S, better.remind(ask_service()))
    return _MESSAGES


def section_name(org: str, ref: str) -> str:
    """The name on the page of the section *ref*, when it is a project's; else ''."""
    return str((page_projects(org).get(ref[2:]) or {}).get("name") or "")[:80] if ref.startswith("p-") else ""


_COMMENTS = None
DECIDE_TIMEOUT_S = 8.0
#: Read a message in the middle of their work. Others count as idle: they are woken for it.
READS_IN_PASSING = {"claude"}
NOT_OFFERED = {"", "host", "dispatch", "librarian", "agentic", "agent-run"}


def comment_service():
    global _COMMENTS
    if _COMMENTS is None:
        from tools.dashboard.plugins.summary import comments
        _COMMENTS = comments.CommentService(message_service(), people=people_at_work, named=who_answers, wakes=worth_waking)
    return _COMMENTS


def people_at_work(org: str) -> list[dict]:
    """The organization's running sessions that can be written to, last active
    first (comments.CommentService). Host terminals are the operator's own, and
    a job the dashboard started has one thing to do: neither is among them."""
    if MOCK:                                    # the sessions the mock's file says are running
        try:
            with open(os.environ.get("SUMMARY_MOCK_LIVE_FILE", "/tmp/summary-mock-live.txt")) as fh:
                return [{"ref": f"{n}@{machine_label()}", "label": n, "active_at": time.time(), "state": "working", "passing": True} for n in fh.read().split()]
        except OSError:
            return []
    active, out = last_activity(org), []
    for s in live_session_rows(org):
        if not s["ref"] or s.get("type", "") in NOT_OFFERED:
            continue
        doing = session_state(s["ref"])
        if doing in ("ended", "away"):
            continue
        title = s["title"]
        out.append({"ref": s["ref"], "label": title if title and not SESSION_ID.match(title) else s["session"], "active_at": active.get(s["session"], 0.0),
                    "state": doing, "passing": s.get("harness") in READS_IN_PASSING})
    return sorted(out, key=lambda p: p["active_at"], reverse=True)


_TOKENS: tuple[float, dict] = (float("-inf"), {})


def worth_waking(ref: str) -> bool:
    """An idle session loads its whole conversation for one message. Unknown is no."""
    from tools.dashboard.plugins.summary import waiting
    global _TOKENS
    if time.monotonic() - _TOKENS[0] > BOX_S:           # reading every session's row, for each of them, adds up
        _TOKENS = (time.monotonic(), {r: s.get("context_tokens") for r, s in _sessions_everywhere().items()})
    tokens = _TOKENS[1].get(ref)
    return bool(tokens) and tokens <= waiting.WAKE_TOKENS


def decide_comment(org: str, key: str, what: str, ref: str = "") -> dict:
    """``take`` or ``look`` (by *ref*), or ``cancel``, on the machine that has the comment's
    row, which decides. {"status": "undecided"} when it can't be asked."""
    if MOCK or f"@{librarian.machine_tag()}:" in key:
        return comment_service().decide(org, key, what, ref)
    from tools.dashboard import remote_api
    try:
        target = owner_target(key, {})
        if target:
            status, data, _record = _run(remote_api.call_json(target, "POST", "/api/summary/comment/decide", {"org": org, "key": key, "what": what, "ref": ref},
                                                              timeout=DECIDE_TIMEOUT_S), DECIDE_TIMEOUT_S + 1)
            if status == 200 and isinstance(data, dict) and data.get("status"):
                return data
    except Exception:  # noqa: BLE001
        logger.info("summary: comment %s can't be decided now", key, exc_info=True)
    return {"status": "undecided"}


_DOCUMENTS = None


def _here(ref: str) -> str:
    """The name of the session *ref* when it is this machine's, else ''."""
    from tools.dashboard.plugins.summary import addresses
    name, _, machine = ref.partition("@")
    return name if not machine or machine.lower() == machine_label().lower() or not MOCK and addresses.is_here(ref) else ""


def _ended_here(ref: str) -> bool:
    """A session of this machine that is known not to run. One on another
    machine isn't assumed to have ended, nor is one that is still starting."""
    name = _here(ref)
    return bool(name) and not _starting(name) and session_ended(name)


STARTING_S = 300                       # one that says for longer that it is starting is taken to run: it must not miss every message


#: Its start waits for the image it runs in (waiting_starts.PHASE), on a new computer for about ten minutes.
IMAGE_PHASE = "waiting_image"


def _waits_for_images(name: str) -> str:
    """What is being prepared for the start of *name*, in words; '' when it waits for nothing."""
    try:
        from tools.dashboard import image_build_worker
        from tools.dashboard.dao import dashboard_db
        from tools.dashboard.plugins.summary import quiet
        row = dashboard_db.get_session(name) or {}
        return quiet.preparing_words(image_build_worker.state()) if row.get("startup_state") == IMAGE_PHASE else ""
    except Exception:  # noqa: BLE001
        return ""


def _starting(name: str) -> bool:
    """Whether this machine is still starting the session *name*."""
    if MOCK or not name:
        return False
    try:
        from tools.dashboard.dao import dashboard_db
        from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
        row = dashboard_db.get_session(name)
        return bool(row) and derive_lifecycle_state(row) == "LAUNCHING" \
            and (row.get("startup_state") == IMAGE_PHASE or time.time() - float(row.get("created_at") or 0) < STARTING_S)
    except Exception:  # noqa: BLE001
        return False


def session_name(ref: str) -> str:
    """What the page calls the session *ref* (name@machine); '' when this
    machine doesn't know it."""
    try:
        from tools.dashboard.dao import dashboard_db
        from tools.dashboard.plugins.getting_started import first as first_text
        name = _here(ref)
        row = dashboard_db.get_session(name) if name else _sessions_everywhere().get(ref)
        if name and (name == first_text.auto_here() or (row or {}).get("launched_by") == first_text.FIRST_WISH):      # also one that didn't start
            return first_text.AUTO
        return str((row or {}).get("label") or "")
    except Exception:  # noqa: BLE001
        return ""


def auto_of(org: str) -> dict | None:
    """{ref, figure}: which session on the page is the person's Auto, and the
    figure they chose for it. Only in their own space, where it works."""
    if MOCK or org != PERSONAL:
        return None
    from tools.dashboard import auto_choice
    from tools.dashboard.plugins.getting_started import first as first_text
    name = first_text.auto_here()
    if not name:
        return None
    try:
        figure = auto_choice.read()["figure"]
    except Exception:  # noqa: BLE001 — the first figure stands there then
        logger.warning("summary: the figure of Auto is unreadable", exc_info=True)
        figure = ""
    return {"ref": f"{name}@{machine_label()}", "figure": figure}


def note_orgs(note: str, named: str = "") -> list[str]:
    """Where to look for a document: the organization it lies in. One that lies
    in none of the page's may be another's published note, which each of them
    reads as text only, so they are asked in turn."""
    from tools.graph import ops as graph_ops
    if named:
        return [named] if named in shown_orgs() else []
    try:
        return [org_holding(lambda o: graph_ops.get_source(note, org=o, peers=[]))]
    except LookupError as exc:
        if type(exc) is not LookupError:        # two have it, or it can't be told
            raise
        return list(shown_orgs())


def document_service():
    global _DOCUMENTS
    if _DOCUMENTS is None:
        from tools.dashboard.plugins.summary import documents
        from tools.dashboard.store_saves import patiently
        from tools.graph import ops as graph_ops

        def patient(write):
            return lambda *args, **kw: patiently(lambda: write(*args, **kw))
        _DOCUMENTS = documents.DocumentService(
            message_service(), MemorySetStore("DocumentWriterV1") if MOCK else _SetStore(WRITER_SET_ID),
            read=lambda org, note: graph_ops.note_document(note, org=org), suggest=patient(graph_ops.suggest_wording),
            keep=patient(graph_ops.keep_suggestion), undo=patient(graph_ops.undo_suggestion), me=my_persona, ended=_ended_here,
            starting=lambda ref: _starting(_here(ref)), fresh=lambda ref: _for_document(_here(ref)),
            aloud=lambda: document_speech().aloud(), reviewed=_reviewed, design=_design_shown)
    return _DOCUMENTS


_DESIGNS_SHOWN: dict[tuple[str, str], tuple[float, dict | None]] = {}     # {(org, path): (when looked up, what was found)}
_DESIGN_KEPT_S = 60


def _design_shown(org: str, path: str) -> dict | None:
    """What a note shows of the design at *path*: its picture and its newest
    version, wherever among the operator's machines it is."""
    from tools.dashboard.plugins.summary import previews
    at, found = _DESIGNS_SHOWN.get((org, path), (0.0, None))
    if time.time() - at < _DESIGN_KEPT_S:
        return found
    found = None
    try:
        ref = previews.parse(path.replace("/present/", "/design/"))
        entry = _finder().find(org, ref) if ref and not MOCK else None
        if entry:
            shown = previews.for_page(entry)
            found = {"image": shown["image"], "href": shown["href"], "revision": entry["revision"], "machine": entry["machine"]}
    except Exception:  # noqa: BLE001 -- the note opens without its picture
        logger.info("summary: the design %s of a note could not be looked up", path, exc_info=True)
    _DESIGNS_SHOWN[(org, path)] = (time.time(), found)
    return found


# ---- the review of what sessions write (document_review.py)

_DOCUMENT_REVIEWS = None
_REVIEWING = concurrent.futures.ThreadPoolExecutor(2, thread_name_prefix="document-review")
_LEFT_TO_THEIRS_S = 300                 # a text just written on another machine is read there
_AT_WORK_S = 30 * 60                    # a session quiet for longer isn't woken for a list


def document_review_on(org: str) -> bool:
    return not MOCK and librarian.service().store.config().get("document_review") is not False and org in orgs_now().unattended


def _document_to_review(org: str, note: str) -> dict | None:
    from tools.graph import ops as graph_ops
    try:
        document = graph_ops.note_document(note, org=org)
    except (ValueError, LookupError):           # a page of its own, or what a note leaves behind that was moved away
        return None
    if document is None or document["org"] != org:
        return None
    return {**document, **graph_ops.note_by_sessions(document["note"], org=org)}


def _document_writer(org: str, document: dict) -> str:
    """Who mends the document: who answers for it, else who wrote it last."""
    ref = document_service().writer(org, document["note"])
    return ref if ref and not _ended_here(ref) else _session_by_uuid(org, document["by"])


def _session_by_uuid(org: str, by: str) -> str:
    """name@machine of the session a note names, by its UUID; '' when no
    machine lists it. One on another machine is found through its transcript
    in the graph, which carries the UUID and which its row points at."""
    from tools.dashboard.dao import dashboard_db
    from tools.graph import ops as graph_ops
    if not by:
        return ""
    if name := dashboard_db.get_tmux_name(by):
        return f"{name}@{machine_label()}"
    source = graph_ops.get_session(by, org=org)
    if not source:
        return ""
    meta = source.get("metadata") or {}
    name = (json.loads(meta) if isinstance(meta, str) else meta).get("container_name")
    rows = _sessions_everywhere()
    return next((r for r, row in rows.items() if row.get("graph_source_id") == source["id"]), "") \
        or next((r for r in rows if name and r.partition("@")[0] == name), "")


def _session_at_work(ref: str) -> bool:
    row = _sessions_everywhere().get(ref) or {}
    return time.time() - float(row.get("last_activity") or 0) < _AT_WORK_S and not _ended_here(ref)


def _ask_document_reader(org: str, primer: str, texts: list[str]) -> list[str]:
    from tools.dashboard import token_ledger
    from tools.dashboard.plugins.summary import document_review as dr, plan_review
    started = time.time()
    got = plan_review.PlanRenderer(model=dr.MODEL, timeout=dr.TIMEOUT_S).render_all(primer, texts)
    for res in got:                             # used, whatever becomes of the others
        if not isinstance(res, Exception):
            token_ledger.record_call(asks.call_record(res, started=started), use=dr.USE, org=org)
    for res in got:
        if isinstance(res, Exception):
            raise res
    return [res.output for res in got]


def document_reviews():
    global _DOCUMENT_REVIEWS
    if _DOCUMENT_REVIEWS is None:
        from tools.dashboard.plugins.summary import document_review as dr

        def admit(org: str, note: str) -> tuple[bool, str]:
            from agents import use_gate
            got = use_gate.admit(dr.USE, org=org, kind="call", trigger=f"note:{note}", wait=True)
            return got.allowed, got.reason
        _DOCUMENT_REVIEWS = dr.DocumentReviews(
            MemorySetStore("DocumentReviewV1") if MOCK else _SetStore(REVIEW_SET_ID), read=_document_to_review, ask=_ask_document_reader,
            writer=_document_writer, awake=_session_at_work, here=lambda ref: bool(_here(ref)), tell=notify, on=document_review_on, admit=admit)
    return _DOCUMENT_REVIEWS


def review_soon(org: str, note: str) -> None:
    """Read the document beside whatever is going on."""
    from tools.dashboard.plugins.summary import document_review as dr

    def go() -> None:
        try:
            document_reviews().review(org, note)
        except dr.Held:                 # the loop comes to it
            pass
        except Exception:  # noqa: BLE001 -- a review never holds up what was opened
            logger.warning("summary: the document %s was not reviewed", note, exc_info=True)
    _REVIEWING.submit(go)


def _reviewed(org: str, document: dict) -> str:
    """What the view says of the document's review; one without gets it now."""
    try:
        svc = document_reviews()
        mark = svc.mark(org, document["note"], document["source"])
        if mark or not document_review_on(org):
            return mark
        from tools.graph import ops as graph_ops
        wrote = graph_ops.note_by_sessions(document["note"], org=org)
        if not wrote["own"].strip() or not svc.due(org, document["note"], document["source"], wrote["at"]).ready:
            return ""
        from tools.dashboard.dao import dashboard_db
        if dashboard_db.get_tmux_name(wrote["by"]) \
                or time.time() - wrote["at"] > _left_to(org, [_session_by_uuid(org, wrote["by"])], ask=False):       # opening waits for no other machine
            review_soon(org, document["note"])
        return "checking"
    except Exception:  # noqa: BLE001 -- the document opens without it
        logger.warning("summary: whether a document was reviewed can't be told", exc_info=True)
        return ""


_REVIEWS_THERE: dict[str, tuple[float, bool | None]] = {}    # {machine: (when it was asked, its answer)}
_ASKED_AGAIN_S, _SILENT_AGAIN_S = 24 * 3600, 10 * 60


def _reviews_there(org: str, ref: str, *, ask: bool = True) -> bool | None:
    """Whether the other machine of the session *ref* reviews *org*'s documents
    itself; one that has no such question doesn't. None when it can't be told.
    Asked again after a day when it does, else after some minutes: it may just
    have been updated, and until this is known both would read the same note."""
    from tools.dashboard import remote_api
    from tools.dashboard.plugins.summary import addresses
    machine, now = ref.partition("@")[2], time.time()
    at, known = _REVIEWS_THERE.get(f"{org}@{machine}", (0.0, None))
    if not ask or now - at < (_ASKED_AGAIN_S if known else _SILENT_AGAIN_S):
        return known
    known = None
    try:
        target = addresses.at(ref)
        if target is not None and target[0] != "unknown":
            status, data, record = _run(remote_api.call_json(target, "GET", "/api/summary/documents/local", timeout=ASK_THERE_S), ASK_THERE_S + 2)
            if status == 200 and isinstance(data, dict):
                known = org in (data.get("reviews") or [])
            elif status is None and (record or {}).get("refusal") == remote_api.ROUTE_NOT_REMOTE or status == 404:
                known = False
    except Exception:  # noqa: BLE001 -- not reached: its notes are left to it as if it reviewed them
        logger.info("summary: whether %s reviews documents can't be told", machine, exc_info=True)
    _REVIEWS_THERE[f"{org}@{machine}"] = (now, known)
    return known


def _left_to(org: str, refs, **how) -> int:
    """How long what belongs to the sessions *refs* of other machines is left
    to them: not at all when none of those machines does it."""
    refs = [r for r in refs if r]
    return 0 if refs and all(_reviews_there(org, r, **how) is False for r in refs) else _LEFT_TO_THEIRS_S


_REVIEWED_TO: dict[str, dict[str, float]] = {}      # {org: {note: when the version looked at last was written}}
_NOT_BEFORE: dict[tuple[str, str], tuple[float, float]] = {}    # {(org, note): (when its version was written, when it is due at the earliest)}
_HELD_UNTIL: dict[str, float] = {}                  # {org: when the limit is asked again}
_HELD_S = 5 * 60


_LEFT_FROM: dict[tuple[str, str, float], float] = {}     # {(org, note, version's time): since when it is left to its own machine}
_PASSED_ON_FROM: dict[tuple[str, str], float] = {}  # {(org, note): since when its writer on another machine could be told}


def _reviewed_up_to(org: str, svc) -> float:
    """Everything sessions wrote before this moment was dealt with, on this
    machine. The first time: up to the newest reading there is, so that what
    was written while the reviews were stopped is read as well."""
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.plugins.summary import document_review as dr
    row = dashboard_db.get_conn().execute("SELECT offset FROM librarian_positions WHERE librarian = ? AND path = ?", (dr.USE, org)).fetchone()
    if row:
        return float(row[0])
    begins = max((r["at"] for _note, r in svc.store.rows(org)), default=time.time() - dr.LATELY_S)
    _keep_reviewed_up_to(org, begins)
    return begins


def _keep_reviewed_up_to(org: str, at: float) -> None:
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.plugins.summary import document_review as dr
    conn = dashboard_db.get_conn()
    conn.execute("INSERT INTO librarian_positions (librarian, path, offset) VALUES (?, ?, ?) "
                 "ON CONFLICT(librarian, path) DO UPDATE SET offset = excluded.offset", (dr.USE, org, int(at)))
    conn.commit()


def review_new_documents(org: str) -> None:
    """Read what sessions wrote and what their open cards link, when it is due,
    and pass on the lists that waited for their writer. This machine's sessions
    come at once. What belongs to another machine is left to it for some
    minutes, and done here when it did nothing; at once when that machine
    doesn't review. What isn't due, or may not start now, keeps its place."""
    if not document_review_on(org):
        return
    from agents import use_gate
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.plugins.summary import document_review as dr
    from tools.graph import ops as graph_ops
    svc, looked, now = document_reviews(), _REVIEWED_TO.setdefault(org, {}), time.time()
    links: dict[bool, set[str]] = {True: set(), False: set()}       # by a session of this machine, by one of another
    linked_by: dict[str, set[str]] = {}
    for _key, row in ask_service().view(org):
        if row.get("state") == "shown" and not row.get("dismissed"):
            for i in re.findall(r"(?:/graph/|graph://|document=)([0-9a-f]{8}[0-9a-f-]*)", json.dumps(row)):
                links[bool(_here(row["session_ref"]))].add(i)
                linked_by.setdefault(i, set()).add(row["session_ref"])
    failed, up_to = svc.failed(org), _reviewed_up_to(org, svc)
    left, held, may_start = [], 0, now >= _HELD_UNTIL.get(org, 0.0)
    for found in sorted(graph_ops.notes_written(since=up_to, ids=sorted(links[True] | links[False] | set(failed)), org=org), key=lambda f: f["at"]):
        note, by = found["note"], found["by"]
        if looked.get(note) == found["at"]:
            continue
        ours = any(note.startswith(i) for i in links[True]) or by and dashboard_db.get_tmux_name(by)
        if not ours:
            if not by and not any(note.startswith(i) for i in links[False]):
                continue
            # From when it is seen here, not from when it was written: an old note may be on a card only now, and both see it at once.
            since = max(_LEFT_FROM.setdefault((org, note, found["at"]), now), failed.get(note, 0) + dr.RETRY_S)
            theirs = [_session_by_uuid(org, by), *(r for i, refs in linked_by.items() if note.startswith(i) for r in refs)]
            if now - since < _left_to(org, theirs):
                left.append(found["at"])
                continue
            _LEFT_FROM.pop((org, note, found["at"]), None)
        version, earliest = _NOT_BEFORE.get((org, note), (0.0, 0.0))
        if version == found["at"] and now < earliest:
            left.append(found["at"])
            continue
        if not may_start:
            left.append(found["at"])
            held += 1
            continue
        try:
            svc.review(org, note)
        except dr.Held:
            left.append(found["at"])
            held, may_start = held + 1, False
            _HELD_UNTIL[org] = now + _HELD_S
            continue
        document = svc.read(org, note)
        due = svc.due(org, note, document["source"], document["at"]) if document and document["own"].strip() else None
        if due is not None and (due.ready or due.until):    # it changed again, or its time has not come
            _NOT_BEFORE[(org, note)] = (found["at"], due.until)
            left.append(found["at"])
        else:
            _NOT_BEFORE.pop((org, note), None)
            looked[note] = found["at"]
    if held or may_start:
        use_gate.line(dr.USE, held, org=org)
    # A note can arrive from another machine after it was written. An old one that only a card brought up holds nothing back.
    lately = min([now - dr.LATELY_S, *(at for at in left if at >= up_to)])
    if abs(lately - up_to) >= 60:
        _keep_reviewed_up_to(org, lately)
    for note in svc.waiting(org):
        document = svc.read(org, note)
        ref = svc.writer(org, document) if document else ""
        if not ref or not svc.awake(ref):
            _PASSED_ON_FROM.pop((org, note), None)
            if any(note.startswith(i) for i in links[True] | links[False]):
                svc.waited_on_a_card(org, note, "rests" if ref and not _ended_here(ref) else "ended")
        elif _here(ref) or now - _PASSED_ON_FROM.setdefault((org, note), now) >= _left_to(org, [ref]):
            _PASSED_ON_FROM.pop((org, note), None)
            svc.pass_on(org, note, document)


def document_workspace(org: str) -> str:
    """Where a session for one of *org*'s documents starts: the workspace the
    operator last started one of that organization's sessions in, here."""
    from agents import workspace_settings
    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db
    there = workspace_settings._workspaces_in_org(org)
    for row in dashboard_db.get_all_sessions():
        if row.get("project") in there and not row.get("bead_id") and row.get("type") == "container" and session_presence.session_org(row) == org:
            return row["project"]
    return next(iter(sorted(there)), "")


FOR_DOCUMENT = "document:"             # in ``launched_by`` of a session started here to talk about one
DOCUMENT_QUIET_S = 3 * 3600
ASK_THERE_S = 5


def _for_document(name: str) -> bool:
    """Whether the session *name* of this machine was started to talk about a document."""
    if MOCK or not name:
        return False
    try:
        from tools.dashboard.dao import dashboard_db
        return str((dashboard_db.get_session(name) or {}).get("launched_by") or "").startswith(FOR_DOCUMENT)
    except Exception:  # noqa: BLE001
        return False


def end_quiet_documents(now: float | None = None) -> list[str]:
    """End the sessions this machine started to talk about a document once
    nothing has happened in them for some hours, whether or not they are still
    the ones who answer. The next tap in the document starts a new one."""
    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db
    now, out = time.time() if now is None else now, []
    for row in dashboard_db.get_live_sessions():
        if str(row.get("launched_by") or "").startswith(FOR_DOCUMENT) \
                and now - max(float(row.get(k) or 0) for k in ("last_activity", "last_input_at", "created_at")) >= DOCUMENT_QUIET_S:
            _run(server._stop_session(row["tmux_name"]))
            out.append(row["tmux_name"])
    return out


async def _ended_there(ref: str) -> bool:
    """Whether the session *ref* of another machine has ended, as that machine
    says now. One that can't be asked is not assumed to have."""
    from tools.dashboard import remote_api
    from tools.dashboard.plugins.summary import addresses
    name = ref.partition("@")[0]
    try:
        target = addresses.at(ref)
        if target is None or target[0] == "unknown":
            return False
        status, data, _record = await remote_api.call_json(target, "GET", f"/api/session/{name}", None, timeout=ASK_THERE_S)
        # Its own "not found" only: a machine that doesn't know the route, or isn't known, says 404 as well.
        return isinstance(data, dict) and (status == 200 and data.get("is_live") is False or status == 404 and data == {"error": "not found"})
    except Exception:  # noqa: BLE001
        return False


def _asker(org: str, note: str, key: str) -> str:
    """The session that asked the card *key*, when *note* is linked on it."""
    row = dict(ask_service().view(org)).get(key) if key else None
    if not row or asks.is_dashboards(row) \
            or not any(note.startswith(i) for i in re.findall(r"(?:/graph/|graph://|document=)([0-9a-f]{8}[0-9a-f-]*)", json.dumps(row))):
        return ""
    return message_service().follow(org, row["session_ref"])


async def attend_document(org: str, note: str, anew: bool = False, ask: str = "") -> dict:
    """Somebody answers for the document from now on (documents.attend). What
    the operator says while the session starts goes to it once it runs."""
    from tools.dashboard.plugins.summary import documents
    from tools.graph import ops as graph_ops
    loop, docs = asyncio.get_running_loop(), document_service()

    def gone(ref: str) -> bool:
        return _ended_here(ref) if _here(ref) else asyncio.run_coroutine_threadsafe(_ended_there(ref), loop).result(ASK_THERE_S + 5)

    async def launch(workspace: str, text: str) -> str:
        name, why = await _launch(org, workspace, FOR_DOCUMENT + note, text)
        if not name:
            logger.warning("summary: no session for a document: %s", why)
            raise documents.CantStart("A session to answer you couldn\u2019t be started. You can still read it.")
        return name

    def start(org: str, document: dict) -> str:
        workspace = document_workspace(org)
        if not workspace:
            raise documents.CantStart("This organization has no workspace on this computer, so no session can answer you here.")
        wrote = str((graph_ops.get_source(document["note"], org=org, peers=[]) or {}).get("session_id") or "")
        text = documents.brief(document, wrote if re.fullmatch(r"[\w-]{1,80}", wrote) else "")
        return f"{asyncio.run_coroutine_threadsafe(launch(workspace, text), loop).result(60)}@{machine_label()}"

    out = await asyncio.to_thread(functools.partial(docs.attend, org, note, start, gone=gone, anew=anew,
                                                    asker=await asyncio.to_thread(_asker, org, note, ask)))
    if out.get("started"):
        task = asyncio.create_task(_bring_when_running(docs, org, note, out["session"].partition("@")[0]))
        _ATTENDING.add(task)
        task.add_done_callback(_ATTENDING.discard)
    return out


_ATTENDING: set = set()                # kept, or a running task may be collected


async def _bring_when_running(docs, org: str, note: str, name: str) -> None:
    for _ in range(STARTING_S + 5):
        await asyncio.sleep(1)
        if not await asyncio.to_thread(_starting, name):
            document = await asyncio.to_thread(docs._own, org, note)
            if document:
                await asyncio.to_thread(docs.bring, org, document["note"])
            return


_STARTS = None
_STARTING_ONE: dict[str, asyncio.Lock] = {}


def starts():
    global _STARTS
    if _STARTS is None:
        from tools.dashboard.plugins.summary import quiet

        def workspaces(org: str) -> list[str]:
            from agents import workspace_settings
            first = document_workspace(org)
            return ([first] if first else []) + [w for w in sorted(workspace_settings._workspaces_in_org(org)) if w != first]

        def ready(org: str, workspace: str):
            from agents import workspace_readiness
            return workspace_readiness.workspace_readiness(workspace, org=org)

        def images() -> dict:
            from tools.dashboard import image_build_worker
            return image_build_worker.state()
        _STARTS = quiet.Starts(workspaces=workspaces, ready=ready,
                               assistant=lambda: assistant_connected(tuple(o for o in shown_orgs() if o != PERSONAL)), founded=founded_here, images=images)
    return _STARTS


def founded_here(org: str) -> bool:
    """Whether the operator founded *org*: its own key invited them, which it
    does once, when it is founded. Unknown is no."""
    if MOCK or org == PERSONAL:
        return False
    try:
        from tools.graph import org_ops
        from tools.network.ledger.store import open_org_ledger
        with open_org_ledger(org) as store:
            first = store.get(store.ledger.genesis_id)
            me = org_ops.persona_pub_for_org(store.ledger.genesis_id)
            return bool(me) and any(e.type == "invite" and e.author_key == first.author_key and e.payload.get("invite_pub") == me
                                    for e in store.ledger.events())
    except Exception:  # noqa: BLE001
        logger.warning("summary: who founded %s can't be told", org, exc_info=True)
        return False


def make_workspace(org: str) -> str:
    """The first workspace of an organization of theirs, named after it."""
    from tools.dashboard.plugins.summary import quiet
    from tools.graph import harness_credentials as hv
    from tools.graph.schemas.workspace import WORKSPACE_REVISION_2, WORKSPACE_SET_ID
    harness = "claude"
    if not os.environ.get("CLAUDE_CODE_OAUTH_TOKEN"):          # the assistant they connected
        for one in hv.HARNESSES:
            try:
                if hv.list_accounts(one, org=None):
                    harness = one
                    break
            except Exception:  # noqa: BLE001 — the start says what is wrong with it
                logger.warning("summary: which assistant is connected can't be told", exc_info=True)
    write_row(WORKSPACE_SET_ID, WORKSPACE_REVISION_2, org, quiet.plain_workspace(_org_face(org)["name"], harness), org=org)
    return org


async def _launch(org: str, workspace: str, launched_by: str, text: str | None = None, harness: str | None = None) -> tuple[str, str]:
    """(session, "") or ("", why not, in words): one start for all that begins on this page."""
    from tools.dashboard import server, session_presence
    local = session_presence.local_machine()
    response = await server._create_session_from_body({"project": workspace, **({"harness": harness} if harness else {})}, workspace_org=org, primer_text=text, provenance={
        "launched_by": launched_by, "home_machine": local.machine_pub if local else "", "launch_op_id": ""})
    said = json.loads(response.body)
    return ("", str(said.get("error") or "")) if response.status_code >= 300 else (said["tmux_name"], "")


STOPPED_AWAY = "away:stopped:"          # + name@machine: when the session stopped that they put away


def stopped_sessions(org: str, seen: dict[str, str] | None) -> list[dict]:
    """The sessions of *org* on this computer that were at work when they were
    found gone and run no more, newest first: {ref, title, begun, at, restart, state}.
    ``title`` is "" for one that was never given any: the page names it by when it was ``begun``.
    ``restart``: the computer restarted, where that is known. ``state``:
    stopped, starting (a resume is under way), or failed (it didn't start). One
    that somebody closed is none, nor one they put away."""
    if MOCK:
        return []
    from datetime import datetime, timezone

    from tools.dashboard import session_presence
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state

    def iso(t: float) -> str:
        return datetime.fromtimestamp(float(t), timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    out = []
    try:
        for r in map(dict, dashboard_db.get_conn().execute("SELECT * FROM tmux_sessions WHERE stopped != ''")):
            state = {"ENDED": "stopped", "FAILED": "failed", "LAUNCHING": "starting", "STOPPING": "starting"}.get(derive_lifecycle_state(r))
            if not state or (session_presence.session_org(r) or PERSONAL) != org:       # it runs, or somebody else's
                continue
            was = json.loads(r["stopped"])
            ref, at = f"{r['tmux_name']}@{machine_label()}", iso(was["at"])
            if (seen or {}).get(STOPPED_AWAY + ref, "") >= at:
                continue
            title = " ".join(str(r.get("label") or "").split())
            out.append({"ref": ref, "title": "" if SESSION_ID.match(title) else title, "begun": iso(r.get("created_at") or was["at"]), "at": at, "restart": bool(was.get("restart")), "state": state})
    except Exception:  # noqa: BLE001 — the page stands without it
        logger.warning("summary: which sessions of %s stopped can't be told", org, exc_info=True)
        return []
    return sorted(out, key=lambda x: x["at"], reverse=True)


def put_stopped_away(org: str, stood: dict[str, str]) -> int:
    """They put away what their page showed: {ref: at}. One that stopped again since stands."""
    here = {x["ref"]: x["at"] for x in stopped_sessions(org, seen_book().all())}
    marks = {STOPPED_AWAY + ref: at for ref, at in stood.items() if here.get(ref) == at}
    for key, at in marks.items():
        seen_book().mark(key, at)
    return len(marks)


def first_session(org: str) -> dict | None:
    """What stands on the page until the first session's first question is
    there (quiet.first_session), with who it is: {state, ref, why?, says?: the
    headline of its own overview, when that came and no question}."""
    if MOCK or org != PERSONAL:
        return None
    from tools.dashboard import launch_failures, session_presence
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.plugins.getting_started import first as first_text
    from tools.dashboard.plugins.summary import quiet
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
    try:
        rows = {r["tmux_name"]: r for r in map(dict, dashboard_db.get_conn().execute("SELECT * FROM tmux_sessions"))
                if (session_presence.session_org(r) or PERSONAL) == org}
        if not any(r["project"] == quiet.FIRST for r in rows.values()):
            return None

        def spoke(names: set[str]) -> bool:
            refs = [r.get("session_ref") or "" for _k, r in ask_service().current(org)] + [r["to"] for _k, r in message_service().current(org)]
            return any(ref.partition("@")[0] in names for ref in refs)
        got = quiet.first_session(list(rows.values()), derive_lifecycle_state, spoke, time.time())
        if got is None:
            return None
        if got["state"] == "ready" and not first_text.is_first(quiet.FIRST, got["name"]):
            got["state"] = "late"           # it was not told to ask anything: they have begun on another computer
        why = launch_failures.shown(rows[got["name"]], "FAILED")["reason"] if got["state"] == "failed" else ""
        says = quiet.headline((newest_overviews(org, {got["name"]}).get(got["name"]) or {}).get("markdown") or "") if got["state"] == "late" else ""     # something did come
        return {"state": got["state"], "ref": f"{got['name']}@{machine_label()}", **({"why": why} if why else {}), **({"says": says} if says else {})}
    except Exception:  # noqa: BLE001 — the page stands without it
        logger.warning("summary: how the first session stands can't be told", exc_info=True)
        return None


async def start_with(org: str, text: str, by: str, n: str, files: list[dict] | None = None) -> dict:
    """A session of *org*, started with their sentence. The same number again
    finds the one it started. A new user's words are all for Auto, which may
    be on its way already."""
    from tools.dashboard.plugins.getting_started import first as first_text
    from tools.dashboard.plugins.summary import comments, messages, quiet
    text = (text or "").strip()
    if not text and not files:
        return {"status": "rejected", "error": "empty message"}
    if len(text) > messages.TEXT_MAX:
        return {"status": "rejected", "error": f"that is over {messages.TEXT_MAX} characters; nothing was started"}
    async with _STARTING_ONE.setdefault(org, asyncio.Lock()):
        again = await asyncio.to_thread(message_service().sent, org, n, text) if n else None
        if again:
            return again
        new = await asyncio.to_thread(onboarding, org)
        if new:
            return await _to_auto(org, text, by, n, new["ref"].partition("@")[0] if new["state"] in ("starting", "ready") else "", files)
        first = await asyncio.to_thread(first_session, org)
        if first and first["state"] in ("ready", "late"):      # it is there and waits: the words are for it, and no second one starts
            now = comments.iso(time.time())
            return await asyncio.to_thread(functools.partial(
                message_service().send, org, to=first["ref"], text=text, place={"kind": "overview", "ref": "", "about": ""}, by=by,
                machine_tag=librarian.machine_tag(), n=n, comment={"until": now, "offered": [], "handed_at": now, "started": True}))
        where = await asyncio.to_thread(starts().now, org)
        workspace = where.get("workspace") or (await asyncio.to_thread(document_workspace, org) if where["can"] else "")
        if not workspace and where.get("makes"):        # with the first sentence, never by opening the page
            workspace = await asyncio.to_thread(make_workspace, org)
            starts().forget()
        if not where["can"] or not workspace:
            raise quiet.CantStart(where.get("why") or quiet.NO_WORKSPACE)
        name, why = await _launch(org, workspace, first_text.FROM_THE_PAGE)
        if not name:
            logger.warning("summary: no session started from the page in %s: %s", org, why)
            starts().forget()
            raise quiet.CantStart("A session couldn\u2019t be started. Your words are back in the box.")
        now = comments.iso(time.time())
        out = await asyncio.to_thread(functools.partial(
            message_service().send, org, to=f"{name}@{machine_label()}", text=text, place={"kind": "overview", "ref": "", "about": ""}, by=by,
            machine_tag=librarian.machine_tag(), n=n, comment={"until": now, "offered": [], "handed_at": now, "started": True}))
    task = asyncio.create_task(_say_when_running(org, out["key"], name))
    _ATTENDING.add(task)
    task.add_done_callback(_ATTENDING.discard)
    return out


async def _to_auto(org: str, text: str, by: str, n: str, name: str, files: list[dict] | None) -> dict:
    """The sentence of a card, or their own words, for Auto: *name*, or a new
    one in Getting Started with the text for a first session. Also while the
    sessions are still being prepared: the start waits for that (waiting_starts)."""
    from tools.dashboard.plugins.summary import comments
    name = name or await _start_auto()
    now = comments.iso(time.time())
    out = await asyncio.to_thread(functools.partial(
        message_service().send, org, to=f"{name}@{machine_label()}", text=text, place={"kind": "overview", "ref": "", "about": ""}, by=by,
        machine_tag=librarian.machine_tag(), files=files, n=n, comment={"until": now, "offered": [], "handed_at": now, "started": True}))
    _when_running(out["key"], name)
    return out


def onboarding(org: str) -> dict | None:
    """What stands in the overview's place for a new user (page/first-cards.js):
    {state: idle | starting | ready | failed, name, figure, ref?, wait?, why?}.
    As long as Auto is the only one who ever worked for them, whatever others do
    in an organization they joined, and a day at most once they have written to
    it. None else, and while no assistant is connected."""
    if MOCK or org != PERSONAL:
        return None
    from tools.dashboard import auto_choice, image_build_worker, launch_failures, personal_profile
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.plugins.getting_started import first as first_text
    from tools.dashboard.plugins.summary import quiet
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
    try:
        db = dashboard_db.get_conn()
        if any(db.execute("SELECT 1 FROM tmux_sessions WHERE launched_by IS NOT ? LIMIT 1", (first_text.FIRST_WISH,))):
            return None                         # somebody else worked on this computer
        mine = sorted(map(dict, db.execute("SELECT * FROM tmux_sessions")), key=lambda r: r.get("created_at") or 0)
        if not mine and not (never_a_session(org) and not message_service().current(org) and assistant_connected() is not False):
            return None
        wait = quiet.preparing_words(image_build_worker.state())

        def kept(read: Callable[[], str]) -> str:
            try:
                return read()
            except Exception:  # noqa: BLE001 - the page stands without it
                logger.warning("summary: a part of a new user's page can't be read", exc_info=True)
                return ""
        who = {"name": kept(lambda: (str((personal_profile.get_effective_profile() or {}).get("display_name") or "").split() or [""])[0][:24]),
               "figure": kept(lambda: auto_choice.read()["figure"])}
        if not mine:
            return {"state": "idle", **who, **({"wait": wait} if wait else {})}
        if time.time() - (mine[0].get("created_at") or 0) > quiet.FIRST_DAY_S and message_service().current(org):
            return None
        last = mine[-1]
        state = {"LAUNCHING": "starting", "ACTIVE": "ready", "FAILED": "failed"}.get(derive_lifecycle_state(last))
        if not state:
            return None
        why = launch_failures.shown(last, "FAILED")["reason"] if state == "failed" else ""
        return {"state": state, **who, "ref": f"{last['tmux_name']}@{machine_label()}", **({"why": why} if why else {}),
                **({"wait": wait} if wait and state == "starting" else {})}
    except Exception:  # noqa: BLE001 - the page stands without it
        logger.warning("summary: how far a new user is can't be told", exc_info=True)
        return None


def _autos_box(ref: str) -> dict:
    """The box of the page (comments.box) while Auto can't be asked itself: it is on its way, or starts with their words."""
    auto = {"ref": ref, "label": "Auto"}
    return {"looks": False, "at_work": 0, "busy": 0, "one": auto, "now_names": [auto] if ref else [], "named": auto, "holder": auto}


async def _start_auto() -> str:
    """Auto's first session, on the assistant they connected; its name. What
    they wrote to one that didn't start is for this one. CantStart when none can."""
    from tools.dashboard.plugins.getting_started import first as first_text
    from tools.dashboard.plugins.summary import quiet
    name, why = await _launch(PERSONAL, first_text.WORKSPACE, first_text.FIRST_WISH, harness=await asyncio.to_thread(first_text.harness))
    if not name:
        logger.warning("summary: Auto didn't start: %s", why)
        raise quiet.CantStart("Couldn\u2019t start Auto")

    def waiting() -> list[str]:
        to = f"{name}@{machine_label()}"
        keys = [k for k, r in message_service().current(PERSONAL) if r.get("delivery") != "delivered" and (r.get("place") or {}).get("kind") == "overview" and r.get("to") != to]
        for key in keys:
            message_service().pass_on(PERSONAL, key, to)
        return keys
    for key in await asyncio.to_thread(waiting):
        _when_running(key, name)
    return name


def _when_running(key: str, name: str) -> None:
    task = asyncio.create_task(_say_when_running(PERSONAL, key, name))
    _ATTENDING.add(task)
    task.add_done_callback(_ATTENDING.discard)


async def begin_auto() -> dict:
    """Auto's first session, started by the last button of the set-up. Asked
    twice, there is one; where somebody has worked, none is started."""
    global _ASSISTANT
    async with _STARTING_ONE.setdefault(PERSONAL, asyncio.Lock()):
        _ASSISTANT = (float("-inf"), None)          # it was connected a moment ago
        now = await asyncio.to_thread(onboarding, PERSONAL)
        if not now or now["state"] not in ("idle", "failed"):
            return {"started": False}
        await _start_auto()
        return {"started": True}


async def _say_when_running(org: str, key: str, name: str) -> None:
    """The first words, as soon as the session runs; the asks loop keeps trying after that."""
    for _ in range(STARTING_S + 5):
        await asyncio.sleep(1)
        if not await asyncio.to_thread(_starting, name):
            await asyncio.to_thread(message_service().again, org, key)
            _LIVE_SESSIONS.pop(org, None)       # the page knows it at once, as somebody to write to
            _BOX.pop(org, None)
            return


def started_state(ref: str) -> dict:
    """{state: starting | has | failed, why?} of a session started on the page."""
    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db
    name = _here(ref)
    if not name:
        return {"state": "has"}
    if _starting(name):
        return {"state": "starting", **({"wait": wait} if (wait := _waits_for_images(name)) else {})}
    failed = server._start_failure(dict(dashboard_db.get_session(name) or {})) if not MOCK else None
    return {"state": "failed", "why": str(failed.get("reason") or "")} if failed else {"state": "has"}


_SUCCESSION = None


def succession():
    global _SUCCESSION
    if _SUCCESSION is None:
        from tools.dashboard.plugins.summary import successor
        _SUCCESSION = successor.SuccessionService(
            MemorySetStore("SessionSuccessorV1") if MOCK else _SetStore(SUCCESSOR_SET_ID), ask_service(),
            ended=lambda name: session_ended(name), of_org=lambda org, name: session_is_of(org, name), here=lambda: machine_label(), tag=lambda: librarian.machine_tag())
    return _SUCCESSION


def session_is_of(org: str, name: str) -> bool:
    """Whether this machine knows session *name* as one of *org*'s, by its own
    record of it, running or ended. Unknown is no."""
    if MOCK:
        return True
    try:
        from tools.dashboard import session_presence
        from tools.dashboard.dao import dashboard_db
        row = dashboard_db.get_session(name)
        return bool(row) and session_presence.session_org(row) == org
    except Exception:  # noqa: BLE001
        logger.warning("summary: the organization of %s is unreadable", name, exc_info=True)
        return False


def machines_of(org: str, session: str) -> set[str]:
    """Tags of the machines a session called *session* ran on, as far as this
    machine knows: from its questions, a handover, and who is running."""
    from tools.dashboard import remote_api, session_presence
    from tools.dashboard.plugins.summary import addresses
    found = {r.get("owner") or k.partition(":")[0].rpartition("@")[2] for k, r in ask_service().store.rows(org)
             if r["session_ref"].partition("@")[0] == session}
    found |= {k.rpartition("@")[2] for k, _r in own_rows(org, SUCCESSOR_SET_ID) if k.rpartition("@")[0] == session}
    for s in live_session_rows(org):
        if s["session"] == session and s["ref"]:
            at = addresses.at(s["ref"])
            tag = librarian.machine_tag() if at is None else (session_presence._active_roster() or {}).get(at[1], "")[:12] \
                if at[0] == remote_api.FLEET else ""
            found |= {tag} - {""}
    return found


async def take_over(org: str, old: str, session: str) -> dict:
    """*session*, on this machine, carries on the work of *old* (its name, or
    name@machine). The old session's machine makes the change (successor.py)."""
    from tools.dashboard import remote_api, session_presence
    from tools.dashboard.plugins.summary import addresses
    name, _, machine = old.partition("@")
    me, tag = f"{session}@{machine_label()}", librarian.machine_tag()
    if machine:
        target = addresses.at(old)
        if target is not None and target[0] != remote_api.FLEET:
            return {"status": "refused", "error": f"no machine of the operator's is called {machine}"}
    else:
        tags = await asyncio.to_thread(machines_of, org, name)
        if len(tags) > 1:
            return {"status": "refused", "error": f"sessions called {name} ran on more than one machine; say which: {name}@MACHINE"}
        pub = None
        if tags and tags != {tag}:
            pub = next((p for p, mid in (await asyncio.to_thread(session_presence._active_roster) or {}).items()
                        if mid.startswith(next(iter(tags)))), None)
            if pub is None:
                return {"status": "refused", "error": f"the machine {name} ran on is not one of the operator's machines now"}
        target = (remote_api.FLEET, pub) if pub else None
    if target is None:
        return await asyncio.to_thread(succession().take, org, name, me, tag)
    status, data, _record = await remote_api.call_json(
        target, "POST", "/api/summary/succeed", {"org": org, "from": name, "to": me, "tag": tag}, timeout=asks.HANDOVER_WAIT_S + 15)
    if status == 200 and isinstance(data, dict):
        return data
    if status == 403 and isinstance(data, dict):
        return {"status": "refused", "error": data.get("error") or "refused"}
    return {"status": "away", "error": f"The machine {name} ran on can't be reached, or runs older code. Its cards are safe; run this again in a while."}


def sent_messages(org: str, seen: dict[str, str] | None) -> list[dict]:
    """What the operator wrote and what came back, before it has its place on
    the page (:func:`page_messages`)."""
    try:
        return message_service().for_page(org, seen, lambda ref: "", away=seen_book().all() or {})
    except Exception:  # noqa: BLE001
        logger.warning("summary: messages of %s unreadable", org, exc_info=True)
        return []


def orphaned(m: dict, card: dict | None) -> bool:
    """Whether the reply in *m*, to words on a *card* that is no longer on the
    page, still has to reach them: it came after they dismissed the card, or
    they hadn't seen it by then. What they had read doesn't come back."""
    reply = (m.get("reply") or {}).get("at") or ""
    unseen = "seen_at" in m and (m["seen_at"] or "") < reply
    away_since = (card or {}).get("dismissed_at") if (card or {}).get("dismissed") else None
    return bool(reply) and (unseen or bool(away_since) and reply > away_since)


def page_messages(org: str, sent: list[dict], topics: list[dict]) -> list[dict]:
    names = {t["source"]["ref"]: t["title"] for t in topics if (t.get("source") or {}).get("ref")}
    try:
        titles = {} if MOCK else {s["ref"]: s["title"] for s in live_session_rows(org) if s["ref"]}

        def label(ref: str) -> str:
            title = titles.get(ref) or names.get(ref) or ""
            return title[:60] if title and not SESSION_ID.match(title) else "the session"
        out = [{**m, "to": {**m["to"], "label": label(m["to"]["ref"])}} for m in sent]
        heard: dict[str, list] = {}
        for v in reversed(asked_for(org) if any(m.get("reply") for m in out) else []):      # in the order they were named
            if v["message"]:
                from tools.dashboard.plugins.summary import asked
                heard.setdefault(v["message"], []).append({"id": v["id"], "line": v["line"], "state": v["state"], "stands": asked.says(v)})
        for m in out:
            if m.get("reply") and heard.get(m["id"].rpartition(":")[2]):
                m["heard"] = heard[m["id"].rpartition(":")[2]]
        return out
    except Exception:  # noqa: BLE001
        logger.warning("summary: messages of %s unreadable", org, exc_info=True)
        return []


SEVERAL = "@several"                   # no organization's name can hold an @


def writable_sessions(page: dict) -> dict[str, str]:
    """``{session ref: organization}`` the operator may write to from the page,
    SEVERAL for one that stands in more than one:
    a section's, a card's, or the one behind a line of the overview, each as
    the server built it, never as the request says."""
    out: dict[str, str] = {}
    for o in page["orgs"]:
        over = o.get("overview") or {}
        refs = [(t.get("source") or {}).get("ref") for t in o["topics"]]
        refs += [(a.get("ref") or {}).get("ref") for t in o["topics"] for a in t["asks"]]
        refs += [(x.get("session") or {}).get("ref") for k in ("now", "done", "next") for x in over.get(k) or []]
        refs += [(x.get("session") or {}).get("ref") for x in (o.get("areas") or {}).get("lines") or []]
        refs.append(((o.get("talk") or {}).get("to") or {}).get("ref"))
        out.update({r: o["id"] if out.get(r, o["id"]) == o["id"] else SEVERAL for r in refs if r})
    return out


# ---- the conversation on the overview (say.py)

_SAY = None
_ANSWERING = None


def answering_store():
    global _ANSWERING
    if _ANSWERING is None:
        _ANSWERING = MemorySetStore("SessionAnsweringV1") if MOCK else _SetStore(ANSWERING_SET_ID)
    return _ANSWERING


def page_sets(addresses, gap: bool) -> list[str]:
    """Which sets of the page the synced *addresses* touched; all after a gap."""
    ours = {ASK_SET_ID, ANSWER_SET_ID, MESSAGE_SET_ID, MESSAGE_REPLY_SET_ID, SAY_SET_ID, ANSWERING_SET_ID, SUCCESSOR_SET_ID, REQUEST_SET_ID, PROJECT_SET_ID, OVERVIEW_ORG_SET_ID, WRITER_SET_ID, AREAS_SET_ID, PAGE_SET_ID, PAGE_BACK_SET_ID}
    return sorted(ours if gap else ours & {getattr(a, "set_id", None) for a in addresses})


def my_persona(org: str) -> str:
    """This dashboard's operator in *org*; their row says who answers them."""
    if MOCK:
        return "me"
    from tools.dashboard import server
    return server._org_operator_persona(org) or ""


def who_answers(org: str) -> str:
    """name@machine of the session that answers this dashboard's operator in
    *org*, or the successor it named itself; '' when nobody was chosen. A new
    user has chosen nobody and has only Auto."""
    me = my_persona(org)
    row = answering_store().get(org, me) if me else None
    if row and row.get("session"):
        return succession().follow_named(org, row["session"])
    new = onboarding(org) or {}
    return new["ref"] if new.get("state") in ("starting", "ready") else ""


_ANSWERS = None


def answering_service():
    global _ANSWERS
    if _ANSWERS is None:
        import time as _time
        from tools.dashboard.plugins.summary import answering

        def runs(org: str, ref: str) -> bool:
            return succession().follow(org, ref).lower() == ref.lower() and session_state(ref) != "ended"

        def name(org: str, ref: str) -> str:
            title = next((s["title"] for s in live_session_rows(org) if s["ref"].lower() == ref.lower()), "")
            return "" if SESSION_ID.match(title) else title

        def shared(org: str, ref: str, title: str) -> bool:
            def plain(t: str) -> str:
                return " ".join(re.findall(r"\w+", t.casefold()))
            return any(plain(s["title"]) == plain(title) for s in live_session_rows(org) if s["ref"].lower() != ref.lower())
        _ANSWERS = answering.AnsweringService(
            answering_store(), ask_service(), me=lambda org: my_persona(org), now_is=lambda org: who_answers(org), runs=runs, name=name, shared=shared,
            tag=lambda: librarian.machine_tag(), here=lambda: machine_label(), clock=_time.time)
    return _ANSWERS


_ASKED = None
TASKS_TIMEOUT_S = 5.0


def _read_task_statuses(org: str, ids: list[str]) -> dict[str, str]:
    """From the organization's tracker, on this machine or on the one that
    holds it. Raises when it can't be read."""
    from tools.dashboard import beads_home, remote_api
    from tools.dashboard.dao import beads as dao_beads
    holder = beads_home.elsewhere(org)
    if holder is None:
        return dao_beads.get_bead_statuses(ids, org=org)
    from urllib.parse import urlencode
    status, data, record = _run(remote_api.call_json((remote_api.FLEET, holder), "GET", "/api/summary/tasks/local",
                                                     query=urlencode({"org": org, "ids": ",".join(ids)}), timeout=TASKS_TIMEOUT_S), TASKS_TIMEOUT_S + 1)
    if status != 200 or not isinstance((data or {}).get("tasks"), dict):
        raise RuntimeError(f"the machine that holds the tasks of {org} did not say: {status} {record}")
    return {str(k): str(v) for k, v in data["tasks"].items() if k in ids}


def asked_service():
    global _ASKED
    if _ASKED is None:
        from tools.dashboard.plugins.summary import asked, lines
        _ASKED = asked.AskedService(
            MemorySetStore("SessionRequestV1") if MOCK else _RequestStore(REQUEST_SET_ID), code=asked.RUNNING,
            tasks=asked.Tasks((lambda org, ids: dict.fromkeys(ids, "open")) if MOCK else _read_task_statuses),
            message=lambda org, mid: next((r for k, r in message_service().current(org) if k.rpartition(":")[2] == mid), None),
            follow=lambda org, ref: succession().follow(org, ref), follows=lambda org: succession().follows(org)[0], known=_running_ref,
            closed=lambda: lines.closed_marks(seen_book().all()), about=lambda org, rid: lines.asked_about(message_service(), org, rid))
    return _ASKED


def line_org(rid: str, named: str = "") -> str:
    """The organization of the page that has the line *rid* of "You asked for"."""
    return org_holding(lambda o: asked_service()._row(o, rid), named)


def _over_and_out(ref: str) -> bool:
    """Whether *ref* is known to have ended, wherever it runs."""
    from tools.dashboard import remote_api
    name, _, machine = ref.partition("@")
    here = MOCK or not machine or machine.lower() == machine_label().lower() or remote_api.resolve(machine) is None
    return session_ended(name) if here else session_state(ref) == "ended"


def line_to(org: str, rid: str, topic: str) -> str:
    """Who gets what they say about the line *rid*, which their page has in the
    section *topic* (lines.first); '' when nobody is there."""
    from tools.dashboard.plugins.summary import lines
    v = asked_service().one(org, rid)
    if not v:
        return ""
    if not _over_and_out(v["ref"]):
        return v["ref"]
    behind = [(t.get("source") or {}).get("ref") for o in build_state(None)["orgs"] if o["id"] == org for t in o["topics"] if t["id"] == topic]
    return lines.first(_over_and_out, *behind, who_answers(org))


def with_line_talks(org: str, topics: list[dict], seen: dict[str, str] | None, label_of) -> None:
    """Each line of "You asked for" gets who is written to about it (``to``;
    left out: nobody is there), what was said of it (``talk``), and its ``check``."""
    from tools.dashboard.plugins.summary import lines
    every = [(t, x) for t in topics for k in ("open", "today", "earlier") for x in (t.get("asked") or {}).get(k) or []]
    if not every:
        return
    ended, here = {}, None

    def gone_(ref: str) -> bool:                # the page is drawn often: only what this machine knows, once for each
        if ref not in ended:
            ended[ref] = _ended_here(ref)
        return ended[ref]
    try:
        said = lines.said_of(message_service().current(org), {x["id"]: (t["id"], x["line"]) for t, x in every})
    except Exception:  # noqa: BLE001 — the lines stand without it
        logger.warning("summary: what was said of the requests of %s is unreadable", org, exc_info=True)
        said = {}
    for t, x in every:
        to = lines.first(gone_, x["ref"]["ref"], (t.get("source") or {}).get("ref") or "")
        if not to:
            here = who_answers(org) if here is None else here
            to = lines.first(gone_, here)
        if to:
            x["to"] = {"ref": to, "label": x["ref"]["label"] if to == x["ref"]["ref"] else label_of(to)}
        of = said.get(x["id"])
        if not of:
            continue
        check = lines.for_page(of, message_service().clock())
        if check:
            x["check"] = check
        talk = [y for k, r in of for y in _said(k, r)[r["place"]["kind"] == lines.CHECK:]]      # the tap itself is no line
        if talk:
            x["talk"] = _talk(sorted(talk, key=lambda y: (y["at"], y["who"] == "them"))[-50:], seen)


def _running_ref(org: str, name: str) -> str:
    """The full name@machine of a session the caller named, if *org* may see
    it running (live_session_rows; unknown is no); a bare name is enough when
    only one machine has it."""
    refs = {s["ref"] for s in live_session_rows(org) if s["ref"] and name.lower() in (s["ref"].lower(), s["ref"].partition("@")[0].lower())}
    return refs.pop() if len(refs) == 1 else ""


def asked_for(org: str) -> list[dict]:
    """What the operator asked for; the page stands without it."""
    try:
        return asked_service().view(org)
    except Exception:  # noqa: BLE001
        logger.warning("summary: the requests of %s are unreadable", org, exc_info=True)
        return []


def say_service():
    global _SAY
    if _SAY is None:
        from tools.dashboard.plugins.summary import say
        _SAY = say.SayService(MemorySetStore("SessionSayV1") if MOCK else _SetStore(SAY_SET_ID),
                              MemorySetStore("SessionSayReadV1") if MOCK else _SetStore(SAY_READ_SET_ID),
                              seen=lambda key: (seen_book().all() or {}).get(key, ""), answers=lambda org: who_answers(org),
                              tag=lambda: librarian.machine_tag())
    return _SAY


_PAGES = None


def page_words():
    global _PAGES
    if _PAGES is None:
        from tools.dashboard.plugins.summary import page_words as pw
        _PAGES = pw.PageWords(MemorySetStore("AskPageV1") if MOCK else _SetStore(PAGE_SET_ID),
                              MemorySetStore("AskPageBackV1") if MOCK else _SetStore(PAGE_BACK_SET_ID),
                              card=lambda org, key: ask_service().card(org, key), find=page_design)
    return _PAGES


def pages_shown() -> bool:
    from tools.dashboard import feature_flags
    return feature_flags.is_enabled("front_page.page_on_card")


def pages_on_cards(org: str, keys: list[str]) -> dict[str, dict]:
    """``card.page`` of the open questions *keys*; none while it is switched off, and
    none when they can't be read: the cards stand without."""
    try:
        return page_words().of_cards(org, keys) if keys and pages_shown() else {}
    except Exception:  # noqa: BLE001
        logger.warning("summary: the pages on the cards of %s are unreadable", org, exc_info=True)
        return {}


def page_design(org: str, named: str, state: str) -> dict:
    """The newest version of a design of *org*, on whichever of the operator's
    machines it is, with the words of its fixture by their places."""
    from tools.dashboard.plugins.summary import page_words as pw, previews
    ref = previews.parse(named)
    if not ref:
        raise pw.Refused("Name the design by its id or its path, /design/ID?machine=NAME.")
    finder = _finder()
    try:
        found = finder.find(org, ref)
    except RuntimeError as exc:
        raise pw.Refused(f"The design can't be looked up right now: {exc}. Try again in a minute.") from None
    if not found:
        raise pw.Refused("There is no such design in this organization.")
    if found["machine"].lower() == machine_label().lower():
        from agents import design_db
        fixture = (design_db.get_design(found["revision"]) or {}).get("fixture") or ""
    else:
        from tools.dashboard import remote_api
        try:
            status, data, _record = finder.run(remote_api.call_json((remote_api.FLEET, finder.peers()[found["machine"]]), "GET",
                                                                    f"/api/design/{found['revision']}/full", timeout=previews.LOOKUP_TIMEOUT_S, acting_org=org))
        except Exception:  # noqa: BLE001
            logger.info("summary: the page of a card is unreadable on %s", found["machine"], exc_info=True)
            status, data = 0, None
        if status != 200 or not isinstance(data, dict):
            raise pw.Refused(f"{found['machine']} has the design and doesn't answer right now. Try again in a minute.")
        fixture = data.get("fixture") or ""
    name, words = pw.state_of(fixture if isinstance(fixture, str) else json.dumps(fixture), state)
    return {"design": found["id"], "machine": found["machine"], "revision": found["revision"], "title": found["title"], "state": name,
            "places": pw.places(words)}


def session_state(ref: str) -> str:
    """What the session can do with a message now: working, idle, full (it reads
    nothing until it is compacted), ended, or away (its machine doesn't answer)."""
    from tools.dashboard import remote_api, server
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
    from tools.dashboard.plugins.summary import addresses
    name, at = ref.partition("@")[0], addresses.at(ref)
    if at is None:
        row = dashboard_db.get_session(name)
        if not row or derive_lifecycle_state(row) in ("ENDED", "FAILED"):
            return "ended"
        doing, blocked = row.get("attention"), row.get("blocked")
    else:
        streams = server._remote_subscriptions
        d = (streams.latest() if streams else {}).get(f"{name}@{at[1]}") if at[0] == remote_api.FLEET else None
        if d is None:
            return "away" if not (streams and at[0] == remote_api.FLEET and streams.connected(at[1])) else "ended"
        doing, blocked = d.get("activity"), d.get("blocked")
    return "full" if blocked == "full" else "working" if doing in ("thinking", "tool_running") else "idle"


def page_talk(org: str) -> dict | None:
    """org.talk: the conversation with the session that answers here: {to: {ref,
    label}, state, lines: [{id, who: you|them, text, more?, files?, at, state?}],
    seen_key?, seen_at?}. None when nobody answers: then there is no box."""
    from tools.dashboard.plugins.summary import attached
    try:
        ref = who_answers(org)
        said = page_comments(org)
        if not ref:
            return {"to": None, "lines": said} if said else None
        records = {k: r for k, r in succession().records(org).items() if r.get("by_name")}
        refs = {ref.lower()} | {old for old in records if succession().follow(org, old, records).lower() == ref.lower()}
        written = [{"id": f"msg:{k}", "text": r["text"], "at": r["at"], "state": r.get("delivery"),
                    **({"files": attached.for_page(r["files"])} if r.get("files") else {})}
                   for k, r in message_service().current(org) if (r.get("place") or {}).get("kind") == "overview" and not r.get("comment")]
        lines = say_service().thread(org, refs, written)
        title = "" if MOCK else next((s["title"] for s in live_session_rows(org) if s["ref"].lower() == ref.lower()), "")
        out = {"to": {"ref": ref, "label": title if title and not SESSION_ID.match(title) else "Your assistant"},
               "state": "idle" if MOCK else session_state(ref), "lines": lines}
        last = next((x for x in reversed(lines) if x["who"] == "them"), None)
        for x in lines:
            key = x.pop("seen_key", None)
            if x is last:
                out.update(seen_key=key, seen_at=(seen_book().all() or {}).get(key) or None)
        out["lines"] = sorted(lines + said, key=lambda x: x["at"]) if said else lines
        return out
    except Exception:  # noqa: BLE001 — the page stands without it
        logger.warning("summary: the conversation of %s is unreadable", org, exc_info=True)
        return None


def page_comments(org: str) -> list[dict]:
    """What the operator wrote on the overview to nobody in particular, or to
    one they chose there (comments.py), as lines of the same conversation."""
    names = {s["ref"].lower(): s["title"] for s in live_session_rows(org) if s["title"] and not SESSION_ID.match(s["title"])}
    out = comment_service().for_page(org, lambda ref: names.get(ref.lower()) or session_name(ref) or "A session", seen_book().all() or {})
    for x in out:                               # what started a session says how far that is, until it is answered
        if x.pop("started", False) and x["who"] and not x["replies"]:
            x["started"] = started_state(x["who"]["ref"])
    return out


_BOX: dict[str, tuple[float, dict]] = {}
BOX_S = 5.0


def page_box(org: str) -> dict:
    """{"box": who a comment on the overview would go to now, or None when no
    session runs}; empty when that can't be read: then nothing is said of it."""
    at, had = _BOX.get(org, (float("-inf"), {}))
    if time.monotonic() - at < BOX_S:
        return had
    try:
        got = {"box": comment_service().box(org)}
    except Exception:  # noqa: BLE001 — the page stands without it
        logger.warning("summary: who is at work in %s is unreadable", org, exc_info=True)
        got = {}
    _BOX[org] = (time.monotonic(), got)
    return got


def section_talks(org: str, sections: dict[str, str], seen: dict[str, str] | None) -> dict[str, dict]:
    """The same for the status card of each of *sections* ({topic id: name@machine
    behind it}): what the operator wrote to that section, and the replies."""
    try:
        written: dict[str, list[dict]] = {}
        for k, r in message_service().current(org):
            place = r.get("place") or {}
            if place.get("kind") == "section" and place.get("ref") in sections:
                written.setdefault(place["ref"], []).extend(_said(k, r))
        return {t: _talk(sorted(lines, key=lambda x: (x["at"], x["who"] == "them"))[-50:], seen) for t, lines in written.items()}
    except Exception:  # noqa: BLE001 — the cards stand without it
        logger.warning("summary: the conversations with the sections of %s are unreadable", org, exc_info=True)
        return {}


def _said(key: str, r: dict) -> list[dict]:
    """One message of the operator's and its replies, as lines of a conversation."""
    mine = {"id": f"msg:{key}", "who": "you", "text": r["text"], "at": r["at"], "state": "replied" if r["replies"] else r.get("delivery")}
    if (r.get("place") or {}).get("taken_back"):
        mine["back"] = True
    if r.get("files"):
        from tools.dashboard.plugins.summary import attached
        mine["files"] = attached.for_page(r["files"])
    from tools.dashboard.plugins.summary.messages import answered
    return [mine] + [{"id": f"msg:{key}/{i}", "who": "them", **answered(x), "seen_key": f"msg:{key}", "by": r["to"]} for i, x in enumerate(r["replies"])]


def _talk(lines: list[dict], seen: dict[str, str] | None) -> dict:
    """What the page gets: the lines, and the seen mark of the newest that is a session's."""
    # The same answer given by one session to two of their messages stands once, the later one.
    def same(x: dict) -> tuple:
        return x["who"], (x.get("by") or x["id"].partition(":")[2].partition("/")[0]).lower(), x["text"], x.get("more") or "", (x.get("preview") or {}).get("id")
    lines = [x for x, y in zip(lines, [*lines[1:], None]) if x["who"] != "them" or not y or same(x) != same(y)]
    for x in lines:
        x.pop("by", None)
    last = next((x for x in reversed(lines) if x["who"] == "them"), None)
    talk = {"lines": lines}
    for x in lines:
        mark = x.pop("seen_key", None)
        if x is last and seen is not None:
            talk.update(seen_key=mark, seen_at=seen.get(mark) or None)
    return talk


def card_talks(org: str, cards: dict[str, str], seen: dict[str, str] | None) -> dict[str, dict]:
    """The conversation on each of *cards* ({key: name@machine of its session})
    that has one: {lines: [{id, who: you|them, text, more?, at, state?, files?}],
    seen_key?, seen_at?}, oldest first. What the operator wrote on the card, the
    replies to it, and what the card's session said there (graph say --on)."""
    try:
        written: dict[str, list[dict]] = {}
        for k, r in message_service().current(org):
            place = r.get("place") or {}
            if place.get("kind") != "card" or place.get("ref") not in cards:
                continue
            written.setdefault(place["ref"], []).extend(_said(k, r))
        said = {x["on"] for _k, r in say_service().store.rows(org) for x in r.get("lines") or []}
        out = {}
        for key, ref in cards.items():
            if key not in written and key not in said:
                continue
            lines = say_service().thread(org, {ref.lower(), succession().follow(org, ref).lower()}, written.get(key, []), on=key)
            if lines:
                out[key] = _talk(lines, seen)
        return out
    except Exception:  # noqa: BLE001 — the cards stand without it
        logger.warning("summary: the conversations on the cards of %s are unreadable", org, exc_info=True)
        return {}


# ---- the organization's overview (overview.py)

_OVERVIEW = None


def aim_of(org: str) -> str:
    """What the organization is for, as the operator put it."""
    aim = (librarian.service().store.config().get("aims") or {}).get(org) or {}
    return " ".join(str(aim.get("text") or "").split())[:200] if isinstance(aim, dict) else ""


_LIVE_SESSIONS: dict[str, tuple[float, list[dict]]] = {}


def live_session_rows(org: str) -> list[dict]:
    """``[{session, title, ref}]`` of the organization's live sessions on the
    operator's machines, newest first, from its own presence rows (signed for
    this operator). ``ref`` is name@machine, to write to it."""
    import time as _time
    if org == PERSONAL:
        return _own_live_sessions()         # no presence rows: machines say it to organizations only
    at, rows = _LIVE_SESSIONS.get(org, (float("-inf"), []))
    if _time.monotonic() - at < PRESENCE_S:
        return rows
    from tools.dashboard import session_presence
    from tools.graph.schemas.org_session_presence import ORG_SESSION_PRESENCE_SET_ID
    from tools.dashboard.plugins.summary import addresses
    found = sorted(((p.get("since") or 0, k.partition(":")[2], p) for k, p in own_rows(org, ORG_SESSION_PRESENCE_SET_ID)
                    if p.get("state") == "ACTIVE"), key=lambda x: x[:2], reverse=True)
    rows = [{"session": name, "title": " ".join(str(p.get("label") or "").split())[:120],
             "ref": f"{name}@{at}" if (at := addresses.by_id(p.get("machine_id") or "")) else "",
             "type": str(p.get("type") or ""), "harness": str(p.get("harness") or "claude")}
            for _since, name, p in found]
    _LIVE_SESSIONS[org] = (_time.monotonic(), rows)
    return rows


def _own_live_sessions() -> list[dict]:
    """The same for the person's own space, from this machine's own record. One
    that belongs to an organization, or to nobody known, is not among them, and
    neither are host terminals and the dashboard's own jobs."""
    if MOCK:
        return []
    from tools.dashboard.dao import dashboard_db
    from tools.dashboard.org_identity import session_org_slug
    from tools.dashboard.session_lifecycle_worker import derive_lifecycle_state
    from tools.dashboard.plugins.getting_started import first as first_text
    here, auto = machine_label(), first_text.auto_here()
    return [{"session": r["tmux_name"], "title": first_text.AUTO if r["tmux_name"] == auto else " ".join(str(r.get("label") or "").split())[:120], "ref": f"{r['tmux_name']}@{here}",
             "type": str(r.get("type") or ""), "harness": str(r.get("harness") or "claude")}
            for r in sorted(dashboard_db.get_live_sessions(), key=lambda r: (r.get("created_at") or 0, r["tmux_name"]), reverse=True)
            if r.get("type") not in NOT_OFFERED and session_org_slug(r) == PERSONAL and derive_lifecycle_state(r) == "ACTIVE"]


def _live_sessions(org: str) -> list[dict]:
    return [{"session": s["session"], "title": s["title"]} for s in live_session_rows(org) if s["title"]]


def last_activity(org: str) -> dict[str, float]:
    """When each live session of *org* last did something (epoch seconds), on
    every machine that says so. One that isn't here is unknown, not idle. One
    in the middle of a long tool run or thought writes nothing for a while:
    it is doing something now."""
    import time as _time
    from tools.dashboard import server
    from tools.dashboard.dao import dashboard_db
    ours = {s["session"] for s in live_session_rows(org)}
    found: dict[str, float] = {}
    try:
        seen = [(r.get("tmux_name"), r.get("last_activity"), r.get("activity_state")) for r in dashboard_db.get_live_sessions()]
        streams = server._remote_subscriptions
        seen += [(address.partition("@")[0], d.get("last_activity"), d.get("activity")) for address, d in (streams.latest() if streams else {}).items()]
    except Exception:  # noqa: BLE001 — then nobody is known to be idle
        logger.warning("summary: activity of sessions unreadable", exc_info=True)
        return {}
    for name, at, doing in seen:
        if doing in ("thinking", "tool_running"):
            at = _time.time()
        if name in ours and isinstance(at, (int, float)) and at > 0:
            found[name] = max(at, found.get(name, 0))
    return found


WORKING_S = 10 * 60


def working_sessions(org: str):
    """``count(names)``: how many of these sessions are in the middle of
    something, or were in the last ten minutes. None when it can't be told: a
    0 is only said when every one of them is known to be idle or to have ended."""
    import time as _time
    try:
        live, active, now = {s["session"] for s in live_session_rows(org)}, last_activity(org), _time.time()
        known = {name for name, _machine in _present_sessions(org)}
    except Exception:  # noqa: BLE001 — the page says nothing about it
        logger.warning("summary: who is working in %s unreadable", org, exc_info=True)
        return lambda names: None

    def count(names) -> int | None:
        names = set(names)
        n = sum(1 for name in names if now - active.get(name, 0) < WORKING_S)
        told = bool(live) and all(name in active if name in live else name in known for name in names)
        return n if n or told and names else None
    return count


def idle_sessions(org: str, rows: list[tuple[str, dict]], quiet_s: float):
    """``idle(name)``: that session, or the one that carries on its work, is
    known to have done nothing for *quiet_s*, or has ended. Unknown is no: one
    this organization has no presence row of, such as a host session, which is
    personal, may well be running."""
    import time as _time
    live, active, now = {s["session"] for s in live_session_rows(org)}, last_activity(org), _time.time()
    known = {name for name, _machine in _present_sessions(org)}

    def idle(name: str) -> bool:
        if name not in live:
            heir = session_to_ask(org, [name], rows)
            if heir is None:
                return bool(live) and name in known     # no live row at all: they couldn't be read
            name = heir["ref"].partition("@")[0]
        return name in active and now - active[name] >= quiet_s
    return idle


def plan_of(org: str) -> dict | None:
    """The goal the operator set for *org*, with its parts from the tracker."""
    from tools.dashboard.dao import beads as dao_beads
    from tools.dashboard.plugins.summary import overview
    aim = (librarian.service().store.config().get("aims") or {}).get(org) or {}
    goal = aim.get("goal") if isinstance(aim, dict) else None
    if not isinstance(goal, dict):
        return None
    epic = None
    try:
        epic = dao_beads.get_bead(str(goal["epic"]), org=org) if goal.get("epic") else None
    except Exception:  # noqa: BLE001 — the goal stands without its parts
        logger.warning("summary: the plan of %s is unreadable", org, exc_info=True)
    return overview.plan_from(goal, epic, org)


def name_links(org: str, lines: list[dict], writes_to: str = "") -> None:
    """A link to a session carries that session's own title, once on a line, and
    is left out for the one the card's box writes to: its name stands there
    (the operator, 2026-12-23: the name itself is the link)."""
    live = {s["session"]: s for s in live_session_rows(org)}
    for x in lines:
        kept, seen = [], {writes_to.partition("@")[0]} - {""}
        for r in x.get("refs") or []:
            to = r["href"]
            if to.startswith("/session/"):
                name = to[len("/session/"):].partition("@")[0]
                s = live.get(name) or {}
                title = s.get("title") or ""
                r = {"label": title[:60] if title and not SESSION_ID.match(title) else "The session that did this",
                     "href": f"/session/{s['ref']}" if s.get("ref") else to}
                to = name
            if to not in seen:
                seen.add(to)
                kept.append(r)
        x["refs"] = kept


def session_to_ask(org: str, names: list[str], rows: list[tuple[str, dict]] | None = None) -> dict | None:
    """{ref, label} of the first of *names* that is still running, or of the
    session that took over from it. A label is its working title, never an id."""
    live = {s["session"]: s for s in live_session_rows(org) if s["ref"]}
    took_over: dict[str, str] = {}
    for _k, r in succession().store.rows(org):
        took_over[r["ref"].partition("@")[0]] = r["to"].partition("@")[0]
    for _k, r in rows if rows is not None else ask_service().view(org):
        to = r.get("adopted_by") or r.get("successor")
        if to:
            took_over[r["session"]] = to
    for name in names:
        seen_names: set[str] = set()
        while name and name not in seen_names:
            seen_names.add(name)
            if name in live:
                title = live[name]["title"]
                return {"ref": live[name]["ref"],
                        "label": title[:60] if title and not SESSION_ID.match(title) else "the session that did this"}
            name = took_over.get(name, "")
    return None


def _overview_inputs(org: str, _key: str, rec: dict) -> tuple[dict, str]:
    import time as _time
    from tools.dashboard import server
    from tools.dashboard.plugins.summary import overview, projects
    marks = server._org_marks(org)                     # a commit's locator names its organization
    commits = projects.landed(lambda who, _s: who in marks, overview.COMMIT_DAYS)
    active = last_activity(org)
    return overview.material(org, rec, records=projects.together(_projects_load(org)), rows=ask_service().view(org), commits=commits,
                             sessions=[{**s, "working": _time.time() - active[s["session"]] < overview.WORKING_S
                                        if s["session"] in active else None} for s in _live_sessions(org)],
                             aim=aim_of(org), plan=plan_of(org), tried=tried_in(org))


def _check_overview(raw, *, org: str, asks: set[str], sessions: set[str]):
    from tools.dashboard.plugins.summary import asks as asks_mod
    from tools.dashboard.plugins.summary import overview, projects
    from tools.dashboard import server
    rows = ask_service().view(org)
    open_ = {k: k for k, r in rows if asks_mod.card_state(r) == "ask" and r["state"] == "shown"}
    by_session = {str(r["session_ref"]).partition("@")[0]: k for k, r in rows if k in open_}
    names = {s["session"] for s in _live_sessions(org)} | {r["session"] for _k, r in rows}
    askers = {k: str(r.get("session_ref") or "").partition("@")[0] for k, r in rows}
    marks = server._org_marks(org)
    return overview.check(raw, org=org, asks=asks, sessions=names, topics=lambda: {f"p-{k}" for k in projects.together(_projects_load(org))},
                          changed=lambda: {k: asks_mod.updated_at(r) for k, r in rows},
                          who=lambda kind, ref: overview.who_did(kind, ref, askers, marks),
                          idle=idle_sessions(org, rows, overview.WORKING_S), tried=tried_in(org),
                          asking=lambda kind, ref: open_.get(ref, "") if kind == "ask" else
                          by_session.get(ref.partition("@")[0], "") if kind == "session" else "")


def overview_service():
    global _OVERVIEW
    if _OVERVIEW is None:
        from tools.dashboard.plugins.summary import activity, overview
        _OVERVIEW = overview.OverviewService(
            load=_overview_load, save=_overview_save, mode=status_mode, groups=lambda: [], org_of=lambda o, s: None,
            inputs=_overview_inputs, launch=lambda org, text: _run(_launch_status_async(org, text, overview.ACTION), timeout=60),
            run_state=_run_state, owner=_is_status_owner, on_limit=activity.record_status_limit, check=_check_overview)
    return _OVERVIEW


def _writes(org: str, svc) -> bool:
    """Whether this machine's owner has summaries written for *org*."""
    return svc.mode() != "off" and org in orgs_now().unattended


def _shown_as_it_is(rec: dict | None) -> bool:
    """The switch decides who writes summaries, not who may read what others
    wrote. One nobody has renewed for two weeks says nothing about now."""
    from tools.dashboard.plugins.summary import quiet
    return bool(rec and rec.get("status")) and time.time() - asks._ts(rec.get("status_at") or "") < quiet.OLD_S


def _overview_row(org: str) -> dict | None:
    from tools.dashboard.plugins.summary import overview
    try:
        return None if MOCK and _OVERVIEW is None else overview_service().load(org).get(overview.KEY)
    except Exception:  # noqa: BLE001 — page_overview says it
        return None


def page_overview(org: str) -> dict | None:
    """org.overview; None while switched off or unreadable."""
    if MOCK and _OVERVIEW is None:
        return None
    from tools.dashboard.plugins.summary import overview
    svc = overview_service()
    try:
        records = svc.load(org)
        rec = records.get(overview.KEY)
        if not _writes(org, svc):               # written somewhere else, or before it was switched off
            rec = rec if _shown_as_it_is(rec) else None
            run = None
        else:
            run = run_info(org, records, overview.KEY, svc) if rec else None
        out = overview.for_page(rec, aim=aim_of(org), run=run, session_of=lambda names: session_to_ask(org, names, ask_service().current(org)))
        for x in (x for k in overview.LISTS for x in (out or {}).get(k) or []):
            name_links(org, [x], (x.get("session") or {}).get("ref") or "")
        return out
    except Exception:  # noqa: BLE001
        logger.warning("summary: overview of %s unreadable", org, exc_info=True)
        return None


def page_areas(org: str, rows: list[tuple[str, dict]]) -> dict | None:
    """org.areas; None while nobody keeps any, or when they can't be read."""
    from tools.dashboard.plugins.summary import areas
    if MOCK:
        return None
    try:
        row = _areas_load(org).get(areas.KEY)
        if not row or not row.get("areas"):
            return None
        shown = {f"{r['session']}/{r['ask_id']}": k for k, r in rows if asks.card_state(r) == "ask" and r["state"] == "shown"}
        return areas.for_page(row, session_of=lambda names: session_to_ask(org, names, rows), open_ask=lambda a: shown.get(a, ""))
    except Exception:  # noqa: BLE001 — the page stands without them
        logger.warning("summary: the areas of %s are unreadable", org, exc_info=True)
        return None


def keep_areas(org: str, raw: Any, by: str) -> list[str]:
    """Write them; what is wrong with *raw*, and then nothing is written."""
    from tools.dashboard.plugins.summary import areas
    row, problems = areas.check(raw)
    if not problems:
        _areas_save(org, areas.KEY, {**row, "at": asks.now_iso(), "by": by})
    return problems


def change_section(org: str, key: str, name: str | None, into: str | None) -> str:
    """Give the project *key* another name on the page, or put it into another
    one ("" takes it out again). What is wrong, else ''."""
    svc = status_service()
    with svc._lock:
        found = svc.load(org)
        rec = found.get(key)
        if rec is None:
            return f"no section {key}; there are: {', '.join(sorted(found)) or 'none'}"
        if into is not None:
            to = into
            while to:
                if to not in found:
                    return f"no section {to}"
                if to == key:
                    return "a section can't be put into itself"
                to = str(found[to].get("into") or "")
            rec = {**rec, "into": into}
        if name is not None:
            name = " ".join(name.split())
            if not 1 <= len(name) <= 24:
                return "a name has 1 to 24 characters"
            if any(k != key and not r.get("into") and r.get("name", "").lower() == name.lower() for k, r in found.items()):
                return "another section has that name"
            rec = {**rec, "name": name}
        svc.save(org, key, rec)
    return ""


def page_projects(org: str) -> dict[str, dict]:
    """The projects the page groups by; none while switched off or unreadable
    (the page then shows one section per session, as before)."""
    if MOCK and _STATUS is None:
        return {}
    from tools.dashboard.plugins.summary import projects
    svc = status_service()
    try:
        found = projects.together(svc.load(org))
        return found if _writes(org, svc) else {k: v for k, v in found.items() if _shown_as_it_is(v)}
    except Exception:  # noqa: BLE001
        if _STRICT.get():
            raise
        logger.warning("summary: projects of %s unreadable; sections by session", org, exc_info=True)
        return {}


def _member_ref(rec: dict) -> str:
    """name@machine of the project's most recently seen session, for a message
    to a project none of whose questions are on the page."""
    members = sorted(rec.get("members") or [], key=lambda m: float(m.get("last_seen") or 0))
    if not members:
        return ""
    name, _, pub = members[-1]["session"].partition("@")
    if not pub:
        return f"{name}@{machine_label()}"
    try:
        from tools.dashboard import fleet_machines
        _local, roster, names, _last = fleet_machines._context()
        return f"{name}@{fleet_machines._label(pub, roster, names)}"
    except Exception:  # noqa: BLE001
        return members[-1]["session"]


def flush_seen() -> int:
    """Write held marks (the asks loop calls this every few seconds)."""
    import time as _time

    def gone(stored: dict[str, str]):
        """Of the marks *stored*, those of cards and messages no longer on the
        page. One whose card isn't among the current ones goes once the mark is
        as old as they are: the card may only not have arrived here yet."""
        now, old, got = _time.time(), _changed_since(), orgs_now()
        if not got.complete:                    # the cards of one that can't be read now would count as gone
            return set()
        cards = {k: r for org in got.members for k, r in ask_service().current(org)}
        from tools.dashboard.plugins.summary import lines
        marked = {k[len(mark):] for k in stored for mark in (ASKED_AWAY, lines.AWAY) if k.startswith(mark)}
        requests = {mark + k.rpartition(":")[2] for org in got.members for k, _r in asked_service().with_ids(org, marked) for mark in (ASKED_AWAY, lines.AWAY)}
        def left(k: str, at: str) -> bool:
            k = k.removeprefix(LOOKED)
            return not on_page(cards[k], now) if k in cards else at < old
        return {k for k, at in stored.items() if not k.startswith((STATUS_SEEN, STATUS_AWAY)) and k not in requests and left(k, at)}
    return seen_book().flush(gone)


STATUS_AWAY = "away:" + STATUS_SEEN


def decided_by_section(rows: list[tuple[str, dict]], projs: dict[str, dict], now: float) -> dict[str, list[dict]]:
    """What was decided without the operator in the last week, for each section;
    that of sessions in no project under OTHER_ID."""
    from tools.dashboard.plugins.summary import projects
    since, members = now - RECEIPT_DAYS * 86400, {"p-" + k: projects.member_names(rec) for k, rec in projs.items()}
    rest = {r["session"] for _k, r in rows if r.get("state") == "decided"} - {n for names in members.values() for n in names}
    return {t: projects.decided_lines(rows, names, since) for t, names in {**members, OTHER_ID: rest}.items()}


def _status_of(key: str, named: str) -> tuple[str, str, str] | None:
    """(organization, when the status *key* was written, when the last thing on
    it was decided), or None when no organization has it."""
    import time as _time
    section = key[len("status:"):]

    def stands(org: str) -> tuple[str, str] | None:
        """(when it was written, when the last thing on it was decided), or None."""
        projs = page_projects(org)
        rec = projs.get(section[2:]) if section.startswith("p-") else None
        if rec is None and section != OTHER_ID:
            return None
        decided = max((x["at"] for x in decided_by_section(ask_service().current(org), projs, _time.time())[section]), default="")
        written = (rec or {}).get("status_at") or ""
        return (written, decided) if written or decided else None
    try:
        org = org_holding(stands, named)
    except LookupError as exc:
        if type(exc) is not LookupError:        # not "it isn't there": two have it, or it can't be told
            raise
        return None
    return (org, *stands(org))


def dismiss_status(key: str, at: str = "", named: str = "", n: str = "") -> bool:
    """The operator dismissed the status card *key* as written at *at*, the one
    their page showed: a newer one may be stored that they haven't seen. What
    was decided without them stands on the same card and goes with it."""
    found = _status_of(key, named)
    if not found:
        return False
    org, written, decided = found
    at = max(min(at or written, written), decided) if written else min(at or decided, decided)
    seen_book().put_away({section_mark("away:" + key, org): at}, n)
    return True


def put_status_back(key: str, named: str = "", n: str = "") -> bool:
    """Undo :func:`dismiss_status`."""
    found = _status_of(key, named)
    return bool(found) and seen_book().take_back([section_mark("away:" + key, found[0])], n)


#: "You asked for" of a section, as the page names it when it is dismissed. The
#: mark is one for each line, with the state it was in: a line that moves to
#: another section is not new, and one that is added or changes state is.
ASKED, ASKED_AWAY = "asked:", "away:asked:"


def asked_is_away(items: list[dict], seen: dict[str, str] | None) -> bool:
    """Dismissed, and nothing on it is new since. What was finished over a day
    ago, or what they don't need any more, is no news either way."""
    import time as _time
    from tools.dashboard.plugins.summary import asked
    known = [(seen or {}).get(ASKED_AWAY + v["id"], "").rpartition("/")[2] == v["state"] for v in items]
    old = [bool(v.get("over")) or v["state"] in asked.DONE and _time.time() - asks._ts(v["since"]) >= 86400 for v in items]
    return any(known) and all(k or o for k, o in zip(known, old))


def dismiss_asked(key: str, at: str, named: str = "", n: str = "") -> bool | None:
    """The operator dismissed "You asked for" of the section *key*, as it was at
    *at*. False when it isn't on the page; None when it changed meanwhile, and
    then it stays: they haven't seen that."""
    found = {o["id"]: t["asked"] for o in build_state()["orgs"] for t in o["topics"] if ASKED + t["id"] == key and t.get("asked")}
    try:
        asked = found[org_holding(found.get, named)]
    except LookupError as exc:
        if type(exc) is not LookupError:        # not "it isn't there": two have it, or it can't be told
            raise
        return False
    if at != asked["at"]:
        return None
    now = asks.now_iso()
    seen_book().put_away({ASKED_AWAY + x["id"]: f"{now}/{x['state']}" for part in ("open", "today", "earlier") for x in asked[part]}, n)
    return True


def put_asked_back(ids: list[str], n: str = "") -> bool:
    """Undo :func:`dismiss_asked` for the lines *ids*, all that stood on the card."""
    return seen_book().take_back([ASKED_AWAY + i for i in ids], n)


def _places(org: str) -> dict[str, dict]:
    """``{message id: where it was written}``."""
    try:
        return {k.rpartition(":")[2]: r.get("place") or {} for k, r in message_service().current(org)}
    except Exception:  # noqa: BLE001 — the section of its session does as well
        logger.warning("summary: the messages of %s are unreadable", org, exc_info=True)
        return {}


def put_messages_away(org: str, had: dict[str, str], n: str = "") -> bool:
    """One "Dismiss" under a card puts away what stood there and all that is
    older in the same place, so that nothing comes up behind it. *had*: {key:
    when it last moved, as the page knew it}, the tapped one first. Each gets
    its own mark, of that very time: what the page didn't have yet still shows,
    an answer that comes later as well as one that was written before and only
    arrives now. The operator's own mark, beside what they have seen: a
    message's rows each have one writer already, and this is neither of them."""
    marks = {AWAY + k: at for k, at in had.items() if asks._ts(at) and message_service().message(org, k)}
    if marks:
        seen_book().put_away(marks, n)
    return bool(marks)


def put_message_away(org: str, key: str, n: str = "") -> bool:
    """The same for one, by a page that doesn't say what it had."""
    from tools.dashboard.plugins.summary import answers
    row = message_service().message(org, key)
    if not row:
        return False
    seen_book().put_away({AWAY + key: answers.after(asks.now_iso(), (row["replies"] or [row])[-1]["at"])}, n)
    return True


def put_messages_back(keys: list[str], n: str = "") -> bool:
    """Undo of either: all that one tap put away."""
    return seen_book().take_back([AWAY + k for k in keys], n)


# --------------------------------------------------------------------------
# Page state: summary-view/4

def _overview_topic(org: str, session: str) -> dict:
    """now + progress from the session's newest overview (schema v0 rules)."""
    try:
        newest = librarian.service().store.newest(org, session)
    except Exception:  # noqa: BLE001
        newest = None
    if not newest:
        return {}
    from tools.summaryview import rules
    doc = rules.parse(newest["markdown"])
    items = []
    for sec in doc["sections"]:
        kind, _ = rules._kind(sec["heading"])
        if kind not in ("now", "next", "done"):
            continue
        for it in sec["items"][:8]:
            st, text = rules._state(it, {"now": "active", "next": "next", "done": "done"}[kind])
            items.append({"text": rules._strip(text)[:90], "state": {"paused": "next", "blocked": "next",
                                                                        "info": "next"}.get(st, st)})
    out = {"now": rules._strip(doc["headline"])[:160]} if doc["headline"] else {}
    if doc["front"].get("title") or doc["headline"]:
        out["_title"] = rules._strip(doc["front"].get("title") or doc["headline"])
    if items:
        order = {"done": 0, "active": 1, "next": 2}
        out["progress"] = {"title": doc["front"].get("title", "Plan")[:60] or "Plan",
                           "items": sorted(items, key=lambda i: order.get(i["state"], 3))[:12]}
    return out


SESSION_ID = re.compile(r"^(?:auto|host|chat|chatwith)-[\w-]+(?:@[\w.-]+)?$")


#: The one section of an organization for what has no other: never one for each.
OTHER_WORK, OTHER_ID = "Other work", "other-work"


def _names(row: dict, overview: dict) -> tuple[str, str]:
    """(short label, title) for a section. Never a session id: the overview's
    title, else the session's working label, else OTHER_WORK."""
    if (row.get("section") or "").strip():
        sec = row["section"].strip()
        return sec[:24], sec[:80]
    for cand in (overview.get("_title"), row.get("session_label")):
        c = (cand or "").strip()
        if c and not SESSION_ID.match(c):
            return _short(c), c[:80]
    return OTHER_WORK, OTHER_WORK


def _short(name: str) -> str:
    short = re.split(r"\s*[:—–]\s|\s-\s", name)[0].strip() or name
    if len(short) > 24:
        short = short[:25].rsplit(" ", 1)[0] if " " in short[:25] else short[:24]
    return short


def _own_names(org: str, topics: dict[str, dict], rows: list[tuple[str, dict]], titles: dict[str, str]) -> None:
    """A first session's section is called "Getting started" only until the
    person has said something there; then by what it is about: what its later
    questions name, its own title, its overview's, else the first words the
    person wrote; a tapped answer gives no name. No two of them stand side by side under one name. Only the name
    changes, never the section, so everything stays where it was."""
    from tools.dashboard.plugins.summary import quiet
    def own(name: str) -> bool:
        return bool(name) and not SESSION_ID.match(name) and asks.slug(name, 48) not in quiet.FIRST_NAMES
    first = [k for k, t in topics.items() if t["source"] and asks.slug(t["label"], 48) == quiet.FIRST]
    if not first:
        return
    try:                                    # all they wrote, also what no longer shows: a name doesn't go back
        sent = [m for _k, m in message_service().current(org)]
    except Exception:  # noqa: BLE001
        logger.warning("summary: messages of %s unreadable", org, exc_info=True)
        sent = []
    taken = {t["label"].lower() for k, t in topics.items() if k not in first}
    for k in sorted(first, key=lambda k: topics[k]["_t"]):
        t, cards = topics[k], sorted((r for _k, r in rows if r["session_ref"] == k), key=lambda r: r.get("created_at", ""))
        said = [(m["at"], m["text"]) for m in sent if m["to"] == k] + \
            [(r["answer"].get("at") or "", r["answer"].get("text") or "") for r in cards if (r.get("answer") or {}).get("option") == "own-words"]
        about = [(r.get("section") or "").strip() for r in reversed(cards)]
        if said or any(r.get("answer") for r in cards):         # a tap says that it began; the words on the button are ours, so they are no name
            about += [titles.get(k, ""), _overview_topic(org, k.partition("@")[0]).get("_title", ""), *(" ".join(x.split()) for _at, x in sorted(said))]
        name = next((c for c in about if own(c)), "")
        label, title = (_short(name), name[:80]) if name else (t["label"], t["title"])
        n, base = 1, label
        while label.lower() in taken:
            n += 1
            label = f"{base[:21].strip()} {n}"
        taken.add(label.lower())
        t["label"], t["title"] = label, title if n == 1 else f"{title[:76]} {n}"


def section_of(row: dict, projs: dict[str, dict]) -> str:
    """The section a card belongs to. What the session named wins: it knows what
    its question is about, and two sessions that name the same one share it. A
    name whose words are all in a project's name is that project. Without a
    name it is its session's project, else the session."""
    if not projs:
        return row["session_ref"]
    from tools.dashboard.plugins.summary import projects
    mine = projects.project_of(projs, row["session_ref"]) or projects.project_of(projs, row["session"])
    said = _words(row.get("section") or "")
    if said:
        fits = [k for k, rec in projs.items() if said <= _words(rec["name"])]
        return "p-" + (mine if mine in fits else sorted(fits)[0]) if fits else "s-" + asks.slug(row["section"], 40)
    return "p-" + mine if mine else row["session_ref"]


def _words(text: str) -> set[str]:
    return set(re.findall(r"\w+", text.lower()))


RECEIPT_DAYS = asks.RECEIPT_DAYS
_LOOK = None


_SPEECH = None


def document_speech():
    global _SPEECH
    if _SPEECH is None:
        from tools.dashboard.plugins.summary import documents
        _SPEECH = documents.MemorySpeech() if MOCK else documents.Speech()
    return _SPEECH


def look_book():
    global _LOOK
    if _LOOK is None:
        from tools.dashboard.plugins.summary import look
        _LOOK = look.Look(look.MemoryLook() if MOCK else look.SettingsLook())
    return _LOOK


def disk_warning() -> dict | None:
    """The line about a machine that runs out of disk; None when none does."""
    if MOCK:
        return None
    try:
        from tools.dashboard import machine_disk
        return machine_disk.warning()
    except Exception:  # noqa: BLE001 — the page stands without it
        logger.warning("summary: disk warning unreadable", exc_info=True)
        return None


def backup_warning() -> dict | None:
    """The line about a backup that fails on one of their computers; None when none does."""
    if MOCK:
        return None
    try:
        from tools.dashboard.plugins.backup import state
        return state.warning()
    except Exception:  # noqa: BLE001 — the page stands without it
        logger.warning("summary: the backups' state is unreadable", exc_info=True)
        return None


_TELLER = None


def back_again(org: str, cards: list[tuple[str, dict]]) -> dict[str, str]:
    """{key: why} for the questions of *cards* that were good for now and need the operator again (good.py)."""
    from tools.dashboard.plugins.summary import good
    out = {k: r["good_back"] for k, r in cards if r.get("good_back")}
    hid = {k: r for k, r in cards if r.get("good_for_now")}
    if hid:
        talks, wanted = card_talks(org, {k: r["session_ref"] for k, r in hid.items()}, None), asked_for(org)
        for k, r in hid.items():
            card = {"good": r["good_for_now"], "talk": talks.get(k)}
            good.heard(card, r.get("good_said") or "", done_on(card, wanted))
            if card.get("back"):
                out[k] = card["back"]
    return out


def done_on(card: dict, wanted: list[dict]) -> list[str]:
    """When what they had asked for on *card* was reported done, for each."""
    theirs = {x["id"].rpartition(":")[2] for x in (card.get("talk") or {}).get("lines") or [] if x["who"] == "you"}
    return [v["since"] for v in wanted if v["state"] == "done" and v["message"] in theirs]


#: What the last look for Auto went by, and when it was. What depends on the time alone is found within TOLD_ANYWAY_S.
_TOLD_BY: tuple[object, float] = (None, float("-inf"))
TOLD_ANYWAY_S = 60


def stirred(org: str) -> tuple:
    """Another value once any row behind the cards of *org* was written, here or by a
    sync. Reading them costs a signature each, about 1 ms; this is one question."""
    from tools.graph import settings_ops
    sets = (ASK_SET_ID, ANSWER_SET_ID, MESSAGE_SET_ID, MESSAGE_REPLY_SET_ID, SAY_SET_ID, REQUEST_SET_ID)
    db = settings_ops._open_read(org, ASK_SET_ID)
    try:
        return tuple(db.conn.execute(
            "SELECT count(*), max(rowid), sum(CAST(strftime('%s', updated_at) AS INTEGER)), sum(length(payload)) FROM settings "
            f"WHERE set_id IN ({','.join('?' * len(sets))}) AND updated_at >= ?", (*sets, _changed_since())).fetchone())
    finally:
        db.close()


def tell_auto() -> bool:
    """One look at the cards for Auto's session (told.py). Whether to look again at once."""
    global _TELLER, _TOLD_BY
    import time as _time
    from tools.dashboard.plugins.summary import addresses, auto, told
    if _TELLER is None:
        def cards(org: str) -> tuple[list, dict]:
            rows = ask_service().current(org)
            return rows, ask_service()._ops(org, [k for k, _r in rows])
        _TELLER = told.Teller(cards=cards, messages=message_service(), back=back_again, tag=lambda: librarian.machine_tag(),
                              is_here=lambda ref: addresses.is_here(ref), clock=lambda: ask_service().clock())
    them = auto.who()
    if them and (them["org"] not in shown_orgs() or not_writable(them["org"])):
        return False
    by = (them, stirred(them["org"])) if them and not MOCK else None
    if by and not _TELLER.waits and by == _TOLD_BY[0] and _time.monotonic() - _TOLD_BY[1] < TOLD_ANYWAY_S:
        return False
    soon = _TELLER.tick(them)
    _TOLD_BY = (by, _time.monotonic())
    return soon


def page_auto() -> dict | None:
    """Auto, before all organizations (auto.py); None while it isn't on.
    ``unreadable``: it can't be told right now, and the page keeps what it has."""
    from tools.dashboard.plugins.summary import auto
    try:
        them = auto.who()
        if not them:
            return None
        them["session"] = succession().follow(them["org"], them["session"])
        seen = seen_book().all() or {}
        return auto.for_page(them, message_service().current(them["org"]), session_state(them["session"]), _said, lambda lines: _talk(lines, seen), seen)
    except Exception:  # noqa: BLE001 — the page stands without it
        logger.warning("summary: Auto is unreadable", exc_info=True)
        return {"unreadable": True}


SIGNINS_S = 20.0                    # what another computer said of its refused sign-ins is asked anew after this
_SIGNINS: dict[str, tuple[float, list[dict]]] = {}


def _signins_of(machine_pub: str) -> list[dict]:
    """The refused sign-ins of another of the operator's computers, by itself:
    session rows are seen by an organization's members too, so they say only
    that a sign-in was refused and not whose."""
    import time as _time
    from tools.dashboard import remote_api
    at, said = _SIGNINS.get(machine_pub, (float("-inf"), []))
    if _time.monotonic() - at >= SIGNINS_S:
        try:
            status, data, _record = _run(remote_api.call_json((remote_api.FLEET, machine_pub), "GET", "/api/summary/signins/local", timeout=3.0), 4.0)
            if status == 200 and isinstance((data or {}).get("signins"), list):
                said = data["signins"]
        except Exception:  # noqa: BLE001 — what it said last stands
            logger.warning("summary: the refused sign-ins of another computer are unreadable", exc_info=True)
        _SIGNINS[machine_pub] = (_time.monotonic(), said)
    return said


def refused_signins() -> list[dict]:
    """The accounts whose sign-in is refused, with the sessions that wait on
    all their computers (refused_signin.joined); the page stands without it."""
    if MOCK:
        return []
    try:
        from tools.dashboard import refused_signin, server
        from tools.dashboard.plugins.summary import addresses
        streams = server._remote_subscriptions
        away = {a.partition("@")[2] for a, d in (streams.latest() if streams else {}).items() if d.get("blocked") == refused_signin.SIGNED_OUT}
        for pub in set(_SIGNINS) - away:
            _SIGNINS.pop(pub, None)
        return refused_signin.joined(refused_signin.accounts(), [(machine_label(), refused_signin.here()), *((addresses.called(pub), _signins_of(pub)) for pub in sorted(away))])
    except Exception:  # noqa: BLE001
        logger.warning("summary: the refused sign-ins are unreadable", exc_info=True)
        return []


def _no_start_on_a_refused_one(orgs: list[dict], signins: list[dict]) -> None:
    """The box that begins a session goes where a new one would start on an
    account that is refused: then there is no other (session_launcher.choose)."""
    harnesses = {x["harness"] for x in signins if not x["renewed"]}
    if not harnesses:
        return
    try:
        from agents import session_launcher, workspace_settings
        taken = {h for h in harnesses if (chosen := session_launcher.choose(h)[0]) is not None and chosen.refused}
        for one in orgs if taken else ():
            start = (one.get("quiet") or {}).get("start") or {}
            if start.get("can"):
                workspace = workspace_settings._workspaces_in_org(one["id"]).get(start.get("workspace") or "")
                if (getattr(workspace, "harness", "") or "claude") in taken:
                    one["quiet"].pop("start")
    except Exception:  # noqa: BLE001 — the box then stays, and the start itself says what is wrong
        logger.warning("summary: whether a new session would be refused can't be told", exc_info=True)


def page_look() -> dict:
    try:
        return look_book().for_page()
    except Exception:  # noqa: BLE001 — the page's own look
        logger.warning("summary: the page's look is unreadable", exc_info=True)
        return {}


def may_change_look(session: str) -> bool:
    """A session of the operator's own: this dashboard runs it, and it was not
    started for another member of an organization."""
    if MOCK:
        return True
    from tools.dashboard.dao import dashboard_db
    row = dashboard_db.get_session(session)
    return bool(row) and not row.get("owner_persona")


def asks_first(rec: dict) -> str:
    """Sort key: projects order among themselves by age, like sections do."""
    from tools.dashboard.plugins.summary import projects
    return projects.iso(rec.get("created_at"))


_FACES: dict[str, dict] = {}


def _org_face(org: str) -> dict:
    """The organization's name, color and icon, from its identity settings."""
    from tools.dashboard.org_identity import resolve_org_identity
    try:
        ident = resolve_org_identity(org)
    except Exception:  # noqa: BLE001 — unreadable settings: as it was last known, else an initial on its own color
        logger.warning("summary: identity of %s unreadable", org, exc_info=True)
        return dict(_FACES.get(org) or {"name": org.capitalize()})
    if ident["name"] == org and org in _FACES:  # what it answers for one it can't read
        return dict(_FACES[org])
    out = {"name": ident["name"] if ident["name"] != org else org.capitalize(), "color": ident["color"]}
    if ident.get("favicon"):
        out["icon"] = ident["favicon"]
    if ident["name"] != org:
        _FACES[org] = dict(out)
    return out


def _org_state(org: str, seen: dict[str, str] | None, now: float) -> dict:
    """One organization of the page, from its own rows alone."""
    svc = ask_service()
    topics: dict[str, dict] = {}
    rows, projs = svc.current(org), page_projects(org)
    titles = {} if MOCK else {s["ref"]: s["title"] for s in live_session_rows(org) if s["ref"]}
    kept, writes = decided_by_section(rows, projs, now), not projs or MOCK or _writes(org, status_service())
    for pkey, rec in projs.items():
        from tools.dashboard.plugins.summary import projects, updates
        mark = section_seen(seen, STATUS_AWAY + pkey, org)
        status = projects.page_status(rec, decided=kept["p-" + pkey])
        if status is not None and not projects.is_away(rec["status"], mark):
            if seen is not None:
                status["seen_at"] = section_seen(seen, STATUS_SEEN + pkey, org) or None
                status["looked_at"] = seen.get(LOOKED + section_mark(STATUS_SEEN + pkey, org))
        else:                               # nothing written, or put away: what was decided since still has to be found
            status = projects.decided_only([x for x in kept["p-" + pkey] if x["at"] > mark])
        run = run_info(org, projs, pkey) if writes else None
        last = None if status else projects.page_status(rec)        # dismissed: still what was last known
        topics["p-" + pkey] = {"id": "p-" + pkey, "label": updates.clip(rec["name"], 24).replace(" &\u2026", "\u2026"), "title": rec["name"][:80],
                               "source": {"kind": "session", "ref": ""}, "now": "", "asks": [],
                               "_t": asks_first(rec), **({"status": status} if status else {}), **({"run": run} if run else {}), **({"last": last} if last else {})}
    def other_work() -> dict:
        return topics.setdefault(OTHER_ID, {"id": OTHER_ID, "label": OTHER_WORK, "title": OTHER_WORK, "source": None, "now": "", "asks": [], "_t": ""})

    def section(row: dict) -> dict:
        """The section a card of this session belongs to, made when it is the first there."""
        sid = section_of(row, projs)
        t = topics.get(sid)
        if t is None:
            ov = _overview_topic(org, row["session"])
            label, title = _names({**row, "session_label": row.get("session_label") or titles.get(row["session_ref"])}, ov)
            if title == OTHER_WORK:
                return other_work()
            ov.pop("_title", None)
            t = topics[sid] = {"id": asks.slug(sid, 48), "label": label, "title": title,
                               # A card the dashboard filed has no session to open or write to.
                               "source": None if asks.is_dashboards(row) else {"kind": "session", "ref": row["session_ref"]},
                               "now": "", "asks": [], "_t": row.get("created_at", "")}
            t.update(ov)
        return t

    from tools.dashboard.plugins.summary import better
    try:
        wanted_better = better.requests(message_service(), org)
    except Exception:  # noqa: BLE001 — the cards stand without it
        logger.warning("summary: what was asked of the choices in %s is unreadable", org, exc_info=True)
        wanted_better = {}
    pages = pages_on_cards(org, [k for k, r in rows if r["state"] == "shown" and on_page(r, now)])
    for key, row in rows:
        if not on_page(row, now):
            continue
        t = section(row)
        card = asks.page_ask(svc.with_designs(key, better.face(row)), key)
        said = better.for_page(row, wanted_better.get(key, []), "~" if seen is None else seen.get(key), now=now)      # "~", unknown: nothing is new
        if said:
            card["better"] = said
        if key in pages:
            card["page"] = pages[key]
        if card["ref"]:                     # its working title, for the link that names it
            title = titles.get(row["session_ref"]) or row.get("session_label") or ""
            if title and not SESSION_ID.match(title):
                card["ref"]["label"] = title
        if asks.is_dashboards(row):         # named here, for the operator's eyes; never in the stored row
            from tools.dashboard import use_control
            card.update(use_control.name_for_operator((row.get("submitted") or {}).get("action") or {}))
        if seen is not None:                # null: never seen; left out: unknown, so nothing glows
            card["seen_at"], card["looked_at"] = seen.get(key), seen.get(LOOKED + key)
            if (row.get("answer") or {}).get("old") and card["state"] != "yours":
                card["seen_at"] = card["updated_at"]        # answered days ago, delivered now: no news to them
        t["asks"].append(card)
    # A reply to words on a card that has left the page stands in the card's section.
    on_it, sent = {a["id"] for t in topics.values() for a in t["asks"]}, sent_messages(org, seen)
    for m in list(sent):
        if m["place"].get("kind") != "card" or m["place"].get("ref") in on_it:
            continue
        from tools.dashboard.plugins.summary import updates
        try:
            card = svc.card(org, m["place"]["ref"])
            if orphaned(m, card):
                t = section(card or {"session_ref": m["to"]["ref"], "session": m["to"]["ref"].partition("@")[0], "created_at": m["at"]})
                m["place"] = {"kind": "section", "ref": t["id"], "about": "",
                              "on": updates.clip(m["place"].get("about") or (card or {}).get("ask") or "", 80)}
                t["_said"] = True
        except Exception:  # noqa: BLE001 — one message is left out, never the page
            logger.warning("summary: message %s has no place", m.get("id"), exc_info=True)
            sent.remove(m)
    from tools.dashboard.plugins.summary import projects
    status = projects.decided_only([x for x in kept[OTHER_ID] if x["at"] > section_seen(seen, "away:status:" + OTHER_ID, org)])
    if status:
        other_work()["status"] = status
    requests: dict[str, tuple[dict, list]] = {}
    wanted = asked_for(org)
    said_in = _places(org) if any(v["message"] for v in wanted) else {}

    def asked_section(v: dict) -> dict:
        """Where it was said: the section of its message, else of the session
        that named it; else of the one that does it. A request alone never
        makes a section (the operator, OD-149: three "Untitled work")."""
        place = said_in.get(v["message"]) or {}
        for t in topics.values():
            if place.get("ref") and (t["id"] == place["ref"] if place.get("kind") != "card" else any(a["id"] == place["ref"] for a in t["asks"])):
                return t
        who = [r for r in (v["named_by"], v["ref"]) if r]
        if projs:
            from tools.dashboard.plugins.summary import projects
            for r in who:
                proj = projects.project_of(projs, r)
                if proj:
                    return topics["p-" + proj]
        return next((topics[r] for r in who if r in topics), None) or other_work()
    for v in wanted:
        t = asked_section(v)
        requests.setdefault(t["id"], (t, []))[1].append(v)
    def named(ref: str) -> str:
        title = titles.get(ref)
        return title if title and not SESSION_ID.match(title) else "the session"
    for t, items in requests.values():
        if asked_is_away(items, seen):
            continue
        t["asked"] = asked_service().for_page(items, named)
        t["looked_at"] = (seen or {}).get(LOOKED + section_mark("asked:" + t["id"], org))
    # A project with neither a question nor a status is sent only when a
    # status could be written: the page keeps it among its quiet sections.
    topics = {k: t for k, t in topics.items() if t["asks"] or t.get("status") or t.get("run") or t.get("asked") or t.pop("_said", False)}
    for k, t in topics.items():
        if k.startswith(("p-", "s-")) and t["source"]:      # a message goes to the session the operator heard from last
            refs = sorted((a["updated_at"], a["ref"]["ref"]) for a in t["asks"]
                          if (a.get("ref") or {}).get("ref"))        # the dashboard's own cards have no session
            if not refs:                    # its cards have gone and a message is left: whoever that was with
                refs = sorted((m["updated_at"], m["to"]["ref"]) for m in sent if m["to"].get("ref")
                              and m["place"].get("kind") in ("section", "line") and m["place"].get("ref") == k)
            t["source"]["ref"] = refs[-1][1] if refs else _member_ref(projs[k[2:]]) if k.startswith("p-") else ""
    for t in topics.values():               # the session's own title, for the link that names it
        if t["source"] and titles.get(t["source"]["ref"]) and not SESSION_ID.match(titles[t["source"]["ref"]]):
            t["source"]["label"] = titles[t["source"]["ref"]]
    if not projs:
        _own_names(org, topics, rows, titles)
    working = working_sessions(org) if topics and not MOCK else None
    for k, t in topics.items():             # an empty section still says whether somebody is at work there
        who = projects.member_names(projs[k[2:]]) if k.startswith("p-") else \
            {str((x or {}).get("ref") or "").partition("@")[0] for x in [t["source"], *(a.get("ref") for a in t["asks"])]} - {""}
        n = working(who) if working else None
        if n is not None:
            t["working"] = n
    out = []
    from tools.dashboard.plugins.summary import good, rank
    shown = [a for t in topics.values() for a in t["asks"]]
    talks, hid = card_talks(org, {a["id"]: a["ref"]["ref"] for a in shown if a.get("ref")}, seen), {k: r.get("good_said") or "" for k, r in rows}
    for a in shown:
        if a["id"] in talks:
            a["talk"] = talks[a["id"]]
        if a.get("good"):
            good.heard(a, hid[a["id"]], done_on(a, wanted))
        if "answer" not in a:
            a["rank"] = rank.of(a)
    for t in sorted(topics.values(), key=lambda x: (*rank.section(x), x["_t"])):
        t.pop("_t")
        t.pop("_said", None)
        t["asks"].sort(key=rank.card)
        if not t["now"]:
            n = sum(1 for a in t["asks"] if "answer" not in a)
            told = any(((a.get("answer") or {}).get("work") or {}).get("update") for a in t["asks"])
            t["now"] = "" if t["source"] is None or n or told or t.get("status") or not t["asks"] else "Working on your answers."
        if t.get("status"):
            from tools.dashboard.plugins.summary import projects
            name_links(org, [x for k in (*projects.LISTS, "decided") for x in t["status"].get(k) or []], (t["source"] or {}).get("ref") or "")
        out.append(t)
    with_line_talks(org, out, seen, named)
    stamps = [r.get("updated_at", "") for _, r in rows]
    sections = section_talks(org, {t["id"]: t["source"]["ref"] for t in out if t.get("status") and (t["source"] or {}).get("ref")}, seen)
    for t in out:
        if t["id"] in sections:
            t["talk"] = sections[t["id"]]
    over, over_row = page_overview(org), _overview_row(org)
    parts = page_areas(org, rows)
    talk, box = page_talk(org), page_box(org)
    from tools.dashboard.plugins.summary import quiet
    calm = {} if any(t.get("asks") or t.get("status") or t.get("asked") for t in out) else {"quiet": {"lately": quiet.lately(over_row, projs, lambda at: now - asks._ts(at)),
                                     **({} if box.get("box") or MOCK else {"start": starts().of(org)})}}
    stopped = stopped_sessions(org, seen)
    new = onboarding(org) if not over else None
    if new:
        calm = {}
        if "box" in box and not box["box"]:
            box = {"box": _autos_box(new.get("ref") or "")}
    first = first_session(org) if calm and not over and not talk and not stopped else None
    if first:                                                     # it stands alone: nobody else is at work yet, and nothing is done
        calm, box = {"quiet": {"lately": [], "first": first}}, {"box": None}
    auto = auto_of(org)
    return ({"id": org, **_org_face(org), **({"auto": auto} if auto else {}), **calm, **({"onboarding": new} if new else {}), **({"stopped": stopped} if stopped else {}), **({"overview": over} if over else {}), **({"areas": parts} if parts else {}), **({"talk": talk} if talk else {}), **box, "updated_at": max(stamps) if stamps else asks.now_iso(),
                 "messages": page_messages(org, sent, out),
                 "topics": out or [{
        "id": "quiet", "label": "All", "title": "Nothing waiting",
        "source": {"kind": "session", "ref": ""}, "now": "No session is waiting on you.", "asks": []}]})


def _only_a_line(org: str, line: str, why: str) -> dict:
    """An organization, or the page itself, that has nothing to show but why."""
    face = _org_face(org) if org else {"name": "Home"}
    return {"id": org, **face, "trouble": why, "updated_at": asks.now_iso(), "messages": [], "topics": [{
        "id": "quiet", "label": "All", "title": line, "source": {"kind": "session", "ref": ""}, "now": line, "asks": []}]}


def without_comments(state: dict) -> dict:
    """The state for a page that doesn't know comments (one still open in an
    older version), as it was before there were any."""
    for o in state["orgs"]:
        o.pop("box", None)
        talk = o.get("talk")
        if talk:
            talk["lines"] = [x for x in talk["lines"] if x.get("kind") != "comment"]
            if not talk["to"]:
                del o["talk"]
    return state


def said_there(one: dict) -> list[dict]:
    """The lines of an organization's conversation on the page: what they
    wrote there without a card, and what was answered."""
    return (one.get("talk") or {}).get("lines") or []


@one_load
def build_state(selected: dict | None = None) -> dict:
    """summary-view/5: per organization, one topic per session with open
    questions or recent receipts. Answered asks come back as receipts (their
    work, with the plain truth about delivery and silence) until dismissed."""
    import time as _time
    now = _time.time()
    seen = seen_book().all()
    got = orgs_now()
    orgs = []
    for org in got.shown:
        try:
            one = _org_state(org, seen, now)
        except Exception:  # noqa: BLE001 — one organization's trouble isn't the others'
            if len(got.shown) == 1:             # the page keeps what it has when it hears nothing
                raise
            logger.warning("summary: %s could not be drawn", org, exc_info=True)
            one = _only_a_line(org, page_orgs.UNREADABLE, "unreadable")
        if org != PERSONAL:                     # its sessions make no projects, so there is nothing to switch on
            one["unattended"] = org in got.unattended
        if "trouble" not in one and not one.get("onboarding") and never_a_session(org):
            one["sessions"] = "none"            # else left out: there was one, or it isn't known
        if "trouble" not in one and one.get("unattended") is False and no_project_yet(org):
            one["projects"] = "none"            # the same; asked only where summaries could be offered
        if org != PERSONAL and org in without_keys(got.shown):
            one["joining"] = True
        # Their own space is there from the start; it shows once there is something in it, or where a session runs while none does elsewhere.
        if org == PERSONAL and orgs and not one.get("onboarding") and not (one.get("quiet") or {}).get("first") and not one.get("stopped") and not one.get("messages") and not said_there(one) and one["topics"][0]["id"] == "quiet" and "trouble" not in one \
                and (one.get("sessions") == "none" or any(o.get("sessions") != "none" for o in orgs)):
            continue
        orgs.append(one)
    orgs += [_only_a_line(o, line, why) for names, line, why in (
        (got.not_set_up, page_orgs.NOT_SET_UP, "not set up"), (got.unreadable, page_orgs.UNREADABLE, "unreadable"),
        (got.not_known_here, page_orgs.NOT_KNOWN_HERE, "not known here")) for o in names]
    if not orgs:
        orgs = [_only_a_line("", page_orgs.NO_LIST if not got.known else "No organization is shown here.", "unreadable" if not got.known else "none")]
    sel = selected or {}
    # It opens where something is: not on an organization without a session while there is one elsewhere.
    # Where the first session's question will stand, where one stopped at work, or where a session was begun with their
    # sentence and hasn't answered yet, as long as nothing else needs them.
    first = next((o for o in orgs if o.get("onboarding") or (o.get("quiet") or {}).get("first") or o.get("stopped") or o["id"] == PERSONAL and any(x.get("started") for x in said_there(o))), None) if not any(t["asks"] for o in orgs for t in o["topics"]) else None
    org0 = next((o for o in orgs if o["id"] == sel.get("org")), first or next((o for o in orgs if o.get("sessions") != "none" and "trouble" not in o), orgs[0]))
    topic0 = next((t for t in org0["topics"] if t["id"] == sel.get("topic")), org0["topics"][0])
    left, disk, backup, signins = setup_left(orgs), disk_warning(), backup_warning(), refused_signins()
    _no_start_on_a_refused_one(orgs, signins)
    again = sign_in_again(got.shown, any(o.get("joining") for o in orgs))
    waiting, auto = address_waiting(), page_auto()
    return {**({"auto": auto} if auto else {}), "version": "summary-view/6", "generated_at": asks.now_iso(), "orgs": orgs, "look": page_look(), "writer_needs": summaries_need(), **({"setup": left} if left else {}), **({"disk": disk} if disk else {}), **({"backup": backup} if backup else {}), **({"signins": signins} if signins else {}), **({"sign_in": list(again)} if again else {}), **({"address_waiting": waiting} if waiting else {}),
            "selected": {"org": org0["id"], "topic": topic0["id"]}}



def address_waiting() -> str:
    """The address somebody went on without in the set-up ('Go on here'):
    the page then asks how it stands and says when it is ready; '' otherwise,
    and then nothing is asked at all."""
    if MOCK:
        return ""
    try:
        from tools.dashboard import onboarding_state
        return str(onboarding_state.read_state().get("address_waiting") or "")
    except Exception:  # noqa: BLE001 - unreadable: no line, nothing asked
        return ""


# --------------------------------------------------------------------------
# Reviews of waiting sessions (waiting.py): shadow only, off until switched on

_WAITING = None


def waiting_mode() -> str:
    """off | shadow. Needs the start limits every kind of unattended work
    shares (agents.use_gate); without them it is off."""
    import importlib.util
    mode = str(librarian.service().store.config().get("waiting_mode") or "off")
    return "shadow" if mode == "shadow" and importlib.util.find_spec("agents.use_gate") else "off"


_waiting_load, _waiting_save = _records(WAITING_SET_ID)


def _sessions_everywhere() -> dict[str, dict]:
    """``{name@machine: status row}`` of every machine, as the sessions list
    shows them: activity, context tokens and transcript."""
    from tools.dashboard import server, session_presence
    from tools.dashboard.dao import sessions as dao_sessions
    here = machine_label()
    out = {f"{r['tmux_name']}@{here}": r for r in dao_sessions.get_session_status_rows(None)}
    held = server._remote_subscriptions
    for r in session_presence.status_rows(session_presence.remote_status_rows(), session_presence.org_status_rows(),
                                          held.latest() if held else {}):
        out[r["tmux_name"]] = r
    return out


def _waiting_items(org: str) -> list[dict]:
    """Sessions of *org* with a question the operator has not answered."""
    live = _sessions_everywhere()
    out = []
    for key, row in ask_service().view(org):            # with the operator's answers, which have their own rows
        if row.get("state") != "shown" or row.get("dismissed"):
            continue
        s = live.get(row["session_ref"]) or {}
        out.append({"session_ref": row["session_ref"], "session": row["session_ref"].split("@", 1)[0],
                    "ask_key": key, "ask_changed_at": row.get("updated_at"), "question": row["ask"],
                    "asked_at": row["created_at"], "label": s.get("label") or row.get("session_label", ""),
                    "last_activity": s.get("last_activity"), "context_tokens": s.get("context_tokens"),
                    "busy": s.get("attention") not in (None, "", "idle"), "source": s.get("graph_source_id")})
    return out


def _turns(org: str, source: str | None) -> list[dict]:
    """A transcript in *org*'s own store; another organization's reads as none."""
    if not source:
        return []
    from tools.graph import ops
    got = ops.read_source_full(source, max_chars=0, org=org, peers=[])
    return list((got or {}).get("entries") or [])


def _bead_text(org: str, bead: str) -> str:
    from tools.dashboard.dao import beads as dao_beads
    b = dao_beads.get_bead(bead, org=org)
    if not b:
        return ""
    return (f"{bead} · {b.get('title')} · {b.get('status')}\n{b.get('description') or ''}\n"
            f"ACCEPTANCE: {b.get('acceptance_criteria') or 'none written'}")


def _waiting_packs(org: str, picked: list[dict]) -> dict[str, dict]:
    import time as _time
    from tools.dashboard.plugins.summary import waiting
    sources = {ref.split("@", 1)[0]: r.get("graph_source_id") for ref, r in _sessions_everywhere().items()}
    out = {}
    for it in picked:
        try:
            turns = _turns(org, it.get("source"))
            if not turns:
                continue
            beads = [t for t in (_bead_text(org, b) for b in waiting.named_beads(turns)) if t]
            peers = {n: _turns(org, sources.get(n)) for n in waiting.named_sessions(it["session"], turns)}
            out[it["session_ref"]] = {
                "pack": waiting.build_pack(it, turns, now=_time.time(), beads=beads, peers=peers),
                "operator": waiting.operator_words(turns, peers)}
        except Exception:  # noqa: BLE001 — one unreadable session is left out, and looked at next time
            logger.warning("summary: could not gather %s for a waiting review", it["session_ref"], exc_info=True)
    return out


def _packs_file(key: str, prefix: str = "waiting-review"):
    from tools.data_paths import resolve_store
    return resolve_store("agent_runs") / f"{prefix}-{key}" / "packs.json"


def _keep_packs(key: str, packs: dict[str, dict], prefix: str = "waiting-review") -> None:
    import json
    path = _packs_file(key, prefix)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(packs))


def _kept_packs(key: str, prefix: str = "waiting-review") -> dict[str, dict]:
    import json
    try:
        return json.loads(_packs_file(key, prefix).read_text())
    except (OSError, ValueError):
        return {}                               # every quote then fails its check: rejected, never sent


def waiting_service():
    global _WAITING
    if _WAITING is None:
        from tools.dashboard.plugins.summary import activity, waiting
        _WAITING = waiting.WaitingService(
            load=_waiting_load, save=_waiting_save, mode=waiting_mode, owner=_is_status_owner,
            items=_waiting_items, packs=_waiting_packs, keep=_keep_packs, kept=_kept_packs,
            launch=lambda org, text: _run(_launch_status_async(org, text, waiting.ACTION), timeout=60),
            run_state=_run_state, report=activity.record_waiting_review)
    return _WAITING


# --------------------------------------------------------------------------
# Attention reviews (attention_review.py): shadow only, off until switched on

_ATTENTION = None
ATTENTION_FILES = "attention-review"


def attention_mode() -> str:
    """off | shadow. Needs the start limits, as waiting_mode."""
    import importlib.util
    mode = str(librarian.service().store.config().get("attention_mode") or "off")
    return "shadow" if mode == "shadow" and importlib.util.find_spec("agents.use_gate") else "off"


_attention_load, _attention_save = _records(ATTENTION_SET_ID)


def _records_since(org: str, since: float) -> list[str]:
    """Tasks and notes of *org* created after *since*, one line each. What
    can't be read is said, so the reader doesn't take it for "none"."""
    import time as _time
    from tools.dashboard.dao import beads as dao_beads
    from tools.graph import ops
    out = []
    try:
        rows = dao_beads.get_beads_created_since(_time.strftime("%Y-%m-%d %H:%M:%S", _time.gmtime(since)), org=org)
        out += [f"{str(b['created_at'])[11:16]} task {b['id']}: {b['title']}" for b in rows]
    except Exception:  # noqa: BLE001
        logger.warning("summary: tasks of %s unreadable for an attention review", org, exc_info=True)
        out.append("(the list of tasks could not be read)")
    try:
        rows = ops.list_notes(org=org, peers=[], since=_time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(since)), limit=100)
        out += [f"{str(n.get('created_at') or '')[11:16]} note {str(n['id'])[:12]}: {str(n.get('title') or '')[:140]}"
                for n in rows]
    except Exception:  # noqa: BLE001
        logger.warning("summary: notes of %s unreadable for an attention review", org, exc_info=True)
        out.append("(the list of notes could not be read)")
    return out


def _session_turns(org: str, name: str, row: dict | None = None) -> list[dict]:
    """A session's transcript in *org*'s own store, running or ended."""
    from tools.graph import ops
    source = (row or {}).get("graph_source_id") or (ops.get_session(name, org=org) or {}).get("id")
    return _turns(org, source)


def _attention_gather(org: str, session_ref: str, rec: dict, now: float, whole: bool) -> list[dict]:
    """The material of one session of *org*, from that organization's own
    store. A session this machine doesn't know as *org*'s gives none."""
    from tools.dashboard.plugins.summary import attention_review as ar, waiting
    known = _sessions_everywhere()
    name = session_ref.split("@", 1)[0]
    turns = _session_turns(org, name, known.get(session_ref) or {"graph_source_id": rec.get("source")})
    if not turns:
        return []
    by_name = {ref.split("@", 1)[0]: r for ref, r in known.items()}
    scope_from = float(rec.get("whole_to" if whole else "reviewed_to") or 0)
    fresh = [t for t in ar.operator_messages(turns) if waiting.epoch(t.get("created_at")) > scope_from]
    since = (waiting.epoch(fresh[0].get("created_at")) if fresh else now) - ar.CONTEXT_S
    peers = []
    for n in ar.named_sessions(name, turns, since):
        r = by_name.get(n)
        theirs = _session_turns(org, n, r)
        if not theirs and (r or {}).get("org") != org:
            continue                             # unknown, or another organization's: nothing is said about it
        spoke = [t for t in theirs if waiting.speaker(t) == "SESSION"]
        peers.append({"name": n, "alive": str((r or {}).get("state") or "").lower() not in ("", "dead", "launch", "launching"), "turns": len(spoke),
                      "last_active": str(spoke[-1].get("created_at") or "")[:16] if spoke else ""})
    successor = None
    to = succession().follow(org, session_ref)
    if to != session_ref:
        theirs = _session_turns(org, to.split("@", 1)[0], known.get(to))
        successor = (to, theirs) if theirs else None
    parts = ar.build_material(session_ref, turns, scope_from=scope_from, now=now, open_items=rec.get("open") or [],
                              peers=peers, records=_records_since(org, since), successor=successor)
    said = waiting.operator_words(turns)
    return [{**p, "said": said} for p in parts]


def _attention_look(org: str, refs: list[str], since: float) -> dict[str, dict]:
    """``{session_ref: {source, times, ended, to}}``: every session of *org*
    the operator spoke to after *since*, and *refs*. One that has ended is
    known by the transcript its record names."""
    import time as _time
    from tools.dashboard.plugins.summary import waiting
    from tools.graph import ops
    known = _sessions_everywhere()
    by_source = {str(r["graph_source_id"]): ref for ref, r in known.items() if r.get("graph_source_id")}
    records = _attention_load(org)
    by_source.update({rec["source"]: ref for ref, rec in records.items()
                      if rec.get("source") and rec["source"] not in by_source})
    times: dict[str, list[float]] = {}
    sources: dict[str, str] = {}
    rows = ops.list_attention(org=org, last=5000, since=_time.strftime("%Y-%m-%dT%H:%M:%SZ", _time.gmtime(since)))
    for m in rows:
        ref = by_source.get(str(m["source_id"]))
        if waiting.speaker({"role": "user", "content": m["content"]}) != "OPERATOR":
            continue                            # as the review itself decides it
        if ref is None:
            continue                            # ended before it was ever seen running here
        times.setdefault(ref, []).append(waiting.epoch(m["created_at"]))
        sources[ref] = str(m["source_id"])
    here = machine_label()
    reachable = {ref.partition("@")[2].lower() for ref in known}
    follow, taken = succession(), succession().records(org)
    out = {}
    for ref in {*times, *refs}:
        name, _, machine = ref.partition("@")
        if ref in known:
            ended = str(known[ref].get("state") or "").lower() == "dead"
        elif machine.lower() == here.lower():
            ended = session_ended(name)
        else:                                   # a machine that answers and doesn't list it; silence is not an end
            ended = machine.lower() in reachable
        to = follow.follow(org, ref, taken)
        out[ref] = {"source": sources.get(ref, ""), "times": sorted(times.get(ref, [])), "ended": ended,
                    "to": "" if to == ref else to}
    return out


def _recheck_look(org: str, refs: list[str]) -> tuple[dict[str, dict], float]:
    """What recheck.Rechecks asks of each session, and when the operator last
    did something here: answered, took back, dismissed or wrote. Not what they
    saw: a page nobody touches marks its top card as seen by itself."""
    import time as _time
    from tools.dashboard.plugins.summary import messages, projects
    found = _attention_look(org, refs, _time.time() - 2 * 86400)
    here = machine_label().lower()
    up = {here} | {ref.partition("@")[2].lower() for ref in _sessions_everywhere()}
    projs = _projects_load(org)
    said: dict[str, list[float]] = {}
    for ref, f in found.items():
        said.setdefault(projects.project_of(projs, ref) or ref, []).extend(f["times"])
    changed: dict[str, float] = {}
    for _k, r in ask_service().current(org):
        at = asks._ts(((r.get("answer") or {}).get("work") or {}).get("at") or "")
        changed[r["session_ref"]] = max(at, changed.get(r["session_ref"], 0.0))
    overviews = newest_overviews(org, {r.partition("@")[0] for r in refs})
    acts = [asks._ts(op.get(k) or "") for op in ask_service().answers.all(org).values() for k in ("at", "taken_back_at", "dismissed_at")]
    acts += [asks._ts(r.get("at") or "") for _k, r in message_service().current(org) if (r.get("place") or {}).get("kind") != messages.TOLD]
    acts += [t for f in found.values() for t in f["times"]]
    return {ref: {"times": sorted(said.get(projects.project_of(projs, ref) or ref, [])), "ended": found[ref]["ended"],
                  "up": ref.partition("@")[2].lower() in up,
                  "changed": max(changed.get(ref, 0.0), asks._ts((overviews.get(ref.partition("@")[0]) or {}).get("at") or ""))}
            for ref in refs if ref in found}, max(acts, default=0.0)


def attention_service():
    global _ATTENTION
    if _ATTENTION is None:
        from tools.dashboard.plugins.summary import activity, attention_review
        _ATTENTION = attention_review.AttentionService(
            load=_attention_load, save=_attention_save, mode=attention_mode, owner=_is_status_owner,
            gather=_attention_gather, keep=lambda k, p: _keep_packs(k, p, ATTENTION_FILES),
            kept=lambda k: _kept_packs(k, ATTENTION_FILES),
            launch=lambda org, text: _run(_launch_status_async(org, text, attention_review.ACTION), timeout=60),
            run_state=_run_state, report=activity.record_attention_review, look=_attention_look)
    return _ATTENTION
