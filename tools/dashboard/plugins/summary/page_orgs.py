"""Which organizations the front page shows and takes questions from.

The ones this machine holds and the operator is a member of, then their own
space, last. The setting ``page_orgs`` can narrow it. Nothing is kept by hand:
an organization is here as soon as it is founded.

Four things are never mixed up: an organization that isn't set up yet (it
never had a ledger, so nothing asked there could be shown), one that can't be
read right now, one in which this machine doesn't know who the operator is,
and one whose ledger says they are no member, which alone is left out. When
the list itself can't be read, the last one known holds; at a start without
one there is none, never "all": sessions of organizations the operator has
switched off could ask then, and half-built ones would show for a moment.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Any, Callable

logger = logging.getLogger(__name__)

PERSONAL = "personal"
KEPT_S = 5.0
LOST_S = 86400.0                       # one of theirs that this machine no longer knows them in may come back, this long
HOLDS_S = 60.0                         # one that was shown stays while it can't be read, this long
NOT_SET_UP = "This organization isn’t set up yet. Until it is, its sessions can’t ask you anything here."
UNREADABLE = "This organization can’t be read right now."
NOT_KNOWN_HERE = "This machine doesn’t know yet who you are in this organization."
NO_LIST = "The page can’t read which organizations to show. It tries again by itself."


@dataclass(frozen=True)
class Orgs:
    """The first four are narrowed by the setting."""
    shown: tuple[str, ...] = ()
    not_set_up: tuple[str, ...] = ()
    unreadable: tuple[str, ...] = ()
    not_known_here: tuple[str, ...] = ()
    #: Of those shown, the ones with summaries and reviews of sessions (``unattended_orgs``).
    unattended: tuple[str, ...] = ()
    #: Every one of the operator's, also those the setting keeps off the page.
    members: tuple[str, ...] = ()
    #: False: the list can't be read, and none was known before.
    known: bool = True
    #: Nothing is missing from ``members`` that may be back soon.
    complete: bool = True


def settings() -> dict[str, Any]:
    """The two lists as set. Raises when they can't be read, by the one strict
    reading there is: config() alone answers with the defaults then, which
    would mean "all"."""
    from tools.dashboard.plugins.summary import librarian
    from tools.dashboard.plugins.summary.entrypoints.schemas import CONFIG_LISTS
    got = librarian.service().store.config(strict=True)
    for name in CONFIG_LISTS:                   # left out: never set. Anything else than a list, also an empty one, is no answer
        if name in got and not isinstance(got[name], (list, tuple)):
            raise ValueError(f"{name} is not a list")
    return {name: tuple(got.get(name, ())) for name in CONFIG_LISTS}


def membership(org: str) -> str:
    """``member``, ``not set up``, ``not known here`` (this machine has no
    record of the operator's persona there, which says nothing about their
    membership) or ``other`` (the ledger was read and doesn't hold them).
    Raises when the store can't be read."""
    from tools.graph import org_ops, settings_ops
    from tools.network.fleet_sync.materialize import LEDGER_EVENT_SET_ID, store_genesis_id
    from tools.network.settingskit.authority import store_fold
    db = settings_ops._open_read(org, LEDGER_EVENT_SET_ID)
    try:
        # store_genesis_id answers None to an error as well, so first whether there is a ledger.
        if not db.conn.execute("SELECT COUNT(*) FROM settings WHERE set_id=?", (LEDGER_EVENT_SET_ID,)).fetchone()[0]:
            return "not set up"
        genesis, fold = store_genesis_id(db.conn), store_fold(db.conn)
    finally:
        db.close()
    if genesis is None or fold is None:
        raise RuntimeError(f"the ledger of {org} can't be used right now")
    persona = org_ops.persona_pub_for_org(genesis)
    if persona is None:
        return "not known here"
    return "member" if persona in fold.members or persona in fold._bare_roles else "other"


def inventory() -> tuple[list[str], list[str]]:
    """(organizations here, stores of a name whose first row can't be read),
    without the local stores and the mirrors of organizations only followed."""
    from tools.graph import cross_org, org_ops
    refs = {r.slug: r for r in org_ops.list_orgs()}
    here = [s for s, r in sorted(refs.items()) if s not in (PERSONAL, "machine") and r.type != "followed"]
    return here, [s for s in cross_org.list_org_slugs() if s not in refs]


class PageOrgs:
    def __init__(self, *, settings: Callable[[], dict] = settings, inventory: Callable[[], tuple] = inventory,
                 membership: Callable[[str], str] = membership, clock: Callable[[], float] = time.monotonic) -> None:
        self.settings, self.inventory, self.membership, self.clock = settings, inventory, membership, clock
        self._kept: tuple[float, Orgs] = (float("-inf"), Orgs(known=False, complete=False))
        self._lock = threading.Lock()
        self._told: set[str] = set()
        self._since: dict[str, float] = {}      # organization: since when it can't be read
        self._lost: dict[str, float] = {}       # one that was theirs: since when they aren't known there

    def look_again(self) -> None:
        """The next one who asks reads it anew."""
        self._kept = (float("-inf"), self._kept[1])

    def now(self) -> Orgs:
        """The list, at most a few seconds old. While one caller reads it, the
        others get the last one; only without any do they wait for it."""
        at, last = self._kept
        if self.clock() - at < KEPT_S:
            return last
        if not self._lock.acquire(blocking=not last.known):
            return last
        try:
            at, last = self._kept
            if self.clock() - at < KEPT_S:
                return last
            try:
                got = self._read(last)
            except Exception:  # noqa: BLE001
                logger.warning("summary: which organizations to show can't be read; %s",
                               "the last list holds" if last.known else "none is shown and nothing starts by itself until it can", exc_info=True)
                got = last
            self._kept = (self.clock(), got)
            return got
        finally:
            self._lock.release()

    def _read(self, last: Orgs) -> Orgs:
        said = self.settings()
        here, no_row = self.inventory()
        found: dict[str, list[str]] = {"member": [], "not set up": [], "not known here": [], "other": [], "unreadable": []}
        for org in here:
            for again in (True, False):
                try:
                    found[self.membership(org)].append(org)
                    break
                except Exception:  # noqa: BLE001 — one store's trouble isn't the others'; mostly a moment's
                    if not again:
                        logger.warning("summary: %s can't be read right now", org, exc_info=True)
                        found["unreadable"].append(org)
        found["unreadable"] += [o for o in no_row if o in last.members or o in last.unreadable]     # else a stray file
        self._lost = {o: self._lost.get(o, self.clock()) for o in found["not known here"] if o in last.members or o in self._lost}
        complete = not found["unreadable"] and all(self.clock() - at >= LOST_S for at in self._lost.values())
        # One that was shown stays for a while: its cards must not all go over a moment. What is asked of it is read strictly.
        self._since = {o: self._since.get(o, self.clock()) for o in found["unreadable"]}
        for org in [o for o in found["unreadable"] if o in last.members and self.clock() - self._since[o] < HOLDS_S]:
            found["unreadable"].remove(org)
            found["member"] = sorted([*found["member"], org])
        for org in found["other"]:
            if org not in self._told:
                logger.info("summary: %s is left out; its ledger doesn't hold the operator", org)
        self._told = set(found["other"])
        only = said["page_orgs"]
        keep = lambda orgs: tuple(o for o in orgs if not only or o in only)
        members = (*found["member"], PERSONAL)
        shown = keep(members)
        return Orgs(shown=shown, not_set_up=keep(found["not set up"]), unreadable=keep(sorted(found["unreadable"])),
                    not_known_here=keep(found["not known here"]), unattended=tuple(o for o in shown if o in said["unattended_orgs"]),
                    members=members, complete=complete)


#: The one list of this process.
LIST = PageOrgs()


def shown() -> tuple[str, ...]:
    """For the primers (plugin.yaml). Raises while the list isn't known, so
    that a session which isn't told of graph ask for that reason is logged."""
    got = LIST.now()
    if not got.known:
        raise RuntimeError("which organizations the front page shows can't be read")
    return got.shown


_CHANGING = threading.Lock()


def set_unattended(org: str, on: bool) -> tuple[str, ...]:
    """Project summaries, the overview and reviews of sessions by themselves for
    *org*, on or off, as the operator says on the page: what uses their plan.
    Reminders to sessions are not among them. The first one switched on also switches on
    the kind of work itself, which is off on a new machine. Raises when the
    setting can't be read: what it says for the others must not get lost."""
    from tools.dashboard.plugins.summary import librarian
    from tools.dashboard.plugins.summary.entrypoints.schemas import CONFIG_KEY, CONFIG_SET_ID, SCHEMA_REVISION
    from tools.graph import settings_ops
    with _CHANGING:
        now = settings()["unattended_orgs"]
        want = tuple(sorted({*now, org} if on else {*now} - {org}))
        patch: dict[str, Any] = {"unattended_orgs": list(want)}
        if on and librarian.service().store.config(strict=True).get("status_mode") == "off":
            patch["status_mode"] = "on"
        if want != tuple(sorted(now)) or len(patch) > 1:
            row = settings_ops.read_set(CONFIG_SET_ID, key_equals=CONFIG_KEY, org=PERSONAL, peers=[]).to_dict().get(CONFIG_KEY)
            if row is None:
                settings_ops.write_by_key(CONFIG_SET_ID, SCHEMA_REVISION, CONFIG_KEY, patch, org="personal")
            else:                               # only these fields; the rest of the row stays as it is
                settings_ops.override_setting(row.id, patch, org="personal")
            LIST.look_again()
    return want


class Unclear(LookupError):
    """More than one organization has it, and nobody said which is meant."""


class NotKnownHere(LookupError):
    """The page named an organization in which this machine doesn't know them."""


class Unreadable(LookupError):
    """It can't be told right now: an organization that may have it can't be read."""


def holding(orgs: Orgs, has: Callable[[str], Any], named: str = "") -> str:
    """The one shown organization for which *has* is true. *named* is the one
    the page meant, and is checked, never believed. Unclear when several have
    it. When none has it: Unreadable if one that can't be read may have it,
    else LookupError. It is never guessed; but where it is found once, trouble
    in another organization doesn't matter."""
    if not orgs.known or named in orgs.unreadable:
        raise Unreadable(named or "the list")
    if named in orgs.not_known_here:
        raise NotKnownHere(named)
    if named and named not in orgs.shown:
        raise LookupError(named)
    found, trouble = [], [Unreadable(o) for o in orgs.unreadable]
    for org in (named,) if named else orgs.shown:
        try:
            if has(org):
                found.append(org)
        except (Unclear, NotKnownHere, Unreadable):
            raise
        except Exception as exc:  # noqa: BLE001 — busy, or a row that can't be made out (a KeyError), isn't "not there"
            trouble.insert(0, Unreadable(org))
            trouble[0].__cause__ = exc
    if len(found) == 1:
        return found[0]
    if found:
        raise Unclear(", ".join(found))
    if trouble and not (named and trouble[0].args[0] != named):
        raise trouble[0]
    raise LookupError(named or "no organization has it")
