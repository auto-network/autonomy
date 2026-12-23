"""``dashboard.service-watch#1`` -- a service the operator wants to be told
about when it stops answering, checked from their own machines
(tools/dashboard/service_watch.py).

One row per service, keyed by a short name. Personal-homed: every machine of
the operator reads the same rows and checks for itself, and ``rings_from``
names the one that rings, so one outage is one ring. No row, no checks.

It does not ring when every one of the operator's machines is off or offline,
nor when the ringing machine goes away in the same minutes as the service. A
ringing machine that starts in the middle of an outage the other one already
rang for rings once more. Only a check from outside covers the first two.
"""

from __future__ import annotations

from urllib.parse import urlsplit

from .registry import (
    SchemaValidationError,
    SettingSchema,
    home,
    keyed_per_entity,
    publication_band,
)

SERVICE_WATCH_SET_ID = "dashboard.service-watch"
SCHEMA_REVISION = 1
_MAX_URLS = 8

SYNOPSIS = {
    "summary": "A service watched from the operator's machines; their phone rings when it stops answering. "
               "Nothing rings while all of those machines are off or offline.",
    "nouns": ["service watch", "uptime", "outage", "alarm", "monitoring"],
    "related_set_ids": [],
}


@publication_band(min="raw", max="curated")
@home("personal")
@keyed_per_entity(key_strategy="service_name")
class ServiceWatchV1(SettingSchema):
    """Shape of a ``dashboard.service-watch#1`` payload."""

    set_id = SERVICE_WATCH_SET_ID
    schema_revision = SCHEMA_REVISION

    _field_metadata: dict[str, dict] = {
        "label": {
            "type": "string", "required": True,
            "description": "The service's name as the notification says it.",
        },
        "says": {
            "type": "string",
            "description": ("What the notification says instead of \"<label> doesn't answer\", "
                            "for an address that reports something else than being there, "
                            "such as running out of room. It rings only when the address "
                            "answers 503 with {\"ok\": false}; no answer rings nothing here."),
        },
        "urls": {
            "type": "array", "required": True,
            "description": ("Addresses that must all answer with a status below 400. "
                            "Never one that carries a secret."),
        },
        "controls": {
            "type": "array", "required": True,
            "description": ("Addresses that have nothing to do with the service, asked only "
                            "when it does not answer. If none of them answers either, the "
                            "machine's own line is down and nothing rings."),
        },
        "rings_from": {
            "type": "string", "required": True,
            "description": ("machine_id of the machine that rings. Another machine rings "
                            "only when that one was already away before the outage. If this "
                            "machine goes away together with the service, nothing rings."),
        },
        "enabled": {
            "type": "boolean", "default": True,
            "description": "False stops the checks and keeps the row.",
        },
    }

    @classmethod
    def validate(cls, payload: dict) -> None:
        super().validate(payload)
        for name in ("label", "rings_from"):
            value = payload.get(name)
            if not isinstance(value, str) or not value.strip() or len(value) > 80 or "\n" in value:
                raise SchemaValidationError(f"{cls.__name__}: {name!r} must be one short line")
        says = payload.get("says")
        if says is not None and (
                not isinstance(says, str) or not says.strip() or len(says) > 80 or "\n" in says):
            raise SchemaValidationError(f"{cls.__name__}: 'says' must be one short line")
        hosts: dict[str, set] = {}
        for name in ("urls", "controls"):
            value = payload.get(name)
            if not isinstance(value, list) or not 1 <= len(value) <= _MAX_URLS:
                raise SchemaValidationError(
                    f"{cls.__name__}: {name!r} must list 1..{_MAX_URLS} addresses")
            hosts[name] = set()
            for url in value:
                parts = urlsplit(url) if isinstance(url, str) else None
                if parts is None or parts.scheme not in ("http", "https") or not parts.hostname \
                        or parts.username or parts.password:
                    raise SchemaValidationError(
                        f"{cls.__name__}: {name!r} takes plain http(s) addresses, got {url!r}")
                hosts[name].add(parts.hostname)
        if hosts["urls"] & hosts["controls"]:
            raise SchemaValidationError(
                f"{cls.__name__}: a control must not be a host of the service itself")
        if not isinstance(payload.get("enabled", True), bool):
            raise SchemaValidationError(f"{cls.__name__}: 'enabled' must be true or false")
