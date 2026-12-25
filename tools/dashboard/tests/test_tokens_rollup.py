"""Settling a day of token spend into Settings (design graph://d6744fce-929).

The ledger (``token_usage``) is local and unreplicated; this turns it into a
durable per-day record the whole fleet can read. Each write is the whole day
recomputed from the calls, so the properties that matter are: a closed day is
written, an unchanged day is not written again, a day that gains calls late is
rewritten complete (the counter-and-watermark settler replaced 65 of 99 days
with only their late sessions, 2026-11-05), and two machines never overwrite
each other.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest

from tools.dashboard import tokens_rollup as tr
from tools.dashboard.dao import dashboard_db
from tools.graph.schemas import registry as schema_registry


NOW = datetime(2026, 9, 8, 5, 0, 0, tzinfo=timezone.utc)
MACHINE = "9ca8797e76b025ce6af2d2f9b730bd9b2dd2290f25f83a0f90bd1e6c5c5147fa"
OTHER_MACHINE = "1111111111111111111111111111111111111111111111111111111111111111"


@pytest.fixture
def db(tmp_path):
    dashboard_db.init_db(tmp_path / "dashboard.db")
    yield dashboard_db.get_conn()
    dashboard_db.reset_conn()


def _call(db, key, *, day="2026-09-07", hour=12, session="s1", account="acct-A",
          model="claude-fable-5-1", org="autonomy", out=5, cr=99, inp=2, cw=0, kind="usage"):
    at = datetime.fromisoformat(f"{day}T{hour:02d}:00:00+00:00").timestamp()
    dashboard_db.record_usage_events([{
        "event_key": key, "tmux_name": session, "at": at, "kind": kind,
        "harness": "claude", "account": account, "org": org, "model": model,
        "input_tokens": inp, "cache_creation_tokens": cw,
        "cache_read_tokens": cr, "output_tokens": out,
    }])


def _settle(db, *, now=NOW, machine=MACHINE, fail=False):
    writes = []
    def upsert(set_id, rev, key, payload, *, org, state="raw"):
        if fail:
            raise RuntimeError("settings store unavailable")
        writes.append({"set_id": set_id, "key": key, "payload": payload,
                       "org": org, "state": state})
    days = tr.promote_closed_days(now=now, conn=db, upsert_by_key=upsert,
                                  machine_id=machine)
    return days, writes


def test_the_schema_is_registered_and_personal_homed():
    cls = schema_registry.get_schema(tr.TOKENS_ROLLUP_SET_ID, 1)
    assert cls is tr.DashboardTokensRollupV1
    assert tr.TOKENS_ROLLUP_ORG == "personal"


def test_the_key_leads_with_the_day_so_a_month_is_a_prefix():
    key = tr.make_rollup_key("2026-09-07", MACHINE)
    assert key.startswith("2026-09-07:")
    assert key.startswith("2026-09-")
    assert key.endswith(MACHINE)


def test_neither_key_segment_is_repeated_in_the_payload(db):
    """Readers recover the day and the machine from the member key; storing
    them again would be a second source of truth for the same fact."""
    _call(db, "m1")
    payload = _settle(db)[1][0]["payload"]
    assert "day" not in payload
    assert "machine_id" not in payload


def _entry(**overrides):
    """A valid entry, then whatever the case changes. ``None`` removes a key,
    so a 'missing field' case is genuinely missing rather than merged over."""
    entry = {"org": "o", "account": "a", "model": "m",
             **dict.fromkeys(tr.ENTRY_COUNTERS, 0)}
    for name, value in overrides.items():
        if value is None:
            entry.pop(name, None)
        else:
            entry[name] = value
    return entry


@pytest.mark.parametrize("entry,reason", [
    (_entry(org=""), "empty org"),
    (_entry(input_tokens=-1), "negative count"),
    (_entry(input_tokens="5"), "count as a string"),
    (_entry(input_tokens=True), "bool masquerading as a count"),
    (_entry(account=None), "missing account"),
    (_entry(model=None), "missing model"),
    (_entry(turns=None), "missing counter"),
    (_entry(sessions=0), "session count below one"),
])
def test_a_malformed_entry_is_refused(entry, reason):
    with pytest.raises(schema_registry.SchemaValidationError):
        tr.DashboardTokensRollupV1.validate(
            {"flushed_at": "2026-09-08T05:00:00Z", "entries": [entry]},
        )


def test_entries_must_be_a_list_of_objects():
    for bad in ("not-a-list", [1], [None]):
        with pytest.raises(schema_registry.SchemaValidationError):
            tr.DashboardTokensRollupV1.validate(
                {"flushed_at": "2026-09-08T05:00:00Z", "entries": bad},
            )


def test_a_well_formed_day_validates(db):
    _call(db, "m1")
    tr.DashboardTokensRollupV1.validate(_settle(db)[1][0]["payload"])


# ── what a settled day contains ───────────────────────────────

def test_spend_is_grouped_by_organization_account_and_model(db):
    _call(db, "m1", session="s1")
    _call(db, "m2", session="s2")
    _call(db, "m3", session="s3", model="claude-opus-5-5")
    _call(db, "m4", session="s4", org="anchore")

    _, writes = _settle(db)

    entries = writes[0]["payload"]["entries"]
    assert [(e["org"], e["model"], e["turns"], e["sessions"]) for e in entries] == [
        ("anchore", "claude-fable-5-1", 1, 1),
        ("autonomy", "claude-fable-5-1", 2, 2),
        ("autonomy", "claude-opus-5-5", 1, 1),
    ]


def test_a_call_with_no_account_is_its_own_bucket_not_a_guess(db):
    _call(db, "m1", account=None)
    _call(db, "m2", account="acct-A")

    _, writes = _settle(db)

    assert sorted(e["account"] for e in writes[0]["payload"]["entries"]) == [
        "acct-A", tr.UNATTRIBUTED_ACCOUNT]


def test_the_schema_warns_readers_that_unattributed_is_not_a_null():
    described = tr.DashboardTokensRollupV1._field_metadata["entries"]["description"]
    assert tr.UNATTRIBUTED_ACCOUNT in described


def test_refusals_are_not_spend(db):
    _call(db, "m1")
    _call(db, "limit-1", kind="limit", out=0, cr=0, inp=0)

    _, writes = _settle(db)

    assert writes[0]["payload"]["entries"][0]["turns"] == 1


def test_each_call_lands_on_the_day_it_was_made(db):
    _call(db, "m1", day="2026-09-06", hour=23)
    _call(db, "m2", day="2026-09-07", hour=0)

    days, _ = _settle(db)

    assert days == ["2026-09-07", "2026-09-06"]                 # newest first


def test_today_is_not_settled(db):
    _call(db, "m1", day="2026-09-08", hour=1)

    assert _settle(db) == ([], [])


def test_the_row_lands_personal_and_raw_under_the_day_and_machine(db):
    _call(db, "m1")

    _, writes = _settle(db)

    assert writes[0]["key"] == f"2026-09-07:{MACHINE}"
    assert (writes[0]["org"], writes[0]["state"]) == ("personal", "raw")
    tr.DashboardTokensRollupV1.validate(writes[0]["payload"])


# ── when a day is written ─────────────────────────────────────

def test_an_unchanged_day_is_not_written_again(db):
    _call(db, "m1")
    _settle(db)

    assert _settle(db) == ([], [])


def test_a_day_that_gains_calls_late_is_rewritten_complete(db):
    """The regression: the old settler rewrote such a day with only the
    late session, erasing everything settled before it."""
    _call(db, "m1", session="early", out=100)
    _settle(db)
    _call(db, "m2", session="late", out=1)

    _, writes = _settle(db)

    entry = writes[0]["payload"]["entries"][0]
    assert (entry["output_tokens"], entry["sessions"]) == (101, 2)


def test_only_a_day_that_changed_is_read_again(db, monkeypatch):
    read, real = [], tr.day_entries
    monkeypatch.setattr(tr, "day_entries", lambda day, *, conn: read.append(day) or real(day, conn=conn))
    _call(db, "m1", day="2026-09-05"), _call(db, "m2", day="2026-09-06"), _call(db, "m3", day="2026-09-08")
    _settle(db)
    assert read == ["2026-09-06", "2026-09-05"]
    _settle(db)
    assert len(read) == 2
    db.execute("UPDATE token_usage SET use = 'x' WHERE event_key LIKE '%m1%'"), db.commit()
    assert _settle(db)[0] == ["2026-09-05"] and len(read) == 3


def test_a_call_that_comes_while_its_day_is_written_is_not_forgotten(db):
    _call(db, "m1", out=100)

    def write(*a, **k):
        if not late:
            late.append(1)
            _call(db, "m2", out=1)
    late = []
    assert tr.promote_closed_days(now=NOW, conn=db, upsert_by_key=write, machine_id=MACHINE) == ["2026-09-07"]
    _, writes = _settle(db)
    assert writes[0]["payload"]["entries"][0]["output_tokens"] == 101 and _settle(db) == ([], [])


def test_a_failed_write_is_sent_again_next_time(db):
    _call(db, "m1")
    with pytest.raises(RuntimeError):
        _settle(db, fail=True)

    days, _ = _settle(db)

    assert days == ["2026-09-07"]


def test_two_machines_write_disjoint_rows(db):
    _call(db, "m1")

    _, home = _settle(db, machine=MACHINE)
    db.execute("UPDATE token_usage_settled SET digest = '', touched = 1")
    _, other = _settle(db, machine=OTHER_MACHINE)

    assert home[0]["key"] != other[0]["key"]


def test_nothing_is_settled_without_a_machine_identity(db, monkeypatch):
    _call(db, "m1")
    monkeypatch.setattr(tr, "machine_identity", lambda: None)

    assert tr.promote_closed_days(now=NOW, conn=db, upsert_by_key=None) == []


# ── uses and payers (auto-d531a) ───────────────────────────────


def _kind(db, key, *, use=None, paid_by="plan", cost=None, day="2026-09-07"):
    at = datetime.fromisoformat(f"{day}T12:00:00+00:00").timestamp()
    dashboard_db.record_usage_events([{
        "event_key": key, "tmux_name": "s1" if paid_by == "plan" else "", "at": at, "org": "autonomy", "account": "a",
        "model": "m", "input_tokens": 1, "cache_creation_tokens": 0, "cache_read_tokens": 0, "output_tokens": 1,
        "use": use, "paid_by": paid_by, "cost_usd": cost}])


def test_plan_and_priced_calls_settle_in_separate_entries(db):
    _kind(db, "p", use="session.work")
    _kind(db, "a1", use="summary.page", paid_by="api", cost=0.25)
    _kind(db, "a2", use="summary.page", paid_by="api")
    _, (write,) = _settle(db)
    api, plan = sorted(write["payload"]["entries"], key=lambda e: e["paid_by"])
    assert plan["use"] == "session.work" and "cost_usd" not in plan and plan["sessions"] == 1
    assert (api["cost_usd"], api["cost_unknown"], api["turns"]) == (0.25, 1, 2) and "sessions" not in api
    tr.DashboardTokensRollupV1.validate(write["payload"])


def test_an_entry_from_before_payers_still_validates():
    tr.DashboardTokensRollupV1.validate({"flushed_at": "2026-09-08T00:00:00Z", "entries": [_entry()]})


@pytest.mark.parametrize("bad", [{"paid_by": "free"}, {"use": ""}, {"cost_usd": -1}, {"cost_usd": True}])
def test_a_malformed_use_payer_or_cost_is_refused(bad):
    with pytest.raises(schema_registry.SchemaValidationError):
        tr.DashboardTokensRollupV1.validate({"flushed_at": "x", "entries": [_entry(**bad)]})


def test_many_changed_days_are_sent_over_several_passes_newest_first(db):
    from datetime import timedelta
    days = [(NOW - timedelta(days=n)).strftime("%Y-%m-%d") for n in range(1, 46)]
    for day in days:
        _kind(db, day, day=day)
    sent = [_settle(db)[0] for _ in range(4)]
    assert [len(s) for s in sent] == [20, 20, 5, 0]
    assert sum(sent, []) == days
