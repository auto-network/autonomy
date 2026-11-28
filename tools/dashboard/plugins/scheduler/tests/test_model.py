"""The scheduler's pure vocabulary: validation, words, slots, events."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import pytest

from tools.dashboard.plugins.scheduler import model

UTC = timezone.utc
WEEKLY = {"kind": "schedule", "days": ["mon"], "at": ["09:00"], "tz": "America/Los_Angeles"}


def test_weekly_slot_is_local_time_across_daylight_saving():
    # 2026-11-02 is a Monday after DST ended (PST, UTC-8); 2026-10-26 is in PDT (UTC-7).
    pst = model.next_slot(WEEKLY, datetime(2026, 11, 1, tzinfo=UTC))
    pdt = model.next_slot(WEEKLY, datetime(2026, 10, 25, tzinfo=UTC))
    assert pst == datetime(2026, 11, 2, 17, 0, tzinfo=UTC)
    assert pdt == datetime(2026, 10, 26, 16, 0, tzinfo=UTC)


def test_every_min_slots_align_to_the_interval():
    trig = {"kind": "schedule", "every_min": 10}
    got = model.slots_between(trig, datetime(2026, 11, 28, 5, 3, tzinfo=UTC),
                              datetime(2026, 11, 28, 5, 31, tzinfo=UTC))
    assert [s.minute for s in got] == [10, 20, 30]


def test_due_fires_the_newest_slot_and_misses_older_ones():
    trig = {"kind": "schedule", "every_min": 60, "grace_min": 30}
    enabled = datetime(2026, 11, 28, 0, 0, tzinfo=UTC)
    now = datetime(2026, 11, 28, 3, 10, tzinfo=UTC)
    slot, missed = model.due(trig, now, last_slot=model.slot_id(enabled), enabled_at=enabled)
    assert slot == datetime(2026, 11, 28, 3, 0, tzinfo=UTC)
    assert [m.hour for m in missed] == [1, 2]


def test_due_past_grace_fires_nothing():
    trig = {**WEEKLY, "grace_min": 60}
    enabled = datetime(2026, 11, 1, tzinfo=UTC)
    slot, missed = model.due(trig, datetime(2026, 11, 2, 19, 0, tzinfo=UTC),
                             last_slot=None, enabled_at=enabled)
    assert slot is None and missed == [datetime(2026, 11, 2, 17, 0, tzinfo=UTC)]


def test_enabling_never_fires_a_slot_from_before_it_was_enabled():
    enabled = datetime(2026, 11, 2, 17, 5, tzinfo=UTC)   # five minutes after the slot
    slot, missed = model.due(WEEKLY, enabled + timedelta(minutes=1), last_slot=None,
                             enabled_at=enabled)
    assert slot is None and missed == []


def test_descriptions_read_as_sentences():
    assert model.describe_trigger(WEEKLY) == "Mondays at 09:00 (America/Los_Angeles)"
    assert model.describe_trigger({"kind": "schedule", "every_min": 10}) == "Every 10 minutes"
    assert model.describe_trigger({"kind": "schedule", "every_min": 60}) == "Every hour"
    assert model.describe_trigger({"kind": "event", "event": "run_finished",
                                   "filter": {"status": "DONE"}}) \
        == "When an agent run finishes (status DONE)"
    assert model.describe_target({"type": "agent_action", "action": "x.y"}) \
        == "agent action x.y on the account pool"


@pytest.mark.parametrize("trigger, why", [
    ({"kind": "cron"}, "trigger.kind"),
    ({"kind": "schedule", "every_min": 0}, "every_min"),
    ({"kind": "schedule", "every_min": 5, "at": ["09:00"]}, "not both"),
    ({"kind": "schedule", "at": ["9am"], "tz": "UTC"}, "HH:MM"),
    ({"kind": "schedule", "at": ["09:00"], "tz": "Mars/Base"}, "time zone"),
    ({"kind": "schedule", "at": ["09:00"]}, "tz is required"),
    ({"kind": "schedule", "at": ["09:00", "09:00"], "tz": "UTC"}, "twice"),
    ({"kind": "event", "event": "deploy"}, "trigger.event"),
    ({"kind": "event", "event": "run_finished", "filter": {"colour": "red"}}, "does not filter"),
    ({"kind": "event", "event": "setting_changed"}, "set_id"),
    ({"kind": "event", "event": "setting_changed", "filter": {"set_id": "scheduler.run"}},
     "own sets"),
])
def test_triggers_refused_with_reasons(trigger, why):
    with pytest.raises(model.TaskInvalid, match=why):
        model.validate_trigger(trigger)


def test_a_job_takes_no_account():
    with pytest.raises(model.TaskInvalid, match="no account"):
        model.validate_target({"type": "job", "job": "ws:name"}, "acct-1")


def test_hash_ignores_who_saved_it():
    a = {"title": "t", "trigger": WEEKLY, "target": {"type": "job", "job": "ws:n"},
         "updated_by": "auto-1", "updated_at": "x"}
    b = {**a, "updated_by": "auto-2", "updated_at": "y"}
    assert model.task_sha(a) == model.task_sha(b)
    assert model.task_sha(a) != model.task_sha({**a, "title": "u"})


def test_event_filters():
    trig = {"kind": "event", "event": "run_finished",
            "filter": {"action_prefix": "librarian:", "status": "DONE"}}
    assert model.event_matches(trig, "run_finished",
                               {"action": "librarian:review_report", "status": "DONE"})
    assert not model.event_matches(trig, "run_finished",
                                   {"action": "bead", "status": "DONE"})
    assert not model.event_matches(trig, "session_ended", {"action": "librarian:x"})


def test_the_shipped_examples_validate():
    import json
    from pathlib import Path

    from tools.dashboard.plugins.scheduler.entrypoints import schemas  # noqa: F401
    from tools.graph import schemas as registry
    from tools.graph.schemas.job import JOB_DEFINITION_SET_ID

    here = Path(__file__).resolve().parents[1] / "examples"
    registry.validate_payload("scheduler.task", 1,
                              json.loads((here / "release-manager-weekly.json").read_text()))
    registry.validate_payload(JOB_DEFINITION_SET_ID, 1,
                              json.loads((here / "release-run.job-definition.json").read_text()))
