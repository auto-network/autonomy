"""Session groups — the Session Board's columns (bead auto-q9y6e.2).

A group is a shared record: agents write it from `graph group`, the operator
writes it by dragging a card, and both land in the Settings set
dashboard.session.group in the operator's personal store (session_board_settings).
Two layers are pinned here:

* the record helpers against an isolated personal store (schema, one group
  per session, dissolve releases members, the layout member), and
* the HTTP API through the booted test app (create/update/dissolve, the
  per-session membership write, and the registry projection that the
  session store and the board read).
"""

import time

import pytest

# Imported at collection time so the two schemas are in the registry before
# the per-test registry snapshot is taken (conftest restores that snapshot
# after every test, which would drop a registration made inside a fixture).
from tools.dashboard import session_board_settings  # noqa: E402


# ── The Settings record ─────────────────────────────────────────────────

@pytest.fixture
def board_settings(tmp_path, monkeypatch):
    """session_board_settings against an isolated personal store (beside a temp orgs dir).

    tools.graph.db pools open handles in a module-level dict keyed by path, so
    a handle opened against this temp store outlives the fixture and the next
    module in the same xdist worker keeps reading a directory that is gone.
    Drop anything this test pooled on the way out.
    """
    from tools.graph import db as graph_db
    before = set(graph_db._CONNECTION_POOL)
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    try:
        yield session_board_settings
    finally:
        for key in list(graph_db._CONNECTION_POOL):
            if key in before:
                continue
            handle = graph_db._CONNECTION_POOL.pop(key, None)
            try:
                if handle is not None and hasattr(handle, "close"):
                    handle.close()
            except Exception:
                pass


class TestGroupRecord:
    def test_schemas_are_registered(self):
        from tools.graph.schemas.registry import SCHEMAS
        assert "dashboard.session.group#1" in SCHEMAS and "dashboard.session.board.layout#1" in SCHEMAS

    def test_upsert_get_list(self, board_settings):
        s = board_settings
        g = s.upsert_group("deploy", {"name": "Registry deploy lane", "color": "#f59e0b", "refs": ["bead:auto-x"]}, created_by="auto-a")
        assert g["slug"] == "deploy" and g["name"] == "Registry deploy lane" and g["refs"] == ["bead:auto-x"]
        assert g["created_by"] == "auto-a" and g["members"] == []
        g2 = s.upsert_group("deploy", {"why": "one effort"})
        assert g2["name"] == "Registry deploy lane" and g2["why"] == "one effort"
        assert [x["slug"] for x in s.list_groups()] == ["deploy"]
        assert s.group_summaries()["deploy"]["color"] == "#f59e0b"
        assert s.get_group("nope") is None

    def test_membership_is_one_group_per_session(self, board_settings):
        s = board_settings
        s.upsert_group("a", {"name": "A"}); s.upsert_group("b", {"name": "B"})
        s.set_session_group("auto-a", "a", "crypto", "self")
        idx = s.session_group_index()
        assert idx["auto-a"]["group_id"] == "a" and idx["auto-a"]["group_tab"] == "crypto" and idx["auto-a"]["group"]["name"] == "A"
        s.set_session_group("auto-a", "b", "t", "operator")
        assert s.get_group("a") is None and s.group_members("b", live_only=False) == ["auto-a"]
        s.set_session_group("auto-a", None)
        assert "auto-a" not in s.session_group_index()

    def test_a_group_its_last_session_leaves_is_dissolved(self, board_settings):
        """Kept, an emptied group is a row no board column shows and nothing
        removes: 47 of them had piled up in the operator's record."""
        s = board_settings
        s.upsert_group("a", {"name": "A"}); s.upsert_group("b", {"name": "B"})
        s.set_session_group("auto-a", "a"); s.set_session_group("auto-b", "a")
        s.set_session_group("auto-a", "b")
        assert s.get_group("a") is not None                 # auto-b is still there
        s.set_session_group("auto-b", None)
        assert s.get_group("a") is None
        s.upsert_group("c", {"name": "C"})                  # created empty, never joined: kept
        s.set_session_group("auto-a", None)
        assert s.get_group("c") is not None and s.get_group("b") is None

    def test_restart_keeps_the_group_and_a_long_ended_member_leaves(self, board_settings, monkeypatch):
        """Restart passes through ENDED and a resumed session returns to its
        column, so ending does not release a session. A member ended longer
        than the TTL does leave, and the group it empties is dissolved."""
        from tools.dashboard.dao import dashboard_db
        s = board_settings
        here, there = "a" * 64, "b" * 64
        now = 1_000_000_000.0
        monkeypatch.setattr(s, "_local_pub", lambda: here)
        rows = {
            "auto-restarted": {"state": "ACTIVE", "is_live": 1},
            "auto-ended-yesterday": {"state": "ENDED", "ended_at": now - 86400},
            "auto-ended-long-ago": {"state": "ENDED", "ended_at": now - s.ENDED_MEMBER_TTL_S - 1},
        }
        monkeypatch.setattr(dashboard_db, "get_session", lambda n: dict(rows[n], tmux_name=n) if n in rows else None)
        s.upsert_group("lane", {"name": "Lane"}); s.upsert_group("old", {"name": "Old"})
        for name in ("auto-restarted", "auto-ended-yesterday"):
            s.set_session_group(name, "lane")
        s.set_session_group("auto-ended-long-ago", "old")
        s.set_session_group(f"auto-elsewhere@{there}", "old")   # another machine's: not judged here
        assert s.prune_ended_members(now=now) == 1
        assert s.group_members("lane", live_only=False) == [f"auto-restarted@{here}", f"auto-ended-yesterday@{here}"]
        assert s.group_members("old", live_only=False) == [f"auto-elsewhere@{there}"]
        s.set_session_group(f"auto-elsewhere@{there}", None)
        assert s.get_group("old") is None

    def test_dissolve_releases_members(self, board_settings):
        s = board_settings
        s.upsert_group("lane", {"name": "Lane"})
        s.set_session_group("auto-a", "lane", "", "self"); s.set_session_group("auto-b", "lane", "", "self")
        assert s.group_members("lane", live_only=False) == ["auto-a", "auto-b"]
        assert s.delete_group("lane") == 2
        assert s.get_group("lane") is None and s.session_group_index() == {}

    def test_a_session_placed_from_another_machine_is_found_where_it_runs(self, board_settings, monkeypatch):
        """The record replicates, so a member must name its session the same
        way everywhere. The operator on Home drags SJC's card, which Home
        addresses as name@<SJC key>; SJC looks its own session up by tmux
        name. Before members were keyed, SJC found nothing and the card came
        back ungrouped."""
        s = board_settings
        home, sjc = "a" * 64, "b" * 64
        s.upsert_group("lane", {"name": "Lane"})
        monkeypatch.setattr(s, "_local_pub", lambda: home)
        s.set_session_group(f"auto-s@{sjc}", "lane", "", "operator")
        s.set_session_group("auto-h", "lane", "", "operator")
        assert s.group_members("lane", live_only=False) == [f"auto-s@{sjc}", f"auto-h@{home}"]
        monkeypatch.setattr(s, "_local_pub", lambda: sjc)
        assert s.session_group_index()[s.session_key("auto-s")]["group_id"] == "lane"
        monkeypatch.setattr(s, "_live_session_names", lambda: {"auto-s"})
        assert s.group_members("lane") == ["auto-s"]   # the local tmux names a delivery reaches
        s.set_session_group("auto-s", None)             # leaving by tmux name removes the same member
        assert s.group_members("lane", live_only=False) == [f"auto-h@{home}"]

    def test_a_machine_named_by_display_name_is_stored_by_key(self, board_settings, monkeypatch):
        from tools.dashboard import session_control_client
        s = board_settings
        sjc = "b" * 64
        monkeypatch.setattr(session_control_client, "resolve_machine",
                            lambda name: sjc if name.lower() == "sjc" else None)
        assert s.session_key("auto-s@SJC") == f"auto-s@{sjc}"
        assert s.session_key("auto-s@nowhere") == "auto-s@nowhere"

    def test_bare_names_are_upgraded_by_the_machine_that_runs_them(self, board_settings, monkeypatch):
        from tools.dashboard.dao import dashboard_db
        s = board_settings
        sjc = "b" * 64
        monkeypatch.setattr(s, "_legacy_checked", set())
        s._write("lane", {"name": "Lane", "members": [{"session": "auto-mine"}, {"session": "auto-theirs"}]})
        monkeypatch.setattr(s, "_local_pub", lambda: sjc)
        monkeypatch.setattr(dashboard_db, "get_session", lambda n: {"tmux_name": n} if n == "auto-mine" else None)
        assert set(s.session_group_index()) == {f"auto-mine@{sjc}", "auto-theirs"}
        stored = s.group_members("lane", live_only=False)
        assert stored == [f"auto-mine@{sjc}", "auto-theirs"]   # persisted; the other machine owns auto-theirs

    def test_layout_round_trip(self, board_settings):
        s = board_settings
        assert s.read_layout() == {"presentation": "transcript", "presentations": {}, "column_order": [],
                                   "widths": {}, "heights": {}, "focus_session": "", "focus_sessions": [],
                                   "boards": [], "active_board": "", "board_of": {}, "updated_at": 0}
        s.write_layout({"column_order": ["deploy", "solo"], "widths": {"deploy": 700}})
        s.write_layout({"presentation": "stats", "heights": {"auto-a": 540}})
        s.write_layout({"presentations": {"auto-a": "stats"}, "focus_session": "auto-b"})
        got = s.read_layout()
        assert got["column_order"] == ["deploy", "solo"] and got["widths"] == {"deploy": 700}
        assert got["presentation"] == "stats" and got["heights"] == {"auto-a": 540} and got["updated_at"] > 0
        # The card face and the full-height card are part of the member: a
        # refresh must put the screen back exactly as the operator left it.
        assert got["presentations"] == {"auto-a": "stats"} and got["focus_session"] == "auto-b"
        s.write_layout({"focus_sessions": ["auto-a", "auto-b"]})
        assert s.read_layout()["focus_sessions"] == ["auto-a", "auto-b"]
        s.write_layout({"focus_sessions": []})
        assert s.read_layout()["focus_sessions"] == []
        # Boards are layout too: the screens, which one is showing, and where
        # each column lives all follow the operator between machines.
        s.write_layout({"boards": [{"id": "b1", "name": "Board 1"}, {"id": "b2", "name": "Ops"}],
                        "active_board": "b2", "board_of": {"deploy": "b2"}})
        got = s.read_layout()
        assert [b["name"] for b in got["boards"]] == ["Board 1", "Ops"]
        assert got["active_board"] == "b2" and got["board_of"] == {"deploy": "b2"}


# ── HTTP API ─────────────────────────────────────────────────────────────

@pytest.fixture
def seeded_session(test_client):
    """A live session's tmux name (the registry keys session_id by tmux name)."""
    rows = test_client.get("/api/dao/active_sessions").json()
    assert rows, "test database has no live sessions"
    return rows[0]["session_id"]


def _row(test_client, name):
    return [s for s in test_client.get("/api/dao/active_sessions").json() if s["session_id"] == name][0]


class TestGroupsApi:
    def test_create_lists_and_gets(self, test_client):
        resp = test_client.post("/api/groups", json={"name": "Registry deploy lane", "slug": "deploy",
                                                     "color": "#f59e0b", "why": "one effort", "refs": ["bead:auto-x"]})
        assert resp.status_code == 201, resp.text
        g = resp.json()["group"]
        assert g["slug"] == "deploy" and g["name"] == "Registry deploy lane"
        assert g["refs"] == ["bead:auto-x"] and g["members"] == [] and g["member_count"] == 0
        assert any(x["slug"] == "deploy" for x in test_client.get("/api/groups").json()["groups"])
        assert test_client.get("/api/groups/deploy").json()["group"]["why"] == "one effort"

    def test_slug_derives_from_name_and_is_validated(self, test_client):
        g = test_client.post("/api/groups", json={"name": "Post-crash Recovery!"}).json()["group"]
        assert g["slug"] == "post-crash-recovery"
        assert test_client.post("/api/groups", json={"name": "x", "slug": "Bad Slug"}).status_code == 400
        assert test_client.post("/api/groups", json={"name": "x", "refs": "nope"}).status_code == 400

    def test_membership_round_trip_through_the_registry(self, test_client, seeded_session):
        test_client.post("/api/groups", json={"name": "Lane", "slug": "lane", "color": "#123456"})
        resp = test_client.put(f"/api/session/{seeded_session}/group", json={"group": "lane", "tab": "crypto", "joined_by": "self"})
        assert resp.status_code == 200, resp.text
        assert resp.json() == {"ok": True, "session": seeded_session, "group": "lane", "tab": "crypto"}
        me = _row(test_client, seeded_session)
        assert me["group_id"] == "lane" and me["group_tab"] == "crypto"
        assert me["group"] == {"slug": "lane", "name": "Lane", "short": "", "color": "#123456", "why": ""}
        assert test_client.get("/api/groups/lane").json()["group"]["members"] == [seeded_session]

    def test_one_group_per_session_and_leave(self, test_client, seeded_session):
        test_client.post("/api/groups", json={"name": "A", "slug": "a"})
        test_client.post("/api/groups", json={"name": "B", "slug": "b"})
        test_client.put(f"/api/session/{seeded_session}/group", json={"group": "a"})
        test_client.put(f"/api/session/{seeded_session}/group", json={"group": "b", "tab": "t"})
        assert test_client.get("/api/groups/a").status_code == 404   # its last session left
        assert test_client.get("/api/groups/b").json()["group"]["members"] == [seeded_session]
        resp = test_client.put(f"/api/session/{seeded_session}/group", json={"group": None})
        assert resp.status_code == 200 and resp.json()["group"] is None
        assert test_client.get("/api/groups/b").status_code == 404
        me = _row(test_client, seeded_session)
        assert me["group_id"] is None and me["group_tab"] == "" and me["group"] is None

    def test_update_and_dissolve(self, test_client, seeded_session):
        test_client.post("/api/groups", json={"name": "Lane", "slug": "lane", "members": [seeded_session]})
        assert _row(test_client, seeded_session)["group_id"] == "lane"
        resp = test_client.put("/api/groups/lane", json={"name": "Renamed lane", "why": "because"})
        assert resp.status_code == 200 and resp.json()["group"]["name"] == "Renamed lane"
        assert _row(test_client, seeded_session)["group"]["name"] == "Renamed lane"
        assert test_client.put("/api/groups/lane", json={"name": ""}).status_code == 400
        assert test_client.put("/api/groups/missing", json={"name": "x"}).status_code == 404
        resp = test_client.delete("/api/groups/lane")
        assert resp.status_code == 200 and resp.json()["released"] == 1
        assert _row(test_client, seeded_session)["group_id"] is None
        assert test_client.get("/api/groups/lane").status_code == 404

    def test_a_group_is_put_on_a_board_by_name(self, test_client):
        """The librarian and `graph group board` place a column on one of the
        operator's screens by its name; membership is untouched."""
        test_client.put("/api/session-board/layout", json={"boards": [{"id": "b1", "name": "Autonomy"}, {"id": "b2", "name": "Widget Metrics"}],
                                                           "board_of": {}})
        test_client.post("/api/groups", json={"name": "Lane", "slug": "lane"})
        resp = test_client.put("/api/groups/lane/board", json={"board": "widget metrics"})
        assert resp.status_code == 200 and resp.json()["board"] == {"id": "b2", "name": "Widget Metrics"}
        assert test_client.get("/api/session-board/layout").json()["layout"]["board_of"]["lane"] == "b2"
        # The first board is the absence of an entry, as the board page writes it.
        test_client.put("/api/groups/lane/board", json={"board": "Autonomy"})
        assert "lane" not in test_client.get("/api/session-board/layout").json()["layout"]["board_of"]
        miss = test_client.put("/api/groups/lane/board", json={"board": "Nope"})
        assert miss.status_code == 404 and miss.json()["boards"] == ["Autonomy", "Widget Metrics"]
        assert test_client.put("/api/groups/missing/board", json={"board": "Autonomy"}).status_code == 404

    def test_unknown_group_is_rejected(self, test_client, seeded_session):
        assert test_client.put(f"/api/session/{seeded_session}/group", json={"group": "nope"}).status_code == 404
        assert test_client.put(f"/api/session/{seeded_session}/group", json={"group": 5}).status_code == 400
        assert _row(test_client, seeded_session)["group_id"] is None


class TestLayoutApi:
    def test_layout_get_put_round_trip(self, test_client):
        assert test_client.get("/api/session-board/layout").json()["layout"]["column_order"] == []
        resp = test_client.put("/api/session-board/layout", json={"presentation": "stats", "column_order": ["deploy", "solo"], "widths": {"deploy": 700.4}, "heights": {"auto-test-alpha": 540}})
        assert resp.status_code == 200, resp.text
        got = test_client.get("/api/session-board/layout").json()["layout"]
        assert got["presentation"] == "stats" and got["column_order"] == ["deploy", "solo"]
        assert got["widths"] == {"deploy": 700} and got["heights"] == {"auto-test-alpha": 540}
        # Partial writes keep the rest.
        test_client.put("/api/session-board/layout", json={"presentation": "transcript"})
        got = test_client.get("/api/session-board/layout").json()["layout"]
        assert got["presentation"] == "transcript" and got["column_order"] == ["deploy", "solo"]

    def test_layout_validation(self, test_client):
        assert test_client.put("/api/session-board/layout", json={"presentation": "huge"}).status_code == 400
        assert test_client.put("/api/session-board/layout", json={"column_order": "deploy"}).status_code == 400
        assert test_client.put("/api/session-board/layout", json={"widths": {"deploy": "wide"}}).status_code == 400
        assert test_client.put("/api/session-board/layout", json={}).status_code == 400


class TestGroupCrossTalkLog:
    def test_group_channel_filter(self, tmp_path):
        from tools.dashboard.dao import auth_db
        auth_db.init_db(tmp_path / "auth.db")   # never the real auth.db
        auth_db.insert_message("s1", "S1", "group:lane", None, None, "hello lane", time.time())
        auth_db.insert_message("s1", "S1", "s2", None, None, "direct", time.time())
        msgs = auth_db.get_messages(limit=10, session="group:lane")
        assert [m["message"] for m in msgs] == ["hello lane"]


class TestSessionModelsApi:
    """What the badge offers is Settings data, not the dispatcher's aliases.

    The switch arguments a harness accepts in-session differ from the names
    the launcher's ``--model`` takes: ``/model fable-5-1`` was rejected as
    unknown, while the bare ``fable`` was accepted and then asked to confirm.
    Keeping these in a Settings set means a wrong string is an edit.
    """

    def test_claude_offers_harness_vocabulary_not_dispatch_aliases(self, test_client):
        body = test_client.get("/api/session-models?harness=claude").json()
        rows = {m["label"]: m for m in body["models"]}
        assert set(rows) >= {"Opus", "Sonnet", "Haiku", "Fable"}
        assert rows["Fable"]["argument"] == "fable"
        # The versioned dispatch alias is exactly what the harness rejected.
        from agents.dispatcher import MODEL_ALIASES
        assert "fable-5-1" in MODEL_ALIASES
        assert all(m["argument"] != "fable-5-1" for m in body["models"])
        assert all(m["command"] == "/model" for m in body["models"])

    def test_a_model_that_confirms_carries_the_key_that_answers_it(self, test_client):
        rows = {m["label"]: m for m in test_client.get("/api/session-models?harness=claude").json()["models"]}
        assert rows["Fable"]["confirm_key"] == "1"
        assert rows["Opus"]["confirm_key"] == ""

    def test_a_harness_with_no_rows_offers_nothing(self, test_client):
        for harness in ("codex", "", "made-up"):
            body = test_client.get(f"/api/session-models?harness={harness}").json()
            assert body["models"] == [] and body["efforts"] == []

    def test_claude_effort_levels_are_typed_arguments_not_a_slider(self, test_client):
        # Bare `/effort` opens an arrow-key slider; `/effort high` sets it in
        # one line (verified on Claude Code 2.1.284).
        efforts = test_client.get("/api/session-models?harness=claude").json()["efforts"]
        assert [e["argument"] for e in efforts] == ["low", "medium", "high", "xhigh", "max"]
        assert all(e["command"] == "/effort" and e["confirm_key"] == "" for e in efforts)
        assert test_client.get("/api/session-models?harness=grok").json()["efforts"] == []
