"""One run of a librarian: read what is new, keep what is found, count.

It is safe to stop at any moment. Results are stored before the position, and
a result found twice is one row, so a run that broke off is read again from its
last batch. What a librarian does with its results goes by their state, not by
the run that found them: a row stays "new" until it was dealt with.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import time
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from tools.dashboard.plugins.librarians import engines
from tools.dashboard.plugins.librarians.entrypoints.schemas import DAY_SET_ID, FINDING_SET_ID, SCHEMA_REVISION, SETUP_SET_ID
from tools.dashboard.plugins.librarians.librarian import Block, Found, Librarian, Piece, blocks

logger = logging.getLogger(__name__)
PLACES_MAX = 50                 # of one result
TRIES = 3                       # of one text by an engine that is there; then it counts as unread


class Settings:
    """The rows in the graph. Tests give a dictionary in its place."""

    def get(self, set_id: str, key: str, org: str) -> dict | None:
        from tools.graph import settings_ops
        row = settings_ops.read_set_key(set_id, key, org=org, peers=[])
        return dict(row["payload"]) if row else None

    def put(self, set_id: str, key: str, row: dict, org: str) -> None:
        from tools.graph import settings_ops
        settings_ops.upsert_by_key(set_id, SCHEMA_REVISION, key, row, org=org)

    def rows(self, set_id: str, org: str) -> dict[str, dict]:
        from tools.graph import settings_ops
        return {m.key: dict(m.payload) for m in settings_ops.read_set(set_id, org=org, peers=[]).members}


class Runner:
    """``admit(use, org)`` (allowed, why not); ``record(call, use, org)`` the
    cost; ``dictating()`` whether a microphone is open; ``key`` what the
    fingerprints are made with; ``machine`` this computer in the daily row;
    ``ask_operator`` and ``settle`` the way to Central and back (central.py)."""

    def __init__(self, store, *, admit, record, dictating: Callable[[], bool], key: Callable[[], bytes], machine: Callable[[], str],
                 ask=engines.ask, ask_operator=None, settle=None, clock: Callable[[], float] = time.time) -> None:
        self.store, self.admit, self.record, self.dictating, self.key, self.machine, self.ask, self.clock = \
            store, admit, record, dictating, key, machine, ask, clock
        self.ask_operator, self.settle = ask_operator, settle
        self._last: dict[str, float] = {}
        self._tries: dict[tuple[str, str, int], int] = {}

    def on(self, librarian: Librarian) -> bool:
        return bool((self.store.get(SETUP_SET_ID, librarian.name, "machine") or {}).get("on"))

    def due(self, librarian: Librarian) -> bool:
        return self.clock() - self._last.get(librarian.name, float("-inf")) >= librarian.every_s

    def tick(self, librarian: Librarian) -> str:
        """Run it when it is on and due. Returns what came of it: off, not due,
        why it may not start, nothing new, read, or waits: why."""
        if not self.on(librarian):
            return "off"
        if not self.due(librarian):
            return "not due"
        self._last[librarian.name] = self.clock()
        return self.run(librarian)

    def run(self, librarian: Librarian) -> str:
        engine = self.store.get(SETUP_SET_ID, "engine", "machine")
        yields = bool((engine or {}).get("yields_to_dictation", True))
        day = {"runs": 0, "seconds": 0.0, "characters": 0, "calls": 0, "unread": 0, "waited": 0, "found": 0}
        began, admitted, why, held, self._probed = self.clock(), False, "", set(), False
        try:
            self.key()                          # locked: before anything is read or asked
            for batch in librarian.source.read(librarian.name):
                if batch.of in held:
                    continue
                if batch.pieces and not admitted:       # an hour without new text is no start
                    admitted, reason = self.admit(librarian.use, batch.pieces[0].org or "personal")
                    if not admitted:
                        why = reason or "it may not start"
                        break
                    day["runs"] = 1
                try:
                    found = self._read(librarian, batch.pieces, engine, day, lambda: yields and self.dictating())
                except engines.Unanswered as exc:
                    key = (librarian.name, batch.of, batch.at)
                    self._tries[key] = self._tries.get(key, 0) + 1
                    if self._tries[key] < TRIES:        # this log waits, the others go on
                        held.add(batch.of)
                        continue
                    del self._tries[key]
                    day["unread"] += 1
                    logger.warning("librarians: %s goes on without a reply to one text: %s", librarian.name, exc)
                    found = [f for p in batch.pieces for f in librarian.rules(p)]
                self._keep(librarian, found, day)
                batch.done()
        except engines.Away as exc:
            why, day["waited"] = f"waits: {exc}", 1
            logger.info("librarians: %s %s", librarian.name, why)
        finally:
            self._report(librarian)
            day["seconds"] = round(self.clock() - began, 1)
            if day["runs"]:
                self.count(librarian, day)
        return why or ("read" if day["runs"] else "nothing new")

    def _read(self, librarian: Librarian, pieces, engine, day: dict, stop) -> list[Found]:
        day["characters"] += sum(len(p.text) for p in pieces)
        found = [f for p in pieces for f in librarian.rules(p)]
        q = librarian.question
        todo = blocks((p for p in pieces if q.wants(p)), q.block) if q else []
        if todo and q.probe and not self._probed:
            self._probe(librarian, engine, day, stop)
        for org in dict.fromkeys(b.pieces[0].org for b in todo):       # each organization's calls stand under its name
            part = [b for b in todo if b.pieces[0].org == org]
            replies = self.ask(q, [b.text for b in part], engine=engine, stop=stop,
                               on_call=lambda call, org=org: self.record(call, librarian.use, org))
            day["calls"] += len(part)
            for block, reply in zip(part, replies, strict=True):
                try:
                    if isinstance(reply, Exception):
                        raise reply
                    found += list(q.read(reply, block))
                except Exception as exc:  # noqa: BLE001 -- one reply that can't be read; its text was, so it isn't asked again
                    day["unread"] += 1
                    logger.info("librarians: a reply for %s could not be read: %s", librarian.name, type(exc).__name__)
        return found

    def _probe(self, librarian: Librarian, engine, day: dict, stop) -> None:
        """An engine that answers can still find nothing: another model behind
        the address, one that thinks until its reply is full, a cut text."""
        q, (text, want) = librarian.question, librarian.question.probe
        block = Block((Piece(text, {"of": "probe"}),))
        [reply] = self.ask(q, [text], engine=engine, stop=stop, on_call=lambda call: self.record(call, librarian.use, ""))
        day["calls"] += 1
        try:
            passed = not isinstance(reply, Exception) and want in {f.identity for f in q.read(reply, block)}
        except Exception:  # noqa: BLE001 -- a reply that can't be read is a failed test
            passed = False
        if not passed:
            raise engines.Away("the model didn't pass its test: it did not find what it was given to find")
        self._probed = True

    def fingerprint(self, name: str, identity: str) -> str:
        return hmac.new(self.key(), f"{name}\0{identity}".encode(), hashlib.sha256).hexdigest()[:32]

    def _keep(self, librarian: Librarian, found: Iterable[Found], day: dict) -> None:
        """One row for each result, wherever it stands."""
        rows: dict[str, dict] = {}
        fresh = 0
        for f in found:
            key = f"{librarian.name}:{self.fingerprint(librarian.name, f.identity)}"
            row = rows.get(key) or self.store.get(FINDING_SET_ID, key, "machine")
            if row is None:
                row = {"state": "new", "first_at": self.clock(), "org": f.piece.org, "keep": f.keep, "places": []}
                fresh += 1
            place = {k: v for k, v in f.piece.place.items() if k != "of"} | f.at
            if place not in row["places"] and len(row["places"]) < PLACES_MAX:
                row["places"] = [*row["places"], place]
            rows[key] = row
        for key, row in rows.items():
            self.store.put(FINDING_SET_ID, key, row, "machine")
        day["found"] += fresh

    def _report(self, librarian: Librarian) -> None:
        """Give the librarian every row nobody has dealt with, also those of a run that broke off."""
        deal = librarian.found or librarian.ask and self.ask_operator and (lambda rows: self.ask_operator(librarian, rows))
        if librarian.ask and self.settle:
            self.settle(librarian)
        if not deal:
            return
        rows = [{"key": k, **row} for k, row in self.store.rows(FINDING_SET_ID, "machine").items()
                if k.startswith(librarian.name + ":") and row["state"] == "new"]
        if rows:
            try:
                deal(rows)
            except Exception:  # noqa: BLE001 -- they stay "new" and come again
                logger.exception("librarians: %s could not deal with its results", librarian.name)

    def count(self, librarian: Librarian, part: dict[str, Any]) -> None:
        """Add *part* to the librarian's figures of today."""
        today = datetime.fromtimestamp(self.clock(), timezone.utc).strftime("%Y-%m-%d")
        key = f"{today}:{self.machine()}:{librarian.name}"
        row = self.store.get(DAY_SET_ID, key, "personal") or {}
        self.store.put(DAY_SET_ID, key, {**row, **{k: round(row.get(k, 0) + v, 1) for k, v in part.items()}}, "personal")


KEY_NAME = "librarians.fingerprint-key"


def machine_key() -> bytes:
    """What this computer's fingerprints are made with: a short password could
    be guessed from a plain hash of it. In the machine vault, made once; while
    that is locked no librarian runs."""
    from tools.graph import settings_ops
    from tools.graph.schemas.machine_vault import MACHINE_VAULT_AUDITED_REVISION, MACHINE_VAULT_AUDITED_SET_ID as VAULT
    for _ in range(2):
        row = settings_ops.read_set_key(VAULT, KEY_NAME, org="machine", peers=[])
        if row is None:
            settings_ops.write_by_key(VAULT, MACHINE_VAULT_AUDITED_REVISION, KEY_NAME, {"value": secrets.token_hex(32)}, org="machine")
            continue
        value = (row.get("payload") or {}).get("value")
        if row.get("vault_error") or not value:
            break
        return bytes.fromhex(value)
    raise engines.Away("the vault is locked")
