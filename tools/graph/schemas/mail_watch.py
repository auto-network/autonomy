"""A mailbox that people outside write to, watched by a program
(tools/dashboard/mail_watch.py).

Four sets:

* ``dashboard.mail-watch#1``: which mailbox this computer checks, and which
  session is told. Machine-homed: the row names the server a password is sent
  to, so nothing that syncs in from elsewhere may change it, and one computer
  checks one mailbox.
* ``dashboard.mail-watch.state#1``: how that check is doing. Personal-homed, so
  the person's other computers notice when it has stopped.
* ``dashboard.mail-arrival#1``: one record for each message.
  Personal-homed: in the organization's store every member's computer would
  get it, and another member could close a report. It never holds anything the
  sender wrote except the domain of their address.
* ``dashboard.mail-watch.words#1``: the words that tell the kinds apart.
  Personal-homed, written by the person alone and not readable by sessions,
  because whoever knows the words can write around them.
"""

from __future__ import annotations

import re
from typing import Any

from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    written_by,
)

WATCH_SET_ID = "dashboard.mail-watch"
STATE_SET_ID = "dashboard.mail-watch.state"
ARRIVAL_SET_ID = "dashboard.mail-arrival"
WORDS_SET_ID, WORDS_KEY = "dashboard.mail-watch.words", "default"
SCHEMA_REVISION = 1

#: What a message seems to be about, by words alone. ``unsorted``: none of the
#: words. ``no-text``: nothing readable. ``child-safety`` and ``intimate-images`` go to the operator.
CHILD_SAFETY, INTIMATE = "child-safety", "intimate-images"
#: What the operator reads at once. A list of words without a rule for each is refused.
AT_ONCE_KINDS = (CHILD_SAFETY, INTIMATE)
KINDS = (CHILD_SAFETY, "authority", INTIMATE, "copyright", "personal-data", "security", "unsorted", "no-text")
#: new: nobody was told; told; closed.
STATES = ("new", "told", "closed")
#: Why a check failed. ``vault-locked``, ``no-password``, ``no-words``
#: (the list is missing, empty or refused), ``mail-server`` (no
#: connection, or it refused), ``error`` (anything else).
WHY = ("", "vault-locked", "no-password", "no-words", "mail-server", "error")

SYNOPSIS = {
    "summary": "A mailbox checked by a program: one record for each new message, and an alert to a session or the operator",
    "nouns": ["mail watch", "support mail", "abuse report", "mailbox check", "message record"],
    "related_set_ids": ["dashboard.service-watch#1"],
}


@publication_band(min="raw", max="raw")
@home("machine")
@keyed_per_entity(key_strategy="short_name")
class MailWatchV1(SettingSchema):
    """One mailbox this computer checks every minute. No row, no checks."""

    set_id = WATCH_SET_ID
    schema_revision = SCHEMA_REVISION

    org: str = field(required=True, description="The organization the mailbox belongs to; its sessions see the records")
    imap_host: str = field(required=True, description="The mail server, reached over TLS")
    imap_port: int = field(default=993, description="Its IMAP port")
    username: str = field(required=True, description="The mailbox's sign-in name")
    vault_entry: str = field(required=True, description="The row of autonomy.machine.vault.audited on this computer that holds its password")
    addresses: list = field(required=True, description="The addresses that lead into the mailbox. When a message names several, the first here counts")
    tell: str = field(required=True, description="The session that is told, <name>@<machine>")
    sign_of_life: str = field(default="", description="A folder in which a job on the mail server leaves a message at least every hour, to say that it runs. "
                              "Its messages get no record, and the operator hears when the newest is older")
    enabled: bool = field(default=True, description="False stops the check and keeps the row")

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        for name, form in (("imap_host", r"[A-Za-z0-9](?:[A-Za-z0-9.-]{0,251}[A-Za-z0-9])?"),
                           ("vault_entry", r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}"), ("tell", r"[A-Za-z0-9._-]+(?:@[^\s@]+)?")):
            if not re.fullmatch(form, str(payload.get(name) or "")):
                raise SchemaValidationError(f"{cls.__name__}: {name!r} isn't valid")
        if not 1 <= int(payload.get("imap_port", 993)) <= 65535:
            raise SchemaValidationError(f"{cls.__name__}: 'imap_port' isn't a port")
        addresses = payload.get("addresses")
        if not addresses or not all(isinstance(a, str) and re.fullmatch(r"[^\s@<>]+@[^\s@<>]+", a) for a in addresses):
            raise SchemaValidationError(f"{cls.__name__}: 'addresses' lists at least one address")


@publication_band(min="raw", max="raw")
@home("personal")
@keyed_per_entity(key_strategy="machine_id:watch")
@written_by("dashboard")
class MailWatchStateV1(SettingSchema):
    """How one computer's check of one mailbox is doing."""

    set_id = STATE_SET_ID
    schema_revision = SCHEMA_REVISION

    ok_at: float = field(required=True, description="When the mailbox was last read without a fault, epoch seconds; 0 when never")
    failing_since: float = field(default=0.0, description="When the present run of failed checks began; 0 when the last one worked")
    why: str = field(default="", enum=list(WHY), description="Why it fails")
    reported_at: float = field(required=True, description="When this row was written; an old one means that the check has stopped")
    positions: dict = field(default_factory=dict, description="How far each folder was read: {folder: [uidvalidity, uid]}")
    job_at: float = field(default=0.0, description="With sign_of_life: when the job last said that it runs; the start of the check before the first time")
    began_at: float = field(default=0.0, description="When this check began; a message from before then is early")


@publication_band(min="raw", max="raw")
@home("personal")
@keyed_per_entity(key_strategy="watch-folder-uidvalidity-uid")
@written_by("dashboard")
class MailArrivalV1(SettingSchema):
    """One message to a watched mailbox. The message itself stays there."""

    set_id = ARRIVAL_SET_ID
    schema_revision = SCHEMA_REVISION

    watch: str = field(required=True, description="The dashboard.mail-watch row")
    org: str = field(required=True, description="The organization the mailbox belongs to; its sessions see the record")
    at: float = field(required=True, description="When the mail server received it, epoch seconds")
    seen_at: float = field(required=True, description="When the check found it")
    address: str = field(default="", description="Which watched address it names; empty when none")
    sender_domain: str = field(default="", description="The domain of the sender's address as the message states it, which anybody can forge; empty when it isn't a plain one")
    size: int = field(default=0, description="Bytes")
    early: bool = field(default=False, description="It was there before the check began")
    folder: str = field(required=True, description="The mailbox folder")
    uid: int = field(required=True, description="Its number in that folder")
    kind: str = field(required=True, enum=list(KINDS), description="What it seems to be about, by words alone")
    state: str = field(required=True, enum=list(STATES), description="new: nobody was told yet; told; closed")
    told_at: float = field(default=0.0, description="When somebody was last told")
    closed_at: float = field(default=0.0, description="When it was closed")
    closed_by: str = field(default="", description="The session, or operator")
    note: str = field(default="", description="What was done about it, in the closer's words")


#: How many ways a pattern may have to go on from one place in a short text.
#: Repetitions behind each other multiply theirs.
WAYS_MAX = 1_000_000


def bounded(pattern: str) -> list[str]:
    """The words that stand in *pattern*. Raises ValueError for one that a
    sender could make take minutes: a repetition without an upper bound,
    anything but plain characters inside a repetition, or too many
    repetitions behind each other. Everything on the computer that waits for
    this program would wait as long. mail_kinds.py measures the rest."""
    import re._parser as parser     # not a public module: if a newer Python lacks it, every list is refused, and the tests say so
    words: list[str] = []

    def walk(items: Any, repeated: bool) -> int:
        word, ways = "", 1
        for op, arg in items:
            name = str(op)
            if name == "LITERAL":
                word += chr(arg)
                continue
            words.append(word)
            word = ""
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                low, high, inner = arg
                if high is parser.MAXREPEAT or high > 200:
                    raise ValueError("a repetition without an upper bound of at most 200")
                if repeated:
                    raise ValueError("a repetition inside another")
                ways *= (min(high, 60) - min(low, 60) + 1) * walk(inner, high > 1)
            elif name == "BRANCH":
                if repeated:
                    raise ValueError("alternatives inside a repetition")
                ways *= max(walk(one, repeated) for one in arg[1])
            elif name == "SUBPATTERN":
                ways *= walk(arg[-1], repeated)
            elif name in ("ASSERT", "ASSERT_NOT"):
                ways *= walk(arg[1], repeated)
            elif name == "ATOMIC_GROUP":
                ways *= walk(arg, repeated)
            elif name.startswith("GROUPREF"):
                raise ValueError("a reference to a group")
        words.append(word)
        if ways > WAYS_MAX:
            raise ValueError("too many repetitions behind each other")
        return ways
    walk(parser.parse(pattern, re.S), False)
    return sorted({w for w in words if w.strip()})


@publication_band(min="raw", max="raw")
@home("personal")
@keyed_per_entity(key_strategy="default")
@written_by("operator")
class MailWatchWordsV1(SettingSchema):
    """The words by which messages are sorted, on every computer of the person."""

    set_id = WORDS_SET_ID
    schema_revision = SCHEMA_REVISION

    rules: list = field(required=True, description="[{kind, pattern}]: regular expressions for text in lower case with single spaces. The first that matches "
                                                   "counts. Every repetition needs an upper bound, and none may stand inside another")

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        rules = payload.get("rules")
        if not isinstance(rules, list) or not 1 <= len(rules) <= 50:
            raise SchemaValidationError(f"{cls.__name__}: 'rules' lists 1 to 50 rules")
        for n, rule in enumerate(rules, 1):
            if not isinstance(rule, dict) or set(rule) != {"kind", "pattern"} or rule["kind"] not in KINDS[:-2]:
                raise SchemaValidationError(f"{cls.__name__}: rule {n} is not {{kind, pattern}} with a known kind")
            pattern = rule["pattern"]
            if not isinstance(pattern, str) or not pattern.strip() or len(pattern) > 4000:
                raise SchemaValidationError(f"{cls.__name__}: the pattern of rule {n} is empty or too long")
            try:
                bounded(pattern)
                if re.search(pattern, "", re.S):
                    raise ValueError("it matches everything")
            except (ValueError, re.error, RecursionError, OverflowError) as exc:
                # The pattern itself is not repeated: this text may stand in a log.
                said = str(exc) if type(exc) is ValueError else "not a regular expression"
                raise SchemaValidationError(f"{cls.__name__}: the pattern of rule {n} is refused: {said}") from None
        for kind in AT_ONCE_KINDS:
            if kind not in {rule["kind"] for rule in rules}:
                raise SchemaValidationError(f"{cls.__name__}: there is no rule for {kind}")
