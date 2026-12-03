"""The person's auto.network registration choice (auto-m2op1).

Registering is offered, explained, in one place (registry-offer.js) and the
answer is remembered here: ``autonomy.network.registration-choice`` in the
personal store. Every sign-in reads :func:`state` through its preparation
(signon_preparation.collect), so prepareSignon prepares the personal
registration only for a person who opted in, and the personal relay work
(fleet reachability discovery, the relay fallback) follows the same answer.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone

from tools.graph.schemas.network_registration_choice import (
    CHOICES, DECLINED, OPTED_IN, REGISTRATION_CHOICE_KEY,
    REGISTRATION_CHOICE_REVISION, REGISTRATION_CHOICE_SET_ID,
)

logger = logging.getLogger(__name__)


def _now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"


def recorded() -> dict | None:
    """The recorded choice row, or None when the person has not chosen."""
    from tools.graph import settings_ops

    row = settings_ops.read_set_key(REGISTRATION_CHOICE_SET_ID, REGISTRATION_CHOICE_KEY,
                                    org=None, peers=[])
    payload = row.get("payload") if row else None
    if not isinstance(payload, dict) or payload.get("choice") not in CHOICES:
        return None
    return dict(payload)


def _personal_binding() -> bool:
    from tools.dashboard.link_approvals import _load_binding

    binding, _err = _load_binding(None)
    return binding is not None


def state() -> dict:
    """``{"registry", "choice", "bound"}``: whether sign-in does the personal
    registry work. An explicit choice decides; with none, an existing personal
    binding counts as opted in (registered before the choice was recorded),
    and no binding as not registered."""
    try:
        row = recorded()
    except Exception:
        logger.exception("registration choice unreadable")
        row = None
    try:
        bound = _personal_binding()
    except Exception:
        bound = False
    choice = row["choice"] if row else None
    registry = choice == OPTED_IN if choice else bound
    return {"registry": registry, "choice": choice, "bound": bound,
            "decided_at": row.get("decided_at") if row else None}


def registry_enabled() -> bool:
    """True when the person's personal registry work may run."""
    return state()["registry"]


def record(choice: str, reason: str | None = None) -> dict:
    """Write the person's choice, stamped now. Raises ValueError for a choice
    or reason the schema refuses."""
    from tools.graph import settings_ops

    if choice not in CHOICES:
        raise ValueError(f"choice must be one of {', '.join(CHOICES)}")
    payload = {"choice": choice, "decided_at": _now()}
    if reason is not None:
        payload["reason"] = reason
    settings_ops.write_by_key(REGISTRATION_CHOICE_SET_ID, REGISTRATION_CHOICE_REVISION,
                              REGISTRATION_CHOICE_KEY, payload, org=None)
    return payload


__all__ = ["DECLINED", "OPTED_IN", "recorded", "record", "registry_enabled", "state"]
