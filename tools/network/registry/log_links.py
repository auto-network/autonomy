"""Which share links does a log name, and which of them still open?

    journalctl --no-pager | admin links in-log

A share link's token opens the link, so a log that kept one is as good as the
link. This reads log text from standard input, finds the tokens in it (as a
``token=`` or ``stream=`` field, or in a link's path) and looks each up. It
answers with counts, and with the open ones by ``link_ref`` and organization
so their publishers can renew them. It never prints a token and writes nothing.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Iterable
import sqlite3

from .relay import link_ref

_TOKEN = r"([A-Za-z0-9_-]{16,128})"
_PLACES = re.compile(rf"(?:\btoken=|\bstream=|/l/|/v1/links/){_TOKEN}")


def tokens_in(lines: Iterable[str]) -> set[str]:
    return {token for line in lines for token in _PLACES.findall(line)}


def links_in_log(path: Path, lines: Iterable[str], *, now: int) -> dict:
    named, still_open = 0, []
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as conn:
        for token in tokens_in(lines):
            row = conn.execute(
                "SELECT l.org_uuid, l.target_type, l.target_uuid, l.expires_at,"
                " l.expires_at_ms, l.revoked_at, o.expires_at AS org_expires_at"
                " FROM links l LEFT JOIN orgs o ON o.org_uuid = l.org_uuid"
                " WHERE l.token = ?", (token,)).fetchone()
            if row is None:
                continue
            named += 1
            org, kind, target, expires, expires_ms, revoked, org_expires = row
            if (revoked is not None
                    or (expires_ms is not None and expires_ms < now * 1000)
                    or (expires_ms is None and expires is not None and expires < now)
                    or org_expires is None or org_expires < now):
                continue
            still_open.append({"link": link_ref(token), "org": org, "type": kind,
                               "target": target, "expires_at": expires})
    return {"links_named": named, "still_open": len(still_open),
            "open": sorted(still_open, key=lambda item: (item["org"], item["link"]))}
