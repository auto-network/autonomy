"""Notice every message to a watched mailbox, and tell somebody.

The rows are ``dashboard.mail-watch`` on this computer (none by default, so
nothing is read). Once a minute the mailbox is opened read-only. Each new
message becomes one ``dashboard.mail-arrival`` record: time, address, the
sender's domain, size, kind and state. The message stays in the mailbox.

**What is read.** The headers, and the start of the first text part, in memory
and only to match words (mail_kinds.py). Attachments and pictures are never
fetched, no link is opened, no model is asked, and nothing the sender wrote is
stored or passed on except the domain of their address.

**Who is told.** The session the row names, with numbers and kinds. A message
that may report child abuse material, or be about intimate images, goes to the
operator: a card on the front page and a ring on the phone, again every six
hours until it is closed. So does one from an authority or about copyright that
is still open after a day. The same way they hear of a check that stays broken, of messages no session could
be told about, and of a check on another of their computers that has stopped.

Records are stored before the position, and a record's key names its message, so
a check that broke off is repeated without a second record. A new check goes
through the messages that are there already, 100 a minute for each folder. The
operator's card about those doesn't ring.
"""
from __future__ import annotations

import asyncio
import email
import email.policy
import hashlib
import logging
import re
import time
from collections import Counter
from datetime import datetime, timezone
from email.utils import getaddresses
from typing import Any, Callable, Iterator

from agents.capabilities.mailbox.backend import api
from tools.dashboard import mail_kinds
from tools.graph.schemas.mail_watch import ARRIVAL_SET_ID, CHILD_SAFETY, INTIMATE, SCHEMA_REVISION, STATE_SET_ID, WATCH_SET_ID

logger = logging.getLogger(__name__)

POLL_S = 60.0
#: What arrives within this time after a notice waits for the next one, so a
#: flood of messages is a few notices and not a flood of its own.
GATHER_S = 10 * 60
REMIND_S = 6 * 3600
#: How long a check fails before the session hears of it, and the operator.
FAILING_S, BROKEN_S = 3 * 60, 30 * 60
UNTOLD_S = 3600                 # a message no session could be told about
JOB_QUIET_S = 3600              # a job on the mail server that gave no sign of life
STATE_AGAIN_S = 15 * 60         # an unchanged state is written this often, to say that the check runs
STOPPED_S = 2 * 3600            # a state older than this: the check has stopped
DAY_S = 86400
#: A record is deleted this long after its message arrived, open or not; the
#: operator hears of an open one before. US law has a report of child abuse
#: material kept for a year after it was submitted, so that record goes by its
#: closing, and an open one never goes.
KEEP_S, WARN_S, KEEP_CHILD_SAFETY_S = 90 * DAY_S, 80 * DAY_S, 366 * DAY_S
#: Kinds the operator reads at once, and those they read when a day has passed.
AT_ONCE_KINDS, AFTER_A_DAY_KINDS = (CHILD_SAFETY, INTIMATE), ("authority", "copyright")
READ_PAGE = "/api/mail-watch/to-read"

AT_ONCE = 100                   # messages of one folder in one look; the rest a minute later
HEAD_BYTES, TEXT_BYTES = 16_384, 20_000
SKIP_FLAGS = {"\\sent", "\\drafts", "\\trash", "\\noselect", "\\nonexistent", "\\all"}
SKIP_NAMES = {"sent", "sent messages", "sent items", "drafts", "trash", "deleted messages", "deleted items"}

CARD_ACTION = "mail-watch"
SECTION = "Support mail"


class Failed(Exception):
    """A check that didn't work; ``why`` is one of the state's reasons."""

    def __init__(self, why: str, said: str = "") -> None:
        super().__init__(said or why)
        self.why = why


# ---------------------------------------------------------------------------
# Reading

def _password(entry: str) -> str:
    from tools.graph import settings_ops
    from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_SET_ID
    row = settings_ops.read_set_key(MACHINE_VAULT_AUDITED_SET_ID, entry, org="machine", peers=[])
    if row is None:
        raise Failed("no-password")
    if row.get("vault_error") is not None:
        raise Failed("vault-locked")
    value = str((row.get("payload") or {}).get("value") or "").strip()
    if not value:
        raise Failed("no-password")
    return value


def config(row: dict) -> api.MailboxConfig:
    """The mailbox of *row*. The row lies on this computer only, so where the
    password goes was decided here."""
    return api.MailboxConfig(imap_host=row["imap_host"], imap_port=int(row.get("imap_port") or 993), username=row["username"],
                             password=_password(row["vault_entry"]), folder="INBOX", smtp_host="", smtp_port=0, from_addr="")


def _parts(data) -> list[bytes]:
    return [item[1] or b"" for item in data if isinstance(item, tuple)]


def _message(raw: bytes):
    return email.message_from_bytes(raw, policy=email.policy.compat32)


def _header(msg, name: str) -> str:
    from email.header import decode_header, make_header
    value = str(msg.get(name) or "")
    try:
        return str(make_header(decode_header(value)))
    except Exception:  # noqa: BLE001 -- a header that can't be decoded is matched as it stands
        return value


def first_text(session, uid: int, head) -> str | None:
    """The start of the first text part, or None without one. Parts are asked
    for by number and by their type first, so no attachment is ever fetched."""
    section, kind = "1", head
    for _depth in range(6):
        if not kind.is_multipart() and kind.get_content_maintype() != "multipart":
            break
        section = section if kind is head else section + ".1"
        got = _parts(session.uid("FETCH", str(uid), f"(BODY.PEEK[{section}.MIME]<0.4096>)"))
        kind = _message(got[0] if got else b"")
    if kind.get_content_maintype() != "text" or kind.get_filename() or kind.get_content_disposition() == "attachment":
        return None
    got = _parts(session.uid("FETCH", str(uid), f"(BODY.PEEK[{section}]<0.{TEXT_BYTES}>)"))
    part = _message(b"")
    for name in ("Content-Type", "Content-Transfer-Encoding"):
        if kind.get(name):
            part[name] = kind[name]
    part.set_payload((got[0] if got else b"").decode("ascii", "surrogateescape"))
    raw = part.get_payload(decode=True) or b""
    try:
        return raw.decode(part.get_content_charset() or "utf-8", "replace")
    except LookupError:                     # an encoding nobody knows
        return raw.decode("utf-8", "replace")


def sender_domain(head) -> str:
    found = getaddresses([str(head.get("From") or "")])
    domain = found[0][1].rpartition("@")[2].lower().rstrip(".") if found else ""
    return domain if "." in domain and api._HOST.fullmatch(domain) else ""


def addressed_to(head, addresses: list[str]) -> str:
    """The first of *addresses* the message names, "" when it names none."""
    for names in (("To", "Cc"), ("X-Original-To", "Delivered-To", "Envelope-To")):
        named = {a.lower() for _n, a in getaddresses([str(v) for n in names for v in head.get_all(n, [])])}
        if hit := next((a for a in addresses if a.lower() in named), None):
            return hit
    return ""


def key_of(name: str, folder: str, valid: int, uid: int) -> str:
    return f"{name}-{hashlib.sha256(folder.encode()).hexdigest()[:8]}-{valid}-{uid}"


def _watched(session) -> Iterator[str]:
    for flags, folder in session.folders():
        if not flags & SKIP_FLAGS and folder.lower().rpartition("/")[2].rpartition(".")[2] not in SKIP_NAMES:
            yield folder


def look(name: str, row: dict, positions: dict, now: float, rules: mail_kinds.Rules) -> Iterator[tuple[list[tuple[str, dict]], dict]]:
    """The new messages, folder by folder, with the positions behind them."""
    with api._Session(config(row)) as session:
        for folder in _watched(session):
            if folder == row.get("sign_of_life"):
                continue
            valid = session.open(folder)
            before = positions.get(folder) or [valid, 0]
            after = int(before[1]) if before[0] == valid else 0         # the server numbered the folder anew
            found = api._text(session.uid("SEARCH", None, "UID", f"{after + 1}:*")).split()
            uids = sorted(u for u in map(int, found) if u > after)[:AT_ONCE]
            if not uids:
                continue
            data = session.uid("FETCH", ",".join(map(str, uids)), "(UID RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS (FROM TO CC SUBJECT "
                               f"CONTENT-TYPE CONTENT-TRANSFER-ENCODING CONTENT-DISPOSITION X-ORIGINAL-TO DELIVERED-TO ENVELOPE-TO)]<0.{HEAD_BYTES}>)")
            heads = {uid: (size, idate, raw) for uid, size, idate, raw in api._parse_fetch(data)}
            records = []
            for uid in uids:
                size, idate, raw = heads.get(uid) or (0, "", b"")       # one that can't be read is still one that came
                received = api._received(idate)
                record = {"watch": name, "org": row["org"], "at": received.timestamp() if received else now, "seen_at": now, "address": "", "sender_domain": "",
                          "size": size, "folder": folder, "uid": uid, "kind": "no-text", "state": "new"}
                try:
                    head = _message(raw)
                    record |= {"address": addressed_to(head, row["addresses"]), "sender_domain": sender_domain(head)}
                    subject = _header(head, "Subject")
                    record["kind"] = mail_kinds.kind_of(subject, None, rules)  # from the subject alone, if the rest can't be read
                    record["kind"] = mail_kinds.kind_of(subject, first_text(session, uid, head), rules)
                except api.MailboxError:
                    raise
                except Exception as exc:  # noqa: BLE001 -- a malformed message must not hide those behind it
                    logger.warning("mail watch: a message of %s could not be sorted (%s)", name, type(exc).__name__)
                records.append((key_of(name, folder, valid, uid), record))
            positions = {**positions, folder: [valid, uids[-1]]}
            yield records, positions


def job_seen(row: dict) -> float:
    """When the newest message came into the folder that shows that a job on the mail server runs; 0 without one."""
    with api._Session(config(row)) as session:
        if row["sign_of_life"] not in [folder for _flags, folder in session.folders()]:
            return 0.0
        session.open(row["sign_of_life"])
        uids = api._text(session.uid("SEARCH", None, "UID", "*")).split()
        if not uids:
            return 0.0
        data = session.uid("FETCH", uids[-1], "(UID RFC822.SIZE INTERNALDATE BODY.PEEK[HEADER.FIELDS (DATE)]<0.200>)")
        received = [api._received(idate) for _uid, _size, idate, _raw in api._parse_fetch(data)]
        return received[0].timestamp() if received and received[0] else 0.0


# ---------------------------------------------------------------------------
# Stores

class Store:
    """The rows in the graph. Tests give dictionaries in its place."""

    def rows(self, set_id: str, org: str) -> dict[str, dict]:
        from tools.graph import settings_ops
        return {m.key: dict(m.payload) for m in settings_ops.read_set(set_id, org=org, peers=[]).members}

    def put(self, set_id: str, key: str, row: dict, org: str) -> None:
        from tools.graph import settings_ops
        settings_ops.upsert_by_key(set_id, SCHEMA_REVISION, key, row, org=org)

    def remove(self, set_id: str, keys: set[str], org: str) -> None:
        from tools.graph import settings_ops
        ids = [m.id for m in settings_ops.read_set(set_id, org=org, peers=[]).members if m.key in keys]
        settings_ops.remove_raw_settings(ids, org=org)


# ---------------------------------------------------------------------------
# Telling

def _many(n: int, one: str, more: str = "") -> str:
    return f"{n} {one if n == 1 else more or one + 's'}"


_CALLED = {"authority": "from an authority or a lawyer", "intimate-images": "about intimate images", "copyright": "about copyright",
           "personal-data": "about personal data", "security": "about a security problem", "unsorted": "not sorted", "no-text": "without readable text",
           CHILD_SAFETY: "that may report child abuse"}


def notice(name: str, records: list[dict]) -> str:
    """What the session reads: numbers and kinds, nothing the sender wrote."""
    kinds = Counter(r["kind"] for r in records)
    to = Counter(r["address"] or "no named address" for r in records)
    old = sum(r["state"] != "new" for r in records)
    early = sum(r["state"] == "new" and bool(r.get("early")) for r in records)
    return (f"[Mail check] Mailbox \"{name}\": {_many(len(records) - old, 'new message')}"
            + (f", {early} of them from before the check began" if early else "") + (f", and {old} still open that you were told about before" if old else "") + " ("
            + ", ".join(f"{a}: {n}" for a, n in sorted(to.items())) + "). By words alone: "
            + ", ".join(f"{n} {_CALLED[k]}" for k, n in kinds.most_common()) + ".\n"
            "The messages are not shown here, because their text comes from outside. The records: "
            "curl -sk -H \"Authorization: Bearer $CROSSTALK_TOKEN\" $GRAPH_API/api/mail-watch/arrivals\n"
            "Close each one when it is dealt with: POST $GRAPH_API/api/mail-watch/arrivals/KEY/close {\"note\": \"what was done\"}. "
            "Do not ask for the text and do not open the mailbox. You are reminded daily of what is open.")


def _counts_from(r: dict) -> float:
    """When the time of a record begins: with its message, or with the first
    look for one that was nearly over by then."""
    return r["seen_at"] if r["seen_at"] - r["at"] >= WARN_S else r["at"]


def _when(at: float) -> str:
    return datetime.fromtimestamp(at, timezone.utc).strftime("%-d %B, %H:%M UTC")


_READ = {
    CHILD_SAFETY: {
        "ask": "may report child abuse", "done": "I've sent the report", "then": "Closed. The record is kept for a year",
        "note": "The operator says that the report to the national center was sent.", "other": "Not about child abuse",
        "title": "If it is such a report", "body": [
            "US law requires a report to the national center as soon as reasonably possible: report.cybertip.org.",
            "Do not open the reported address. Do not save, copy or forward anything. Do not delete the message."]},
    INTIMATE: {
        "ask": "may be about intimate images", "done": "I've dealt with it", "then": "Closed", "note": "", "other": "Not about intimate images",
        "title": "If it is such a request", "body": ["US law may give 48 hours from the arrival of the message to remove the images."]},
}


def read_card(name: str, org: str, kind: str, records: dict[str, dict], now: float) -> tuple[dict, dict]:
    """The card about messages the operator has to read, and what its answer runs."""
    n, first, say = len(records), min(records.values(), key=lambda r: r["at"]), _READ[kind]
    it = "it" if n == 1 else "them"
    facts = [{"label": _when(r["at"]), "value": f"to {r['address'] or 'no named address'}, from {r['sender_domain'] or 'an unknown domain'}"}
             for r in sorted(records.values(), key=lambda r: r["at"])[:12]]
    return ({"id": f"mail-{name}-{kind}-{int(now // 60)}", "section": SECTION,
             "ask": f"{_many(n, 'message')} {say['ask']}. Will you read {it} now?",
             "why": f"The first came on {_when(first['at'])}. Only words were matched, and nobody has read {it}.",
             "default": "later",
             "options": [{"id": "done", "label": say["done"], "then": {"title": say["then"], "quiet": True}},
                         {"id": "other", "label": say["other"], "then": {"title": "The session for support mail handles " + it, "quiet": True}},
                         {"id": "later", "label": "Later", "then": {"title": "You are asked again in six hours", "quiet": True}}],
             "link": {"label": "Read the text", "href": READ_PAGE},
             "detail": [{"type": "facts", "id": "messages", "title": "Messages", "items": facts},
                        {"type": "text", "id": "law", "title": say["title"], "body": say["body"]}]},
            {"kind": CARD_ACTION, "about": f"read:{kind}:{name}", "org": org, "keys": sorted(records)})


_BECAUSE = {"vault-locked": "The vault on that computer is locked. Signing in there opens it.", "no-password": "The mailbox's password isn't in the vault of that computer.",
            "no-words": "The list of words that tells a report from other mail is missing or was refused.",
            "mail-server": "The mail server doesn't answer or refuses the sign-in.", "error": "The program itself fails."}


def fault_card(about: str, since: float, ask: str, why: str, now: float, link: dict | None = None) -> tuple[dict, dict]:
    """One card a day for as long as it lasts; the same fault that comes back
    later has another *since* and gets its own."""
    day = datetime.fromtimestamp(now, timezone.utc).strftime("%Y%m%d")
    return ({"id": f"mail-fault-{hashlib.sha256(f'{about}:{int(since)}'.encode()).hexdigest()[:8]}-{day}", "section": SECTION, "ask": ask,
             "why": f"Since {_when(since)}. {why}"[:400], "default": "leave", "link": link or {},
             "options": [{"id": "leave", "label": "Leave it", "then": {"title": "You are asked again tomorrow", "quiet": True}},
                         {"id": "done", "label": "I've seen to it", "then": {"title": "The next check shows it", "quiet": True}}]},
            {"kind": CARD_ACTION, "about": about})


class Operator:
    """The way to the person: a card on their front page, and their phone."""

    def _cards(self):
        from tools.dashboard.plugins.summary import runtime
        svc = runtime.ask_service()
        return svc, [(org, key, row) for org in {*runtime.shown_orgs(), runtime.PERSONAL} for key, row in svc.store.rows(org)
                     if ((row.get("submitted") or {}).get("action") or {}).get("kind") == CARD_ACTION]

    def tell(self, card: dict, action: dict, ring: bool = True) -> bool:
        """File *card* unless it is there, and ring once for it. One about
        messages lies in the person's own space alone: a row in an organization
        reaches every member. Where their page doesn't show that space, the
        phone rings in any case."""
        from tools.dashboard import web_push
        from tools.dashboard.plugins.summary import librarian, runtime
        svc, there = self._cards()
        if any(row.get("ask_id") == card["id"] for _o, _k, row in there):
            return True
        about_messages = action["about"].startswith("read:")
        seen = not about_messages or runtime.PERSONAL in runtime.shown_orgs()
        rung = 0
        if ring or not seen:
            rung = web_push.register_mail_watch_sync(card["id"], fault=not about_messages)
            if not rung:
                logger.warning("mail watch: no phone is registered on this computer for a notification")
        if not seen and not rung:
            return False                                        # nobody was told; tried again at the next look
        place = runtime.PERSONAL if about_messages else runtime.own_place()
        if place:
            self.withdraw({action["about"]}, there)             # the new one says what the old one did
            svc.file_own(place, librarian.machine_tag(), runtime.machine_label(), card, action)
        return bool(place or rung)

    def withdraw(self, abouts: set[str], there=None) -> None:
        svc = self._cards()[0]
        for org, key, row in self._cards()[1] if there is None else there:
            if row.get("state") == "shown" and row["submitted"]["action"].get("about") in abouts:
                svc.withdraw(org, key)

    def standing(self) -> set[str]:
        """What the cards that are shown now are about."""
        return {row["submitted"]["action"].get("about") for _o, _k, row in self._cards()[1] if row.get("state") == "shown"}


def _deliver(session: str, text: str) -> bool:
    from tools.dashboard.plugins.summary import runtime
    return runtime.deliver(session, text, "")


def _here() -> tuple[str | None, dict[str, str]]:
    """This computer's id, and the names of all the person's computers."""
    from tools.dashboard import session_presence, tokens_rollup
    names = session_presence._machine_names()
    roster = set((session_presence._active_roster() or {}).values())
    return tokens_rollup.machine_identity(), {m: names.get(m) or "one of your computers" for m in roster}


class MailWatch:
    def __init__(self, *, store: Any = None, operator: Any = None, deliver: Callable[[str, str], bool] = _deliver,
                 here: Callable[[], tuple] = _here, read=look, job=job_seen) -> None:
        self.store, self.operator, self.deliver, self.here, self.read, self.job = store or Store(), operator or Operator(), deliver, here, read, job
        self._said: set[tuple[str, float]] = set()      # failures the session was told about
        self._swept = 0.0

    def tick(self, now: float | None = None) -> None:
        now = time.time() if now is None else now
        mine, names = self.here()
        if not mine:
            return
        rows = {k: r for k, r in self.store.rows(WATCH_SET_ID, "machine").items() if r.get("enabled", True)}
        states = self.store.rows(STATE_SET_ID, "personal")
        if gone := {k for k in states if k.startswith(f"{mine}:") and k.partition(":")[2] not in rows}:
            self.store.remove(STATE_SET_ID, gone, "personal")
        faults: dict[str, tuple[dict, dict]] = {}
        for name, row in rows.items():
            try:
                state = self._check(mine, name, row, states.get(f"{mine}:{name}"), now)
                faults |= self._tell(name, row, state, now)
            except Exception:  # noqa: BLE001 -- the other mailboxes are looked at all the same
                logger.exception("mail watch: %s could not be dealt with; trying again", name)
        for key, state in states.items():
            machine, _, name = key.partition(":")
            if machine != mine and machine in names and now - state["reported_at"] > STOPPED_S:
                about = f"stopped:{key}"
                faults[about] = fault_card(about, state["reported_at"], f"The check of support mail on {names[machine]} has stopped. See to it?",
                                           "That computer hasn't reported since then, so new messages may be waiting unseen.", now)
        self._faults(faults, rows, now)
        if rows and now - self._swept > DAY_S:
            self._sweep(rows, now)
            self._swept = now

    # ---- one mailbox -----------------------------------------------------
    def _check(self, mine: str, name: str, row: dict, old: dict | None, now: float) -> dict:
        key, state = f"{mine}:{name}", dict(old or {"ok_at": 0.0, "failing_since": 0.0, "why": "", "reported_at": 0.0, "positions": {}, "began_at": now})
        try:
            try:
                rules = mail_kinds.rules()
            except mail_kinds.NoWords as exc:           # nothing is read: what waits is sorted once the list is there
                raise Failed("no-words", str(exc)) from None
            for records, positions in self.read(name, row, dict(state["positions"]), now, rules):
                there = self.store.rows(ARRIVAL_SET_ID, "personal")
                for k, record in records:
                    record["early"] = record["at"] < state["began_at"]
                    if k not in there:                  # stored by a check that broke off; somebody may have closed it
                        self.store.put(ARRIVAL_SET_ID, k, record, "personal")
                state = {**state, "positions": positions, "reported_at": now}
                self.store.put(STATE_SET_ID, key, state, "personal")
            if row.get("sign_of_life"):
                state["job_at"] = max(self.job(row), state.get("job_at") or now)
            else:
                state.pop("job_at", None)
            why = ""
        except Failed as exc:
            why = exc.why
        except api.MailboxError as exc:
            why = "mail-server"
            logger.warning("mail watch: %s: %s", name, exc)
        except Exception:  # noqa: BLE001 -- a fault of ours is a failed check, too
            why = "error"
            logger.exception("mail watch: %s could not be read", name)
        new = {**state, "why": why, "failing_since": (state["failing_since"] or now) if why else 0.0, "ok_at": state["ok_at"] if why else now}
        if old is None or new["why"] != old["why"] or bool(new.get("job_at")) != bool(old.get("job_at")) or now - state["reported_at"] >= STATE_AGAIN_S:
            new["reported_at"] = now
            self.store.put(STATE_SET_ID, key, new, "personal")
        return new

    def _tell(self, name: str, row: dict, state: dict, now: float) -> dict[str, tuple[dict, dict]]:
        """Tell who has to be told, and return what the operator must see to."""
        org, faults = row["org"], {}
        open_ = {k: r for k, r in self.store.rows(ARRIVAL_SET_ID, "personal").items() if r["watch"] == name and r["state"] != "closed"}
        for kind in AT_ONCE_KINDS:
            mine = {k: r for k, r in open_.items() if r["kind"] == kind}
            if not mine:
                continue
            last = max(r.get("told_at") or 0.0 for r in mine.values())
            fresh = any(r["state"] == "new" for r in mine.values())
            if now - last >= (GATHER_S if fresh else REMIND_S) and self.operator.tell(
                    *read_card(name, org, kind, mine, now), ring=not all(r.get("early") for r in mine.values())):
                self._told(mine, now)
        others = {k: r for k, r in open_.items() if r["kind"] not in AT_ONCE_KINDS}
        new = {k: r for k, r in others.items() if r["state"] == "new"}
        due = new | {k: r for k, r in others.items() if now - (r.get("told_at") or 0.0) >= DAY_S}
        last = max((r.get("told_at") or 0.0 for r in others.values()), default=0.0)
        if due and now - last >= GATHER_S:
            if self.deliver(row["tell"], notice(name, list(due.values()))):
                self._told(due, now)
            elif new and now - (since := min(r["seen_at"] for r in new.values())) >= UNTOLD_S:
                about = f"untold:{name}"
                faults[about] = fault_card(about, since, f"{_many(len(new), 'support message waits', 'support messages wait')} and no session is told. See to it?",
                                           "The session that looks after them can't be reached. Another one has to take over.", now)
        if late := [r for r in others.values() if r["kind"] in AFTER_A_DAY_KINDS and now - r["seen_at"] >= DAY_S]:
            about = f"late:{name}"
            faults[about] = fault_card(about, min(r["seen_at"] for r in late), f"{_many(len(late), 'legal message is', 'legal messages are')} still open after a day. Will you read "
                                       + ("it?" if len(late) == 1 else "them?"), "From an authority or a lawyer, or about copyright, by words alone.", now,
                                       {"label": "Read the text", "href": READ_PAGE})
        if old := [r for r in open_.values() if r["kind"] != CHILD_SAFETY and now - _counts_from(r) >= WARN_S]:
            about = f"old:{name}"
            faults[about] = fault_card(about, min(map(_counts_from, old)), f"{_many(len(old), 'support message is', 'support messages are')} still open after 80 days. See to it?",
                                       "Their records are deleted ten days after this card.", now)
        if (at := state.get("job_at")) and not state["failing_since"] and now - at >= JOB_QUIET_S:
            about = f"job:{name}"
            faults[about] = fault_card(about, at, "Mail the server holds back may go unseen. See to it?",
                                       "The job on the mail server that brings held messages into the mailbox gives no sign of life.", now)
        if since := state["failing_since"]:
            if now - since >= FAILING_S and (name, since) not in self._said and self.deliver(
                    row["tell"], f"[Mail check] The mailbox \"{name}\" can't be read since {_when(since)}. {_BECAUSE[state['why']]} "
                                 "The operator is told after half an hour."):
                self._said.add((name, since))
            if now - since >= BROKEN_S:
                about = f"broken:{name}"
                faults[about] = fault_card(about, since, "The mailbox for support mail can't be read. See to it?", _BECAUSE[state["why"]], now)
        return faults

    def _told(self, records: dict[str, dict], now: float) -> None:
        now_there = self.store.rows(ARRIVAL_SET_ID, "personal")
        for k in records:
            if (r := now_there.get(k)) and r["state"] != "closed":      # closed while it was being told
                self.store.put(ARRIVAL_SET_ID, k, {**r, "state": "told", "told_at": now}, "personal")

    def _faults(self, faults: dict[str, tuple[dict, dict]], rows: dict, now: float) -> None:
        for card, action in faults.values():
            self.operator.tell(card, action)
        over = {a for a in self.operator.standing() if a and not a.startswith("read:") and a not in faults}
        # Another computer's card about its own mailbox is that computer's to take back.
        ours = {f"{what}:{name}" for name in rows for what in ("untold", "broken", "late", "old", "job")}
        if over := {a for a in over if a in ours or a.startswith("stopped:")}:
            self.operator.withdraw(over)

    def _sweep(self, rows: dict, now: float) -> None:
        old = {k for k, r in self.store.rows(ARRIVAL_SET_ID, "personal").items() if r["watch"] in rows
               and (r["state"] == "closed" and now - r["closed_at"] > KEEP_CHILD_SAFETY_S if r["kind"] == CHILD_SAFETY else now - _counts_from(r) > KEEP_S)}
        if old:
            self.store.remove(ARRIVAL_SET_ID, old, "personal")


# ---------------------------------------------------------------------------
# Closing

def close(store, org: str | None, key: str, *, by: str, note: str, now: float, operator: bool) -> dict:
    """Close a record of *org*. One the operator has to read only they close."""
    row = store.rows(ARRIVAL_SET_ID, "personal").get(key)
    if row is None or row["org"] != org:
        raise LookupError(key)
    if row["kind"] in AT_ONCE_KINDS and not operator:
        raise PermissionError("only the operator closes this message")
    row = {**row, "state": "closed", "closed_at": now, "closed_by": by, "note": " ".join(note.split())[:400]}
    store.put(ARRIVAL_SET_ID, key, row, "personal")
    return row


def on_card_answer(action: dict, option: str | None, *, store=None, now: float | None = None) -> None:
    """*option* is None when the operator takes the answer back."""
    if not str(action.get("about")).startswith("read:"):
        return                                          # the next check shows whether it is seen to
    kind = action["about"].split(":")[1]
    store, now = store or Store(), time.time() if now is None else now
    rows = store.rows(ARRIVAL_SET_ID, "personal")
    for key in action["keys"]:
        row = rows.get(key)
        if row is None or option == "later":
            continue
        if option == "done":
            close(store, action["org"], key, by="operator", note=_READ[kind]["note"], now=now, operator=True)
        elif option == "other":
            store.put(ARRIVAL_SET_ID, key, {**row, "kind": "unsorted", "state": "new", "told_at": 0.0}, "personal")
        else:
            store.put(ARRIVAL_SET_ID, key, {**row, "kind": kind, "state": "told", "told_at": now, "closed_at": 0.0, "closed_by": "", "note": ""}, "personal")


async def run() -> None:
    """The dashboard worker's loop (started at activation, one per machine)."""
    watch = MailWatch()
    while True:
        try:
            await asyncio.to_thread(watch.tick)
        except Exception:
            logger.exception("mail watch: a look failed; trying again")
        await asyncio.sleep(POLL_S)
