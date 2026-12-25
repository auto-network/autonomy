"""Settings contract + normalization helpers for harness usage tiles."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
import logging
import threading
from typing import Any, Callable

from tools.graph.schemas.registry import (
    publication_band,
    home,
    SchemaValidationError,
    SettingSchema,
    cache,
    field,
    keyed_per_entity,
    singleton,
)


logger = logging.getLogger(__name__)

HARNESS_USAGE_SET_ID = "dashboard.harness.usage"
HARNESS_USAGE_SCHEMA_REVISION = 1
HARNESS_USAGE_HISTORY_SET_ID = "dashboard.harness.usage-history"
# Harness credentials and usage are host-local operator data.  Keep the
# owning org next to the schema constants so every publisher uses the same
# scope instead of independently deriving it from GRAPH_ORG.
HARNESS_USAGE_ORG = "personal"

# The background publisher refreshes active identities every 15 minutes
# (server._HARNESS_USAGE_POLL_INTERVAL), matched to the cache TTL below.
# Keep UI staleness much tighter than the cache TTL, and let cache-gc
# sweep old rows eventually when identities stop reporting entirely.
HARNESS_USAGE_CACHE_TTL = timedelta(minutes=15)

USAGE_PROBE_SET_ID = "dashboard.harness.usage_probe"
USAGE_PROBE_REVISION = 1
USAGE_PROBE_KEY = "__default__"
#: The note of a Claude row while the probe is off: "switched off", as
#: distinct from a reading that is not there yet or failed.
USAGE_PROBE_OFF_NOTE = "no reading: the usage request to Anthropic is switched off"


@home("personal")
@publication_band(max="raw")
@singleton(key=USAGE_PROBE_KEY)
class HarnessUsageProbeV1(SettingSchema):
    """Whether the operator's dashboards ask Anthropic what is left of a plan.

    The reading comes from the headers of a one-token message sent every 15
    minutes with each installed Claude account's own sign-in, outside Claude
    Code. Whether Anthropic's terms allow that is not settled, so without a
    row it is off: a new installation sends nothing. One personal row, for
    every machine of the operator.
    """

    set_id = USAGE_PROBE_SET_ID
    schema_revision = USAGE_PROBE_REVISION

    claude: bool = field(default=False, description="Send the one-token request to Anthropic that reads each Claude account's remaining usage.")


def claude_probe_enabled() -> bool:
    """The operator's choice; off when unset or unreadable."""
    try:
        from tools.graph.settings_ops import read_set_key

        row = read_set_key(USAGE_PROBE_SET_ID, USAGE_PROBE_KEY, org=HARNESS_USAGE_ORG, peers=[])
    except Exception:
        return False
    payload = row.get("payload") if isinstance(row, dict) else getattr(row, "payload", None)
    return isinstance(payload, dict) and payload.get("claude") is True


#: A week's use counts as fallen from this many points on: sessions that work
#: at the same time report the same use a little apart.
FELL_PERCENT = 5

_publish_lock = threading.RLock()
_published_payload_fingerprints: dict[str, str] = {}
#: key -> epoch seconds of the most recent reading published under it, so a
#: late writer holding an older reading cannot roll the row backwards.
_published_reading_epochs: dict[str, float] = {}


def clear_published_payload_cache(*, key: str | None = None) -> None:
    """Clear one publisher fingerprint, or all memory at lifecycle reset."""
    with _publish_lock:
        if key is None:
            _published_payload_fingerprints.clear()
            _published_reading_epochs.clear()
        else:
            _published_payload_fingerprints.pop(key, None)
            _published_reading_epochs.pop(key, None)


def reading_epoch(payload: object) -> float | None:
    """When a payload's reading was taken, as epoch seconds.

    Kept float-precise: Codex transcript timestamps carry milliseconds, and
    two readings can land in the same second.
    """
    if not isinstance(payload, dict):
        return None
    value = payload.get("updated_at")
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


def publish_if_newer(
    key: str,
    payload: dict[str, Any],
    *,
    upsert_by_key: Callable[..., Any],
) -> bool:
    """Publish a reading only when it is not older than the last one published.

    Every live Codex session tails its own transcript and publishes the same
    ``codex:default`` row, so "last writer wins" lets a session holding a
    stale reading roll the row backwards. Observed live on 2026-09-07: the
    row read 21:27:50Z / 7d 1%, and a minute later read 02:48:18Z / 7d 16%
    -- an eighteen-hour-old reading from another session presented as the
    current one.

    Freshest-wins used to be done by the poller picking the freshest
    ``harness_state`` across live sessions before writing once. auto-pojkz
    removed that indirection to give the row a single writer and an honest
    reading-time clock, so the ordering has to live at the write instead.

    A reading with no parseable ``updated_at`` is published (we have nothing
    better to order it by); the first reading under a key always publishes.
    """
    taken = reading_epoch(payload)
    with _publish_lock:
        last = _published_reading_epochs.get(key)
        if taken is not None and last is not None and taken < last:
            return False
        published = publish_if_changed(
            key, payload, upsert_by_key=upsert_by_key,
        )
        if published and taken is not None:
            _published_reading_epochs[key] = taken
        return published


def publish_if_changed(
    key: str,
    payload: dict[str, Any],
    *,
    upsert_by_key: Callable[..., Any],
) -> bool:
    """Persist one Personal/raw usage row only when telemetry changed.

    ``updated_at`` timestamps the telemetry envelope and can advance while the
    actual rate-limit state is identical, so it is deliberately excluded from
    equality. The lock makes the comparison + write single-flight across the
    session-tail and background-poller publishers.
    """
    semantic_payload = {k: v for k, v in payload.items() if k != "updated_at"}
    fingerprint = json.dumps(
        semantic_payload, sort_keys=True, separators=(",", ":"),
    )
    with _publish_lock:
        if _published_payload_fingerprints.get(key) == fingerprint:
            return False
        if (payload.get("windows") or {}).get("long"):
            payload = with_fall(payload, _stored_reading(key))
        upsert_by_key(
            HARNESS_USAGE_SET_ID,
            HARNESS_USAGE_SCHEMA_REVISION,
            key,
            payload,
            org=HARNESS_USAGE_ORG,
            state="raw",
        )
        _published_payload_fingerprints[key] = fingerprint
        _keep_reading(key, payload, upsert_by_key=upsert_by_key)
        return True


#: A provider's end of the same week moves by a second or two between readings.
SAME_WEEK_S = 600
#: What a plan's page looks back on, and the most readings a row can come to.
HISTORY_KEPT_S = 7 * 86400
HISTORY_MOST = 500


def same_week(a: Any, b: Any) -> bool:
    return a is None or b is None or abs(a - b) <= SAME_WEEK_S


def with_reading(points: list[dict[str, Any]], at: float, used: float, ends: int | None) -> list[dict[str, Any]] | None:
    """*points* with one more reading of the week, or None when it says nothing
    new. Only a changed percentage is kept, for :data:`HISTORY_KEPT_S`, and the
    last one before that, which is what the first day began with."""
    at = int(at)
    if points:
        last = points[-1]
        if at < last["at"] or (last["used_percent"] == used and same_week(last.get("resets_at"), ends)):
            return None
        if at == last["at"]:            # two in one second: the later one holds
            points = points[:-1]
    old = [p for p in points if p["at"] < at - HISTORY_KEPT_S]
    kept = old[-1:] + points[len(old):] + [{"at": at, "used_percent": used, **({"resets_at": int(ends)} if ends is not None else {})}]
    return kept[-HISTORY_MOST:]


def history_of(key: str) -> list[dict[str, Any]]:
    from tools.graph.settings_ops import read_set_key
    row = read_set_key(HARNESS_USAGE_HISTORY_SET_ID, key, org=HARNESS_USAGE_ORG, peers=[]) or {}
    return list((row.get("payload") or {}).get("points") or [])


def _keep_reading(key: str, payload: dict[str, Any], *, upsert_by_key: Callable[..., Any]) -> None:
    """The row above holds only the newest reading; how it came there is kept
    beside it. A failure costs one point of a curve, never the reading."""
    week = (payload.get("windows") or {}).get("long") or {}
    used, taken = week.get("used_percent"), reading_epoch(payload)
    if payload.get("status") != "ok" or used is None or taken is None:
        return
    try:
        points = with_reading(history_of(key), taken, used, week.get("resets_at"))
        if points is not None:
            upsert_by_key(HARNESS_USAGE_HISTORY_SET_ID, HARNESS_USAGE_SCHEMA_REVISION, key, {"points": points}, org=HARNESS_USAGE_ORG, state="raw")
    except Exception:  # noqa: BLE001
        logger.warning("harness usage: a reading was not added to its history", exc_info=True)


def _stored_reading(key: str) -> dict[str, Any] | None:
    try:
        from tools.graph.settings_ops import read_set_key
        stored = (read_set_key(HARNESS_USAGE_SET_ID, key, org=HARNESS_USAGE_ORG, peers=[]) or {}).get("payload")
    except Exception:  # noqa: BLE001 -- the reading itself is published all the same
        logger.warning("harness usage: the reading before this one could not be read", exc_info=True)
        return None
    return stored if isinstance(stored, dict) else None


def with_fall(payload: dict[str, Any], before: dict[str, Any] | None) -> dict[str, Any]:
    """*payload*, saying of its week when its use fell and to how much.

    A provider can lower a plan's use in the middle of a week. The percentage
    is then no longer about all the work since the week began, only about what
    came after the fall. The two facts stay with the readings of that week."""
    week = (payload.get("windows") or {}).get("long")
    was = ((before or {}).get("windows") or {}).get("long")
    if not isinstance(week, dict) or not isinstance(was, dict):
        return payload
    used, used_before, ends, taken = week.get("used_percent"), was.get("used_percent"), week.get("resets_at"), reading_epoch(payload)
    taken_before = reading_epoch(before)
    if None in (used, used_before, ends, taken, taken_before):
        return payload
    begins = ends - 60 * (week.get("window_minutes") or 10080)
    if begins >= taken_before:          # a new week has begun, so of course it fell
        return payload
    if used <= used_before - FELL_PERCENT:
        fell = {"fell_at": int(taken), "fell_to": used}
    elif (was.get("fell_at") or 0) > begins and was.get("fell_to") is not None:
        fell = {"fell_at": was["fell_at"], "fell_to": was["fell_to"]}
    else:
        return payload
    return {**payload, "windows": {**payload["windows"], "long": {**week, **fell}}}


SYNOPSIS = {
    "summary": (
        "Dashboard footer harness-usage cache. One row per harness auth "
        "identity carrying compact rate-limit telemetry for Codex and Claude."
    ),
    "nouns": [
        "harness usage",
        "rate limits",
        "claude usage",
        "codex usage",
        "footer tiles",
        "auth identity",
    ],
    "related_set_ids": [
        "autonomy.vault.audited#1",
    ],
}


#: Every figure of an account that is charged per call, in dollars.
_SPEND_NUMBERS = ("usage_daily", "usage_monthly", "limit", "limit_remaining", "balance")
_SPEND_TEXTS = ("limit_reset", "limit_by", "resets_at")

_VALID_HARNESSES = ("claude", "codex", "grok", "openrouter")
_VALID_STATUSES = ("ok", "unavailable")
_VALID_SOURCES = ("oauth_usage", "transcript", "probe_headers", "key_api")


#: The operator's own store. Observed: every stored row lives there
#: and none in any organization's database. Declared so it is
#: enforced rather than agreed -- an undeclared home refuses
#: nothing, and a plain read looks in the caller's own store and
#: reports nothing for rows sitting one database over.
@publication_band(min="raw", max="curated")
@home("personal")
@cache(ttl=HARNESS_USAGE_CACHE_TTL)
@keyed_per_entity(key_strategy="harness:identity_id")
class DashboardHarnessUsageV1(SettingSchema):
    """Per-auth-identity harness usage row.

    Auto-10lsv migrated this schema from imperative ``validate()`` checks
    to declarative typed-field annotations. Field metadata now drives
    ``graph set schema`` introspection, ``graph set example`` stub
    payloads, and the substrate's unknown-field check; ``validate()``
    keeps a slim residual check for the per-window substructure that
    typed annotations can't express.
    """

    set_id = HARNESS_USAGE_SET_ID
    schema_revision = HARNESS_USAGE_SCHEMA_REVISION

    harness: str = field(
        required=True,
        enum=list(_VALID_HARNESSES),
        description="Harness this row reports for.",
    )
    identity_id: str = field(
        required=True,
        description="Stable per-account id (e.g. 'org:<uuid>').",
    )
    identity_label: str = field(
        required=True,
        description="Auto-derived short label for footer rendering.",
    )
    alias: str | None = field(
        default=None,
        description=(
            "Operator-controlled friendly alias (e.g. 'primary'). For Claude "
            "this is the ``alias`` field on the matching "
            "account record in the vault; informational on this row "
            "so the dashboard can render the friendly name without a join. "
            "None for non-token paths (transcript, env override)."
        ),
    )
    account_id: str | None = field(
        default=None,
        description="Anthropic org UUID (Claude only).",
    )
    status: str = field(
        required=True,
        enum=list(_VALID_STATUSES),
        description="'ok' when telemetry is fresh; 'unavailable' otherwise.",
    )
    source: str = field(
        required=True,
        enum=list(_VALID_SOURCES),
        description=(
            "Data origin: 'probe_headers' for Claude (rate-limit headers of a "
            "one-token /v1/messages probe on the setup token); 'oauth_usage' "
            "for the legacy Claude /api/oauth/usage bundle path; 'transcript' "
            "for Codex; 'key_api' for OpenRouter's own account of the key."
        ),
    )
    updated_at: str = field(
        required=True,
        description="ISO-8601 timestamp the publisher stamped at write time.",
    )
    plan_type: str | None = field(
        default=None,
        description="Subscription plan the account is on, as the harness reports it.",
    )
    tier: str | None = field(
        default=None,
        description="Usage tier within the plan, when the harness distinguishes one.",
    )
    limit_id: str | None = field(
        default=None,
        description="Identifier of the rate limit currently in force.",
    )
    limit_name: str | None = field(
        default=None,
        description="Human-readable name of that rate limit, for display.",
    )
    rate_limit_reached_type: str | None = field(
        default=None,
        description="Which limit was hit, when the harness reports having hit one.",
    )
    note: str | None = field(
        default=None,
        description="Free-text note from the publisher; shown as-is when present.",
    )
    windows: dict = field(
        default_factory=dict,
        description=(
            "{short, long} → {used_percent, window_minutes, resets_at}, and "
            "when the use fell in the middle of the window: fell_at, fell_to. "
            "Empty dict when status='unavailable'."
        ),
    )
    spend: dict = field(
        default_factory=dict,
        description=(
            "For an account charged per call, in dollars: usage_daily, "
            "usage_monthly, the cap that refuses first (limit, "
            "limit_remaining, limit_reset, resets_at, and limit_by: key, "
            "workspace or guardrail) and the prepaid "
            "balance left. limit is null when nothing caps it. Empty for "
            "an account on a plan."
        ),
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        """Substructure validator for the typed-field-derived schema.

        Typed annotations cover field types, required-ness, enums, and
        unknown-field rejection (via the ``_field_metadata`` set used
        below). The window dict still needs hand-rolled substructure
        checks because the declarative form can't express element shape
        for nested dicts — kept here as the smallest possible residual
        override.
        """
        if not isinstance(payload, dict):
            raise SchemaValidationError(
                f"{cls.__name__}: payload must be a dict, "
                f"got {type(payload).__name__}"
            )

        for required_field, meta in cls._field_metadata.items():
            if not meta.get("required"):
                continue
            value = payload.get(required_field)
            if value is None:
                raise SchemaValidationError(
                    f"{cls.__name__}: missing required field "
                    f"{required_field!r}"
                )
            if meta.get("type") == "string" and (
                not isinstance(value, str) or not value.strip()
            ):
                raise SchemaValidationError(
                    f"{cls.__name__}: {required_field!r} must be a "
                    f"non-empty string"
                )

        for enum_field, meta in cls._field_metadata.items():
            allowed = meta.get("enum")
            if not allowed:
                continue
            if enum_field not in payload:
                continue
            value = payload[enum_field]
            if value is None and not meta.get("required"):
                continue
            if value not in allowed:
                raise SchemaValidationError(
                    f"{cls.__name__}: {enum_field!r} must be one of "
                    f"{list(allowed)}, got {value!r}"
                )

        # Optional string-typed fields may be string OR null.
        for opt_field, meta in cls._field_metadata.items():
            if meta.get("required"):
                continue
            if meta.get("type") != "string":
                continue
            if opt_field not in payload:
                continue
            value = payload[opt_field]
            if value is not None and not isinstance(value, str):
                raise SchemaValidationError(
                    f"{cls.__name__}: {opt_field!r} must be a string or null"
                )

        windows = payload.get("windows")
        if windows is None:
            windows = {}
        if not isinstance(windows, dict):
            raise SchemaValidationError(
                f"{cls.__name__}: 'windows' must be a dict"
            )
        extra_windows = sorted(set(windows) - {"short", "long"})
        if extra_windows:
            raise SchemaValidationError(
                f"{cls.__name__}: unknown window key(s): {extra_windows}"
            )
        for window_name, window in windows.items():
            _validate_window(cls.__name__, window_name, window)
        _validate_spend(cls.__name__, payload.get("spend"))

        extra = set(payload) - set(cls._field_metadata)
        if extra:
            raise SchemaValidationError(
                f"{cls.__name__}: unknown field(s): {sorted(extra)}"
            )


@publication_band(max="raw")
@home("personal")
@keyed_per_entity(key_strategy="harness:identity_id")
class DashboardHarnessUsageHistoryV1(SettingSchema):
    """How much of a plan's week was used, over the last seven days.

    Key: as ``dashboard.harness.usage``, whose row is the newest reading. One
    row for each account, written only when its percentage changes and trimmed
    each time, so it doesn't grow. Two machines that write at the same moment:
    the later one wins, and the other's point is missing from the curve until
    the next change.
    """

    set_id = HARNESS_USAGE_HISTORY_SET_ID
    schema_revision = HARNESS_USAGE_SCHEMA_REVISION

    points: list = field(
        required=True,
        element={
            "at": {"type": "integer", "required": True, "description": "When it was taken, in epoch seconds"},
            "used_percent": {"type": "number", "required": True, "description": "Percent of the week used"},
            "resets_at": {"type": "integer", "description": "When that week ends"},
        },
        description="The readings that changed something, oldest first.",
    )

    @classmethod
    def validate(cls, payload: Any) -> None:
        super().validate(payload)
        points = payload.get("points") if isinstance(payload, dict) else None
        if not isinstance(points, list) or not all(isinstance(p, dict) and isinstance(p.get("at"), int) and isinstance(p.get("used_percent"), (int, float)) for p in points):
            raise SchemaValidationError(f"{cls.__name__}: every point needs 'at' and 'used_percent'")
        if any(a["at"] >= b["at"] for a, b in zip(points, points[1:])):
            raise SchemaValidationError(f"{cls.__name__}: points must be in the order they were taken")


def _validate_spend(schema_name: str, spend: Any) -> None:
    if spend is None:
        return
    if not isinstance(spend, dict):
        raise SchemaValidationError(f"{schema_name}: 'spend' must be a dict")
    extra = sorted(set(spend) - {*_SPEND_NUMBERS, *_SPEND_TEXTS})
    if extra:
        raise SchemaValidationError(f"{schema_name}: 'spend' has unknown field(s): {extra}")
    for name in _SPEND_NUMBERS:
        value = spend.get(name)
        if value is not None and (isinstance(value, bool) or not isinstance(value, (int, float))):
            raise SchemaValidationError(f"{schema_name}: spend {name!r} must be numeric or null")
    for name in _SPEND_TEXTS:
        if spend.get(name) is not None and not isinstance(spend[name], str):
            raise SchemaValidationError(f"{schema_name}: spend {name!r} must be a string or null")


def _validate_window(schema_name: str, window_name: str, window: Any) -> None:
    if not isinstance(window, dict):
        raise SchemaValidationError(
            f"{schema_name}: window {window_name!r} must be a dict"
        )
    allowed = {"used_percent", "window_minutes", "resets_at", "fell_at", "fell_to"}
    extra = sorted(set(window) - allowed)
    if extra:
        raise SchemaValidationError(
            f"{schema_name}: window {window_name!r} has unknown field(s): {extra}"
        )
    used = window.get("used_percent")
    if used is not None and not isinstance(used, (int, float)):
        raise SchemaValidationError(
            f"{schema_name}: window {window_name!r} used_percent must be numeric or null"
        )
    if not isinstance(window.get("fell_to"), (int, float, type(None))) or not isinstance(window.get("fell_at"), (int, type(None))):
        raise SchemaValidationError(
            f"{schema_name}: window {window_name!r} fell_at must be int and fell_to numeric, or null"
        )
    minutes = window.get("window_minutes")
    if minutes is not None and not isinstance(minutes, int):
        raise SchemaValidationError(
            f"{schema_name}: window {window_name!r} window_minutes must be int or null"
        )
    resets_at = window.get("resets_at")
    if resets_at is not None and not isinstance(resets_at, int):
        raise SchemaValidationError(
            f"{schema_name}: window {window_name!r} resets_at must be int or null"
        )


def make_harness_usage_key(harness: str, identity_id: str) -> str:
    return f"{(harness or '').strip().lower()}:{(identity_id or '').strip()}"


def short_identity_label(prefix: str, raw_id: str) -> str:
    trimmed = (raw_id or "").strip()
    if not trimmed:
        return prefix
    if len(trimmed) <= 8:
        return f"{prefix} {trimmed}"
    return f"{prefix} {trimmed[:8]}"


def iso_to_epoch_seconds(value: Any) -> int | None:
    if not isinstance(value, str) or not value.strip():
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return int(parsed.timestamp())


def normalize_codex_usage_payload(
    state: dict[str, Any],
    *,
    identity_id: str = "default",
    identity_label: str = "default",
    updated_at: str | None = None,
) -> dict[str, Any]:
    windows = state.get("windows") if isinstance(state.get("windows"), dict) else {}
    return _build_usage_payload(
        harness="codex",
        identity_id=identity_id,
        identity_label=identity_label,
        status="ok",
        source=_string_or(state.get("source"), "transcript"),
        updated_at=(
            updated_at
            or _string_or(state.get("updated_at"))
            or datetime.now(timezone.utc).isoformat()
        ),
        plan_type=_string_or(state.get("plan_type")),
        limit_id=_string_or(state.get("limit_id")),
        limit_name=_string_or(state.get("limit_name")),
        rate_limit_reached_type=_string_or(state.get("rate_limit_reached_type")),
        windows=_normalize_existing_windows(windows),
    )


def reading_still_valid(payload: object, *, now_epoch: int | None = None) -> bool:
    """Whether a stored usage reading is still true.

    A window's usage is MONOTONIC: it only rises until the window resets. So a
    reading stays valid as a lower bound until its own ``resets_at``, however
    old it is and however badly a later poll went. Judging it by a fixed
    time-to-live throws away a fact that has not stopped being true, and a
    later failed poll overwriting it destroys the very reading that proves an
    account is exhausted -- exactly when knowing that matters most.
    """
    import time as _time

    if not isinstance(payload, dict) or payload.get("status") not in (None, "ok"):
        return False
    windows = payload.get("windows")
    if not isinstance(windows, dict) or not windows:
        return False
    now = now_epoch if now_epoch is not None else int(_time.time())
    for window in windows.values():
        if not isinstance(window, dict):
            continue
        resets_at = window.get("resets_at")
        if isinstance(resets_at, int) and resets_at > now:
            return True
    return False


def reading_is_fresh(
    payload: object, *, max_age_seconds: float, now_epoch: int | None = None,
) -> bool:
    """Whether a stored reading was taken recently enough to skip re-polling.

    This is the restart-storm guard, and only that. A reading that is still
    *valid* (``reading_still_valid``) is a lower bound the strip may keep
    showing; it is not a reason to stop asking the vendor, because usage keeps
    rising inside the window and the operator is watching the number move.
    Skip the vendor call only while the stored reading is younger than one
    poll interval, so a burst of restarts collapses to one call per interval
    and a healthy poller keeps its normal cadence.
    """
    import time as _time

    if not isinstance(payload, dict) or payload.get("status") not in (None, "ok"):
        return False
    taken_at = iso_to_epoch_seconds(payload.get("updated_at"))
    if taken_at is None:
        return False
    now = now_epoch if now_epoch is not None else int(_time.time())
    return 0 <= (now - taken_at) < max_age_seconds


def is_exhausted(payload: object, *, now_epoch: int | None = None) -> bool:
    """Whether a still-valid reading says the account has no headroom left.

    Being told this by a live reading is not the same as failing to reach the
    API. No amount of re-asking changes a window that is full; it changes when
    the window resets.
    """
    if not reading_still_valid(payload, now_epoch=now_epoch):
        return False
    if payload.get("rate_limit_reached_type"):
        return True
    for window in (payload.get("windows") or {}).values():
        if not isinstance(window, dict):
            continue
        used = window.get("used_percent")
        if isinstance(used, (int, float)) and used >= 100:
            return True
    return False


def make_unavailable_usage_payload(
    *,
    harness: str,
    identity_id: str,
    identity_label: str,
    source: str,
    note: str,
    updated_at: str,
    account_id: str | None = None,
    plan_type: str | None = None,
    tier: str | None = None,
    alias: str | None = None,
) -> dict[str, Any]:
    return _build_usage_payload(
        harness=harness,
        identity_id=identity_id,
        identity_label=identity_label,
        account_id=account_id,
        alias=alias,
        status="unavailable",
        source=source,
        updated_at=updated_at,
        plan_type=plan_type,
        tier=tier,
        note=note,
        windows={},
    )


def _build_usage_payload(
    *,
    harness: str,
    identity_id: str,
    identity_label: str,
    status: str,
    source: str,
    updated_at: str,
    windows: dict[str, dict[str, int | float | None]],
    account_id: str | None = None,
    alias: str | None = None,
    plan_type: str | None = None,
    tier: str | None = None,
    limit_id: str | None = None,
    limit_name: str | None = None,
    rate_limit_reached_type: str | None = None,
    note: str | None = None,
) -> dict[str, Any]:
    return {
        "harness": harness,
        "identity_id": identity_id,
        "identity_label": identity_label,
        "alias": alias,
        "account_id": account_id,
        "status": status,
        "source": source,
        "updated_at": updated_at,
        "plan_type": plan_type,
        "tier": tier,
        "limit_id": limit_id,
        "limit_name": limit_name,
        "rate_limit_reached_type": rate_limit_reached_type,
        "note": note,
        "windows": windows,
    }


def _resolve_claude_identity(org_id: str | None) -> dict[str, str | None]:
    """Build identity fields for a Claude row.

    Pre-auto-10lsv this had a fingerprint fallback for the
    ``acct:<fp>`` case. After 28a1b56 (zombie-row cleanup) we never
    write acct rows — every successful poll has an org id from the
    /usage response header, and unsuccessful polls write nothing.
    Callers that want a placeholder row (no live token) use
    :func:`make_unavailable_usage_payload` directly with
    ``identity_id="unresolved"``.
    """
    if not org_id:
        raise ValueError(
            "Claude harness usage requires an org_id; the /usage response "
            "header carries one on every successful poll."
        )
    return {
        "identity_id": org_id,
        "identity_label": short_identity_label("org", org_id),
        "account_id": org_id,
    }


def _build_windows(
    windows: dict[str, dict[str, int | float | None] | None],
) -> dict[str, dict[str, int | float | None]]:
    return {
        name: window
        for name, window in windows.items()
        if isinstance(window, dict)
    }


def _normalize_existing_windows(
    windows: dict[str, Any],
) -> dict[str, dict[str, int | float | None]]:
    out: dict[str, dict[str, int | float | None]] = {}
    for name in ("short", "long"):
        window = windows.get(name)
        if not isinstance(window, dict):
            continue
        out[name] = {
            "used_percent": _coerce_float(window.get("used_percent")),
            "window_minutes": _coerce_int(window.get("window_minutes")),
            "resets_at": _coerce_int(window.get("resets_at")),
        }
    return out


def _string_or(value: Any, default: str | None = None) -> str | None:
    return value if isinstance(value, str) else default


#: Header prefix Anthropic stamps on every /v1/messages response for an
#: OAuth (setup-token) principal. Utilization is a 0..1 fraction; reset is
#: epoch seconds; status is "allowed", "allowed_warning" or a rejection.
CLAUDE_PROBE_HEADER_PREFIX = "anthropic-ratelimit-unified-"


def normalize_claude_probe_headers(
    headers: dict[str, str],
    *,
    http_status: int,
    org_id: str | None,
    updated_at: str,
    alias: str | None = None,
) -> dict[str, Any] | None:
    """Build a Claude harness-usage row from probe response headers.

    The setup token (``sk-ant-oat01-…``) lacks the ``user:profile`` scope
    that ``GET /api/oauth/usage`` requires, but a ``max_tokens: 1`` call to
    ``POST /v1/messages`` answers with the same 5h / 7d utilization in
    ``anthropic-ratelimit-unified-*`` headers -- on HTTP 200 and on HTTP 429
    alike. A 429 is therefore a reading (the account is capped), not a
    failure. Returns None when neither window header is present, which the
    caller treats as a failed poll.
    """
    lowered = {str(k).lower(): str(v) for k, v in (headers or {}).items()}

    def _window(tag: str, minutes: int) -> dict[str, int | float | None] | None:
        util = _coerce_float(lowered.get(f"{CLAUDE_PROBE_HEADER_PREFIX}{tag}-utilization"))
        reset = _coerce_int(lowered.get(f"{CLAUDE_PROBE_HEADER_PREFIX}{tag}-reset"))
        if util is None and reset is None:
            return None
        return {
            "used_percent": round(util * 100.0, 1) if util is not None else None,
            "window_minutes": minutes,
            "resets_at": reset,
        }

    windows = _build_windows({"short": _window("5h", 300), "long": _window("7d", 10080)})
    if not windows:
        return None
    unified_status = _string_or(lowered.get(f"{CLAUDE_PROBE_HEADER_PREFIX}status"))
    reached: str | None = None
    if int(http_status) == 429:
        reached = unified_status if unified_status and not unified_status.startswith("allowed") else "429"
    identity = _resolve_claude_identity(org_id)
    return _build_usage_payload(
        harness="claude",
        identity_id=identity["identity_id"],
        identity_label=identity["identity_label"],
        account_id=identity["account_id"],
        alias=alias,
        status="ok",
        source="probe_headers",
        updated_at=updated_at,
        rate_limit_reached_type=reached,
        windows=windows,
    )


def _normalize_claude_usage_window(
    window: Any,
    window_minutes: int,
) -> dict[str, int | float | None] | None:
    if not isinstance(window, dict):
        return None
    utilization = _coerce_float(window.get("utilization"))
    resets_at = iso_to_epoch_seconds(window.get("resets_at"))
    if utilization is None and resets_at is None:
        return None
    return {
        "used_percent": utilization,
        "window_minutes": window_minutes,
        "resets_at": resets_at,
    }


def _coerce_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def _coerce_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


# ── Organization-shared accounts (auto-26e8a, auto-elxua) ──────────────────

#: Usage readings of an organization's shared inference accounts, homed in
#: the organization so every member reads the same reading (graph://7eb29bc8-31a
#: v6 §11 Delta 6). Same payload as the personal row.
ORG_HARNESS_USAGE_SET_ID = "autonomy.org.harness-usage"


@publication_band(min="raw", max="raw")
@home("organization")
@keyed_per_entity(key_strategy="harness:identity_id")
class OrgHarnessUsageV1(DashboardHarnessUsageV1):
    """A usage reading of one organization-shared account. Any member's
    machine may write it -- the Codex transcript publisher where the session
    runs, a Claude probe when a member opens the launch chooser on a stale
    reading -- and a reading is written only when it is newer than the one
    stored, so the newest reading wins whoever took it."""

    set_id = ORG_HARNESS_USAGE_SET_ID
    schema_revision = HARNESS_USAGE_SCHEMA_REVISION


#: An unchanged shared reading is rewritten at most this often (seconds).
ORG_UNCHANGED_REFRESH_S = 60


def _window_usage(payload: Any) -> dict:
    windows = payload.get("windows") if isinstance(payload, dict) else None
    return {name: (w or {}).get("used_percent") for name, w in (windows or {}).items()
            if isinstance(w, dict)}


def publish_org_reading(
    org: str,
    key: str,
    payload: dict[str, Any],
    *,
    read_key: Callable[..., Any],
    upsert_by_key: Callable[..., Any],
) -> bool:
    """Write *payload* to organization *org*'s usage set when it is newer than
    the stored reading (or nothing is stored). Ordering is against the STORED
    row, not this process's memory: another member's machine may have written
    a newer reading since."""
    taken = reading_epoch(payload)
    with _publish_lock:
        try:
            stored = (read_key(ORG_HARNESS_USAGE_SET_ID, key, org=org, peers=[]) or {}).get("payload")
        except Exception:
            stored = None
        stored_at = reading_epoch(stored) if isinstance(stored, dict) else None
        if taken is not None and stored_at is not None and taken <= stored_at:
            return False
        # Each write is a signed organization row that syncs to every member,
        # so an unchanged reading is refreshed at most once a minute (a busy
        # Codex session reports on every turn).
        if (taken is not None and stored_at is not None
                and taken - stored_at < ORG_UNCHANGED_REFRESH_S
                and _window_usage(stored) == _window_usage(payload)):
            return False
        upsert_by_key(ORG_HARNESS_USAGE_SET_ID, HARNESS_USAGE_SCHEMA_REVISION, key, payload,
                      org=org, state="raw")
        return True


def org_readings(org: str, harness: str, *, read_set: Callable[..., Any]) -> dict[str, dict]:
    """Organization *org*'s stored readings for *harness*, by identity id."""
    try:
        members = read_set(ORG_HARNESS_USAGE_SET_ID, org=org, peers=[])
    except Exception:
        return {}
    out = {}
    for member in getattr(members, "members", []) or []:
        payload = getattr(member, "payload", None)
        if isinstance(payload, dict) and payload.get("harness") == harness:
            out[str(payload.get("identity_id") or "")] = payload
    return out


def account_source(row: dict[str, Any]) -> str | None:
    """The organization whose shared account a session launched on, from the
    selection record the launcher stored on its row (auto-dgr2c); None for a
    personal account or no record."""
    raw = row.get("account_selection") if isinstance(row, dict) else None
    try:
        selection = json.loads(raw) if isinstance(raw, str) else raw
    except ValueError:
        return None
    source = selection.get("source") if isinstance(selection, dict) else None
    return source if isinstance(source, str) and source and source != "personal" else None
