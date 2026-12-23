"""Photos and files the operator adds to what they write on the front page.

The page uploads each one to the session it is for, over the session viewer's
own route (``POST /api/session/{name@machine}/upload``), so the file lies in that
session's run directory on its own machine. What is kept with the words says
which session has it (name@machine), so its picture opens from every machine.
"""
from __future__ import annotations

from pathlib import PurePosixPath
from urllib.parse import quote

MOST = 10


def clean(raw) -> list[dict]:
    """What the page sent, as it is kept: ``[{name, path, rel_path, mime, session}]``.
    Raises ValueError for anything that isn't an upload's answer."""
    if raw in (None, []):
        return []
    if not isinstance(raw, list) or len(raw) > MOST:
        raise ValueError(f"at most {MOST} files")
    out = []
    for f in raw:
        row = {k: str(f.get(k) or "") if isinstance(f, dict) else "" for k in ("name", "path", "rel_path", "mime", "session")}
        rel = PurePosixPath(row["rel_path"])
        if not (row["path"] and row["rel_path"] and row["session"]) or rel.is_absolute() or ".." in rel.parts \
                or any(len(v) > 400 or not v.isprintable() for v in row.values()):
            raise ValueError("not an uploaded file")
        row["name"] = row["name"] or rel.name
        out.append(row)
    return out


def url(f: dict) -> str:
    return f"/api/session/{quote(f['session'], safe='@')}/output/{quote(f['rel_path'])}"


def words(files: list[dict]) -> str:
    """What stands for an answer that has no words of its own."""
    what = "photo" if all(f["mime"].startswith("image/") for f in files) else "file"
    return f"A {what}" if len(files) == 1 else f"{len(files)} {what}s"


def for_page(files: list[dict] | None, again: bool = False) -> list[dict]:
    """*again*: with what it takes to send each once more (``up``), for an answer they may edit."""
    return [{"name": f["name"], "href": url(f), "image": f["mime"].startswith("image/"),
             **({"up": {k: f[k] for k in ("path", "rel_path", "mime", "session")}} if again else {})} for f in files or []]


def places(files: list[dict] | None) -> list[tuple[str, str]]:
    """Which files these are, whatever they are called."""
    return [(f["session"], f["rel_path"]) for f in files or []]


def lines(files: list[dict] | None) -> str:
    """What the session reads: each path on a line of its own, as the session
    viewer sends them, so that the viewer shows them as pictures too."""
    if not files:
        return ""
    return ("\n\nThe operator added " + ("this file" if len(files) == 1 else f"these {len(files)} files") + ":\n"
            + "\n".join(f["path"] for f in files)
            + "\n(If one isn't there: " + " ; ".join(f'curl -sk "$GRAPH_API{url(f)}"' for f in files) + ")\n")
