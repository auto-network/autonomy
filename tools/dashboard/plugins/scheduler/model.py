"""The scheduler's vocabulary as pure functions: no I/O, no clock.

A **task** is one row of ``scheduler.task``: a *trigger* (when it runs) and
a *target* (what it runs). A trigger is one of two kinds, the operator's
two words (2026-11-28): a ``schedule`` ("something that runs on a
recurring schedule") makes the task a *scheduled task*; an ``event``
("something that runs in response to some event") makes it a *pipeline*.

The target is one of two types, each an existing thing this plugin starts
and never re-implements:

* ``agent_action`` — a ``dashboard.agent-actions`` member, dispatched
  headless exactly as ``POST /api/agent-actions/dispatch`` does; its
  account is a named account or the pool, ranked by the launcher's own
  headroom order.
* ``job`` — an ``autonomy.job.definition`` (a workspace's deterministic
  command in a container, signed by the operator), started exactly as
  ``graph job run`` does.

Everything here is deterministic over its arguments, so the simulator
and the tests drive the same code the background engine runs.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TASK_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{2,63}$")
ACTION_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,127}$")
JOB_KEY_RE = re.compile(r"^[A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+$")
AT_RE = re.compile(r"^([01][0-9]|2[0-3]):[0-5][0-9]$")

TRIGGER_KINDS = ("schedule", "event")
TARGET_TYPES = ("agent_action", "job")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
DAY_WORDS = {"mon": "Mondays", "tue": "Tuesdays", "wed": "Wednesdays",
             "thu": "Thursdays", "fri": "Fridays", "sat": "Saturdays",
             "sun": "Sundays"}

#: The events a pipeline can wait for. Each names the dashboard signal it
#: comes from, the filter fields it accepts, and the field of the event
#: that identifies it (the dedup key: one run per task per event).
EVENTS: dict[str, dict] = {
    "run_finished": {
        "label": "an agent run finishes",
        "source": "dispatch_runs: a headless run (bead, librarian or agent "
                  "action) reaches a terminal status",
        "filters": {"action_prefix": "the run's action or job type starts with this",
                    "status": "the run's final status (DONE, FAILED, BLOCKED, ...)",
                    "org": "the organization the run belongs to"},
        "id_field": "run_id",
    },
    "session_ended": {
        "label": "a session ends",
        "source": "the dashboard's session:ended event",
        "filters": {"project": "the session's workspace"},
        "id_field": "session",
    },
    "setting_changed": {
        "label": "a Setting changes",
        "source": "the dashboard's setting.changed event",
        "filters": {"set_id": "the Settings set (required)",
                    "key_prefix": "the member key starts with this"},
        "id_field": "change_id",
    },
}

#: Run statuses. ``running`` until the target reports; ``missed`` is a
#: slot that was never started (with its reason); ``refused`` a start the
#: target refused (an unsigned job, no account, an unknown action).
RUN_STATUSES = ("running", "succeeded", "failed", "missed", "refused")
TERMINAL = frozenset({"succeeded", "failed", "missed", "refused"})

DEFAULT_GRACE_MIN = 60
#: A task's runs per hour unless it says otherwise: twelve is a run every
#: five minutes, more than any task on record needs, and caps an event flood
#: at a small, bounded spend.
DEFAULT_MAX_RUNS_PER_HOUR = 12
MAX_MISSED_RECORDED = 20


class TaskInvalid(ValueError):
    """A task definition the scheduler refuses; the message says why."""


# ── validation ─────────────────────────────────────────────────────────────


def _tz(name: str) -> ZoneInfo:
    try:
        return ZoneInfo(str(name))
    except (ZoneInfoNotFoundError, ValueError) as exc:
        raise TaskInvalid(f"unknown time zone {name!r}") from exc


def validate_trigger(trigger) -> None:
    if not isinstance(trigger, dict):
        raise TaskInvalid("trigger must be an object")
    kind = trigger.get("kind")
    if kind not in TRIGGER_KINDS:
        raise TaskInvalid(f"trigger.kind must be one of {list(TRIGGER_KINDS)}")
    if kind == "schedule":
        allowed = {"kind", "every_min", "days", "at", "tz", "grace_min"}
        extra = sorted(set(trigger) - allowed)
        if extra:
            raise TaskInvalid(f"a schedule does not take {extra}")
        grace = trigger.get("grace_min", DEFAULT_GRACE_MIN)
        if not isinstance(grace, int) or isinstance(grace, bool) or grace < 1:
            raise TaskInvalid("schedule.grace_min must be a whole number of minutes, at least 1")
        every = trigger.get("every_min")
        if every is not None:
            if {"days", "at", "tz"} & set(trigger):
                raise TaskInvalid("a schedule is either every_min or days/at/tz, not both")
            if not isinstance(every, int) or isinstance(every, bool) or not 1 <= every <= 10080:
                raise TaskInvalid("schedule.every_min must be 1..10080")
            return
        at = trigger.get("at")
        if not isinstance(at, list) or not at or not all(
                isinstance(t, str) and AT_RE.match(t) for t in at):
            raise TaskInvalid("schedule.at must be a non-empty list of \"HH:MM\" times")
        days = trigger.get("days", [])
        if not isinstance(days, list) or not all(d in DAYS for d in days):
            raise TaskInvalid(f"schedule.days must be a list of {list(DAYS)} (empty: every day)")
        if not isinstance(trigger.get("tz"), str):
            raise TaskInvalid("schedule.tz is required with days/at (an IANA zone)")
        _tz(trigger["tz"])
        return
    allowed = {"kind", "event", "filter"}
    extra = sorted(set(trigger) - allowed)
    if extra:
        raise TaskInvalid(f"an event trigger does not take {extra}")
    event = trigger.get("event")
    if event not in EVENTS:
        raise TaskInvalid(f"trigger.event must be one of {sorted(EVENTS)}")
    flt = trigger.get("filter", {})
    if not isinstance(flt, dict) or not all(isinstance(v, str) for v in flt.values()):
        raise TaskInvalid("trigger.filter maps filter names to strings")
    unknown = sorted(set(flt) - set(EVENTS[event]["filters"]))
    if unknown:
        raise TaskInvalid(f"{event} does not filter on {unknown}; it takes "
                          f"{sorted(EVENTS[event]['filters'])}")
    if event == "setting_changed" and not flt.get("set_id"):
        raise TaskInvalid("a setting_changed pipeline names filter.set_id")
    if event == "setting_changed" and flt.get("set_id", "").startswith("scheduler."):
        raise TaskInvalid("a pipeline may not trigger on the scheduler's own sets")


def validate_target(target, account) -> None:
    if not isinstance(target, dict):
        raise TaskInvalid("target must be an object")
    kind = target.get("type")
    if kind not in TARGET_TYPES:
        raise TaskInvalid(f"target.type must be one of {list(TARGET_TYPES)}")
    if kind == "agent_action":
        extra = sorted(set(target) - {"type", "action", "input"})
        if extra:
            raise TaskInvalid(f"an agent_action target does not take {extra}")
        if not isinstance(target.get("action"), str) or not ACTION_KEY_RE.match(target["action"]):
            raise TaskInvalid("target.action is a dashboard.agent-actions member key")
        if "input" in target and not isinstance(target["input"], str):
            raise TaskInvalid("target.input is text")
        if len(target.get("input", "")) > 64 * 1024:
            raise TaskInvalid("target.input is at most 64 KB")
    else:
        extra = sorted(set(target) - {"type", "job"})
        if extra:
            raise TaskInvalid(f"a job target does not take {extra}")
        if not isinstance(target.get("job"), str) or not JOB_KEY_RE.match(target["job"]):
            raise TaskInvalid("target.job is an autonomy.job.definition key, <workspace>:<name>")
        if account not in (None, "", "pool"):
            raise TaskInvalid("a job runs with its workspace's own token; it takes no account")
    if account is not None and not isinstance(account, str):
        raise TaskInvalid("account is \"pool\" or an account id")


def validate_task(payload: dict) -> None:
    """Every cross-field rule of a task definition."""
    validate_trigger(payload.get("trigger"))
    validate_target(payload.get("target"), payload.get("account"))
    limit = payload.get("max_runs_per_hour", DEFAULT_MAX_RUNS_PER_HOUR)
    if not isinstance(limit, int) or isinstance(limit, bool) or not 1 <= limit <= 600:
        raise TaskInvalid("max_runs_per_hour is 1..600")


def canonical_sha(value) -> str:
    body = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


# ── identity of a definition ───────────────────────────────────────────────

#: Fields the route stamps; a definition's hash does not cover them, so a
#: re-save by another writer of the same content is not a change.
STAMPS = ("created_by", "created_at", "updated_by", "updated_at")


def definition(payload: dict) -> dict:
    return {k: v for k, v in payload.items() if k not in STAMPS}


def task_sha(payload: dict) -> str:
    """sha256 of the canonical definition (keys sorted, no whitespace)."""
    body = json.dumps(definition(payload), sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False)
    return hashlib.sha256(body.encode("utf-8")).hexdigest()


def kind_of(payload: dict) -> str:
    """``scheduled`` or ``pipeline``: what the operator calls it."""
    trigger = payload.get("trigger") or {}
    return "pipeline" if trigger.get("kind") == "event" else "scheduled"


# ── words ──────────────────────────────────────────────────────────────────


def _join(words: list[str]) -> str:
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def describe_trigger(trigger: dict) -> str:
    """The trigger in a sentence a reader outside the code understands."""
    if not isinstance(trigger, dict):
        return "no trigger"
    if trigger.get("kind") == "event":
        spec = EVENTS.get(trigger.get("event"), {})
        text = "When " + spec.get("label", str(trigger.get("event")))
        flt = trigger.get("filter") or {}
        parts = [f"{k.replace('_', ' ')} {v}" for k, v in sorted(flt.items())]
        return text + (f" ({', '.join(parts)})" if parts else "")
    every = trigger.get("every_min")
    if every:
        if every % 1440 == 0:
            n = every // 1440
            return "Every day" if n == 1 else f"Every {n} days"
        if every % 60 == 0:
            n = every // 60
            return "Every hour" if n == 1 else f"Every {n} hours"
        return "Every minute" if every == 1 else f"Every {every} minutes"
    days = trigger.get("days") or []
    when = "Every day" if not days or len(days) == 7 else _join([DAY_WORDS[d] for d in days])
    return f"{when} at {_join(list(trigger.get('at') or []))} ({trigger.get('tz')})"


def describe_target(target: dict, account: str | None = None) -> str:
    if not isinstance(target, dict):
        return "nothing"
    if target.get("type") == "job":
        return f"job {target.get('job')}"
    who = "the account pool" if account in (None, "", "pool") else f"account {account}"
    return f"agent action {target.get('action')} on {who}"


# ── slots ──────────────────────────────────────────────────────────────────


def slot_id(at: datetime) -> str:
    return at.astimezone(timezone.utc).strftime("%Y%m%dT%H%MZ")


def parse_slot(value: str) -> datetime:
    return datetime.strptime(value, "%Y%m%dT%H%MZ").replace(tzinfo=timezone.utc)


def _daily_candidates(trigger: dict, day_local: datetime) -> list[datetime]:
    tz = _tz(trigger["tz"])
    days = trigger.get("days") or list(DAYS)
    if DAYS[day_local.weekday()] not in days:
        return []
    out = []
    for at in trigger["at"]:
        hh, mm = (int(x) for x in at.split(":"))
        local = datetime(day_local.year, day_local.month, day_local.day, hh, mm, tzinfo=tz)
        out.append(local.astimezone(timezone.utc))
    return out


def slots_between(trigger: dict, after: datetime, until: datetime) -> list[datetime]:
    """Every slot S with ``after < S <= until``, oldest first (UTC).
    Bounded: callers pass at most a few weeks."""
    if trigger.get("kind") != "schedule" or until <= after:
        return []
    every = trigger.get("every_min")
    if every:
        step = every * 60
        start = int(after.timestamp()) // step * step + step
        end = int(until.timestamp())
        if (end - start) // step > 10000:
            start = end // step * step - 10000 * step
        return [datetime.fromtimestamp(t, timezone.utc) for t in range(start, end + 1, step)]
    tz = _tz(trigger["tz"])
    day = after.astimezone(tz).replace(hour=0, minute=0, second=0, microsecond=0)
    last = until.astimezone(tz)
    out: list[datetime] = []
    while day.date() <= last.date():
        out.extend(s for s in _daily_candidates(trigger, day) if after < s <= until)
        day = (day + timedelta(days=1)).replace(hour=0, minute=0)
    return sorted(set(out))         # a time listed twice is still one slot


def next_slot(trigger: dict, now: datetime) -> datetime | None:
    """The first slot after *now*; None for an event trigger."""
    if trigger.get("kind") != "schedule":
        return None
    for horizon in (2, 9, 40):
        found = slots_between(trigger, now, now + timedelta(days=horizon))
        if found:
            return found[0]
    return None


def due(trigger: dict, now: datetime, *, last_slot: str | None,
        enabled_at: datetime) -> tuple[datetime | None, list[datetime]]:
    """``(slot to fire, slots missed)`` at *now*.

    Only slots after both the last fired slot and the moment the task was
    enabled count: enabling a task never fires a slot from before it was
    enabled. The newest due slot fires when it is within ``grace_min``;
    every older one, and the newest when it is past the grace, is missed
    (plan of record §6: a missed digest self-heals on the next slot, a
    duplicate spends money)."""
    floor = enabled_at
    if last_slot:
        floor = max(floor, parse_slot(last_slot))
    floor = max(floor, now - timedelta(days=35))
    pending = slots_between(trigger, floor, now)
    if not pending:
        return None, []
    newest = pending[-1]
    grace = timedelta(minutes=int(trigger.get("grace_min", DEFAULT_GRACE_MIN)))
    if now - newest <= grace:
        return newest, pending[:-1][-MAX_MISSED_RECORDED:]
    return None, pending[-MAX_MISSED_RECORDED:]


# ── events ─────────────────────────────────────────────────────────────────


def event_matches(trigger: dict, event: str, fields: dict) -> bool:
    """Whether an event with *fields* starts a pipeline with *trigger*."""
    if trigger.get("kind") != "event" or trigger.get("event") != event:
        return False
    for name, want in (trigger.get("filter") or {}).items():
        if name == "action_prefix":
            if not str(fields.get("action") or "").startswith(want):
                return False
        elif name == "key_prefix":
            if not str(fields.get("key") or "").startswith(want):
                return False
        elif str(fields.get(name) or "") != want:
            return False
    return True


def event_id(event: str, fields: dict) -> str | None:
    value = fields.get(EVENTS[event]["id_field"]) if event in EVENTS else None
    return str(value) if value not in (None, "") else None


# ── run keys ───────────────────────────────────────────────────────────────

_SAFE = re.compile(r"[^A-Za-z0-9_.-]+")


def run_id_for_slot(task_id: str, slot: datetime) -> str:
    """Deterministic: a slot is one run, whoever asks and however often."""
    return f"s-{task_id}-{slot_id(slot)}"


def run_id_for_event(task_id: str, event: str, ident: str) -> str:
    digest = hashlib.sha256(f"{event}\0{ident}".encode()).hexdigest()[:12]
    return f"e-{task_id}-{digest}"


def run_key(task_id: str, started: datetime) -> str:
    """``<task>:<startedUTC>``: one task's runs are a key-prefix read,
    and sort by start time."""
    return f"{task_id}:{started.astimezone(timezone.utc).strftime('%Y%m%dT%H%M%SZ')}"
