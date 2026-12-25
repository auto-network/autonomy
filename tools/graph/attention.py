"""The operator's own words: whole, once, and nothing else.

``graph attention`` reads from here. Two places hold what they said:

- What they write on their front page is stored before it is sent
  (``session.message``, ``session.ask.answer``; only the dashboard writes
  those). Those rows are the lines. The session receives the words inside a
  frame of instructions; a framed text without its row is not theirs, so no
  session can write one.
- What they type to a session is a user turn of its transcript. So is what
  others write there: CrossTalk, notices, a timer's text, the brief of a
  session that another session started. The transcript calls all but a timer
  "human", so it can rule a line out and never in.

This module reads one store and decides. What only the dashboard knows comes
in as :class:`Known` (tools/dashboard/operator_words.py).
"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any, Iterable

WHERE = ("card", "page", "auto", "session", "terminal")
MESSAGES, ANSWERS = "session.message", "session.ask.answer"
#: Since then each front page message has its row, and each answer its own,
#: also when they changed it. A framed text from before is taken by its
#: wording; there is nothing to check it against.
MESSAGES_SINCE, ANSWERS_SINCE = "2026-12-23", "2026-12-24"
#: A message can reach its session long after it was written.
ARRIVES_WITHIN = timedelta(days=1)
#: Before a transcript's ``filed_once_since`` (ingest._filed_once) a message
#: typed during work was filed twice, as it was queued and as it was taken up,
#: and the second is looked for this long. After it, the same words again are
#: another message.
TAKEN_UP_WITHIN = timedelta(hours=6)
#: What was said just now may not be filed yet.
FILED_WITHIN = timedelta(minutes=2)
#: How many older turns in a row end the way back through a transcript: one or
#: two can stand out of order, such as a short answer filed later.
OUT_OF_ORDER = 25
#: More transcripts than this are not gone through one by one: the whole store
#: is then read in one go.
ONE_BY_ONE = 2000
DEFAULT_LAST = 50
OTHERS = "another member"
_HUMAN = ("terminal", "chatwith", "host")
_DIGITS = "0123456789abcdefghijklmnopqrstuvwxyz"


@dataclass
class Known:
    """What the store alone doesn't say."""
    messages: list[tuple[str, dict]] = field(default_factory=list)
    answers: list[tuple[str, dict]] = field(default_factory=list)
    me: set[str] = field(default_factory=set)       # the operator's personas; none known: nobody else writes here
    briefed: set[str] = field(default_factory=set)  # sessions that another session started
    others: set[str] = field(default_factory=set)   # sessions here that belong to another member
    machine: str = ""                               # this computer, as sessions are addressed
    owner: bool = False                             # the operator themselves asks, not one of an organization's sessions


# ---- one message -----------------------------------------------------------

@dataclass
class Reading:
    kind: str           # words | framed | crosstalk | notice
    text: str
    mid: str = ""       # the front page's id of the message
    ask: str = ""
    about: str = ""
    where: str = ""


_MID = re.compile(r"graph (?:ask reply|document say) ([0-9a-f]{8})\b")
_ASK = re.compile(r"\n\(ask ([^\s;]+); option [^)\n]*\)")
_FILES = re.compile(r"\n\nThe operator added (?:this file|these \d+ files):\n.*\Z", re.S)
_ABOUT = re.compile(r"about \u201c(.*?)\u201d", re.S)
_TO_AUTO = "\n\n(The operator wrote this on their front page and reads your answer there"
#: Where the words stand in each frame: (what it begins with, the words, where).
_FRAMES = (
    (re.compile(r"Message from the operator(?:, written on their front page| \(summary page\))"),
     re.compile(r"(?:\u201d|page\)?|They wrote): (.*?)(?=\nThey are talking about that question|\nYour reply shows there|\Z)", re.S), "page"),
    (re.compile(r"Nobody has answered this comment of the operator's"),
     re.compile(r"front page(?:, about \u201c.*?\u201d)?: (.*?)(?=\nYour reply shows there|\Z)", re.S), "page"),
    (re.compile(r"The operator wrote a comment on their front page"),
     re.compile(r"\n\n(.*?)(?=\nAdded: |\n\nIs it about your work\?|\Z)", re.S), "page"),
    (re.compile(r"The operator took back what they had answered"),
     re.compile(r"not as an answer: (.*?)(?=\nRead it and reply|\Z)", re.S), "card"),
    (re.compile(r"The operator is reading \u201c"),
     re.compile(r".*\nThey said: (.*?)(?=\n\nThey are waiting|\Z)", re.S), "page"),
    (re.compile(r"Answer from the operator to your question \u201c"),
     re.compile(r"\u201d: (.*?)(?=\n\(ask |\Z)", re.S), "card"),
    (re.compile(r"The operator CHANGED their answer"),
     re.compile(r"instead of the earlier one: (.*?)(?=\nYou have already begun|\nIf you have started|\n\(ask |\Z)", re.S), "card"),
)
#: What the dashboard says to a session in its own words. Its text is ours.
_OURS = re.compile(
    r"Th(?:is question|ese questions) of yours (?:is|are) still open on the operator's page"
    r"|The operator (?:has been on their page, and (?:a card|cards) of yours"
    r"|dismissed your question \u201c|took back their answer \u201c|brought back your question \u201c"
    r"|says that these choices don't fit your question \u201c|still waits for better choices for your question \u201c"
    r"|asks you to check one line of what they asked for|still wants what they had dismissed"
    r"|has dismissed something they asked for|opened \u201c.*\u201d to talk it over, and you answer them)"
    r"|\[dashboard\] |<<auto[a-z]+-loop-dynamic>>|# Autonomous loop tick|<recommended_plugins>"
    r"|\[Image(?: #\d+|: source: [^\]]*)\]\s*\Z")


_SENT = re.compile(r'\s*(<pasted_content(?:\s+[\w-]+="[^"]*")*\s*>\s*)?<(?:crosstalk\s|task-notification|system-)')


def _plainly_sent(content: str) -> bool:
    """What most turns are, seen by their first characters: :func:`read` calls
    each of these crosstalk or a notice, but takes longer."""
    found = _SENT.match(content)
    return bool(found) and (not found[1] or "</pasted_content" in content[-60:] and content.rstrip().endswith(">"))


def read(content: str | None) -> Reading:
    """What one user turn is, and the words in it."""
    from . import ops
    text = ops._unwrap_message(content or "").strip()
    if ops._is_machine_message(content):
        return Reading("crosstalk" if text.startswith("<crosstalk") else "notice", text)
    if _TO_AUTO in text:
        return Reading("framed", _FILES.sub("", text.partition(_TO_AUTO)[0]).strip(), where="auto")
    for begins, words, where in _FRAMES:
        if not begins.match(text):
            continue
        found, mid, ask = words.search(text), _MID.search(text), _ASK.search(text)
        about = _ABOUT.search(text[:text.index(found[1], found.start(1))] if found else text)
        question = re.search(r"your question \u201c(.*?)\u201d", text, re.S) if ask or where == "card" else None
        return Reading("framed", _FILES.sub("", found[1]).strip() if found else "", mid[1] if mid else "",
                       ask[1] if ask else "", (question or about)[1] if question or about else "",
                       "card" if question else where)
    return Reading("notice" if _OURS.match(text) else "words", text)


# ---- ids and times ---------------------------------------------------------

def epoch(at: str) -> float:
    try:
        then = datetime.fromisoformat((at or "").replace("Z", "+00:00"))
    except ValueError:
        return 0.0
    return (then if then.tzinfo else then.replace(tzinfo=timezone.utc)).timestamp()


def line_id(at: str, text: str) -> str:
    """Short, the same on every computer, and it says when: so a line is found
    by its id without reading everything."""
    n, out = int(epoch(at)), ""
    while n:
        n, digit = divmod(n, 36)
        out = _DIGITS[digit] + out
    return f"{out or '0'}-{hashlib.sha256(text.strip().encode('utf-8', 'replace')).hexdigest()[:6]}"


def _bound(moment: datetime) -> str:
    """For comparing with stored times: without the zone, so that a second
    comes before its own fractions ("05" < "05.1Z" < "05Z")."""
    return moment.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")


def moment(value: str, now: datetime) -> datetime:
    """``6h`` (ago), ``2026-12-25`` or ``2026-12-25T02:14`` (UTC when it names
    no zone). ValueError when it is neither."""
    from .duration import parse_duration
    try:
        return now - timedelta(seconds=parse_duration(value))
    except ValueError:
        pass
    try:
        then = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        raise ValueError(f"{value!r} is no time. Use 6h, 2d, 2026-12-25 or 2026-12-25T02:14 (UTC).") from None
    return then if then.tzinfo else then.replace(tzinfo=timezone.utc)


# ---- the front page's rows -------------------------------------------------

def _files(row: dict) -> list[str]:
    return [str(f.get("name") or f.get("path") or "") for f in row.get("files") or [] if isinstance(f, dict)]


def _where(place: dict, comment: bool) -> str:
    if place.get("kind") in ("card", "better"):
        return "card"
    return "auto" if place.get("kind") == "overview" and not comment else "page"


_PERSONA = re.compile(r"[0-9a-f]{64}")


def page_lines(known: Known) -> list[dict]:
    """A line for each thing the operator wrote or chose on the front page."""
    def mine(row: dict) -> bool:
        """Only a persona can be another member's. Without one the row has the
        sign-in or the session it was written by, and is the person's own."""
        by = str(row.get("by") or "")
        return not (known.me and _PERSONA.fullmatch(by)) or by in known.me

    out, answered = [], set()
    for key, row in known.answers:
        if not mine(row):
            continue
        owner, _, ask = key.rpartition(":")
        for one in [*(row.get("past") or []), row]:
            text = str(one.get("text") or one.get("label") or "").strip()
            if one.get("dismissal") or one.get("option") == "dismissed" or not one.get("at") or not (text or one.get("files")):
                continue
            answered.add((key, text))
            out.append({"at": one["at"], "text": text, "where": "card", "about": row.get("asked") or "", "ask": ask, "mid": "",
                        "to": owner.partition("@")[0], "files": _files(one)})
    for key, row in known.messages:
        place = row.get("place") or {}
        text, kind = str(row.get("text") or "").strip(), place.get("kind")
        if not mine(row) or kind in ("check", "closed") or (kind == "better" and not place.get("wrote")) or not (text or row.get("files")):
            continue
        if place.get("taken_back") and (place.get("ref"), text) in answered:
            continue                                # the same words, as the answer they were
        out.append({"at": row.get("at") or "", "text": text, "where": _where(place, bool(row.get("comment"))),
                    "about": place.get("about") or place.get("title") or "", "ask": "", "mid": key.rpartition(":")[2],
                    "to": ((row.get("comment") or {}).get("taken") or {}).get("ref") or row.get("to") or "", "files": _files(row)})
    return out


# ---- the lines -------------------------------------------------------------

def _sources(db, start: str = "", end: str = "") -> dict[str, dict]:
    """Every transcript a person can have typed in; with *start* those still
    written to since then, with *end* those begun before it."""
    out = {}
    for r in db.conn.execute(
            "SELECT id, last_activity_at, json_extract(metadata, '$.session_type'), json_extract(metadata, '$.tmux_session'), "
            "json_extract(metadata, '$.container_name'), json_extract(metadata, '$.session_id'), json_extract(metadata, '$.timers'), json_extract(metadata, '$.filed_once_since'), file_path IS NOT NULL "
            "FROM sources WHERE type = 'session' AND (? = '' OR last_activity_at >= ? OR last_activity_at IS NULL) AND (? = '' OR created_at < ?)",
            (start, start, end, end)):
        kind, container = r[2], str(r[4] or "")
        # A job's own transcript, from before its type was recorded (ops._query_attention).
        if kind not in _HUMAN and (kind is not None or container.startswith(("agentic-", "librarian-"))):
            continue
        out[r[0]] = {"id": r[0], "last": r[1] or "", "where": "session" if kind in ("terminal", "chatwith") else "terminal",
                     "name": r[3] or container or r[5] or "host", "uuid": r[5] or "",
                     "timers": set(json.loads(r[6])) if r[6] else set(), "once": r[7], "here": bool(r[8])}
    return out


def _named(sources: dict[str, dict], session: str) -> set[str]:
    name = session.partition("@")[0]
    return {i for i, s in sources.items() if name and (i.startswith(name) or name in (s["name"], s["uuid"]))}


def _of_another(known: Known, source: dict, persona: str) -> bool:
    """Whether a turn of *source* was said in another member's session. A
    transcript has its path only on the computer it ran on, and there the list
    of sessions says whose it is. One that came from elsewhere may be from
    another computer of the operator's or from a member's: that says the
    persona its message was filed under. One that carries none, and whose whole
    transcript carries none, is theirs."""
    if source["here"]:
        return source["name"] in known.others
    return bool(persona and known.me) and persona not in known.me


def _persona_of(db, source: str) -> str:
    """The persona of a transcript, for a message of it that was filed without."""
    row = db.conn.execute("SELECT persona_id FROM thoughts WHERE source_id = ? AND persona_id <> '' LIMIT 1", (source,)).fetchone()
    return row[0] if row else ""


def _like(word: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", word) + "%"


_COLUMNS = "SELECT id, source_id, content, turn_number, COALESCE(message_id, ''), created_at, COALESCE(persona_id, '') FROM thoughts"


def _newest(db, start: str, end: str, among: Iterable[str]) -> list:
    """The turns since *start* of the transcripts *among*, each read from its
    end back to there. A time is no index of the store, and one would take long
    to build; a turn's number is one, and goes with the time."""
    out = []
    for source in among:
        older = 0
        for row in db.conn.execute(f"{_COLUMNS} WHERE source_id = ? AND role = 'user' ORDER BY turn_number DESC", (source,)):
            older = older + 1 if row[5] < start else 0
            if older > OUT_OF_ORDER:
                break
            if not older and (not end or row[5] < end):
                out.append(row)
    return sorted(out, key=lambda row: (row[5], row[3] or 0))


def _turns(db, start: str, end: str, words: list[str], any_word: bool, only: set[str] | None) -> Iterable[Any]:
    sql, params = ["role = 'user'"], []
    for clause, value in (("created_at >= ?", start), ("created_at < ?", end)):
        if value:
            sql.append(clause)
            params.append(value)
    if words:
        sql.append("(" + (" OR " if any_word else " AND ").join(["content LIKE ? ESCAPE '\\'"] * len(words)) + ")")
        params += [_like(w) for w in words]
    if only is not None:
        sql.append("source_id IN (SELECT value FROM json_each(?))")
        params.append(json.dumps(sorted(only)))
    return db.conn.execute(f"{_COLUMNS} WHERE {' AND '.join(sql)} ORDER BY created_at, turn_number", params)


def _corrections(db, source_ids: Iterable[str]) -> dict[str, str]:
    """The wording the operator accepted for one of their messages, by its id."""
    return {json.loads(r[1] or "{}").get("original_thought_id") or "": r[0] for r in db.conn.execute(
        "SELECT content, metadata FROM thoughts WHERE source_id IN (SELECT value FROM json_each(?)) "
        "AND message_id >= 'supersedes:' AND message_id < 'supersedes;'", (json.dumps(sorted(source_ids)),))}


def lines(db, known: Known, *, start: datetime | None = None, end: datetime | None = None, words: list[str] = (),
          any_word: bool = False, session: str = "", where: str = "", everything: bool = False,
          begun: bool = False) -> list[dict]:
    """What the operator said from *start* on and before *end*, oldest first.
    With *everything* also what was left out, each with ``left_out``: why.
    With *begun* only from transcripts that had begun by *end*, which is
    quicker and misses a message only a later copy of a conversation has."""
    from .ingest import _said
    words = [w for w in words if w]
    lo, hi = _bound(start) if start else "", _bound(end) if end else ""
    first = _bound(start - TAKEN_UP_WITHIN) if start else ""
    latest = _bound(end + ARRIVES_WITHIN) if end else ""
    sources = _sources(db, first, latest if begun else "")
    only = _named(sources, session) if session else None
    page = page_lines(known)
    by_mid = {p["mid"]: p for p in page if p["mid"]}
    by_words: dict[tuple[str, str], dict] = {}
    for p in page:
        by_words.setdefault((p["ask"], p["text"]), p)

    typed: dict[tuple[int | str, str], dict] = {}
    queued: dict[tuple[str, str], list[str]] = {}
    among = sources if only is None else only
    turns = (_newest(db, first, latest, among) if first and len(among) <= ONE_BY_ONE
             else _turns(db, first, latest, words, any_word, only))
    for tid, sid, content, turn, message_id, at, persona in turns:
        source = sources.get(sid)
        if source is None or message_id.startswith("supersedes:") or not everything and _plainly_sent(content):
            continue
        # A timer's text always comes through the queue. What the operator typed
        # to a session that waited has an id of its own, also with the same words.
        said, why, in_queue = read(content), "", message_id.startswith("claude-queued-user:")
        if not persona and not source["here"]:
            if "persona" not in source:
                source["persona"] = _persona_of(db, sid)
            persona = source["persona"]
        if _of_another(known, source, persona):
            # What is said in a member's session stays with them: a session that
            # asks learns that something was left out, and neither the words nor,
            # by searching, whether they are there.
            if everything and said.text and (known.owner or not words) and not ((lo and at < lo) or (hi and at >= hi)):
                line = {"at": at, "text": "", "where": source["where"], "about": "", "files": [], "session": source["name"], "left_out": OTHERS}
                typed[(tid, OTHERS)] = {**line, "text": said.text, "source": sid, "turn": turn, "thought": tid} if known.owner else line
            continue
        place, about = said.where or source["where"], said.about
        if said.kind == "framed":
            row = by_mid.get(said.mid) or by_words.get((said.ask, said.text))
            if row is not None and (said.mid or said.ask or row["where"] == said.where):
                if "source" not in row or row["to"].partition("@")[0] == source["name"]:
                    row.update(source=sid, turn=turn, thought=tid, session=source["name"])
                continue
            if at >= (ANSWERS_SINCE if said.ask else MESSAGES_SINCE):
                why = "not on record"
        elif said.kind != "words":
            why = said.kind
        elif in_queue and source["timers"] and _said(content) in source["timers"]:
            why = "timer"
        elif source["name"] in known.briefed and (turn or 0) <= 1:
            why = "brief"
        if not said.text:
            continue
        if in_queue:
            if why != "timer" and (source["once"] is None or at <= source["once"]):
                queued.setdefault((sid, said.text), []).append(at)
        elif queued.get((sid, said.text)):
            first = queued[(sid, said.text)].pop(0)
            if epoch(at) - epoch(first) <= TAKEN_UP_WITHIN.total_seconds():
                continue                            # taken up now, said then
        if (lo and at < lo) or (hi and at >= hi) or (why and not everything):
            continue
        # A conversation that was resumed or forked stands in several transcripts,
        # and some messages were sent twice at once: nobody says a thing twice in a second.
        had = typed.get((int(epoch(at)), said.text))
        if had and sources[had["source"]]["last"] >= source["last"]:
            continue
        typed[(int(epoch(at)), said.text)] = {"at": at, "text": said.text, "where": place, "about": about, "files": [], "source": sid, "turn": turn,
                                  "thought": tid, "session": source["name"], **({"left_out": why} if why else {})}

    better = _corrections(db, {t["source"] for t in typed.values() if "source" in t}) if typed else {}
    for t in typed.values():
        if t.get("thought") in better:
            t["original"], t["text"] = t["text"], better[t["thought"]]
    name = session.partition("@")[0]
    found = [p for p in page if not (lo and p["at"] < lo) and not (hi and p["at"] >= hi)
             and (not name or name == p["to"].partition("@")[0] or p.get("source") in only)] + list(typed.values())
    out = []
    for line in found:
        low = f"{line['text']}\n{line.get('original', '')}".lower()
        if where and line["where"] != where or words and not (any if any_word else all)(w.lower() in low for w in words):
            continue
        to = line.pop("to", "") or line.get("session") or ""
        if "@" not in to and known.machine and (sources.get(line.get("source") or "") or {}).get("here"):
            to = f"{to}@{known.machine}"
        out.append({"id": line_id(line["at"], line.get("original") or line["text"] or " ".join(line["files"])), "at": line["at"],
                    "where": line["where"], "about": line["about"], "session": to, "source_id": line.get("source") or "",
                    "turn": line.get("turn"), "text": line["text"], "files": line["files"],
                    **{k: line[k] for k in ("original", "left_out") if line.get(k)}, "_thought": line.get("thought") or "",
                    "_mid": line.get("mid") or ""})
    out.sort(key=lambda x: (epoch(x["at"]), x["session"], x["id"]))
    return out


def _public(line: dict) -> dict:
    return {k: v for k, v in line.items() if not k.startswith("_")}


def listing(db, known: Known, *, since: str = "", to: str = "", last: int | None = None, now: datetime | None = None, **how) -> dict:
    """``{lines, more, until}``. *more*: older ones exist that aren't listed.
    *until*: where the next look begins so that it misses nothing; a line said
    in the last two minutes can come again then, under the same id."""
    now = now or datetime.now(timezone.utc)
    start, end = moment(since, now) if since else None, moment(to, now) if to else None
    how["words"] = [w for w in how.get("words") or () if w]
    if last is None and not since:
        last = DEFAULT_LAST
    more = False
    if start is None and last and not (how["words"] or how.get("session")):
        # The newest few without reading everything: look back further until there are enough.
        for days in (1, 5, 30):
            got = lines(db, known, start=(end or now) - timedelta(days=days), end=end, **how)
            if len(got) > last:
                break
        else:
            got = lines(db, known, end=end, **how)
    else:
        got = lines(db, known, start=start, end=end, **how)
    if last and len(got) > last:
        got, more = got[-last:], True
    until = min(end, now - FILED_WITHIN) if end else now - FILED_WITHIN
    return {"lines": [_public(x) for x in got], "more": more, "until": _bound(until) + "Z"}


# ---- one line and what stands around it ------------------------------------

def tokens(text: str) -> int:
    """At most this many: three characters each is on the safe side."""
    return -(-len(text) // 3)


def _find(db, known: Known, ref: str) -> list[dict]:
    ref = ref.strip().lower()
    if re.fullmatch(r"[0-9a-f]{8}", ref):           # the id the session answers it by
        at = next((p["at"] for p in page_lines(known) if p["mid"] == ref), "")
    else:
        head = ref.partition("-")[0]
        try:
            at = datetime.fromtimestamp(int(head, 36), timezone.utc).isoformat() if head else ""
        except (ValueError, OverflowError, OSError):
            at = ""
    if not at:
        return []
    second = datetime.fromtimestamp(int(epoch(at)), timezone.utc)
    for begun in (True, False):
        found = [x for x in lines(db, known, start=second, end=second + timedelta(seconds=1), everything=True, begun=begun)
                 if ref == x["_mid"] or x["id"].startswith(ref)]
        if found:
            break
    return found


def _around(db, line: dict, newer: bool, limit: int) -> list[dict]:
    """The turns of its session on one side of it, nearest first."""
    way, order = (">", "ASC") if newer else ("<", "DESC")
    rows = db.conn.execute(
        "SELECT * FROM (SELECT id, 'user' AS role, content, turn_number AS turn, created_at AS at FROM thoughts WHERE source_id = :s "
        "UNION ALL SELECT id, 'assistant', content, turn_number, created_at FROM derivations WHERE source_id = :s) "
        f"WHERE id <> :id AND (at {way} :at OR (at = :at AND turn {way} :turn)) ORDER BY at {order}, turn {order} LIMIT :n",
        {"s": line["source_id"], "id": line["_thought"], "at": line["_arrived"], "turn": line["turn"] or 0, "n": limit * 2 + 4})
    out, before = [], ""
    for r in rows:
        said = read(r["content"]) if r["role"] == "user" else None
        text = said.text if said else r["content"] or ""
        if said and said.kind in ("words", "framed") and text in (line["text"], line.get("original"), before):
            continue                                # the second copy of a queued message
        before = text if said else before
        out.append({"turn": r["turn"], "at": r["at"], "who": "session" if said is None else
                    "operator" if said.kind in ("words", "framed") else said.kind, "text": text})
        if len(out) >= limit:
            break
    return out


def show(db, known: Known, ref: str, *, turns: int | None = None, token_limit: int | None = None) -> list[dict]:
    """The line(s) *ref* names, whole, with what stands around them:
    ``before`` and ``after``, oldest first. *turns*: that many on each side.
    *token_limit*: as many whole turns, nearest first, as fit with the line
    itself; the line is never cut, and ``over`` says when it alone is longer."""
    out = []
    for line in _find(db, known, ref):
        before: list[dict] = []
        after: list[dict] = []
        if line["source_id"]:
            arrived = db.conn.execute("SELECT created_at FROM thoughts WHERE id = ?", (line["_thought"],)).fetchone()
            line["_arrived"] = arrived[0] if arrived else line["at"]
            many = turns if token_limit is None else 200
            many = 5 if many is None else many
            if many > 0:
                before, after = _around(db, line, False, many), _around(db, line, True, many)
        size = tokens(line["text"])
        if token_limit is not None:
            left, sides = token_limit - size, [(before, []), (after, [])]
            while any(side for side, _ in sides):
                for i, (side, kept) in enumerate(sides):
                    if side and tokens(side[0]["text"]) <= left:
                        left -= tokens(side[0]["text"])
                        kept.append(side.pop(0))
                    else:
                        sides[i] = ([], kept)       # no gap in the conversation: this side ends here
            before, after = sides[0][1], sides[1][1]
        out.append({**_public(line), "before": before[::-1], "after": after,
                    "tokens": size + sum(tokens(t["text"]) for t in before + after),
                    **({"over": True} if token_limit is not None and size > token_limit else {}),
                    **({} if line["source_id"] else {"context": "it was said in another member's session" if line.get("left_out") == OTHERS
                                                     else "its transcript is not on this computer"})})
    return out
