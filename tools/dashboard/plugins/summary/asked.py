"""What the operator asked for, in their words, and where each stands.

Whoever asks a session for work must see that it was heard and is kept track
of (OD-132). A session that hears a request names it, under a
reply on the front page or from its own transcript alike (``graph ask took``).

A row holds what was asked and what it is linked to. Where it stands is worked
out when it is read, never typed (stands): from the task, and from whether its
commits are in the code this dashboard runs. A commit is known by git's patch
id, because landing rebases it and gives it a new commit id; an OD number or a
title is no link at all. A landing that changes the patch leaves the line at
"being built" until the session links the new commit: late, never false.
Design: auto-vcpfh.
"""
from __future__ import annotations

import hashlib
import re
import secrets
import subprocess
import threading
import time
from pathlib import Path
from typing import Callable

from tools.dashboard.plugins.summary import asks, updates
from tools.dashboard.plugins.summary.answers import after
from tools.git_reverts import undone_by

LINE_MAX, WORDS_MAX, WAITS_MAX, WHY_MAX, RESULT_MAX = 80, 2000, 60, 200, 90
KEEP_S = 30 * 86400             # on the page at all; what isn't finished stays
BARE_S = 86400                  # heard, nothing said since: a fault somebody should see
COMMITS_MAX, EARLIER_MAX = 20, 50
STATES = ("heard", "making", "closed", "built", "live", "done", "undone", "declined")
DONE = ("live", "done", "declined")
REPO = Path(__file__).resolve().parents[4]
WINDOW = "60 days ago"
_HEX = re.compile(r"[0-9a-f]{40}")


def _git(*args: str, stdin: bytes | None = None) -> bytes:
    return subprocess.run(["git", "-C", str(REPO), *args], input=stdin, capture_output=True, timeout=60, check=True).stdout


def _started() -> str:
    from tools.dashboard import server
    return server._RUNNING_CODE["commit"] or ""


class Code:
    """What became of each patch here, as :meth:`read` returns it: live, landed
    and waiting for a new process, or landed and taken out again; each
    ``{patch id: when}``. Live is what this process started on, and what landed
    since and is read from disk at each request; which files are,
    software_update decides, for this and for whoever lands code.

    A revert is found by git's own line, else by its title (git_reverts). A
    title is a weak link, but a wrong one here only withholds a "live"."""

    def __init__(self, git: Callable[..., bytes] = _git, started: Callable[[], str] = _started) -> None:
        self.git, self.started, self._lock = git, started, threading.Lock()
        self._start, self._head = "", ""
        self._base: tuple[dict, dict, dict] = ({}, {}, {})
        self._now = self._base
        self._patch: dict[str, str] = {}            # commit -> its patch
        self._title: dict[str, str] = {}            # title -> the newest commit with it
        self._undoes: dict[str, list[str]] = {}     # commit -> the commits it takes out

    def _walk(self, state: tuple[dict, dict, dict], revs: str, waits_for_process: Callable[[str], bool]) -> tuple[dict, dict, dict]:
        """*state* after the commits of *revs*, oldest first."""
        live, waiting, gone = (dict(x) for x in state)
        ids = self.git("patch-id", "--stable", stdin=self.git("log", "-p", f"--since={WINDOW}", revs)).decode().split()
        patches = dict(zip(ids[1::2], ids[::2]))
        log = self.git("log", "--reverse", "--topo-order", "--format=%x1e%H%x1f%ct%x1f%s%x1f%b", f"--since={WINDOW}", revs).decode(errors="replace")
        for entry in log.split("\x1e")[1:]:
            commit, at, title, body = entry.split("\x1f", 3)
            if commit not in patches:
                continue                            # a merge: it changes nothing of its own
            when = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(int(at)))
            into, undoes = waiting if waits_for_process(commit) else live, undone_by(title, body, self._patch, self._title)
            back = [c for u in undoes for c in self._undoes.get(u, [])]         # it undoes a revert
            self._title.pop(title, None)                # so that the newest is last
            self._patch[commit], self._title[title], self._undoes[commit] = patches[commit], commit, undoes
            for p in (self._patch[u] for u in undoes):
                live.pop(p, None), waiting.pop(p, None)     # at once: its pages are gone, even if its code still runs
                gone[p] = when
            for p in (patches[commit], *(self._patch[c] for c in back)):
                into[p] = when
                gone.pop(p, None)
        return live, waiting, gone

    def _needs_process(self, commit: str) -> bool:
        from tools.dashboard import software_update
        return any(software_update.needs_new_process(f) for f in self.git("show", "--format=", "--name-only", commit).decode().splitlines())

    def read(self) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        """(live, waiting, taken out). Raises when git can't say."""
        with self._lock:
            if not self._start:
                start = self.started()
                if not start:                   # not a checkout: nothing is ever said to be live
                    return {}, {}, {}
                self._base = self._now = self._walk(({}, {}, {}), start, lambda commit: False)
                self._start = self._head = start
            head = self.git("rev-parse", "HEAD").decode().strip()
            if head != self._head:
                self._now = self._base if head == self._start else self._walk(self._base, f"{self._start}..{head}", self._needs_process)
                self._head = head
            return self._now


#: Of this process.
RUNNING = Code()


class Tasks:
    """The status of linked tasks. An organization's tracker is on one machine
    (beads_home), so on the others a read crosses to it and can hang while that
    one is away. The page takes only what is known (known). The asks loop reads
    every linked task again each pass (refresh), and the command that links one
    reads it at once (now). Not read for a while is unknown again."""

    KEEP_S = 15 * 60

    def __init__(self, read: Callable[[str, list[str]], dict[str, str]], clock: Callable[[], float] = time.monotonic) -> None:
        self.read, self.clock, self._known, self._lock = read, clock, {}, threading.Lock()

    def known(self, org: str, ids: list[str]) -> dict[str, str]:
        """``{id: status}``, from memory alone: one that isn't there is unknown."""
        now = self.clock()
        with self._lock:
            found = {i: self._known.get((org, i)) for i in ids}
        return {i: f[1] for i, f in found.items() if f and now - f[0] < self.KEEP_S}

    def now(self, org: str, ids: list[str]) -> dict[str, str]:
        """``{id: status}`` of those that exist, read now. Raises when the
        tracker can't be read."""
        got = self.read(org, ids) if ids else {}
        with self._lock:
            self._known.update({(org, i): (self.clock(), got[i]) for i in ids if i in got})
            for i in ids:
                if i not in got:
                    self._known.pop((org, i), None)
        return got

    refresh = now


UNKNOWN = "unknown"             # a linked task that can't be read


def stands(row: dict, code: tuple[dict, dict, dict], bead: str | None) -> tuple[str, str]:
    """(state, since when). *code*: what :meth:`Code.read` returns; *bead*: the
    linked task's status or UNKNOWN, None when no task is linked.

    Built and live are said of the whole thing: every commit is there, and its
    task is closed. Without a task, the commit a session links is the one that
    finishes it, unless it says with it that it has only begun."""
    live, waiting, gone = code
    if row.get("declined"):
        return "declined", row["updated_at"]
    if row.get("result"):
        return "done", row["updated_at"]
    patches = [c["patch"] for c in row.get("commits") or []]
    finished = bead == "closed" or bead is None and not row.get("begun")
    if patches and finished and all(p in live for p in patches):
        return "live", max(live[p] for p in patches)
    if patches and finished and all(p in live or p in waiting for p in patches):
        return "built", max(live.get(p) or waiting[p] for p in patches)
    if any(p in gone for p in patches) and bead != "in_progress":
        return "undone", max(gone[p] for p in patches if p in gone)
    if patches or bead == "in_progress" or row.get("begun"):
        return "making", row["updated_at"]
    return ("closed" if bead == "closed" else "heard"), row["updated_at"]


def says(v: dict) -> str:
    """The line under it: only what is known. One that is live as far as it was
    built, and only waits for something, says so instead of "Being built"."""
    waits = f" \u00b7 {v['waits_for']}" if v["waits_for"] else ""
    pieces = "" if not v["pieces"] else " \u00b7 one piece live" if v["pieces"] == 1 else f" \u00b7 {v['pieces']} pieces live"
    return {"heard": "Heard" + waits, "undone": "Taken out again" + waits, "making": "Live" + waits if v["whole"] and waits else "Being built" + pieces + waits,
            "closed": "Done, not confirmed as built", "built": "Built \u00b7 not on this machine yet", "live": "Live",
            "done": f"Done \u00b7 {v['result']}", "declined": "You dismissed this" if v["over"] == "you" else
            f"{'No longer needed' if v['over'] else 'Not doing it'}: {v['why']}"}[v["state"]]


class AskedService:
    """``store`` holds the rows (session.request); ``code`` says what runs;
    ``tasks`` the statuses of linked tasks; ``known(org, ref)`` the full
    name@machine of a running session of the organization, or ""; ``message(org, id)`` the
    operator's message row; ``follow`` who a session is now; ``closed()`` the
    lines the operator dismissed, {id: when}; ``about(org, id)`` the sessions they
    wrote to about a line, which may say more about it than any other."""

    def __init__(self, store, *, code, tasks: Tasks, message: Callable[[str, str], dict | None],
                 follow: Callable[[str, str], str] = lambda org, ref: ref, known: Callable[[str, str], str] = lambda org, ref: ref, clock: Callable[[], float] = time.time,
                 closed: Callable[[], dict[str, str]] = dict, about: Callable[[str, str], set] = lambda org, rid: set(),
                 follows: Callable[[str], Callable[[str, str], str]] | None = None) -> None:
        self.closed, self.about = closed, about
        self.store, self.code, self.tasks, self.message, self.follow, self.known, self.clock = store, code, tasks, message, follow, known, clock
        self.follows = follows or (lambda org: self.follow)     # for a whole list: the handovers are read once
        self._lock, self._last = threading.Lock(), ""

    # ---- the session ----------------------------------------------------
    @staticmethod
    def _problems(line: str, waits: str, declined: str, result: str) -> list[str]:
        out = []
        if len(line) > LINE_MAX:
            out.append(f"Keep the line to {LINE_MAX} characters.")
        for name, text in (("line", line), ("--waits-for", waits), ("--declined or --no-longer", declined), ("--result", result)):
            bad = next((what for pat, what in asks.INTERNAL if pat.search(text)), None)
            if bad:
                out.append(f"The {name} contains {bad}; say it in words. A task goes in --bead, a commit in --commit.")
        if len(result) > RESULT_MAX:
            out.append(f"Keep --result to {RESULT_MAX} characters: what they got, such as \"your card has the new times\".")
        if len(waits) > WAITS_MAX:
            out.append(f"Keep --waits-for to {WAITS_MAX} characters, such as \"after the box\".")
        return out

    def take(self, org: str, ref: str, tag: str, *, line: str, words: str = "", message: str = "", holder: str = "", said_at: str = "", **links) -> dict:
        """A request the session heard. *holder*: the session that will do it,
        when that is another one; both may say more about it."""
        line, words = " ".join(line.split()), words.strip()
        if message:
            row = self.message(org, message)
            if not row or self.follow(org, row["to"]).lower() != ref.lower():
                return {"status": "missing", "error": "No message with that id for you has reached this machine yet."}
            if words and " ".join(words.split()) not in " ".join(row["text"].split()):
                return {"status": "rejected", "error": "Those are not the operator's words in that message; copy them exactly, or leave --words out."}
            words, said_at = words or row["text"], said_at or row["at"]
        if not line or not words:
            return {"status": "rejected", "error": "Give the request in one short line, and the operator's own sentence with --words."}
        with self._lock:                        # two named in one second still have an order
            self._last = now = after(asks.now_iso(), self._last)
        rid = secrets.token_hex(4)
        if links.pop("no_longer", ""):
            return {"status": "rejected", "error": "--no-longer goes with the id of a request."}
        new = {"session_ref": ref, "named_by": ref, "line": line, "words": asks.redact(words)[:WORDS_MAX], "message": message, "at": now, "updated_at": now}
        return self._save(org, f"{ref.partition('@')[0]}@{tag}:{rid}", new, holder=holder, said_at=said_at, **links)

    def update(self, org: str, ref: str, rid: str, **links) -> dict:
        found = self._theirs(org, ref, rid)
        return found if isinstance(found, dict) else self._save(org, found[0], {**found[1], "updated_at": asks.now_iso()}, **links)

    def still(self, org: str, ref: str, rid: str) -> dict:
        """It is right as it stands (lines.py)."""
        found = self._theirs(org, ref, rid)
        if isinstance(found, dict):
            return found
        v = self.one(org, rid)
        return {"status": "ok", "id": rid, "state": v["state"], "line": v["line"]}

    def _theirs(self, org: str, ref: str, rid: str) -> tuple[str, dict] | dict:
        """(key, row) of the line, when *ref* may say more about it; else why not."""
        found = self._row(org, rid)
        if not found or ref.lower() not in {self.follow(org, found[1][w]).lower() for w in ("session_ref", "named_by") if found[1].get(w)} | self.about(org, rid):
            return {"status": "missing", "error": "You have taken no request with that id (graph ask took list)."}
        if found[1].get("over") or rid in self.closed():
            return {"status": "rejected", "error": "The operator doesn't need this any more, so it stays closed. If they ask for it again, name it anew."}
        return found

    def _row(self, org: str, rid: str) -> tuple[str, dict] | None:
        return next(iter(self.with_ids(org, [rid])), None)

    def with_ids(self, org: str, ids) -> list[tuple[str, dict]]:
        """The rows of the lines *ids*, repeated ones too."""
        ids = set(ids)
        if not ids:
            return []
        read = getattr(self.store, "with_ids", None)
        return [(k, r) for k, r in (read(org, ids) if read else self.store.rows(org)) if k.rpartition(":")[2] in ids]

    def one(self, org: str, rid: str) -> dict | None:
        """The line *rid* as :meth:`view` has it, however old it is."""
        found = self._row(org, rid)
        if not found:
            return None
        v = self._view(*found, self._code(), self._statuses(org, [found[1]]), self.closed().get(rid, ""))
        return {**v, "ref": self.follow(org, v["ref"])}

    def _code(self) -> tuple[dict, dict, dict]:
        try:
            return self.code.read()
        except (OSError, subprocess.SubprocessError):       # git can't say, so nothing is called built or live
            return {}, {}, {}

    def _save(self, org: str, key: str, row: dict, *, line: str = "", bead: str = "", waits_for: str = "", declined: str = "",
              begun: bool = False, commits: list | None = None, holder: str = "", said_at: str = "", same_as: str = "", result: str = "",
              instead: bool = False, no_task: bool = False, no_longer: str = "", must_change: bool = False) -> dict:
        """*no_longer*: they don't need it any more, and why. *must_change*: refused when the line would say what it said before."""
        line, waits_for, declined, result, no_longer = (" ".join(x.split()) for x in (line, waits_for, declined, result, no_longer))
        old = row
        problems = self._problems(line or row["line"], waits_for, no_longer or declined, result)
        if no_longer and (declined or result or commits or begun or waits_for):
            problems.append("--no-longer closes it; it goes alone.")
        if no_task and bead or instead and not commits:
            problems.append("--no-task goes without --bead, and --instead only with --commit.")
        if no_task:
            row = {**row, "bead": ""}
        if instead:                             # a rebase that had to change the patch: the old one never lands
            row = {**row, "commits": []}
        if result and (row.get("commits") or commits or row.get("bead") or bead):
            problems.append("--done is for what needed no code and no task. This one has some: it says Live, or done, by itself when they are.")
        if holder and not (has := self.known(org, holder)):
            problems.append(f"{holder} is not a running session of this organization.")
        if said_at and (not asks._ts(said_at) or said_at > row["updated_at"]):
            problems.append("--said-at takes a past time in UTC, such as 2026-12-23T01:00:00Z.")
        if same_as and (key.endswith(":" + same_as) or not any(not r.get("same_as") for _k, r in self.with_ids(org, [same_as]))):
            problems.append(f"--same-as takes the id of another request that is on the page; {same_as} isn't one.")
        if bead and not re.fullmatch(r"[a-z0-9]+-[a-z0-9.]{2,20}", bead):
            problems.append("--bead takes one task id.")
        elif bead and self._no_such_task(org, bead):
            problems.append(f"There is no task {bead} in this organization's tracker.")
        links = [{"id": str(c.get("id")), "patch": str(c.get("patch"))} for c in commits or [] if isinstance(c, dict)]
        if any(not _HEX.fullmatch(v) for c in links for v in c.values()):
            problems.append("--commit takes a commit that exists where you run this and changes something.")
        if problems:
            return {"status": "rejected", "error": " ".join(problems)}
        row = {**row, **{k: v for k, v in (("line", line), ("bead", bead), ("waits_for", waits_for), ("declined", (no_longer or declined)[:WHY_MAX]),
                                             ("said_at", said_at), ("same_as", same_as), ("result", result), ("session_ref", has if holder else "")) if v}}
        if waits_for or begun or links:         # what it waited for before it was built is over
            row["waits_now"] = bool(waits_for)
        if not result and (begun or links or bead or waits_for):
            row["result"] = ""                  # there is more to it after all
        code = self._code()
        if begun or links:                      # what was taken out again no longer counts: this is the next try
            row["commits"] = [c for c in row.get("commits") or [] if c["patch"] not in code[2]]
        if begun:
            row["begun"] = row.get("begun") or row["updated_at"]
        elif links:
            row["begun"] = ""                   # a commit on its own finishes it
        if links:
            known = {c["patch"] for c in links}
            row["commits"] = ([c for c in row.get("commits") or [] if c["patch"] not in known] + links)[-COMMITS_MAX:]
        if no_longer:
            row["over"] = True
        status = self._statuses(org, [old, row])
        view = self._view(key, row, code, status)
        if must_change and (view["line"], says(view)) == (old["line"], says(self._view(key, old, code, status))):
            return {"status": "rejected", "error": f"That leaves the line as it was: \u201c{says(view)}\u201d. Say what is different, or --still."}
        self.store.write(org, key, row)
        out = {"status": "ok", "id": view["id"], "state": view["state"], "line": view["line"]}
        if view["bare"]:
            out["note"] = "The operator sees only that you heard it. Say what it waits for (--waits-for), or link its task (--bead)."
        return out

    def _no_such_task(self, org: str, bead: str) -> bool:
        try:
            return bead not in self.tasks.now(org, [bead])
        except Exception:  # noqa: BLE001 - unreadable: taken as it is, and never called live meanwhile
            return False

    # ---- reading --------------------------------------------------------
    def _statuses(self, org: str, rows: list[dict]) -> dict[str, str]:
        ids = sorted({r["bead"] for r in rows if r.get("bead")})
        return self.tasks.known(org, ids)

    @staticmethod
    def _view(key: str, row: dict, code: tuple, status: dict, closed: str = "") -> dict:
        """*closed*: when the operator dismissed it. ``over``: "you" did, or
        "it" is no longer needed; what was finished before still says so."""
        state, since = stands(row, code, status.get(row["bead"], UNKNOWN) if row.get("bead") else None)
        over = "you" if closed else "it" if row.get("over") else ""
        if closed and state not in DONE:
            state, since = "declined", closed
        waits = row.get("waits_for") or ""
        return {"id": key.rpartition(":")[2], "key": key, "over": over, "line": row["line"], "words": row["words"], "state": state,
                "at": row.get("said_at") or row["at"], "named": row["at"],
                "since": since, "waits_for": waits if state in ("heard", "undone") or state == "making" and row.get("waits_now") else "", "why": row.get("declined") or "", "result": row.get("result") or "",
                "pieces": sum(c["patch"] in code[0] for c in row.get("commits") or []) if state == "making" else 0,
                "whole": bool(row.get("commits")) and not row.get("begun") and all(c["patch"] in code[0] for c in row["commits"]),
                "message": row.get("message") or "", "ref": row["session_ref"], "named_by": row.get("named_by") or "",
                "bare": state == "heard" and not waits and not row.get("bead")}

    def refresh_tasks(self, org: str) -> None:
        """The asks loop: read every linked task again, new ones too."""
        self.tasks.refresh(org, sorted({r["bead"] for _k, r in getattr(self.store, "with_tasks", self.store.rows)(org) if r.get("bead") and not r.get("same_as")}))

    def view(self, org: str) -> list[dict]:
        """Every request, newest first, without those finished over a month ago."""
        now, code, read = self.clock(), self._code(), getattr(self.store, "current", None)
        if read:                                # a day more than KEEP_S: the last word on what is left out is below
            before = time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(now - KEEP_S - 86400))
            rows = read(org, before, [p for p, at in code[0].items() if at < before])
        else:
            rows = [(k, r) for k, r in self.store.rows(org) if not r.get("same_as")]
        status, closed = self._statuses(org, [r for _k, r in rows]), self.closed()
        follow = self.follows(org)
        out = [{**v, "ref": follow(org, v["ref"])} for v in (self._view(k, r, code, status, closed.get(k.rpartition(":")[2], "")) for k, r in rows)]
        return sorted((v for v in out if v["state"] not in DONE or now - asks._ts(v["since"]) < KEEP_S or now - asks._ts(v["at"]) < KEEP_S),
                      key=lambda v: (v["at"], v["named"]), reverse=True)

    def for_page(self, items: list[dict], label_of: Callable[[str], str]) -> dict:
        """One section's card: what isn't live yet, what is being built before
        what waits; what went live within a day; and the rest, with what they
        dismissed or don't need any more. ``at`` changes when a line is added or
        changes state, and for nothing else."""
        out, now = {"open": [], "today": [], "earlier": []}, self.clock()
        for v in items:
            part = "open" if v["state"] not in DONE else "today" if not v["over"] and now - asks._ts(v["since"]) < 86400 else "earlier"
            if part == "earlier" and len(out[part]) >= EARLIER_MAX:
                continue
            out[part].append({**{k: v[k] for k in ("id", "line", "words", "state", "at", "since")}, "stands": says(v), **({"over": v["over"]} if v["over"] else {}),
                              "ref": {"kind": "session", "ref": v["ref"], "label": label_of(v["ref"])}})
        out["open"].sort(key=lambda x: x["state"] not in ("making", "built"))        # each still newest first
        out["at"] = hashlib.sha256("|".join(sorted(f"{v['id']}:{v['state']}" for v in items)).encode()).hexdigest()[:16]
        return out

    def overdue(self, org: str) -> list[dict]:
        """Heard over a day ago, and nothing said of it since."""
        return [v for v in self.view(org) if v["bare"] and self.clock() - asks._ts(v["at"]) >= BARE_S]
