"""Add the short messages ("Ok", "Yes.") that transcripts lost before auto-3bw0t.

Until 2026-12-22 the reader dropped messages under 5 characters. New ones are
kept, but a session that has ended is never read again. This reads this
machine's transcripts once more and adds only the missing short messages, to
sources that exist. It never deletes, renumbers or changes a stored row.
``graph sessions --all --force`` is NOT a substitute: it deletes each source
and makes a new one, which breaks every link and comment that names it.

A short message takes the number stored for the turn before it, not today's
count, because older sources were numbered under older rules. When that turn
is not stored, or has no message id to find it by, the message is left out and
counted as not placed.

Safe to stop and to run again: a message already stored is recognized by its
id. Rows replicate to the operator's other machines, so a source is written in
one transaction and followed by a pause. Run it on each machine that ran
sessions, because each has only its own transcripts.

    python3 -m tools.graph.migrations.backfill_short_turns            # count only
    python3 -m tools.graph.migrations.backfill_short_turns --apply

Every row a run adds is written to a log before it is committed, one line each
with its id. Undoing a run removes those rows and nothing else; one that
something else has come to refer to since is kept and named:

    python3 -m tools.graph.migrations.backfill_short_turns --undo LOG            # what it would remove
    python3 -m tools.graph.migrations.backfill_short_turns --undo LOG --apply

A short message before anything else in its transcript is number 0, as the
reader stores it today.

A transcript is matched to its source by the path the dashboard stored, which
is the host's. The dashboard's entrypoint works that out for its own process
only, so inside its container pass the same values, or the script refuses:

    docker exec -u autonomy -w /app <container> sh -c 'AUTONOMY_CONTAINER_ROOT=/app \\
      AUTONOMY_HOST_ROOT="$AUTONOMY_HOST_DATA_ROOT/code" python3 -m tools.graph.migrations.backfill_short_turns'

A transcript whose path matches nothing but whose session id names exactly one
source is counted apart, and left alone unless --by-id is given.

"No source" means a transcript with something in it that graph never stored.
Two kinds without a source of their own are expected and counted apart: a
subagent's transcript has "nothing in it" for the reader, which skips every
line of one, and an "agent action" is stored under its action's source.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import time
from collections import Counter
from pathlib import Path

from tools.graph import ingest
from tools.graph.db import GraphDB, resolve_caller_db_path

PARSERS = {"claude": ingest.parse_claude_code_session, "codex": ingest.parse_codex_session,
           "grok": ingest.parse_grok_session}


def add_old_ids(turns: list[dict]) -> None:
    """Give Codex turns the id they had before 2026-10-03, which left out the
    time (session_harness.codex_message_id). Without it a source stored under
    that rule shares no id with its own transcript. A text said more than once
    had one id for all, so it can't say which turn it was and gets none."""
    old = {}
    for t in turns:
        if str(t.get("message_id") or "").startswith("codex-"):
            role = "user" if t["role"] == "injected" else t["role"]
            old[id(t)] = f"codex-{role}:" + hashlib.sha1(f"{role}\n{t['content']}".encode()).hexdigest()[:16]
    said = Counter(old.values())
    for t in turns:
        if said[old.get(id(t))] == 1:
            t["old_id"] = old[id(t)]


def missing_short_turns(db: GraphDB, source_id: str, turns: list[dict]) -> tuple[list[dict], int]:
    """(short turns to add, numbered as this source is; how many can't be placed)."""
    stored = {r["message_id"]: r["turn_number"] for r in db.conn.execute(
        "SELECT message_id, turn_number FROM thoughts WHERE source_id = ? AND message_id IS NOT NULL "
        "UNION ALL SELECT message_id, turn_number FROM derivations WHERE source_id = ? AND message_id IS NOT NULL",
        (source_id, source_id))}
    if not stored:
        return [], 0                # never read at all: not this script's to fill
    add, unplaced = [], 0
    number: int | None = 0          # of the turn before; None when it can't be told
    seen: set[str] = set()
    for turn in turns:
        mid = turn.get("message_id")
        if not turn.get("shares_number"):
            number = stored.get(mid, stored.get(turn.get("old_id"))) if mid else None
        elif mid and mid not in stored and turn.get("old_id") not in stored and mid not in seen:
            seen.add(mid)
            if number is None:
                unplaced += 1
            else:
                add.append({**{k: v for k, v in turn.items() if k != "old_id"}, "turn_number": number})
    return add, unplaced


def find_source(db: GraphDB, path: Path) -> tuple[dict | None, str]:
    """(the transcript's source, how it was found): by "path", else by the
    session's own id, which is its file's name. A path can differ from the
    stored one when the machine or its mounts changed since. More than one
    source with the id is "ambiguous", and then none is touched."""
    source = db.get_source_by_path(ingest._normalize_session_path(path))
    if source is not None:
        return source, "path"
    own = ingest._grok_session_id(path)
    rows = db.conn.execute(
        "SELECT * FROM sources WHERE type IN ('session', 'agentic') AND "
        "(session_id = ? OR json_extract(metadata, '$.session_uuid') = ?)", (own, own)).fetchall()
    if len(rows) == 1:
        return dict(rows[0]), "id"
    return None, "ambiguous" if rows else "no source"


def _without_source(db: GraphDB, path: Path) -> str:
    """Which kind of transcript has no source of its own."""
    action = ingest._load_session_meta(path).get("agentic_source_id")
    if action and db.get_source(action) is not None:
        return "agent action"
    return "no source" if PARSERS[ingest.detect_session_format(path)](path)[1] else "nothing in it"


def path_problem(env=os.environ) -> str:
    """Why stored paths can't be matched from this process, or "". The
    container is given AUTONOMY_HOST_DATA_ROOT; deploy/entrypoint.sh derives
    AUTONOMY_HOST_ROOT from it, which a ``docker exec`` does not get. Without
    it nearly every transcript would look as if it had no source."""
    if env.get("AUTONOMY_HOST_DATA_ROOT") and not (env.get("AUTONOMY_HOST_ROOT") and env.get("AUTONOMY_CONTAINER_ROOT")):
        return ("AUTONOMY_HOST_ROOT and AUTONOMY_CONTAINER_ROOT are not set, so stored paths can't be matched here. "
                "Set them as deploy/entrypoint.sh does; this file's docstring has the command.")
    return ""


def backfill_file(db: GraphDB, path: Path, *, apply: bool, persona_id: str | None = None, by_id: bool = False, log=None) -> dict:
    """One transcript: ``{outcome, by, added, unplaced}``. ``outcome`` is
    read | id only | nothing in it | agent action | no source | ambiguous |
    nothing stored | not its transcript; only "read" says anything about what
    is missing. *log* gets every added row, on disk before it is committed."""
    source, how = find_source(db, path)
    got = {"outcome": how, "by": "", "added": 0, "unplaced": 0}
    if source is None:
        return {**got, "outcome": _without_source(db, path)} if how == "no source" else got
    if how == "id" and not by_id:
        return {**got, "outcome": "id only"}
    meta, turns = PARSERS[ingest.detect_session_format(path)](path)
    add_old_ids(turns)
    stored = {r[0] for r in db.conn.execute(
        "SELECT message_id FROM thoughts WHERE source_id = ? UNION SELECT message_id FROM derivations WHERE source_id = ?",
        (source["id"], source["id"]))}
    if not stored:
        return {**got, "outcome": "nothing stored"}
    if turns and not stored & {i for t in turns for i in (t.get("message_id"), t.get("old_id")) if i}:
        return {**got, "outcome": "not its transcript"}      # not one message in common
    add, unplaced = missing_short_turns(db, source["id"], turns)
    if add and apply:
        try:
            thoughts, derivations = ingest._write_new_turns(db, source["id"], add, model=meta.get("model"),
                                                            persona_id=persona_id, session_id=path.stem)
            if log is not None:
                for table, rows in (("thoughts", thoughts), ("derivations", derivations)):
                    for r in rows:
                        log.write(json.dumps({"table": table, "id": r.id, "source": source["id"], "message_id": r.message_id,
                                              "turn": r.turn_number}) + "\n")
                log.flush()
                os.fsync(log.fileno())
            db.commit()
        except Exception:
            db.conn.rollback()
            raise
    return {"outcome": "read", "by": how, "added": len(add), "unplaced": unplaced}


def undo_rows(db: GraphDB, rows: list[dict], *, apply: bool) -> Counter:
    """Remove exactly the logged *rows*: ``{removed, gone already, kept}``. A
    row is kept when it isn't what was added, or when something refers to it
    that isn't removed too: a short answer added with its message is no reason
    to keep the message, but one that is kept keeps it. Counting decides the
    same way as removing."""
    n: Counter = Counter()
    here: dict[str, dict] = {}
    why: dict[str, str] = {}
    for r in rows:
        if r["table"] not in ("thoughts", "derivations"):
            raise ValueError(f"not a table a run writes to: {r['table']!r}")
        found = db.conn.execute(f"SELECT source_id, message_id FROM {r['table']} WHERE id = ?", (r["id"],)).fetchone()
        if found is None:
            n["gone already"] += 1
            continue
        here[r["id"]] = r
        if (found[0], found[1]) != (r["source"], r["message_id"]):
            why[r["id"]] = "it is not what was added"
    refers = {i: {e[0] for e in db.conn.execute(        # an answer's own link to its message is part of the answer
        "SELECT source_id FROM edges WHERE target_id = ? UNION SELECT id FROM derivations WHERE thought_id = ? "
        "UNION SELECT target_id FROM edges WHERE source_id = ? AND NOT (source_type = 'derivation' AND relation = 'responds_to')", (i, i, i))}
        for i in here}
    while True:
        more = [i for i in here if i not in why and any(x not in here or x in why for x in refers[i])]
        if not more:
            break
        why.update(dict.fromkeys(more, "something else refers to it"))
    for i, reason in why.items():
        print(f"kept {here[i]['table']} {i}: {reason}", file=sys.stderr)
    n["kept"], n["removed"] = len(why), len(here) - len(why)
    if apply:
        for table in ("derivations", "thoughts"):       # answers before what they answer
            for i in (i for i, r in here.items() if r["table"] == table and i not in why):
                db.conn.execute("DELETE FROM edges WHERE source_id = ? AND source_type = 'derivation' AND relation = 'responds_to'", (i,))
                db.conn.execute(f"DELETE FROM {table} WHERE id = ?", (i,))
    return n


def undo(path: Path, *, apply: bool) -> int:
    lines = [json.loads(x) for x in path.read_text().splitlines() if x.strip()]
    org, rows = lines[0]["org"], lines[1:]          # the first line says what the log is of
    db = GraphDB(resolve_caller_db_path(org))
    try:
        n = undo_rows(db, rows, apply=apply)
        db.commit()
    except Exception:
        db.conn.rollback()
        raise
    finally:
        db.close()
    print(f"{org}: {len(rows)} rows in the log: " + ", ".join(f"{n[k]} {k if apply or k != 'removed' else 'to remove'}" for k in ("removed", "gone already", "kept")))
    return 0


#: Every transcript ends as exactly one of these, so they add up to the total.
OUTCOMES = ("read", "id only", "nothing in it", "agent action", "no source", "ambiguous", "nothing stored", "not its transcript", "failed", "not reached")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--apply", action="store_true", help="write; without it, only count")
    ap.add_argument("--org", help="only this organization")
    ap.add_argument("--limit", type=int, help="stop after this many sources with something to add")
    ap.add_argument("--pause", type=float, default=0.2, help="seconds to wait after each source written")
    ap.add_argument("--by-id", action="store_true", help="also use a source found only by the session's id")
    ap.add_argument("--log-dir", type=Path, default=ingest.DATA_ROOT / "graph-backfill", help="where --apply writes what it added")
    ap.add_argument("--undo", type=Path, metavar="LOG", help="remove what the run with this log added; with --apply, else only count")
    args = ap.parse_args(argv)
    if args.undo:
        return undo(args.undo, apply=args.apply)
    problem = path_problem()
    if problem:
        print(problem, file=sys.stderr)
        return 2
    persona = ingest._ingest_persona()
    by_org: dict[str, list[Path]] = {}
    no_org = 0
    for path in ingest._scan_session_files():
        org = ingest.session_target_org(path)
        if not org:
            no_org += 1
        elif not args.org or org == args.org:
            by_org.setdefault(org, []).append(path)
    failed, done = 0, 0
    for org, paths in sorted(by_org.items()):
        total: Counter = Counter(files=len(paths))
        db = GraphDB(resolve_caller_db_path(org))
        log = None
        if args.apply:
            args.log_dir.mkdir(parents=True, exist_ok=True)
            log = open(args.log_dir / f"short-turns-{org}-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime())}.jsonl", "x", encoding="utf-8")
            log.write(json.dumps({"org": org, "started": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}) + "\n")
        try:
            for path in paths:
                if args.limit and done >= args.limit:
                    total["not reached"] += 1
                    continue
                try:
                    got = backfill_file(db, path, apply=args.apply, persona_id=persona, by_id=args.by_id, log=log)
                except Exception as exc:  # noqa: BLE001 - one bad transcript must not stop the rest
                    total["failed"] += 1
                    print(f"{org}: {path.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
                    continue
                total[got["outcome"]] += 1
                total["by id"] += got["by"] == "id"
                total["messages"] += got["added"]
                total["not placed"] += got["unplaced"]
                if got["added"]:
                    done += 1
                    total["sources"] += 1
                    if args.apply:
                        time.sleep(args.pause)
        finally:
            db.close()
            if log is not None:
                log.close()
                print(f"{org}: what was added is in {log.name}; to undo: --undo {log.name} --apply")
        failed += total["failed"]
        print(f"{org}: {total['files']} transcripts = "
              + " + ".join(f"{total[o]} {o}" for o in OUTCOMES if total[o] or o == "read")
              + (f" ({total['by id']} found by session id)" if total["by id"] else ""))
        print(f"    in the {total['read']} read: {total['messages']} short messages "
              f"{'added to' if args.apply else 'missing from'} {total['sources']} sources, {total['not placed']} not placed")
        if sum(total[o] for o in OUTCOMES) != total["files"]:
            print(f"    THE COUNTS DO NOT ADD UP for {org}: don't trust them", file=sys.stderr)
            failed += 1
    if no_org:
        print(f"{no_org} transcripts have no organization and were not looked at")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
