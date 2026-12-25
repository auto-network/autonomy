"""Tests for GraphAppender wiring into SessionMonitor (W3, auto-ea9g3).

GraphAppender's own extraction/write/dedup logic is covered in
tools/graph/tests/test_graph_appender.py. This file covers the
session_monitor.py integration: the single _graph_appender_tick() call
site self-heals (lazy build, rollover rebuild, gap catch-up on resume),
truncation triggers a reset, and the death path does an in-process final
catch-up instead of shelling out to `graph ingest-session`.
"""

from __future__ import annotations

import importlib
import json
import sqlite3
import time
from pathlib import Path
from unittest.mock import patch

import pytest


@pytest.fixture(autouse=True)
def _evict_pooled_orgs():
    from tools.graph.db import GraphDB
    GraphDB.close_all_pooled()
    yield
    GraphDB.close_all_pooled()


def _init_dashboard_db(db_path: Path) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute("""CREATE TABLE IF NOT EXISTS tmux_sessions (
        tmux_name TEXT PRIMARY KEY, session_uuid TEXT, graph_source_id TEXT,
        harness TEXT NOT NULL DEFAULT 'claude', harness_state TEXT NOT NULL DEFAULT '{}',
        type TEXT NOT NULL, project TEXT NOT NULL, jsonl_path TEXT,
        bead_id TEXT, created_at REAL NOT NULL, is_live INTEGER DEFAULT 1,
        file_offset INTEGER DEFAULT 0, last_activity REAL,
        last_message TEXT DEFAULT '', entry_count INTEGER DEFAULT 0,
        context_tokens INTEGER DEFAULT 0, label TEXT DEFAULT '',
        topics TEXT DEFAULT '[]', role TEXT DEFAULT '',
        resolution_dir TEXT, session_uuids TEXT DEFAULT '[]',
        curr_jsonl_file TEXT, activity_state TEXT DEFAULT 'idle',
        todos TEXT DEFAULT '[]'
    )""")
    conn.commit()
    conn.close()


def _insert_row(
    db_path: Path, tmux_name: str, *, jsonl_path: str | None,
    project: str = "autonomy", is_live: int = 1, graph_source_id: str = "",
) -> None:
    conn = sqlite3.connect(str(db_path))
    conn.execute(
        "INSERT INTO tmux_sessions"
        " (tmux_name, type, project, jsonl_path, graph_source_id, created_at, is_live)"
        " VALUES (?, 'container', ?, ?, ?, ?, ?)",
        (tmux_name, project, jsonl_path, graph_source_id, time.time(), is_live),
    )
    conn.commit()
    conn.close()


@pytest.fixture
def setup_env(tmp_path, monkeypatch):
    db_path = tmp_path / "dashboard.db"
    _init_dashboard_db(db_path)
    orgs_dir = tmp_path / "orgs"
    orgs_dir.mkdir()
    from tools.graph.db import GraphDB
    GraphDB(orgs_dir / "autonomy.db").close()

    monkeypatch.setenv("DASHBOARD_DB", str(db_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_DB", raising=False)

    from tools.dashboard.dao import dashboard_db as ddb
    importlib.reload(ddb)
    from tools.dashboard import session_monitor as sm_mod
    importlib.reload(sm_mod)

    yield tmp_path, db_path, orgs_dir


def _fresh_monitor():
    from tools.dashboard import session_monitor as sm_mod
    return sm_mod, sm_mod.SessionMonitor()


def _entry_bytes(text: str, ts: str, role: str = "user", uuid: str = "u1") -> bytes:
    entry = {
        "type": role, "uuid": uuid,
        "message": {"role": role, "content": text},
        "timestamp": ts,
    }
    return (json.dumps(entry) + "\n").encode("utf-8")


def _thoughts_for(orgs_dir: Path, org: str, source_id: str) -> list[dict]:
    from tools.graph.db import GraphDB
    g = GraphDB(orgs_dir / f"{org}.db")
    rows = [dict(r) for r in g.conn.execute(
        "SELECT * FROM thoughts WHERE source_id = ? ORDER BY turn_number", (source_id,)
    ).fetchall()]
    g.close()
    return rows


# ══════════════════════════════════════════════════════════════════════
# _graph_appender_tick — lazy build, feed, resume, rollover
# ══════════════════════════════════════════════════════════════════════


class TestGraphAppenderTick:
    @pytest.mark.asyncio
    async def test_noop_when_flag_disabled(self, setup_env):
        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("hello", "2026-05-01T10:00:00Z"))
        _insert_row(db_path, "auto-flagoff", jsonl_path=str(jsonl))

        sm_mod, mon = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=False):
            await mon._graph_appender_tick("auto-flagoff", jsonl)

        assert "auto-flagoff" not in mon._graph_appenders

    @pytest.mark.asyncio
    async def test_a_new_computer_files_what_is_said_at_once(self, setup_env, monkeypatch):
        """Read 2026-12-24: the switch stood on our own dashboards only, so
        everywhere else a running session's words were found by no search.
        No row of any flag here, and none is pretended."""
        from tools.dashboard import feature_flags
        from tools.graph.db import GraphDB

        tmp_path, db_path, orgs_dir = setup_env
        monkeypatch.setattr(feature_flags, "_flags_snapshot", lambda org: {})
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("Please count the ladders tonight", "2026-05-01T10:00:00Z"))
        _insert_row(db_path, "auto-new", jsonl_path=str(jsonl))
        _, mon = _fresh_monitor()
        await mon._graph_appender_tick("auto-new", jsonl)
        found = GraphDB(orgs_dir / "autonomy.db")
        try:
            # its words, and the title made of them
            assert {r["content"] for r in found.search("ladders")} == {"Please count the ladders tonight"}
        finally:
            found.close()

    @pytest.mark.asyncio
    async def test_builds_and_feeds_on_first_tick(self, setup_env):
        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("Do the thing", "2026-05-01T10:00:00Z"))
        _insert_row(db_path, "auto-first", jsonl_path=str(jsonl))

        sm_mod, mon = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon._graph_appender_tick("auto-first", jsonl)

        appender = mon._graph_appenders.get("auto-first")
        assert appender is not None
        assert appender.graph_ingest_offset == jsonl.stat().st_size

        from tools.dashboard.dao import dashboard_db as ddb
        row = ddb.get_session("auto-first")
        thoughts = _thoughts_for(orgs_dir, "autonomy", row["graph_source_id"])
        assert len(thoughts) == 1
        assert thoughts[0]["content"] == "Do the thing"

    @pytest.fixture
    def late(self, setup_env, monkeypatch):
        """A session whose graph writes are refused ``left`` more times, as
        while another computer's clock is ahead (seen 2026-12-24)."""
        import asyncio
        from types import SimpleNamespace

        from tools.graph.db import GraphDB
        from tools.network.fleet_sync.compaction import WatermarkError

        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("Do the thing", "2026-05-01T10:00:00Z", uuid="u1"))
        _insert_row(db_path, "auto-late", jsonl_path=str(jsonl))
        sm_mod, mon = _fresh_monitor()
        monkeypatch.setattr(sm_mod, "_GRAPH_FEED_AGAIN_S", 0.02)
        monkeypatch.setattr("tools.dashboard.feature_flags.is_enabled", lambda *a, **k: True)
        w = SimpleNamespace(left=0, tries=0, mon=mon, jsonl=jsonl)
        real = GraphDB.update_source_summary

        def write(self, *a, **kw):
            w.tries += 1
            if w.left:
                w.left -= 1
                raise WatermarkError("write refused before time 1")
            return real(self, *a, **kw)
        monkeypatch.setattr(GraphDB, "update_source_summary", write)

        async def settled():
            for _ in range(500):
                if not mon._graph_feeds_due:
                    return
                await asyncio.sleep(0.01)
            raise AssertionError("it goes on for good")

        def turns():
            from tools.dashboard.dao import dashboard_db as ddb
            source = ddb.get_session("auto-late")["graph_source_id"]
            return [(t["turn_number"], t["content"]) for t in _thoughts_for(orgs_dir, "autonomy", source)]
        w.settled, w.turns = settled, turns
        return w

    @pytest.mark.asyncio
    @pytest.mark.parametrize("over", [False, True], ids=["it goes on", "it has ended"])
    async def test_a_refused_feed_is_tried_again_by_itself(self, late, over):
        late.left = 2
        await late.mon._graph_appender_tick("auto-late", late.jsonl)
        # The live view goes on at once; the line is still to come.
        assert late.tries == 1 and late.turns() == [] and len(late.mon._graph_feeds_due) == 1
        if over:
            await late.mon._final_graph_catchup("auto-late", str(late.jsonl))
            assert "auto-late" not in late.mon._graph_appenders
        await late.settled()
        assert late.turns() == [(1, "Do the thing")]

    @pytest.mark.asyncio
    async def test_a_line_that_comes_meanwhile_is_fed_once_with_the_one_before(self, late):
        late.left = 1
        await late.mon._graph_appender_tick("auto-late", late.jsonl)
        with open(late.jsonl, "ab") as f:
            f.write(_entry_bytes("And the other", "2026-05-01T10:01:00Z", uuid="u2"))
        await late.mon._graph_appender_tick("auto-late", late.jsonl)
        assert late.turns() == [(1, "Do the thing"), (2, "And the other")]
        await late.settled()
        assert late.tries == 2  # the try that was due found nothing to feed
        assert late.turns() == [(1, "Do the thing"), (2, "And the other")]

    @pytest.mark.asyncio
    async def test_after_a_minute_the_log_says_it_once_and_the_next_line_brings_it(self, late, caplog):
        late.left = 10 ** 6
        for _ in range(2):
            await late.mon._graph_appender_tick("auto-late", late.jsonl)
            await late.settled()
        assert late.tries == 2 * 21
        assert len([r for r in caplog.records if "clock is behind" in r.getMessage()]) == 1
        assert not [r for r in caplog.records if "feed failed" in r.getMessage()]
        late.left = 0
        await late.mon._graph_appender_tick("auto-late", late.jsonl)
        assert late.turns() == [(1, "Do the thing")]

    @pytest.mark.asyncio
    async def test_second_tick_feeds_only_the_delta(self, setup_env):
        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("First", "2026-05-01T10:00:00Z", uuid="u1"))
        _insert_row(db_path, "auto-delta", jsonl_path=str(jsonl))

        sm_mod, mon = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon._graph_appender_tick("auto-delta", jsonl)
            with open(jsonl, "ab") as f:
                f.write(_entry_bytes("Second", "2026-05-01T10:01:00Z", uuid="u2"))
            await mon._graph_appender_tick("auto-delta", jsonl)

        from tools.dashboard.dao import dashboard_db as ddb
        row = ddb.get_session("auto-delta")
        thoughts = _thoughts_for(orgs_dir, "autonomy", row["graph_source_id"])
        assert [t["content"] for t in thoughts] == ["First", "Second"]

    @pytest.mark.asyncio
    async def test_rollover_rebuilds_against_new_path(self, setup_env):
        """A new jsonl_path (rollover) must produce a NEW source, not
        append onto the old one — 'codex rollover creates new source'."""
        tmp_path, db_path, orgs_dir = setup_env
        jsonl_a = tmp_path / "a.jsonl"
        jsonl_a.write_bytes(_entry_bytes("Session A content", "2026-05-01T10:00:00Z"))
        _insert_row(db_path, "auto-roll", jsonl_path=str(jsonl_a))

        sm_mod, mon = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon._graph_appender_tick("auto-roll", jsonl_a)
            source_id_a = mon._graph_appenders["auto-roll"].source_id

            jsonl_b = tmp_path / "b.jsonl"
            jsonl_b.write_bytes(_entry_bytes("Session B content", "2026-05-01T10:05:00Z"))
            await mon._graph_appender_tick("auto-roll", jsonl_b)

        appender = mon._graph_appenders["auto-roll"]
        assert appender.file_path == jsonl_b
        assert appender.source_id != source_id_a

        thoughts_a = _thoughts_for(orgs_dir, "autonomy", source_id_a)
        thoughts_b = _thoughts_for(orgs_dir, "autonomy", appender.source_id)
        assert [t["content"] for t in thoughts_a] == ["Session A content"]
        assert [t["content"] for t in thoughts_b] == ["Session B content"]

    @pytest.mark.asyncio
    async def test_truncation_triggers_reset_not_crash(self, setup_env):
        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(
            _entry_bytes("First", "2026-05-01T10:00:00Z", uuid="u1")
            + _entry_bytes("Second", "2026-05-01T10:01:00Z", uuid="u2")
        )
        _insert_row(db_path, "auto-trunc", jsonl_path=str(jsonl))

        sm_mod, mon = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon._graph_appender_tick("auto-trunc", jsonl)
            appender_before = mon._graph_appenders["auto-trunc"]
            assert appender_before.graph_ingest_offset > 0

            # Truncate in place (same path, smaller size) — simulates a
            # compaction rewrite without an inode change.
            jsonl.write_bytes(_entry_bytes("Restarted", "2026-05-01T10:02:00Z", uuid="u3"))
            await mon._graph_appender_tick("auto-trunc", jsonl)

        appender_after = mon._graph_appenders["auto-trunc"]
        assert appender_after.graph_ingest_offset == jsonl.stat().st_size

    @pytest.mark.asyncio
    async def test_resumes_from_persisted_offset_after_reinit(self, setup_env):
        """Simulates a dashboard restart: the in-memory appender dict is
        empty, but the source's metadata still has the prior offset —
        the next tick must resume, not duplicate."""
        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("Before restart", "2026-05-01T10:00:00Z", uuid="u1"))
        _insert_row(db_path, "auto-restart", jsonl_path=str(jsonl))

        sm_mod, mon1 = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon1._graph_appender_tick("auto-restart", jsonl)
        source_id = mon1._graph_appenders["auto-restart"].source_id

        with open(jsonl, "ab") as f:
            f.write(_entry_bytes("After restart", "2026-05-01T10:05:00Z", uuid="u2"))

        # Fresh monitor instance == empty _graph_appenders, as after a
        # process restart.
        mon2 = sm_mod.SessionMonitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon2._graph_appender_tick("auto-restart", jsonl)

        thoughts = _thoughts_for(orgs_dir, "autonomy", source_id)
        assert [t["content"] for t in thoughts] == ["Before restart", "After restart"]


# ══════════════════════════════════════════════════════════════════════
# Death path — final in-process catch-up, no subprocess
# ══════════════════════════════════════════════════════════════════════


class TestFinalGraphCatchup:
    @pytest.mark.asyncio
    async def test_uses_active_appender_and_drops_it(self, setup_env):
        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("First", "2026-05-01T10:00:00Z", uuid="u1"))
        _insert_row(db_path, "auto-death", jsonl_path=str(jsonl))

        sm_mod, mon = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon._graph_appender_tick("auto-death", jsonl)
            source_id = mon._graph_appenders["auto-death"].source_id

            with open(jsonl, "ab") as f:
                f.write(_entry_bytes("Final words before death", "2026-05-01T10:10:00Z", uuid="u2"))

            await mon._final_graph_catchup("auto-death", str(jsonl))

        assert "auto-death" not in mon._graph_appenders
        thoughts = _thoughts_for(orgs_dir, "autonomy", source_id)
        assert [t["content"] for t in thoughts] == ["First", "Final words before death"]

    @pytest.mark.asyncio
    async def test_falls_back_to_full_reparse_when_no_appender_active(self, setup_env):
        """Session died before ever getting a tail tick (flag was off, or
        it died immediately) — no subprocess, but content still lands via
        an in-process full reparse."""
        tmp_path, db_path, orgs_dir = setup_env
        sessions_dir = tmp_path / "sessions"
        sessions_dir.mkdir()
        jsonl = sessions_dir / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("Never tailed", "2026-05-01T10:00:00Z", uuid="u1"))
        (sessions_dir / ".session_meta.json").write_text(json.dumps({"org": "autonomy"}))
        _insert_row(db_path, "auto-untailed", jsonl_path=str(jsonl))

        sm_mod, mon = _fresh_monitor()
        assert "auto-untailed" not in mon._graph_appenders

        await mon._final_graph_catchup("auto-untailed", str(jsonl))

        from tools.graph.db import GraphDB
        g = GraphDB(orgs_dir / "autonomy.db")
        row = g.conn.execute(
            "SELECT id FROM sources WHERE file_path LIKE ?", (f"%{jsonl.name}",)
        ).fetchone()
        g.close()
        assert row is not None, "final full-reparse fallback must still create a source"


# ══════════════════════════════════════════════════════════════════════
# Cross-thread crash regression — _build_graph_appender (live incident,
# 2026-07-02 23:19-23:26Z). GraphAppender.feed_lines already had its
# pooled-connection fix (auto-ea9g3 concurrency addition); the BUILD path
# used tools.graph.db.GraphDB.for_org(org) — a pooled, cross-thread-unsafe
# connection — and every asyncio.to_thread(self._build_graph_appender, ...)
# call crashed with sqlite3.ProgrammingError the moment it landed on a
# worker thread different from whichever thread first populated the pool
# for that org. Single-threaded tests never exercised this: the pool's
# first-touch thread and the test's calling thread were the same one.
# ══════════════════════════════════════════════════════════════════════


class TestBuildGraphAppenderThreadSafety:
    def test_build_survives_pooled_connection_created_on_another_thread(self, setup_env):
        """Reproduces the live crash directly: pre-warm the org's pooled
        GraphDB.for_org connection on THIS thread (simulating some other
        code path having already touched the pool for this org), then run
        _build_graph_appender on a genuinely different thread — matching
        what asyncio.to_thread's executor actually does under concurrent
        load. Must not raise."""
        import threading

        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("hello", "2026-05-01T10:00:00Z"))
        _insert_row(db_path, "auto-crossthread", jsonl_path=str(jsonl))

        # Pre-warm the pool on the current (main) thread.
        from tools.graph.db import GraphDB
        GraphDB.for_org("autonomy")

        sm_mod, mon = _fresh_monitor()
        result: dict = {}

        def _worker():
            with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
                try:
                    result["appender"] = mon._build_graph_appender("auto-crossthread", jsonl)
                except Exception as exc:  # noqa: BLE001 - captured for the assertion below
                    result["error"] = exc

        t = threading.Thread(target=_worker)
        t.start()
        t.join(timeout=10)

        assert "error" not in result, f"_build_graph_appender raised on a different thread: {result.get('error')}"
        assert result.get("appender") is not None
        assert result["appender"].source_id

    @pytest.mark.asyncio
    async def test_graph_appender_tick_survives_via_real_to_thread(self, setup_env):
        """End-to-end via the actual asyncio.to_thread call site (not a
        bare threading.Thread), with the org's pool pre-warmed on the
        event loop thread first — closest simulation of the live crash
        conditions short of running the real dashboard process."""
        tmp_path, db_path, orgs_dir = setup_env
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("hello", "2026-05-01T10:00:00Z"))
        _insert_row(db_path, "auto-tothread", jsonl_path=str(jsonl))

        from tools.graph.db import GraphDB
        GraphDB.for_org("autonomy")

        sm_mod, mon = _fresh_monitor()
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            await mon._graph_appender_tick("auto-tothread", jsonl)  # must not raise

        assert "auto-tothread" in mon._graph_appenders


# ══════════════════════════════════════════════════════════════════════
# The person leaves the organization of a running session, and joins it again
# ══════════════════════════════════════════════════════════════════════


class TestLeftAndJoinedAgain:
    ID = "11111111-0000-4000-8000-000000000001"

    @pytest.fixture
    def left(self, setup_env):
        from tools.graph import org_ops
        from tools.graph.db import GraphDB

        tmp_path, db_path, orgs_dir = setup_env
        for name in ("personal", "machine"):
            GraphDB.create_org_db(name, type_="personal", path=tmp_path / f"{name}.db").close()
        org_ops.create_org("boatlore", org_id=self.ID)
        jsonl = tmp_path / "sess.jsonl"
        jsonl.write_bytes(_entry_bytes("Count the ladders", "2026-05-01T10:00:00Z"))
        _insert_row(db_path, "auto-stays", jsonl_path=str(jsonl), project="boatlore")
        _, mon = _fresh_monitor()

        def say(text, at):
            with open(jsonl, "ab") as f:
                f.write(_entry_bytes(text, f"2026-05-01T10:0{at}:00Z", uuid=f"later-{at}"))
            return mon._graph_appender_tick("auto-stays", jsonl)

        def leave():
            org_ops.remove_org("boatlore", everywhere=True)
            GraphDB.close_all_pooled()

        def join_again():
            slug = org_ops.local_slug_for_org("Boatlore", self.ID, own="boatlore")
            org_ops.create_org(slug, org_id=self.ID)
            return slug

        def filed():
            from tools.dashboard.dao import dashboard_db as ddb
            return [t["content"] for t in _thoughts_for(orgs_dir, "boatlore", ddb.get_session("auto-stays")["graph_source_id"])]
        from types import SimpleNamespace
        with patch("tools.dashboard.feature_flags.is_enabled", return_value=True):
            yield SimpleNamespace(mon=mon, jsonl=jsonl, store=orgs_dir / "boatlore.db", say=say, leave=leave,
                                  join_again=join_again, filed=filed)

    @pytest.mark.asyncio
    async def test_what_it_says_meanwhile_is_filed_once_it_is_here_again(self, left, caplog):
        await left.mon._graph_appender_tick("auto-stays", left.jsonl)
        assert left.filed() == ["Count the ladders"]
        left.leave()
        caplog.clear()
        await left.say("Oil the drills", 1)
        await left.say("Sweep the floor", 2)
        assert not left.store.exists() and not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
        assert left.join_again() == "boatlore"
        await left.say("Lock the door", 3)
        assert left.filed() == ["Count the ladders", "Oil the drills", "Sweep the floor", "Lock the door"]

    @pytest.mark.asyncio
    async def test_a_dashboard_started_meanwhile_and_a_session_that_ends(self, left, caplog):
        await left.mon._graph_appender_tick("auto-stays", left.jsonl)
        left.leave()
        left.mon._graph_appenders.clear()                # started anew
        await left.say("Oil the drills", 1)
        assert left.mon._eager_create_missing_sources() == 0
        await left.mon._final_graph_catchup("auto-stays", str(left.jsonl))
        assert not left.store.exists() and not [r for r in caplog.records if r.levelname == "ERROR"]

    def test_nothing_is_written_for_it_as_if_it_were_here(self, left):
        from tools.graph.db import GraphDB, GraphDBMissing

        left.leave()
        with pytest.raises(GraphDBMissing):
            GraphDB(org="boatlore")
        assert not left.store.exists()
        GraphDB(org="ember").close()                     # one they never left, as before

    def test_nor_does_an_empty_one(self, left):
        left.leave()
        left.store.touch()
        assert left.join_again() == "boatlore"

    @pytest.mark.parametrize("holds", [False, True])
    def test_a_file_somebody_made_meanwhile_holds_no_name(self, left, holds):
        from tools.graph import org_ops
        from tools.network.ledger.store import LedgerStore

        left.leave()
        before = set(left.store.parent.glob("boatlore.db.forgotten-*"))
        LedgerStore(left.store).close()
        if holds:
            with sqlite3.connect(left.store) as conn:
                conn.execute("CREATE TABLE said(words)")
                conn.execute("INSERT INTO said VALUES ('kept')")
            conn.close()
        assert left.join_again() == "boatlore" and org_ops.get_org("boatlore").id == self.ID
        aside = set(left.store.parent.glob("boatlore.db.forgotten-*")) - before
        assert len(aside) == holds
        for path in aside:
            assert sqlite3.connect(path).execute("SELECT words FROM said").fetchall() == [("kept",)]
