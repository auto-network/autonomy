"""The fleet producer: the operator's device says WHICH machine paused
(auto-2a69z). Operator, 2026-11-02: "a notification that SJC two
synchronization paused, please re-login"."""

from __future__ import annotations

import json
import sqlite3

from tools.dashboard import web_push
from tools.dashboard.tests.test_web_push import _enroll, transport  # noqa: F401  (fixture)

SIGNED_OUT = "SJC-2 synchronization paused — sign in on SJC-2"
UNKNOWN = "SJC-2 not discoverable since 14:56Z"


def _event(db_path, event_id):
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(
            "SELECT * FROM web_push_attention_events WHERE event_id=?", (event_id,),
        ).fetchone()
    finally:
        connection.close()


def test_the_stored_event_and_the_pushed_payload_name_the_machine(transport):  # noqa: F811
    _enroll()
    event_id = "fleet-paused:5555555555555555:1793631360:registry-refused"
    assert web_push.register_fleet_sync_paused_sync(event_id, SIGNED_OUT) == 1
    stored = _event(transport, event_id)
    assert stored["detail"] == SIGNED_OUT
    assert stored["attention_class"] == "fleet_sync_paused"
    assert stored["budget_class"] == "system_health"
    assert stored["route"] == "/fleet"

    row = web_push._claim_due()
    payload = json.loads(web_push._payload_for(row))
    assert payload["body"] == SIGNED_OUT
    assert payload["title"] == "Fleet synchronization paused"
    assert payload["route"] == "/fleet"
    assert len(web_push._payload_for(row).encode()) <= 2048


def test_reason_unknown_says_since_when(transport):  # noqa: F811
    _enroll()
    event_id = "fleet-paused:5555555555555555:1793631360:unknown"
    web_push.register_fleet_sync_paused_sync(event_id, UNKNOWN)
    payload = json.loads(web_push._payload_for(web_push._claim_due()))
    assert payload["body"] == UNKNOWN


def test_registering_every_poll_queues_one_push(transport):  # noqa: F811
    _enroll()
    event_id = "fleet-paused:5555555555555555:1793631360:unknown"
    for _ in range(5):
        web_push.register_fleet_sync_paused_sync(event_id, UNKNOWN)
    connection = sqlite3.connect(transport)
    try:
        assert connection.execute("SELECT COUNT(*) FROM web_push_outbox").fetchone()[0] == 1
    finally:
        connection.close()


def test_a_resumed_peer_or_a_changed_reason_cancels_the_old_event(transport):  # noqa: F811
    _enroll()
    old = "fleet-paused:5555555555555555:1793631360:unknown"
    new = "fleet-paused:5555555555555555:1793631360:registry-refused"
    web_push.register_fleet_sync_paused_sync(old, UNKNOWN)
    web_push.register_fleet_sync_paused_sync(new, SIGNED_OUT)
    assert web_push.cancel_fleet_sync_paused_except({new}) == 1
    assert _event(transport, old)["cancel_reason"] == "fleet_sync_resumed"
    assert _event(transport, new)["canceled_at"] is None
    assert web_push.cancel_fleet_sync_paused_except(set()) == 1


def test_other_classes_keep_their_fixed_text(transport):  # noqa: F811
    _enroll()
    web_push._register_attention(
        event_id="approval:abc", event_version=1, application="approvals",
        attention_class="approval_pending", route="/activity", coalesce_key="approval:abc",
        delivery_class="normal", budget_class="operator_approval", grace_seconds=0,
        detail="should never be shown",
    )
    payload = json.loads(web_push._payload_for(web_push._claim_due()))
    assert payload["body"] == "Open the dashboard to review."


def test_an_existing_store_gains_the_detail_column(tmp_path):
    path = tmp_path / "old.db"
    connection = sqlite3.connect(path)
    connection.executescript(web_push.SCHEMA.replace("    detail          TEXT,\n", ""))
    connection.close()
    connection = sqlite3.connect(path)
    connection.row_factory = sqlite3.Row
    web_push._migrate(connection)
    columns = {r["name"] for r in connection.execute(
        "PRAGMA table_info(web_push_attention_events)")}
    connection.close()
    assert "detail" in columns
