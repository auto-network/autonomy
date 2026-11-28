"""The operator's software-update preference (graph://89d3c8df-544 §6).

Two choices, set once at onboarding and changeable later (operator decision
2026-09-27):

- ``auto_check`` — "Automatically check for and notify me of updates": the
  dashboard fetches origin every ``interval_minutes`` and the profile menu
  shows the update when one exists. Off: nothing reaches GitHub until the
  operator clicks "Check for updates".
- ``auto_install`` — "Automatically install updates when available", offered
  only while ``auto_check`` is on: an available fast-forward is applied on the
  next check (pull latest code; the dashboard hot-reloads and sessions keep
  running). It never applies where ``software_update.perform_update`` refuses
  (a dirty tree, or an author machine ahead of origin).

One personal row, key ``__default__``. With no row the defaults below apply.

The branch a dashboard follows, its channel (graph://2018893a-478 §3.2), is a
fact about one machine, so it is its own set, ``software_update.branch``: one
personal row per machine, keyed by its fleet ``machine_id`` and settable from
any machine of the fleet. A machine with no row follows ``master``.
"""

from __future__ import annotations

import logging
import re
from typing import Any

from tools.graph.schemas.registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
    singleton,
)

logger = logging.getLogger(__name__)

SOFTWARE_UPDATE_PREFERENCE_SET_ID = "software_update.preference"
SCHEMA_REVISION = 1
PREFERENCE_KEY = "__default__"
PREFERENCE_ORG = "personal"

DEFAULTS: dict[str, Any] = {"auto_check": True, "auto_install": False, "interval_minutes": 360}
MIN_INTERVAL_MINUTES = 30


@home("personal")
@publication_band(max="raw")
@singleton(key=PREFERENCE_KEY)
class SoftwareUpdatePreferenceV1(SettingSchema):
    """Whether this operator's dashboards check for, and install, updates."""

    set_id = SOFTWARE_UPDATE_PREFERENCE_SET_ID
    schema_revision = SCHEMA_REVISION

    auto_check: bool = field(default=True, description="Check origin on a schedule and notify when an update exists.")
    auto_install: bool = field(default=False, description="Apply an available fast-forward on the next check (only while auto_check).")
    interval_minutes: int = field(default=360, description=f"Minutes between checks; at least {MIN_INTERVAL_MINUTES}.")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            raise SchemaValidationError(f"{cls.__name__}: payload must be a dict")
        for name in ("auto_check", "auto_install"):
            if name in payload and not isinstance(payload[name], bool):
                raise SchemaValidationError(f"{cls.__name__}: {name!r} must be a boolean")
        if "interval_minutes" in payload:
            value = payload["interval_minutes"]
            if isinstance(value, bool) or not isinstance(value, int) or value < MIN_INTERVAL_MINUTES:
                raise SchemaValidationError(
                    f"{cls.__name__}: 'interval_minutes' must be an integer >= {MIN_INTERVAL_MINUTES}"
                )


def resolve(payload: Any) -> dict[str, Any]:
    """The effective preference: stored fields over the defaults. Auto-install
    without auto-check is not a state the operator can choose, so it reads off."""
    out = dict(DEFAULTS)
    if isinstance(payload, dict):
        out.update({k: payload[k] for k in DEFAULTS if k in payload})
    if not out["auto_check"]:
        out["auto_install"] = False
    return out


def read_preference() -> dict[str, Any]:
    """The operator's preference, or the defaults when unset or unreadable."""
    try:
        from tools.graph.settings_ops import read_set_key

        row = read_set_key(
            SOFTWARE_UPDATE_PREFERENCE_SET_ID, PREFERENCE_KEY, org=PREFERENCE_ORG, peers=[],
        )
    except Exception:
        logger.debug("software_update: preference read failed; using defaults", exc_info=True)
        return resolve(None)
    # read_set_key returns the row as a dict (payload parsed, schema defaults
    # applied) — not an object. Reading an attribute off it silently yielded
    # the defaults, so a saved preference never took effect (S7 witness,
    # 2026-09-28: PUT interval 30, poller kept 360).
    payload = row.get("payload") if isinstance(row, dict) else getattr(row, "payload", None)
    return resolve(payload)


def write_preference(changes: dict[str, Any]) -> dict[str, Any]:
    """Merge *changes* into the stored preference and persist it."""
    from tools.graph.settings_ops import upsert_by_key

    unknown = set(changes) - set(DEFAULTS)
    if unknown:
        raise SchemaValidationError(f"unknown preference field(s): {sorted(unknown)}")
    merged = resolve({**read_preference(), **changes})
    SoftwareUpdatePreferenceV1.validate(merged)
    upsert_by_key(
        SOFTWARE_UPDATE_PREFERENCE_SET_ID, SCHEMA_REVISION, PREFERENCE_KEY, merged,
        org=PREFERENCE_ORG,
    )
    return merged


SOFTWARE_UPDATE_BRANCH_SET_ID = "software_update.branch"
BRANCH_SCHEMA_REVISION = 1
BRANCH_ORG = "personal"
DEFAULT_BRANCH = "master"
_MACHINE_ID_RE = re.compile(r"^[0-9a-f]{64}$")


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="machine_id")
class SoftwareUpdateBranchV1(SettingSchema):
    """The origin branch one machine's dashboard follows (its channel)."""

    set_id = SOFTWARE_UPDATE_BRANCH_SET_ID
    schema_revision = BRANCH_SCHEMA_REVISION

    branch: str = field(required=True, description="The origin branch this machine follows, e.g. dev.")

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if not _MACHINE_ID_RE.fullmatch(key or ""):
            raise SchemaValidationError(
                f"{cls.__name__}: key is the machine's 64-hex fleet machine_id, got {key!r}")

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            raise SchemaValidationError(f"{cls.__name__}: payload must be a dict")
        if not (isinstance(payload.get("branch"), str) and payload["branch"]):
            raise SchemaValidationError(f"{cls.__name__}: 'branch' must be a non-empty string")


def _this_machine_id() -> str | None:
    from tools.dashboard import service_publication

    return service_publication._read_local_machine_id()


def read_branch() -> str:
    """The branch this machine follows: its row's ``branch``, else master."""
    from tools.graph.settings_ops import read_set_key

    machine_id = _this_machine_id()
    if machine_id is None:
        return DEFAULT_BRANCH
    row = read_set_key(SOFTWARE_UPDATE_BRANCH_SET_ID, machine_id, org=BRANCH_ORG, peers=[])
    return row["payload"]["branch"] if row is not None else DEFAULT_BRANCH
