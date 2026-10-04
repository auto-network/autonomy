"""How the operator reaches each dashboard from elsewhere (graph://c9d72ea4-feb §10).

One row per MACHINE, keyed by its fleet ``machine_id``: which reach mode
onboarding chose on that machine (the Autonomy Network relay, Tailscale, or
local only) and the origin every link to that machine's dashboard should use
(auto-w622e). The set is ``personal``-homed, so every machine of the fleet
can discover every other machine's origin.

This was ``@singleton(key="default")``, and that cardinality was the defect:
the origin is a fact about ONE machine, but the row replicated fleet-wide, so
each machine's write overwrote the others' and every machine linked to
whichever origin was written last. A row still at ``default`` is a legacy row
(or a machine not yet enrolled in a fleet); a machine adopts it only when its
origin is one this machine's own certificate serves
(tools/dashboard/remote_access.current). For the relay mode the row also names the reservation the
dashboard is published under. The gate section (the passkey helper's
enrollment state) is added by the helper's own bead; nothing here is a secret.
"""

from __future__ import annotations

import re
from typing import Any

from .namespace_reservation import _is_rfc3339_millis, validate_reservation_key
from .registry import (
    SchemaValidationError,
    SettingSchema,
    field,
    home,
    keyed_per_entity,
    publication_band,
)

REMOTE_ACCESS_SET_ID = "autonomy.dashboard.remote-access"
REMOTE_ACCESS_REVISION = 1
#: The key before a machine has a fleet id, and the legacy singleton key.
REMOTE_ACCESS_KEY = "default"

REACH_MODES = ("autonomy", "tailscale", "local")

SYNOPSIS = {
    "summary": "How the operator reaches this dashboard (relay, Tailscale or local) and the origin every link to it uses.",
    "nouns": ["remote access", "dashboard origin", "reach mode", "relay URL", "Tailnet"],
    "related_set_ids": ["autonomy.network.service-target#2", "autonomy.dashboard.passkey-gate#1"],
}

# scheme://host[:port], the host a DNS name, an IPv4 literal or a bracketed IPv6 literal.
_ORIGIN_RE = re.compile(r"^https?://(?:\[[0-9A-Fa-f:.]+\]|[A-Za-z0-9.\-]+)(?::\d{1,5})?$")
_APP_LABEL_RE = re.compile(r"^(?![a-z0-9]{2}--)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$")
_MACHINE_ID_RE = re.compile(r"^[0-9a-f]{64}$")


@home("personal")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="machine_id")
class DashboardRemoteAccessV1(SettingSchema):
    """The reach mode onboarding recorded and the origin links must use."""

    set_id = REMOTE_ACCESS_SET_ID
    schema_revision = REMOTE_ACCESS_REVISION

    @classmethod
    def validate_member_key(cls, key: str) -> None:
        if key != REMOTE_ACCESS_KEY and not _MACHINE_ID_RE.fullmatch(key or ""):
            raise SchemaValidationError(
                f"{cls.__name__}: key is the machine's 64-hex fleet machine_id "
                f"(or {REMOTE_ACCESS_KEY!r} before it has one), got {key!r}")

    mode: str = field(required=True, description="autonomy (relay), tailscale, or local.")
    origin: str = field(
        required=True,
        description="The dashboard's origin for every link: the relay origin, the Tailnet "
                    "origin, or the local address onboarding ran on.",
    )
    publisher: str = field(required=False, description="Relay mode: the scope (personal or an organization slug) the reservation lives in.")
    reservation_id: str = field(required=False, description="Relay mode: the Service reservation the dashboard is published under.")
    app_label: str = field(required=False, description="Relay mode: the app label of that reservation.")
    local_origin: str = field(
        required=False,
        description="Relay mode: the local or Tailnet origin the operator published from; links use it "
                    "until the relay route is advertised with its gate up.",
    )
    origin_verified: bool = field(
        required=False,
        description="Tailscale mode: whether the recorded origin is a name in the served certificate's "
                    "subjectAltName; false means the operator typed a name this node could not confirm.",
    )
    published_at: str = field(required=True, description="When this mode was recorded (UTC RFC 3339, milliseconds).")
    paused_relay: dict = field(
        required=False,
        description="Local or Tailscale mode: the relay publication an earlier choice made, paused when "
                    "the operator switched away ({publisher, reservation_id, origin}); resumes on the next relay choice.",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        if not isinstance(payload, dict):
            return
        mode = payload.get("mode")
        if mode not in REACH_MODES:
            raise SchemaValidationError(f"{cls.__name__}: mode must be one of {', '.join(REACH_MODES)}")
        origin = payload.get("origin")
        if not isinstance(origin, str) or not _ORIGIN_RE.fullmatch(origin):
            raise SchemaValidationError(f"{cls.__name__}: origin must be an http(s) origin with no path")
        if mode == "autonomy":
            if not origin.startswith("https://"):
                raise SchemaValidationError(f"{cls.__name__}: a relay origin is https")
            validate_reservation_key(payload.get("reservation_id"))
            app_label = payload.get("app_label")
            if not isinstance(app_label, str) or not _APP_LABEL_RE.fullmatch(app_label):
                raise SchemaValidationError(f"{cls.__name__}: app_label must be a lowercase DNS label")
            publisher = payload.get("publisher")
            if not isinstance(publisher, str) or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", publisher):
                raise SchemaValidationError(f"{cls.__name__}: publisher must name the personal scope or an organization slug")
            if "paused_relay" in payload:
                raise SchemaValidationError(f"{cls.__name__}: paused_relay belongs to the local and tailscale modes")
            if "origin_verified" in payload:
                raise SchemaValidationError(f"{cls.__name__}: origin_verified belongs to the tailscale mode")
            local_origin = payload.get("local_origin")
            if local_origin is not None and (not isinstance(local_origin, str) or not _ORIGIN_RE.fullmatch(local_origin)):
                raise SchemaValidationError(f"{cls.__name__}: local_origin must be an http(s) origin with no path")
        else:
            for name in ("reservation_id", "app_label", "publisher", "local_origin"):
                if name in payload:
                    raise SchemaValidationError(f"{cls.__name__}: {name} belongs to the relay mode only")
            if "origin_verified" in payload and (mode != "tailscale" or not isinstance(payload["origin_verified"], bool)):
                raise SchemaValidationError(f"{cls.__name__}: origin_verified is a boolean of the tailscale mode")
            paused = payload.get("paused_relay")
            if paused is not None:
                if not isinstance(paused, dict) or set(paused) != {"publisher", "reservation_id", "origin"}:
                    raise SchemaValidationError(f"{cls.__name__}: paused_relay carries publisher, reservation_id and origin")
                validate_reservation_key(paused.get("reservation_id"))
        if not _is_rfc3339_millis(payload.get("published_at")):
            raise SchemaValidationError(f"{cls.__name__}: published_at must be UTC RFC 3339 with milliseconds")
