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
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from pathlib import Path

from tools.graph import ingest
from tools.graph.db import GraphDB, resolve_caller_db_path

PARSERS = {"claude": ingest.parse_claude_code_session, "codex": ingest.parse_codex_session,
           "grok": ingest.parse_grok_session}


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
            number = stored.get(mid) if mid else None
        elif mid and mid not in stored and mid not in seen:
            seen.add(mid)
            if number is None:
                unplaced += 1
            else:
                add.append({**turn, "turn_number": number})
    return add, unplaced


def backfill_file(db: GraphDB, path: Path, *, apply: bool, persona_id: str | None = None) -> tuple[int, int]:
    """(short messages added, or that would be; not placed) for one transcript."""
    source = db.get_source_by_path(ingest._normalize_session_path(path))
    if source is None:
        return 0, 0
    meta, turns = PARSERS[ingest.detect_session_format(path)](path)
    add, unplaced = missing_short_turns(db, source["id"], turns)
    if add and apply:
        try:
            ingest._write_new_turns(db, source["id"], add, model=meta.get("model"),
                                    persona_id=persona_id, session_id=path.stem)
            db.commit()
        except Exception:
            db.conn.rollback()
            raise
    return len(add), unplaced


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n", 1)[0])
    ap.add_argument("--apply", action="store_true", help="write; without it, only count")
    ap.add_argument("--org", help="only this organization")
    ap.add_argument("--limit", type=int, help="stop after this many sources with something to add")
    ap.add_argument("--pause", type=float, default=0.2, help="seconds to wait after each source written")
    args = ap.parse_args(argv)
    persona = ingest._ingest_persona()
    by_org: dict[str, list[Path]] = {}
    for path in ingest._scan_session_files():
        org = ingest.session_target_org(path)
        if org and (not args.org or org == args.org):
            by_org.setdefault(org, []).append(path)
    failed, done = 0, 0
    for org, paths in sorted(by_org.items()):
        total: Counter = Counter(files=len(paths))
        db = GraphDB(resolve_caller_db_path(org))
        try:
            for path in paths:
                if args.limit and done >= args.limit:
                    break
                try:
                    added, unplaced = backfill_file(db, path, apply=args.apply, persona_id=persona)
                except Exception as exc:  # noqa: BLE001 - one bad transcript must not stop the rest
                    total["failed"] += 1
                    print(f"{org}: {path.name}: {type(exc).__name__}: {exc}", file=sys.stderr)
                    continue
                total["messages"] += added
                total["not placed"] += unplaced
                if added:
                    done += 1
                    total["sources"] += 1
                    if args.apply:
                        time.sleep(args.pause)
        finally:
            db.close()
        failed += total["failed"]
        print(f"{org}: {total['files']} transcripts, {total['messages']} short messages "
              f"{'added to' if args.apply else 'missing from'} {total['sources']} sources, "
              f"{total['not placed']} not placed, {total['failed']} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
