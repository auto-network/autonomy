"""``autonomy.backup.state#1``: how one of the person's computers is doing with
its backup, one row per computer (auto-gm2cg).

Home: the person's own store, not the machine's as ``backup.run`` is. The front
page says that a computer's backup fails whichever computer serves the page,
also while that one is off. So it holds a state and times and nothing else: no
path, no bucket, no error text. Each computer writes only its own row.
"""
from __future__ import annotations

from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    written_by,
)

SET_ID = "autonomy.backup.state"
SCHEMA_REVISION = 1
#: ok; failed: the last runs made no copy; offsite-failed and
#: offsite-incomplete: the copy here is good, the one elsewhere isn't;
#: drill-failed: the last trial of a restore failed, nothing worse stands.
STATES = ("ok", "failed", "offsite-failed", "offsite-incomplete", "drill-failed")
#: Why a run made no copy, for a sentence in plain words.
WHY = ("", "no-place", "full", "own-disk-full", "not-writable", "stopped", "error")

SYNOPSIS = {
    "summary": "How the backup of each of the person's computers is doing: its state, since when, the last good copy",
    "nouns": ["backup", "backup state", "last backup", "restore", "machine"],
    "related_set_ids": ["backup.config#1", "backup.run#1", "backup.drill#1"],
}


@publication_band(max="raw")
@home("personal")
@keyed_per_entity(key_strategy="machine_id")
@written_by("dashboard")
class BackupStateV1(SettingSchema):
    """One computer's backup, as it last reported itself."""

    set_id = SET_ID
    schema_revision = SCHEMA_REVISION

    state: str = field(required=True, enum=list(STATES), description="The worst that stands: " + ", ".join(STATES))
    since: float = field(required=True, description="When this state began, epoch seconds.")
    good_at: float = field(required=True, description="When the last good copy was finished; 0 when there is none yet.")
    interval_s: int = field(required=True, description="How often a copy is due. None for three times as long is said too.")
    reported_at: float = field(required=True, description="When the computer wrote this row.")
    why: str = field(default="", enum=list(WHY), description="For failed: which plain reason, or empty.")
    unread: int = field(default=0, description="For offsite-incomplete: how many files the copy elsewhere went without.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if isinstance(payload, dict) and (isinstance(payload.get("interval_s"), bool) or payload.get("interval_s", 1) < 1):
            raise SchemaValidationError(f"{cls.__name__}: interval_s must be at least 1")
        unread = payload.get("unread", 0) if isinstance(payload, dict) else 0
        if isinstance(unread, bool) or not isinstance(unread, int) or unread < 0:
            raise SchemaValidationError(f"{cls.__name__}: unread is a number of files")
