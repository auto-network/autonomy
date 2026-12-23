"""Autonomy's guides, as they come with the software (auto-7w46n).

``guides/`` beside this file holds one text per guide: the published notes an
agent on somebody else's computer is sent to. Every start puts them into the
read-only store of Autonomy's published notes, so ``graph read``, search and
the label for text from others work as they do for an organization that is
followed. Nothing is fetched for them, and an update of the software brings
the newer texts.

Whoever follows Autonomy (``autonomy.org.follow#1``, design of record
graph://5f2f5a49-00d) reads the live notes; then the folder is left alone.

The folder is written from the notes at a release::

    python3 -m tools.graph.platform_guides write

``guides/read.txt`` names the notes and the digest of each text that was read
before it went public. A note edited since stops the command.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from dataclasses import dataclass
from pathlib import Path

FOLDER = Path(__file__).resolve().parent / "guides"
READ = "read.txt"
_PUBLIC = ("published", "canonical")
#: What says that a row came from the folder.
_MARK = "packaged"

logger = logging.getLogger(__name__)


class GuidesError(ValueError):
    """The folder and the texts that were read do not agree; the text says where."""


@dataclass(frozen=True)
class Guide:
    id: str
    version: int
    created: str
    tags: tuple[str, ...]
    text: str

    @property
    def title(self) -> str:
        return self.text.splitlines()[0].lstrip("#").strip()

    @property
    def digest(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()

    def dump(self) -> str:
        return (f"---\nid: {self.id}\nversion: {self.version}\ncreated: {self.created}\n"
                f"tags: {', '.join(self.tags)}\n---\n{self.text}\n")


def parse(raw: str) -> Guide:
    head, _, text = raw.removeprefix("---\n").partition("\n---\n")
    fields = dict(line.split(": ", 1) for line in head.splitlines())
    return Guide(id=fields["id"], version=int(fields["version"]), created=fields["created"],
                 tags=tuple(t for t in fields["tags"].split(", ") if t), text=text.removesuffix("\n"))


def load(folder: Path | None = None) -> list[Guide]:
    return [parse(p.read_text("utf-8")) for p in sorted((folder or FOLDER).glob("*.md"))]


def read_digests(folder: Path | None = None) -> dict[str, str]:
    """``{note id: digest}`` of the texts that were read, in the order of the list."""
    lines = ((folder or FOLDER) / READ).read_text("utf-8").splitlines()
    return {note: digest for digest, note in
            (line.split() for line in lines if line.strip() and not line.startswith("#"))}


def _autonomy() -> tuple[str, str]:
    """``(slug, organization id)`` of Autonomy, as committed with the software."""
    from tools.graph.curation import allowlist

    allow = allowlist.load(allowlist.DEFAULT_AUTONOMY_PATH)
    return allow.org, str((allow.follow or {})["org_uuid"])


def install(guides: list[Guide] | None = None) -> str:
    """Put the guides where they are read, and take out those the software no
    longer has. Returns what was done, in a few words."""
    from tools.graph import settings_ops
    from tools.graph.db import GraphDB, _org_db_path, _org_type_of
    from tools.graph.schemas.org_follow import ORG_FOLLOW_SET_ID

    slug, org_id = _autonomy()
    guides = load() if guides is None else guides
    row = settings_ops.read_set_key(ORG_FOLLOW_SET_ID, slug, org=None, peers=[])
    if row and (row.get("payload") or {}).get("enabled"):
        return "followed: the live notes are read"
    path = _org_db_path(slug)
    if not path.exists():
        db = GraphDB.create_org_db(slug, type_="followed", org_id=org_id)
    elif _org_type_of(slug) is None:
        db = GraphDB.adopt_org_db(slug, type_="followed", org_id=org_id, path=path)
    else:
        db = GraphDB(path)
        held = db.conn.execute("SELECT id, type FROM orgs LIMIT 1").fetchone()
        if tuple(held) != (org_id, "followed"):
            db.close()
            return f"this computer has an organization of its own named {slug!r}"
    try:
        return _store(db.conn, guides)
    finally:
        db.close()


def _store(conn, guides: list[Guide]) -> str:
    metadata = {g.id: json.dumps({"tags": list(g.tags), _MARK: g.digest}) for g in guides}
    there = {r[0]: r[1] for r in conn.execute(
        f"SELECT id, metadata FROM sources WHERE json_extract(metadata, '$.{_MARK}') IS NOT NULL")}
    if there == metadata:
        return "unchanged"
    with conn:
        for note in {*there, *metadata}:
            for table in ("thoughts", "derivations", "attachments"):
                conn.execute(f"DELETE FROM {table} WHERE source_id = ?", (note,))
            conn.execute("DELETE FROM sources WHERE id = ?", (note,))
        for g in guides:
            conn.execute(
                "INSERT INTO sources(id, type, platform, title, file_path, metadata, created_at,"
                " ingested_at, last_activity_at, publication_state) VALUES (?,'note','local',?,?,?,?,?,?,'published')",
                (g.id, g.title, f"note:{g.id}", metadata[g.id], g.created, g.created, g.created))
            conn.execute(
                "INSERT INTO thoughts(id, source_id, content, role, turn_number, tags, metadata, created_at)"
                " VALUES (?,?,?,'user',1,?,?,?)",
                (f"{g.id}:{_MARK}", g.id, g.text, json.dumps(list(g.tags)), json.dumps({_MARK: True}), g.created))
    return f"{len(guides)} guides"


def install_quietly() -> str:
    """:func:`install` for a start: a fault leaves the guides as they are and
    never stops the dashboard."""
    try:
        said = install()
    except Exception as exc:
        logger.warning("guides: not put in place", exc_info=True)
        return f"not put in place: {exc}"
    logger.info("guides: %s", said)
    return said


def write(folder: Path | None = None, *, fetch=None) -> list[Guide]:
    """The folder anew, from the notes named in ``read.txt``. All or nothing."""
    folder, fetch = folder or FOLDER, fetch or _fetch
    guides = []
    for note, digest in read_digests(folder).items():
        state, guide = fetch(note)
        if state not in _PUBLIC:
            raise GuidesError(f"{note} is not published ({state})")
        if guide.digest != digest:
            raise GuidesError(f"{note} was edited after it was read: its text is {guide.digest}")
        guides.append(guide)
    for old in folder.glob("*.md"):
        old.unlink()
    for g in guides:
        (folder / f"{g.id[:12]}.md").write_text(g.dump(), "utf-8")
    return guides


def _fetch(note: str) -> tuple[str, Guide]:
    from tools.graph.client import get_client

    slug, _org_id = _autonomy()
    full = get_client().read_source_full(note, org=slug)
    source, meta = full["source"], full["source"]["metadata"]
    meta = json.loads(meta) if isinstance(meta, str) else meta or {}
    return source["publication_state"], Guide(
        id=source["id"], version=max(1, int(full.get("version_count") or 1)), created=source["created_at"],
        tags=tuple(meta.get("tags") or ()), text=full["entries"][0]["content"])


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python3 -m tools.graph.platform_guides")
    parser.add_argument("do", choices=("write", "digests"),
                        help="write: the folder from the notes; digests: of the texts in the folder")
    if parser.parse_args(argv).do == "digests":
        for g in load():
            print(g.digest, g.id[:12])
        return 0
    try:
        for g in write():
            print(g.id[:12], g.title)
    except GuidesError as exc:
        print(exc, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
