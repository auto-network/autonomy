"""Whose is it? From a reported address to the organization behind it.

    admin whose
    Paste the address, then Enter: https://<page>.<name>.serve.auto.network/...

or a shared link. Reads only. It answers what is needed to act: the organization's id, whether it
is a page or a link and of what kind, since when it is here, whether it is
blocked or has a grant, and how many pages and links it has. A page may as well
be somebody's own dashboard; the relay can't tell. It never prints the link
back, and not what its owner called it: look at the page itself for that.
"""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from urllib.parse import urlsplit

from .relay import link_ref

_LINK = re.compile(r"/l/([A-Za-z0-9_-]{16,128})(?:/|$)")


def whose(path: Path, address: str, *, now: int) -> dict:
    parts = urlsplit(address if "//" in address else "//" + address)
    host = (parts.hostname or "").rstrip(".").lower()
    link = _LINK.search(parts.path)
    if not host:
        raise ValueError("that isn't an address")
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        if link is not None:
            row = db.execute(
                "SELECT org_uuid, target_type, created_at, expires_at, expires_at_ms, revoked_at"
                " FROM links WHERE token = ?", (link.group(1),)).fetchone()
            if row is None:
                raise ValueError("no such link is known here (it may have been deleted)")
            ends = (row["expires_at_ms"] // 1000 if row["expires_at_ms"] is not None
                    else row["expires_at"])
            found = {"it_is": "a shared link", "link": link_ref(link.group(1)),
                     "kind": row["target_type"], "made_at": row["created_at"],
                     "open": row["revoked_at"] is None and (ends is None or ends >= now)}
        else:
            row = db.execute("SELECT org_uuid, created_at FROM serve_hosts WHERE host = ?",
                             (host,)).fetchone()
            if row is None:
                raise ValueError("no page is registered here under that name")
            found = {"it_is": "a page, or its owner's own dashboard", "made_at": row["created_at"]}
        org = row["org_uuid"]
        count = lambda sql: db.execute(sql, (org,)).fetchone()[0]
        bound = db.execute("SELECT created_at, renewed_at FROM orgs WHERE org_uuid = ?",
                           (org,)).fetchone()
        return {"organization": org, **found,
                "registered_at": bound["created_at"] if bound else None,
                "last_renewed_at": bound["renewed_at"] if bound else None,
                "blocked": bool(count("SELECT COUNT(*) FROM org_blocks WHERE org_uuid = ?")),
                "has_grant": bool(count("SELECT COUNT(*) FROM relay_grants WHERE org_uuid = ?")),
                "its_pages": count("SELECT COUNT(*) FROM serve_hosts WHERE org_uuid = ?"),
                "its_links": count("SELECT COUNT(*) FROM links WHERE org_uuid = ?")}
