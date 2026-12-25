from __future__ import annotations

import json
import sqlite3

import pytest

from tools.dashboard import server
from tools.dashboard import session_monitor
from tools.graph import ops
from tools.dashboard import harness_usage_settings as hus
from tools.dashboard.session_harness import CLAUDE_HARNESS, CODEX_HARNESS


@pytest.fixture
def graph_db_env(tmp_path, monkeypatch):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    # Orgs-tree hermeticity, no GRAPH_DB pin: the collector reads credentials
    # at explicit org='personal' and the server boot touches 'autonomy', both
    # of which a pin silently swallows (73bad14e) and the fail-loud resolver
    # refuses. Caller-scope writes (org=CALLER_ORG with no GRAPH_ORG) resolve
    # to the same personal.db, so the yielded path stays count-able directly.
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir(exist_ok=True)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    db_path = orgs_dir / "personal.db"
    if not db_path.exists():
        GraphDB.create_org_db("personal", type_="personal", path=db_path).close()
    yield db_path
    GraphDB.close_all_pooled()


@pytest.fixture(autouse=True)
def _usage_probe_on(request, monkeypatch):
    """These tests are about the reading, so the operator's switch is on;
    ``probe_switch`` marks the ones about the switch itself."""
    if not request.node.get_closest_marker("probe_switch"):
        monkeypatch.setattr(hus, "claude_probe_enabled", lambda: True)


@pytest.fixture(autouse=True)
def _clear_harness_usage_write_cache():
    hus.clear_published_payload_cache()
    yield
    hus.clear_published_payload_cache()


def _count_setting_rows(db_path, set_id: str, key: str) -> int:
    conn = sqlite3.connect(str(db_path))
    try:
        row = conn.execute(
            "SELECT COUNT(*) FROM settings WHERE set_id = ? AND key = ?",
            (set_id, key),
        ).fetchone()
        return int(row[0] if row else 0)
    finally:
        conn.close()


def test_harness_usage_setting_visible_via_api(graph_db_env, test_client):
    payload = hus.normalize_codex_usage_payload({
        "source": "transcript",
        "updated_at": "2026-05-02T04:16:20.630Z",
        "plan_type": "pro",
        "limit_id": "codex",
        "windows": {
            "short": {
                "used_percent": 2.0,
                "window_minutes": 300,
                "resets_at": 1777709435,
            },
            "long": {
                "used_percent": 10.0,
                "window_minutes": 10080,
                "resets_at": 1777959419,
            },
        },
    })
    ops.upsert_by_key(
        hus.HARNESS_USAGE_SET_ID,
        hus.HARNESS_USAGE_SCHEMA_REVISION,
        hus.make_harness_usage_key("codex", "default"),
        payload,
     org=ops.CALLER_ORG)

    resp = test_client.get(f"/api/graph/settings/{hus.HARNESS_USAGE_SET_ID}")

    assert resp.status_code == 200
    members = resp.json()["members"]
    assert len(members) == 1
    assert members[0]["key"] == "codex:default"
    assert members[0]["payload"]["identity_label"] == "default"
    assert members[0]["payload"]["windows"]["short"]["used_percent"] == 2.0


def test_upsert_by_key_updates_existing_setting_in_place(graph_db_env):
    key = hus.make_harness_usage_key("codex", "default")
    payload = hus.normalize_codex_usage_payload({
        "source": "transcript",
        "updated_at": "2026-05-02T04:16:20.630Z",
        "plan_type": "pro",
        "limit_id": "codex",
        "windows": {
            "short": {
                "used_percent": 2.0,
                "window_minutes": 300,
                "resets_at": 1777709435,
            },
        },
    })

    first = ops.upsert_by_key(
        hus.HARNESS_USAGE_SET_ID,
        hus.HARNESS_USAGE_SCHEMA_REVISION,
        key,
        payload,
     org=ops.CALLER_ORG)
    second = ops.upsert_by_key(
        hus.HARNESS_USAGE_SET_ID,
        hus.HARNESS_USAGE_SCHEMA_REVISION,
        key,
        {**payload, "updated_at": "2026-05-02T04:17:20.630Z"},
     org=ops.CALLER_ORG)

    assert first == second
    assert _count_setting_rows(graph_db_env, hus.HARNESS_USAGE_SET_ID, key) == 1


def test_upsert_by_key_replaces_payload_in_place(graph_db_env):
    key = hus.make_harness_usage_key("codex", "default")
    payload = hus.normalize_codex_usage_payload({
        "source": "transcript",
        "updated_at": "2026-05-02T04:16:20.630Z",
        "plan_type": "pro",
        "limit_id": "codex",
        "windows": {
            "short": {
                "used_percent": 2.0,
                "window_minutes": 300,
                "resets_at": 1777709435,
            },
        },
    })

    ops.upsert_by_key(
        hus.HARNESS_USAGE_SET_ID,
        hus.HARNESS_USAGE_SCHEMA_REVISION,
        key,
        payload,
     org=ops.CALLER_ORG)
    ops.upsert_by_key(
        hus.HARNESS_USAGE_SET_ID,
        hus.HARNESS_USAGE_SCHEMA_REVISION,
        key,
        {
            **payload,
            "updated_at": "2026-05-02T04:25:20.630Z",
            "windows": {
                "short": {
                    "used_percent": 9.0,
                    "window_minutes": 300,
                    "resets_at": 1777709435,
                },
            },
        },
     org=ops.CALLER_ORG)

    assert _count_setting_rows(graph_db_env, hus.HARNESS_USAGE_SET_ID, key) == 1
    members = ops.read_set(hus.HARNESS_USAGE_SET_ID, org=ops.CALLER_ORG)
    assert members.members[0].payload["windows"]["short"]["used_percent"] == 9.0


def test_publish_codex_harness_usage_setting_writes_personal_once_when_unchanged(
    monkeypatch,
):
    row = {"harness": "codex"}
    state = {
        "kind": "rate_limits",
        "source": "transcript",
        "updated_at": "2026-05-02T21:01:00Z",
        "limit_id": "codex",
        "windows": {
            "short": {
                "used_percent": 4.0,
                "window_minutes": 300,
                "resets_at": 1777755350,
            },
        },
    }

    writes = []
    monkeypatch.setattr(
        session_monitor.graph_ops,
        "upsert_by_key",
        lambda set_id, schema_revision, key, payload, *, org, state="raw":
            writes.append({
                "set_id": set_id,
                "schema_revision": schema_revision,
                "key": key,
                "payload": payload,
                "org": org,
                "state": state,
            }) or "sid",
    )

    first = session_monitor._publish_codex_harness_usage_setting(row, state)
    second = session_monitor._publish_codex_harness_usage_setting(row, state)

    assert first is True
    assert second is False
    assert len(writes) == 1
    assert writes[0]["org"] == "personal"
    assert writes[0]["state"] == "raw"
    assert writes[0]["key"] == "codex:default"
    assert writes[0]["payload"]["windows"]["short"]["used_percent"] == 4.0


def test_publish_codex_harness_usage_setting_rewrites_changed_payload(monkeypatch):
    writes = []
    monkeypatch.setattr(
        session_monitor.graph_ops,
        "upsert_by_key",
        lambda set_id, schema_revision, key, payload, *, org, state="raw":
            (set_id == hus.HARNESS_USAGE_SET_ID and writes.append(payload)) or "sid",
    )
    state = {
        "kind": "rate_limits",
        "source": "transcript",
        "updated_at": "2026-05-02T21:01:00Z",
        "limit_id": "codex",
        "windows": {
            "short": {
                "used_percent": 4.0,
                "window_minutes": 300,
                "resets_at": 1777755350,
            },
        },
    }

    assert session_monitor._publish_codex_harness_usage_setting(
        {"harness": "codex"}, state,
    ) is True
    changed = {
        **state,
        "updated_at": "2026-05-02T21:02:00Z",
        "windows": {
            "short": {
                **state["windows"]["short"],
                "used_percent": 5.0,
            },
        },
    }
    assert session_monitor._publish_codex_harness_usage_setting(
        {"harness": "codex"}, changed,
    ) is True

    assert len(writes) == 2
    assert writes[1]["windows"]["short"]["used_percent"] == 5.0


def test_publish_codex_harness_usage_ignores_timestamp_only_refresh(monkeypatch):
    writes = []
    monkeypatch.setattr(
        session_monitor.graph_ops,
        "upsert_by_key",
        lambda *args, **kwargs: writes.append((args, kwargs)) or "sid",
    )
    state = {
        "kind": "rate_limits",
        "source": "transcript",
        "updated_at": "2026-05-02T21:01:00Z",
        "limit_id": "codex",
        "windows": {
            "short": {
                "used_percent": 4.0,
                "window_minutes": 300,
                "resets_at": 1777755350,
            },
        },
    }

    assert session_monitor._publish_codex_harness_usage_setting(
        {"harness": "codex"}, state,
    ) is True
    assert session_monitor._publish_codex_harness_usage_setting(
        {"harness": "codex"},
        {**state, "updated_at": "2026-05-02T21:02:00Z"},
    ) is False
    assert len(writes) == 1


def test_claude_harness_state_tracks_last_user_message_at():
    state = CLAUDE_HARNESS.extract_harness_state({
        "type": "user",
        "timestamp": "2026-05-02T21:00:00Z",
        "isSidechain": False,
        "message": {"role": "user", "content": "hello"},
    }, {})

    assert state == {"last_user_message_at": "2026-05-02T21:00:00Z"}


def test_codex_harness_state_preserves_last_user_message_at():
    state = CODEX_HARNESS.extract_harness_state({
        "type": "event_msg",
        "timestamp": "2026-05-02T21:00:00Z",
        "payload": {"type": "user_message", "message": "hello"},
    }, {})
    state = CODEX_HARNESS.extract_harness_state({
        "timestamp": "2026-05-02T21:01:00Z",
        "type": "event_msg",
        "payload": {
            "type": "token_count",
            "rate_limits": {
                "limit_id": "codex",
                "primary": {
                    "used_percent": 4.0,
                    "window_minutes": 300,
                    "resets_at": 1777755350,
                },
            },
        },
    }, state)

    assert state["last_user_message_at"] == "2026-05-02T21:00:00Z"
    assert state["windows"]["short"]["used_percent"] == 4.0


def _stub_fleet_gate(monkeypatch, *, allowed: bool = True) -> None:
    """Pin the singular-ownership gate the usage tick runs behind.

    Without this a test's result depends on whether the machine running it
    happens to be the Fleet tunnel-server, which is not a property of the
    code under test.
    """
    from types import SimpleNamespace
    from tools.network import fleet_tunnel_server

    monkeypatch.setattr(
        fleet_tunnel_server, "state",
        lambda: SimpleNamespace(
            allowed=allowed, managed=True,
            reason="selected" if allowed else "other-machine-selected",
        ),
    )


def test_publish_harness_usage_snapshot_collects_claude_but_writes_only_changes(
    monkeypatch,
):
    """auto-08n3f: the Claude path is decoupled from live sessions, so it
    runs every tick; auto-pojkz removed the session-signature dedup that
    used to gate codex alongside it.
    """
    writes: list[str] = []

    _stub_fleet_gate(monkeypatch)
    monkeypatch.setattr(server.dashboard_db, "get_live_sessions", lambda: [])
    monkeypatch.setattr(
        server,
        "_collect_claude_usage_payloads",
        lambda updated_at: [(
            "claude:org-X",
            hus.make_unavailable_usage_payload(
                harness="claude",
                identity_id="org-X",
                identity_label="org X",
                source="oauth_usage",
                note="test",
                updated_at=updated_at,
                account_id="org-X",
                alias="gmail",
            ),
        )],
    )
    monkeypatch.setattr(
        server.graph_ops,
        "upsert_by_key",
        lambda set_id, schema_revision, key, payload, org=None, state="raw": writes.append(key) or "sid",
    )
    monkeypatch.setattr(server, "operator_is_idle", lambda threshold_minutes=15: False)

    server._publish_harness_usage_snapshot()
    server._publish_harness_usage_snapshot()

    # Substrate enumeration still runs every tick, but timestamp-only refreshes
    # do not rewrite the Personal/raw Setting.
    assert writes == ["claude:org-X"]


# ── auto-pojkz: one Codex writer, reading-time clock, cold-row expiry ──


def _codex_state(*, updated_at: str, used_percent: float = 4.0) -> dict:
    return {
        "kind": "rate_limits",
        "source": "transcript",
        "updated_at": updated_at,
        "limit_id": "codex",
        "windows": {
            "long": {
                "used_percent": used_percent,
                "window_minutes": 10080,
                "resets_at": 1789409110,
            },
        },
    }


def test_codex_row_has_single_writer(monkeypatch):
    """The poller tick must not write a codex row at all: the session tail
    is the only Codex writer, so the two can no longer stamp one row with
    two different clocks."""
    writes: list[str] = []

    _stub_fleet_gate(monkeypatch)
    monkeypatch.setattr(server, "operator_is_idle", lambda threshold_minutes=15: False)
    monkeypatch.setattr(
        server.dashboard_db, "get_live_sessions",
        lambda: [{
            "tmux_name": "codex-a",
            "harness": "codex",
            "harness_state": json.dumps(_codex_state(updated_at="2026-09-07T20:00:00Z")),
        }],
    )
    monkeypatch.setattr(server, "_collect_claude_usage_payloads", lambda updated_at: [])
    monkeypatch.setattr(
        server.graph_ops, "upsert_by_key",
        lambda set_id, schema_revision, key, payload, org=None, state="raw":
            writes.append(key) or "sid",
    )

    server._publish_harness_usage_snapshot()

    assert writes == []
    assert not hasattr(server, "_collect_codex_usage_payloads")


def test_codex_updated_at_is_event_timestamp(monkeypatch):
    """The row's updated_at is when the reading was TAKEN, not when a tick
    happened to notice it."""
    writes: list[dict] = []
    monkeypatch.setattr(
        session_monitor.graph_ops, "upsert_by_key",
        lambda set_id, schema_revision, key, payload, *, org, state="raw":
            (set_id == hus.HARNESS_USAGE_SET_ID and writes.append(payload)) or "sid",
    )

    session_monitor._publish_codex_harness_usage_setting(
        {"harness": "codex"}, _codex_state(updated_at="2026-09-07T20:00:00Z"),
    )

    assert writes[0]["updated_at"] == "2026-09-07T20:00:00Z"


def test_codex_publishes_each_changed_reading_without_user_message(monkeypatch):
    """Codex rate limits advance on ASSISTANT turns, so a long autonomous run
    with no new user message must still publish every changed reading. The
    old last_user_message_at gate froze exactly this case."""
    writes: list[dict] = []
    monkeypatch.setattr(
        session_monitor.graph_ops, "upsert_by_key",
        lambda set_id, schema_revision, key, payload, *, org, state="raw":
            (set_id == hus.HARNESS_USAGE_SET_ID and writes.append(payload)) or "sid",
    )

    for pct, at in ((4.0, "2026-09-07T20:00:00Z"),
                    (5.0, "2026-09-07T20:05:00Z"),
                    (6.0, "2026-09-07T20:10:00Z")):
        session_monitor._publish_codex_harness_usage_setting(
            {"harness": "codex"}, _codex_state(updated_at=at, used_percent=pct),
        )

    assert [w["windows"]["long"]["used_percent"] for w in writes] == [4.0, 5.0, 6.0]


def test_codex_older_reading_never_overwrites_a_newer_one(monkeypatch):
    """Regression, observed live 2026-09-07 21:29Z: with the poller's
    freshest-across-sessions selection gone, two Codex sessions tailing their
    own transcripts flapped the shared row -- an 02:48 reading landed on top
    of a 21:27 one. The ordering now lives at the write."""
    writes: list[dict] = []
    monkeypatch.setattr(
        session_monitor.graph_ops, "upsert_by_key",
        lambda set_id, schema_revision, key, payload, *, org, state="raw":
            (set_id == hus.HARNESS_USAGE_SET_ID and writes.append(payload)) or "sid",
    )
    hus.clear_published_payload_cache()

    fresh = _codex_state(updated_at="2026-09-07T21:27:50.805Z", used_percent=1.0)
    stale = _codex_state(updated_at="2026-09-07T02:48:18.263Z", used_percent=16.0)

    assert session_monitor._publish_codex_harness_usage_setting(
        {"harness": "codex"}, fresh) is True
    assert session_monitor._publish_codex_harness_usage_setting(
        {"harness": "codex"}, stale) is False

    assert [w["updated_at"] for w in writes] == ["2026-09-07T21:27:50.805Z"]


def test_codex_newer_reading_still_publishes(monkeypatch):
    writes: list[dict] = []
    monkeypatch.setattr(
        session_monitor.graph_ops, "upsert_by_key",
        lambda set_id, schema_revision, key, payload, *, org, state="raw":
            (set_id == hus.HARNESS_USAGE_SET_ID and writes.append(payload)) or "sid",
    )
    hus.clear_published_payload_cache()

    for at, pct in (("2026-09-07T21:27:50.805Z", 1.0),
                    ("2026-09-07T21:30:08.297Z", 2.0)):
        session_monitor._publish_codex_harness_usage_setting(
            {"harness": "codex"}, _codex_state(updated_at=at, used_percent=pct))

    assert [w["windows"]["long"]["used_percent"] for w in writes] == [1.0, 2.0]


def test_reading_epoch_is_sub_second_precise():
    a = hus.reading_epoch({"updated_at": "2026-09-07T21:27:50.805Z"})
    b = hus.reading_epoch({"updated_at": "2026-09-07T21:27:50.806Z"})
    assert a is not None and b is not None and b > a
    assert hus.reading_epoch({"updated_at": "not-a-time"}) is None
    assert hus.reading_epoch({}) is None
    assert hus.reading_epoch(None) is None


def test_publish_if_newer_publishes_a_reading_with_no_timestamp(monkeypatch):
    """Nothing to order it by, so it is not silently dropped."""
    writes: list[str] = []
    hus.clear_published_payload_cache()
    hus.publish_if_newer(
        "codex:default",
        {"harness": "codex", "identity_id": "default", "identity_label": "d",
         "status": "ok", "source": "transcript", "windows": {}},
        upsert_by_key=lambda *a, **k: writes.append(a[2]) or "sid",
    )
    assert writes == ["codex:default"]


def _run_codex_expiry(monkeypatch, *, stored: dict | None, live_codex: bool):
    published: list[dict] = []
    monkeypatch.setattr(server, "_existing_usage_payload", lambda key: stored)
    monkeypatch.setattr(
        server.graph_ops, "upsert_by_key",
        lambda set_id, schema_revision, key, payload, org=None, state="raw":
            published.append(payload) or "sid",
    )
    hus.clear_published_payload_cache()
    rows = [{"tmux_name": "codex-a", "harness": "codex"}] if live_codex else []
    server._expire_cold_codex_usage_row(rows, updated_at="2026-09-07T21:00:00Z")
    return published


def _cold_codex_row(age_seconds: float, *, status: str = "ok") -> dict:
    import datetime as _dt
    taken = _dt.datetime.now(_dt.timezone.utc) - _dt.timedelta(seconds=age_seconds)
    return {
        "harness": "codex", "identity_id": "default", "identity_label": "default",
        "status": status, "source": "transcript", "plan_type": "pro",
        "updated_at": taken.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "windows": {"long": {"used_percent": 12.0, "window_minutes": 10080,
                             "resets_at": 1789409110}},
    }


def test_codex_cold_row_expires_after_three_intervals(monkeypatch):
    age = 3 * server._HARNESS_USAGE_POLL_INTERVAL + 60
    published = _run_codex_expiry(
        monkeypatch, stored=_cold_codex_row(age), live_codex=False,
    )

    assert len(published) == 1
    assert published[0]["status"] == "unavailable"
    assert published[0]["source"] == "transcript"
    assert "no Codex reading since" in published[0]["note"]
    # The last good reading survives in the note rather than vanishing.
    assert "long 12.0%" in published[0]["note"]


def test_codex_cold_row_survives_until_three_intervals(monkeypatch):
    age = 3 * server._HARNESS_USAGE_POLL_INTERVAL - 60
    assert _run_codex_expiry(
        monkeypatch, stored=_cold_codex_row(age), live_codex=False,
    ) == []


def test_codex_cold_row_not_expired_while_a_codex_session_is_live(monkeypatch):
    age = 3 * server._HARNESS_USAGE_POLL_INTERVAL + 60
    assert _run_codex_expiry(
        monkeypatch, stored=_cold_codex_row(age), live_codex=True,
    ) == []


def test_codex_cold_row_not_rewritten_when_already_unavailable(monkeypatch):
    age = 30 * server._HARNESS_USAGE_POLL_INTERVAL
    assert _run_codex_expiry(
        monkeypatch, stored=_cold_codex_row(age, status="unavailable"),
        live_codex=False,
    ) == []


def test_codex_cold_row_expiry_tolerates_a_missing_row(monkeypatch):
    assert _run_codex_expiry(monkeypatch, stored=None, live_codex=False) == []


def test_operator_is_idle_delegates_to_operator_activity(monkeypatch):
    calls = []

    class _FakeOperatorActivity:
        @staticmethod
        def is_idle(*, threshold):
            calls.append(threshold)
            return True

    monkeypatch.setattr("tools.graph.surface.OperatorActivity", _FakeOperatorActivity)

    assert server.operator_is_idle(threshold_minutes=15) is True
    assert len(calls) == 1
    assert int(calls[0].total_seconds()) == 900


def test_publish_harness_usage_snapshot_skips_when_operator_is_idle(monkeypatch):
    monkeypatch.setattr(server, "operator_is_idle", lambda threshold_minutes=15: True)
    monkeypatch.setattr(
        server.dashboard_db,
        "get_live_sessions",
        lambda: (_ for _ in ()).throw(AssertionError("poller should skip before reading sessions")),
    )

    server._publish_harness_usage_snapshot()


_ACCOUNTS: dict[str, "hv.Account"] = {}


@pytest.fixture(autouse=True)
def _accounts_in_the_vault(monkeypatch):
    """The collector reads Claude accounts from the vault; these tests
    describe them through the two install helpers below."""
    from tools.graph import harness_credentials as hv
    _ACCOUNTS.clear()
    monkeypatch.setattr(
        hv, "list_accounts",
        lambda harness, **kw: [a for a in _ACCOUNTS.values() if a.harness == harness],
    )
    yield
    _ACCOUNTS.clear()


def _account(org_uuid: str):
    from tools.graph import harness_credentials as hv
    return _ACCOUNTS.setdefault(org_uuid, hv.Account("claude", org_uuid))


def _install_credentials(graph_db_env, *, alias: str, org_uuid: str,
                         access_token: str = "fake-access") -> None:
    """One Claude account with an OAuth bundle and its labels — what the
    install command and the Getting Started scan seal (record v16 §10.9)."""
    acct = _account(org_uuid)
    acct.apply({
        "alias": alias, "org_name": f"{alias}-org", "email": f"{alias}@example.com",
        "access": access_token, "refresh": f"refresh-{alias}",
        "expires": "9999999999999", "scopes": "user:profile",
    })


def test_collect_claude_usage_writes_one_row_per_credential(graph_db_env, monkeypatch):
    """auto-08n3f: substrate-backed enumeration. Each
    ``dashboard.claude.credentials`` row produces one harness-usage row,
    keyed by the bare ``claude:<uuid>`` (no alias suffix)."""
    _install_credentials(graph_db_env, alias="default",
                         org_uuid="org-DEFAULT", access_token="tok-default")
    _install_credentials(graph_db_env, alias="primary",
                         org_uuid="org-PRIMARY", access_token="tok-primary")

    fetch_calls: list[str] = []

    def _fake_fetch(token):
        fetch_calls.append(token)
        return 200, dict(_PROBE_HEADERS_200)

    monkeypatch.setattr(server, "_fetch_claude_usage_probe", _fake_fetch)

    payloads = server._collect_claude_usage_payloads("2026-05-04T13:00:00Z")

    assert sorted(fetch_calls) == ["tok-default", "tok-primary"]
    keys = [k for k, _ in payloads]
    assert keys == sorted([
        "claude:org-DEFAULT",
        "claude:org-PRIMARY",
    ])
    by_alias = {p["alias"]: p for _, p in payloads}
    assert by_alias["default"]["account_id"] == "org-DEFAULT"
    assert by_alias["primary"]["account_id"] == "org-PRIMARY"


def test_collect_claude_usage_returns_nothing_when_no_credentials(
    graph_db_env, monkeypatch,
):
    monkeypatch.setattr(
        server,
        "_fetch_claude_usage_probe",
        lambda token: (_ for _ in ()).throw(AssertionError("must not call OAuth")),
    )

    payloads = server._collect_claude_usage_payloads("2026-05-04T13:00:00Z")

    assert payloads == []


def test_collect_claude_usage_writes_unavailable_on_failure(
    graph_db_env, monkeypatch,
):
    """One credential's /usage call failing produces an
    ``unavailable``-status row for that org while other credentials
    still get an ``ok`` row."""
    _install_credentials(graph_db_env, alias="default",
                         org_uuid="org-DEFAULT", access_token="tok-default")
    _install_credentials(graph_db_env, alias="primary",
                         org_uuid="org-PRIMARY", access_token="tok-primary")

    def _fake_fetch(token):
        if token == "tok-default":
            raise RuntimeError("Claude usage API returned HTTP 401")
        return 200, dict(_PROBE_HEADERS_200)

    monkeypatch.setattr(server, "_fetch_claude_usage_probe", _fake_fetch)

    payloads = dict(
        server._collect_claude_usage_payloads("2026-05-04T13:00:00Z"),
    )

    assert set(payloads) == {"claude:org-DEFAULT", "claude:org-PRIMARY"}
    assert payloads["claude:org-DEFAULT"]["status"] == "unavailable"
    assert "HTTP 401" in (payloads["claude:org-DEFAULT"].get("note") or "")
    assert payloads["claude:org-DEFAULT"]["account_id"] == "org-DEFAULT"
    assert payloads["claude:org-PRIMARY"]["status"] == "ok"


def test_collect_claude_usage_no_session_dependency(graph_db_env, monkeypatch):
    """Acceptance criterion: poller works with zero live sessions.

    The substrate-backed enumeration is decoupled from
    ``tmux_sessions`` entirely, so handing in ``rows=[]`` still
    produces telemetry."""
    _install_credentials(graph_db_env, alias="default",
                         org_uuid="org-X", access_token="tok-default")
    monkeypatch.setattr(
        server,
        "_fetch_claude_usage_probe",
        lambda token: (200, dict(_PROBE_HEADERS_200)),
    )

    payloads = server._collect_claude_usage_payloads("2026-05-04T13:00:00Z")

    keys = [k for k, _ in payloads]
    assert keys == ["claude:org-X"]


def _install_setup_token(graph_db_env, *, org_uuid: str, raw_key: str) -> None:
    """A freshly minted setup token on the account, so the probe path reads it."""
    from datetime import datetime, timezone
    acct = _account(org_uuid)
    acct.apply({"setup": raw_key,
                "setup_minted_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")})


_PROBE_HEADERS_200 = {
    "anthropic-ratelimit-unified-5h-utilization": "0.06",
    "anthropic-ratelimit-unified-5h-reset": "1788210000",
    "anthropic-ratelimit-unified-5h-status": "allowed",
    "anthropic-ratelimit-unified-7d-utilization": "0.82",
    "anthropic-ratelimit-unified-7d-reset": "1788274800",
    "anthropic-ratelimit-unified-7d-status": "allowed_warning",
    "anthropic-ratelimit-unified-status": "allowed_warning",
    "anthropic-organization-id": "org-X",
}


# ── auto-r5wlw: usage from the setup-token probe ───────────────


def test_probe_headers_parse_200():
    payload = hus.normalize_claude_probe_headers(
        _PROBE_HEADERS_200, http_status=200, org_id="org-X",
        updated_at="2026-09-07T20:00:00Z", alias="gmail",
    )
    assert payload["status"] == "ok"
    assert payload["source"] == "probe_headers"
    assert payload["identity_id"] == "org-X"
    assert payload["alias"] == "gmail"
    assert payload["rate_limit_reached_type"] is None
    assert payload["windows"]["short"] == {
        "used_percent": 6.0, "window_minutes": 300, "resets_at": 1788210000,
    }
    assert payload["windows"]["long"] == {
        "used_percent": 82.0, "window_minutes": 10080, "resets_at": 1788274800,
    }


def test_probe_headers_parse_429_marks_exhausted():
    headers = dict(_PROBE_HEADERS_200)
    headers["anthropic-ratelimit-unified-5h-utilization"] = "1.0"
    headers["anthropic-ratelimit-unified-status"] = "rejected"
    payload = hus.normalize_claude_probe_headers(
        headers, http_status=429, org_id="org-X",
        updated_at="2026-09-07T20:00:00Z",
    )
    assert payload["status"] == "ok"
    assert payload["rate_limit_reached_type"] == "rejected"
    assert hus.is_exhausted(payload, now_epoch=1788200000)


def test_probe_missing_headers_is_failure():
    assert hus.normalize_claude_probe_headers(
        {"content-type": "application/json"}, http_status=200, org_id="org-X",
        updated_at="2026-09-07T20:00:00Z",
    ) is None


def test_collect_claude_usage_probes_each_setup_token_row(graph_db_env, monkeypatch):
    _install_setup_token(graph_db_env, org_uuid="org-A", raw_key="sk-ant-oat01-A")
    _install_setup_token(graph_db_env, org_uuid="org-B", raw_key="sk-ant-oat01-B")
    probed: list[str] = []
    monkeypatch.setattr(
        server, "_fetch_claude_usage_probe",
        lambda token: probed.append(token) or (200, _PROBE_HEADERS_200),
    )

    payloads = dict(server._collect_claude_usage_payloads("2026-09-07T20:00:00Z"))

    assert sorted(probed) == ["sk-ant-oat01-A", "sk-ant-oat01-B"]
    assert set(payloads) == {"claude:org-A", "claude:org-B"}
    assert all(p["source"] == "probe_headers" for p in payloads.values())
    assert payloads["claude:org-A"]["account_id"] == "org-A"


def test_collect_claude_usage_joins_alias_from_credentials(graph_db_env, monkeypatch):
    """The probe row needs no bundle, but an existing credentials row with the
    same org key lends its alias -- and its dead refresh token changes nothing."""
    _install_setup_token(graph_db_env, org_uuid="org-X", raw_key="sk-ant-oat01-X")
    _install_credentials(graph_db_env, alias="gmail", org_uuid="org-X",
                         access_token="tok-expired-bundle")
    monkeypatch.setattr(
        server, "_fetch_claude_usage_probe",
        lambda token: (200, _PROBE_HEADERS_200) if token == "sk-ant-oat01-X"
        else (_ for _ in ()).throw(AssertionError("a fresh setup token is probed first")),
    )

    payloads = dict(server._collect_claude_usage_payloads("2026-09-07T20:00:00Z"))

    assert payloads["claude:org-X"]["alias"] == "gmail"
    assert payloads["claude:org-X"]["status"] == "ok"


def test_collect_claude_usage_probe_failure_keeps_valid_reading(graph_db_env, monkeypatch):
    import time as _time

    _install_setup_token(graph_db_env, org_uuid="org-X", raw_key="sk-ant-oat01-X")
    now = int(_time.time())
    stored = _stored_reading("2026-09-06T19:52:30Z", long_resets_at=now + 20 * 3600)
    monkeypatch.setattr(server, "_existing_usage_payload", lambda key: stored)
    monkeypatch.setattr(
        server, "_fetch_claude_usage_probe",
        lambda token: (_ for _ in ()).throw(RuntimeError("Claude usage probe failed: URLError")),
    )

    payloads = dict(server._collect_claude_usage_payloads("2026-09-07T20:00:00Z"))

    assert payloads == {}


def test_collect_claude_usage_probe_failure_writes_unavailable_when_no_valid_reading(
    graph_db_env, monkeypatch,
):
    _install_setup_token(graph_db_env, org_uuid="org-X", raw_key="sk-ant-oat01-X")
    monkeypatch.setattr(server, "_existing_usage_payload", lambda key: None)
    monkeypatch.setattr(
        server, "_fetch_claude_usage_probe",
        lambda token: (_ for _ in ()).throw(RuntimeError("Claude usage probe returned HTTP 401")),
    )

    payloads = dict(server._collect_claude_usage_payloads("2026-09-07T20:00:00Z"))

    row = payloads["claude:org-X"]
    assert row["status"] == "unavailable"
    assert row["source"] == "probe_headers"
    assert "HTTP 401" in row["note"]


def test_collect_claude_usage_probes_the_access_token_without_a_setup_token(
    graph_db_env, monkeypatch,
):
    """auto-n9tdh: the probe runs on whichever token the account holds; the
    legacy /api/oauth/usage path is gone."""
    _install_credentials(graph_db_env, alias="fresh", org_uuid="org-N",
                         access_token="tok-N")
    probed: list[str] = []
    monkeypatch.setattr(
        server, "_fetch_claude_usage_probe",
        lambda token: probed.append(token) or (200, dict(_PROBE_HEADERS_200)),
    )

    payloads = dict(server._collect_claude_usage_payloads("2026-09-07T20:00:00Z"))

    assert probed == ["tok-N"]
    assert payloads["claude:org-N"]["source"] == "probe_headers"


def _snapshot_with_fleet_gate(monkeypatch, *, allowed: bool) -> list[str]:
    claude_runs: list[str] = []
    _stub_fleet_gate(monkeypatch, allowed=allowed)
    monkeypatch.setattr(server.dashboard_db, "get_live_sessions", lambda: [])
    monkeypatch.setattr(server, "operator_is_idle", lambda threshold_minutes=15: False)
    monkeypatch.setattr(server, "_expire_cold_codex_usage_row",
                        lambda rows, *, updated_at: None)
    monkeypatch.setattr(
        server, "_publish_claude_harness_usage_unconditional",
        lambda updated_at: claude_runs.append(updated_at),
    )
    server._publish_harness_usage_snapshot()
    return claude_runs


def test_publish_snapshot_skips_claude_when_fleet_gate_denies(monkeypatch):
    assert _snapshot_with_fleet_gate(monkeypatch, allowed=False) == []


def test_publish_snapshot_runs_claude_when_fleet_gate_allows(monkeypatch):
    assert len(_snapshot_with_fleet_gate(monkeypatch, allowed=True)) == 1


def test_fetch_claude_usage_probe_returns_headers_on_429(monkeypatch):
    import email.message
    from urllib import error as urllib_error

    hdrs = email.message.Message()
    for k, v in _PROBE_HEADERS_200.items():
        hdrs[k] = v

    def _raise(req, timeout=0):
        raise urllib_error.HTTPError(req.full_url, 429, "Too Many Requests", hdrs, None)

    monkeypatch.setattr(server.urllib_request, "urlopen", _raise)
    status, headers = server._fetch_claude_usage_probe("sk-ant-oat01-test")
    assert status == 429
    assert headers["anthropic-ratelimit-unified-7d-utilization"] == "0.82"


def _stored_reading(updated_at: str, *, long_resets_at: int) -> dict:
    """A persisted ok reading whose 7d window is still open."""
    return {
        "harness": "claude", "identity_id": "org-X", "status": "ok",
        "source": "oauth_usage", "updated_at": updated_at,
        "windows": {
            "short": {"used_percent": 74.0, "window_minutes": 300,
                      "resets_at": long_resets_at - 6 * 86400},
            "long": {"used_percent": 48.0, "window_minutes": 10080,
                     "resets_at": long_resets_at},
        },
    }


def test_collect_claude_usage_refetches_when_stored_reading_is_older_than_interval(
    graph_db_env, monkeypatch,
):
    """Regression for 2026-09-06: skipping the /usage call while the stored
    reading was merely *valid* (7d window not yet reset) froze both accounts
    at one reading for the entire week. Validity is a lower bound for the
    strip to keep showing; it is not a reason to stop polling."""
    import datetime as _dt
    import time as _time

    _install_credentials(graph_db_env, alias="default",
                         org_uuid="org-X", access_token="tok-default")
    now = int(_time.time())
    taken = _dt.datetime.fromtimestamp(now - 23 * 3600, _dt.timezone.utc)
    stored = _stored_reading(taken.strftime("%Y-%m-%dT%H:%M:%SZ"),
                             long_resets_at=now + 20 * 3600)
    assert hus.reading_still_valid(stored, now_epoch=now)
    monkeypatch.setattr(server, "_existing_usage_payload", lambda key: stored)

    fetch_calls: list[str] = []

    def _fake_fetch(token):
        fetch_calls.append(token)
        return 200, dict(_PROBE_HEADERS_200)

    monkeypatch.setattr(server, "_fetch_claude_usage_probe", _fake_fetch)

    payloads = server._collect_claude_usage_payloads("2026-09-07T19:00:00Z")

    assert fetch_calls == ["tok-default"]
    assert [k for k, _ in payloads] == ["claude:org-X"]


def test_collect_claude_usage_skips_fetch_when_stored_reading_is_fresh(
    graph_db_env, monkeypatch,
):
    """The restart-storm guard: a reading younger than one poll interval is
    reused rather than re-fetched."""
    import datetime as _dt
    import time as _time

    _install_credentials(graph_db_env, alias="default",
                         org_uuid="org-X", access_token="tok-default")
    now = int(_time.time())
    taken = _dt.datetime.fromtimestamp(now - 60, _dt.timezone.utc)
    stored = _stored_reading(taken.strftime("%Y-%m-%dT%H:%M:%SZ"),
                             long_resets_at=now + 20 * 3600)
    monkeypatch.setattr(server, "_existing_usage_payload", lambda key: stored)
    monkeypatch.setattr(
        server, "_fetch_claude_usage_probe",
        lambda token: (_ for _ in ()).throw(AssertionError("must not call /usage")),
    )

    payloads = server._collect_claude_usage_payloads("2026-09-07T19:00:00Z")

    assert payloads == []


def test_reading_is_fresh_is_age_based_not_validity_based():
    now = 1_788_808_743
    recent = {"status": "ok", "updated_at": "2026-09-07T19:10:00Z",
              "windows": {"long": {"resets_at": now + 86400}}}
    old = {"status": "ok", "updated_at": "2026-09-06T19:52:30Z",
           "windows": {"long": {"resets_at": now + 86400}}}
    assert hus.reading_is_fresh(recent, max_age_seconds=900, now_epoch=now)
    assert not hus.reading_is_fresh(old, max_age_seconds=900, now_epoch=now)
    assert hus.reading_still_valid(old, now_epoch=now)
    unavailable = dict(recent, status="unavailable")
    assert not hus.reading_is_fresh(unavailable, max_age_seconds=900, now_epoch=now)
    assert not hus.reading_is_fresh(None, max_age_seconds=900, now_epoch=now)
    assert not hus.reading_is_fresh({"status": "ok"}, max_age_seconds=900, now_epoch=now)


# ── auto-10lsv: declarative schema migration ───────────────────


def test_schema_migration_declarative_field_metadata():
    """Acceptance criterion #2: ``graph set schema dashboard.harness.usage``
    prints the declared field set with descriptions."""
    schema = hus.DashboardHarnessUsageV1
    meta = schema._field_metadata
    # The full set of declared fields (no quietly-inherited ``set_id``
    # / ``schema_revision`` leakage).
    expected_fields = {
        "harness", "identity_id", "identity_label", "alias", "account_id",
        "status", "source", "updated_at", "plan_type", "tier", "limit_id",
        "limit_name", "rate_limit_reached_type", "note", "windows", "spend",
    }
    assert set(meta.keys()) == expected_fields
    # Required fields carry descriptions.
    assert meta["harness"]["required"] is True
    assert meta["harness"]["enum"] == ["claude", "codex", "grok", "openrouter"]
    assert "Harness this row reports for" in meta["harness"]["description"]
    # ``alias`` is optional with a None default so the launcher can omit it
    # for legacy compat paths.
    assert meta["alias"].get("required") is not True
    assert meta["alias"]["type"] == "string"
    # The exported JSON schema carries the same shape.
    exported = schema.export_json_schema()
    assert exported["set_id"] == hus.HARNESS_USAGE_SET_ID
    assert "alias" in exported["properties"]
    assert exported["properties"]["alias"]["description"]


def test_schema_migration_accepts_alias_field():
    """Acceptance criterion #7 (positive): payload with alias='primary' validates."""
    payload = hus.normalize_claude_probe_headers(
        dict(_PROBE_HEADERS_200), http_status=200, org_id="org-uuid-XYZ",
        updated_at="2026-05-04T13:00:00Z", alias="primary",
    )
    # No exception → schema accepts the new field.
    hus.DashboardHarnessUsageV1.validate(payload)
    assert payload["alias"] == "primary"


def test_schema_migration_rejects_unknown_field():
    """Acceptance criterion #7 (negative): unknown field → SchemaValidationError."""
    from tools.graph.schemas.registry import SchemaValidationError

    payload = hus.normalize_claude_probe_headers(
        dict(_PROBE_HEADERS_200), http_status=200, org_id="org-uuid-XYZ",
        updated_at="2026-05-04T13:00:00Z", alias="primary",
    )
    payload["unknown_field"] = "boom"
    with pytest.raises(SchemaValidationError):
        hus.DashboardHarnessUsageV1.validate(payload)


def test_schema_migration_rejects_missing_required_field():
    from tools.graph.schemas.registry import SchemaValidationError

    payload = hus.normalize_claude_probe_headers(
        dict(_PROBE_HEADERS_200), http_status=200, org_id="org-uuid-XYZ",
        updated_at="2026-05-04T13:00:00Z",
    )
    del payload["harness"]
    with pytest.raises(SchemaValidationError):
        hus.DashboardHarnessUsageV1.validate(payload)


def test_schema_migration_rejects_invalid_enum_value():
    from tools.graph.schemas.registry import SchemaValidationError

    payload = hus.normalize_claude_probe_headers(
        dict(_PROBE_HEADERS_200), http_status=200, org_id="org-uuid-XYZ",
        updated_at="2026-05-04T13:00:00Z",
    )
    payload["harness"] = "definitely-not-a-real-harness"
    with pytest.raises(SchemaValidationError):
        hus.DashboardHarnessUsageV1.validate(payload)


def test_schema_migration_preserves_existing_window_substructure():
    from tools.graph.schemas.registry import SchemaValidationError

    payload = hus.normalize_claude_probe_headers(
        dict(_PROBE_HEADERS_200), http_status=200, org_id="org-uuid-XYZ",
        updated_at="2026-05-04T13:00:00Z",
    )
    payload["windows"]["short"]["unexpected_subfield"] = "boom"
    with pytest.raises(SchemaValidationError):
        hus.DashboardHarnessUsageV1.validate(payload)


@pytest.mark.probe_switch
def test_nothing_is_sent_to_anthropic_unless_the_operator_switched_it_on(graph_db_env, monkeypatch):
    """A new installation has no row: no request, and a row that says it is
    switched off, not that a reading failed. With the row, it is read."""
    from tools.graph.settings_ops import upsert_by_key

    _install_credentials(graph_db_env, alias="default", org_uuid="org-X", access_token="tok")
    sent: list[str] = []
    monkeypatch.setattr(server, "_fetch_claude_usage_probe",
                        lambda token: sent.append(token) or (200, dict(_PROBE_HEADERS_200)))

    off = dict(server._collect_claude_usage_payloads("2026-05-04T13:00:00Z"))["claude:org-X"]
    assert sent == []
    assert (off["status"], off["note"], off["windows"]) == ("unavailable", hus.USAGE_PROBE_OFF_NOTE, {})
    hus.DashboardHarnessUsageV1.validate(off)

    upsert_by_key(hus.USAGE_PROBE_SET_ID, hus.USAGE_PROBE_REVISION, hus.USAGE_PROBE_KEY,
                  {"claude": True}, org=hus.HARNESS_USAGE_ORG)
    on = dict(server._collect_claude_usage_payloads("2026-05-04T13:00:00Z"))["claude:org-X"]
    assert sent == ["tok"] and on["status"] == "ok"


@pytest.mark.probe_switch
def test_switching_off_keeps_a_reading_until_its_window_resets(graph_db_env, monkeypatch):
    _install_credentials(graph_db_env, alias="default", org_uuid="org-X", access_token="tok")
    monkeypatch.setattr(server, "_fetch_claude_usage_probe",
                        lambda token: (_ for _ in ()).throw(AssertionError("must not send")))
    monkeypatch.setattr(hus, "reading_still_valid", lambda payload: True)
    assert server._collect_claude_usage_payloads("2026-05-04T13:00:00Z") == []


def _of_a_week(used, at, *, ends="2026-12-29T12:00:00Z", **more):
    return {"harness": "claude", "identity_id": "o1", "identity_label": "org o1", "status": "ok", "source": "probe_headers",
            "updated_at": at, "windows": {"long": {"used_percent": used, "window_minutes": 10080, "resets_at": hus.iso_to_epoch_seconds(ends), **more}}}


def test_a_week_whose_use_falls_says_when_and_to_how_much():
    morning, noon, later = "2026-12-24T06:00:00Z", "2026-12-24T12:00:00Z", "2026-12-24T18:00:00Z"
    fell = {"fell_at": hus.iso_to_epoch_seconds(noon), "fell_to": 10.0}
    long = lambda p: p["windows"]["long"]  # noqa: E731
    first = hus.with_fall(_of_a_week(10.0, noon), _of_a_week(80.0, morning))
    assert fell.items() <= long(first).items()
    hus.DashboardHarnessUsageV1.validate(first)
    assert fell.items() <= long(hus.with_fall(_of_a_week(20.0, later), first)).items()           # and keeps it
    assert hus.with_fall(_of_a_week(78.0, noon), _of_a_week(80.0, morning)) == _of_a_week(78.0, noon)     # two sessions, a little apart
    assert hus.with_fall(_of_a_week(90.0, noon), _of_a_week(80.0, morning)) == _of_a_week(90.0, noon)
    new_week = _of_a_week(1.0, "2026-12-29T12:05:00Z", ends="2027-01-05T12:00:00Z")
    assert hus.with_fall(new_week, first) == new_week
    assert hus.with_fall(first, None) == first and hus.with_fall({"windows": {}}, first) == {"windows": {}}


def test_a_published_reading_is_held_against_the_stored_one(monkeypatch):
    from tools.graph import settings_ops
    monkeypatch.setattr(settings_ops, "read_set_key", lambda *a, **k: {"payload": _of_a_week(80.0, "2026-12-24T06:00:00Z")})
    written = []
    hus.clear_published_payload_cache()
    hus.publish_if_newer("claude:o1", _of_a_week(10.0, "2026-12-24T12:00:00Z"), upsert_by_key=lambda *a, **k: a[0] == hus.HARNESS_USAGE_SET_ID and written.append(a[3]))
    assert written[0]["windows"]["long"]["fell_to"] == 10.0

    def broken(*a, **k):
        raise OSError("locked")
    monkeypatch.setattr(settings_ops, "read_set_key", broken)
    hus.publish_if_newer("claude:o1", _of_a_week(11.0, "2026-12-24T12:05:00Z"), upsert_by_key=lambda *a, **k: a[0] == hus.HARNESS_USAGE_SET_ID and written.append(a[3]))
    assert len(written) == 2


def test_each_changed_percentage_is_kept_beside_the_reading(monkeypatch):
    from tools.graph import settings_ops
    rows = {}
    monkeypatch.setattr(settings_ops, "read_set_key", lambda set_id, key, **k: {"payload": rows[set_id, key]} if (set_id, key) in rows else None)
    hus.clear_published_payload_cache()

    def publish(used, at, **more):
        return hus.publish_if_newer("claude:o1", {**_of_a_week(used, at), **more}, upsert_by_key=lambda set_id, rev, key, payload, **k: rows.__setitem__((set_id, key), payload))
    publish(40.0, "2026-12-24T06:00:00Z"), publish(40.0, "2026-12-24T06:15:00Z", plan_type="max"), publish(42.0, "2026-12-24T06:30:00Z"), publish(1.0, "2026-12-24T06:45:00Z")
    assert [p["used_percent"] for p in hus.history_of("claude:o1")] == [40.0, 42.0, 1.0]
    hus.DashboardHarnessUsageHistoryV1.validate(rows[hus.HARNESS_USAGE_HISTORY_SET_ID, "claude:o1"])
    publish(2.0, "2026-12-24T07:00:00Z", status="unavailable")
    publish(3.0, "2026-12-24T07:15:00.100Z"), publish(4.0, "2026-12-24T07:15:00.900Z")                  # as Codex sessions do
    assert [p["used_percent"] for p in hus.history_of("claude:o1")] == [40.0, 42.0, 1.0, 4.0]
    hus.DashboardHarnessUsageHistoryV1.validate(rows[hus.HARNESS_USAGE_HISTORY_SET_ID, "claude:o1"])
    assert len(hus.history_of("claude:o1")) == 4 and hus.history_of("claude:other") == []
