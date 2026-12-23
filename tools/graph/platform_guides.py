"""Autonomy's guides: whether this person's computers fetch them (auto-7w46n).

Autonomy's published notes come live over its standing follow link, from the
relay at auto.network, which sees the computer's address and when it asks. So
they are fetched only after the person said yes, where they choose how to
reach their dashboard, or later on the Synchronization page. No registration
is needed for it.

The answer is the ``autonomy.org.follow#1`` row of the link committed with
this software (the ``follow:`` block of the bootstrap allowlist, design of
record graph://5f2f5a49-00d §10.5): no row is "not asked", ``enabled`` is the
answer. The row is personal-homed, so one answer holds on all of the person's
computers; first run writes none, or a computer added later would answer for
the others.
"""
from __future__ import annotations

from pathlib import Path

from tools.graph.schemas.org_follow import (
    ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID, normalize_link_pub,
)

#: Whole values that stand for a link not published yet (§10.1). Matched
#: whole, so a real link token that contains one is not taken for it.
_PLACEHOLDERS = frozenset(
    {"placeholder", "changeme", "change-me", "todo", "tbd", "xxx", "none", "null"})


class GuidesUnavailable(ValueError):
    """This computer cannot follow Autonomy; the text says why."""


def _is_placeholder(value) -> bool:
    if not isinstance(value, str) or not value.strip():
        return True
    low = value.strip().lower()
    return "<" in low or ">" in low or "placeholder" in low or low in _PLACEHOLDERS


def _committed(path: Path | None = None) -> tuple[str, dict]:
    """``(slug, follow fields)`` of the link committed with this software."""
    from tools.graph import org_ops
    from tools.graph.curation import allowlist

    path = path or allowlist.DEFAULT_AUTONOMY_PATH
    try:
        allow = allowlist.load(path)
    except Exception as exc:
        raise GuidesUnavailable(f"the committed follow link is unreadable: {exc}") from exc
    block = allow.follow or {}
    if any(_is_placeholder(block.get(k)) for k in ("org_uuid", "rendezvous", "link_pub")):
        raise GuidesUnavailable("Autonomy's follow link is not published yet")
    if any(o.id == block["org_uuid"] and o.type != "followed" for o in org_ops.list_orgs()):
        raise GuidesUnavailable("this computer holds the organization the guides come from")
    try:
        fields = {"org_uuid": block["org_uuid"], "rendezvous": block["rendezvous"],
                  "link_pub": normalize_link_pub(block["link_pub"])}
    except ValueError as exc:
        raise GuidesUnavailable(f"the committed link_pub is not a channel key: {exc}") from exc
    if not _is_placeholder(block.get("registry_url")):
        fields["registry_url"] = block["registry_url"]
    return allow.org, fields


def _row(slug: str) -> dict | None:
    from tools.graph import settings_ops

    row = settings_ops.read_set_key(ORG_FOLLOW_SET_ID, slug, org=None, peers=[])
    payload = row.get("payload") if row else None
    return dict(payload) if isinstance(payload, dict) else None


def state() -> dict:
    """``{"on", "answered", "available"}``."""
    try:
        slug, _fields = _committed()
    except GuidesUnavailable:
        return {"on": False, "answered": False, "available": False}
    row = _row(slug)
    return {"on": bool(row and row.get("enabled")), "answered": row is not None, "available": True}


def presence() -> str:
    """"here" when a copy of the notes, or the organization itself, is on this
    computer; else "coming" after a yes, and "off" without one."""
    from tools.graph.db import _org_db_path

    try:
        slug, _fields = _committed()
    except GuidesUnavailable:
        return "here"
    if _org_db_path(slug).exists():
        return "here"
    return "coming" if state()["on"] else "off"


def switch(on: bool) -> dict:
    """Store the person's answer. What has been fetched stays."""
    from tools.graph import settings_ops
    from tools.graph.org_ops import _now_iso

    slug, fields = _committed()
    row = _row(slug)
    if row is None:
        row = {**fields, "added_at": _now_iso()}
    elif on:
        row.update(fields)   # the link may have been published anew
    settings_ops.write_by_key(ORG_FOLLOW_SET_ID, ORG_FOLLOW_REVISION, slug,
                              {**row, "enabled": bool(on)}, org=None)
    return state()


__all__ = ["GuidesUnavailable", "presence", "state", "switch"]
