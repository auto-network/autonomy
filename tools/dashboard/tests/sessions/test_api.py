"""
HTTP-level functional tests for the sessions page.

Tests the /api/dao/active_sessions, /api/dao/recent_sessions endpoints and
the /sessions HTML page. Also validates JS wiring by reading source files.
No browser needed — uses TestClient.
"""
from pathlib import Path

import pytest
from starlette.responses import JSONResponse

from tools.dashboard.tests.sessions.conftest import SESSIONS_PAGE_SESSIONS


JS_DIR = Path(__file__).resolve().parents[2] / "static" / "js"
SESSIONS_TEMPLATE = Path(__file__).resolve().parents[2] / "templates" / "pages" / "sessions.html"


# ── Active Sessions API ─────────────────────────────────────────────


class TestActiveSessionsAPI:
    """GET /api/dao/active_sessions returns the mock registry."""

    def test_returns_sessions(self, test_client):
        resp = test_client.get("/api/dao/active_sessions")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) >= 5

    def test_has_card_fields(self, test_client):
        resp = test_client.get("/api/dao/active_sessions")
        session = resp.json()[0]
        for field in ("session_id", "label", "type", "is_live", "entry_count", "context_tokens"):
            assert field in session, f"missing field: {field}"

    def test_labels_populated(self, test_client):
        data = test_client.get("/api/dao/active_sessions").json()
        labeled = [s for s in data if s.get("label")]
        assert len(labeled) >= 5

    def test_roles_populated(self, test_client):
        data = test_client.get("/api/dao/active_sessions").json()
        with_role = [s for s in data if s.get("role")]
        assert len(with_role) >= 4

    def test_host_type_present(self, test_client):
        data = test_client.get("/api/dao/active_sessions").json()
        hosts = [s for s in data if s.get("type") == "host"]
        assert len(hosts) >= 1

    def test_topics_present_as_arrays(self, test_client):
        data = test_client.get("/api/dao/active_sessions").json()
        with_topics = [s for s in data if isinstance(s.get("topics"), list) and len(s["topics"]) > 0]
        assert len(with_topics) >= 3, "expected at least 3 sessions with topic arrays"

    def test_entry_counts(self, test_client):
        data = test_client.get("/api/dao/active_sessions").json()
        counts = {s["session_id"]: s["entry_count"] for s in data}
        assert counts.get("auto-test-alpha") == 150
        assert counts.get("auto-test-beta") == 200

    def test_context_tokens(self, test_client):
        data = test_client.get("/api/dao/active_sessions").json()
        tokens = {s["session_id"]: s["context_tokens"] for s in data}
        assert tokens.get("host-test-delta") == 250000
        assert tokens.get("auto-test-epsilon") == 30000

    def test_nag_fields(self, test_client):
        data = test_client.get("/api/dao/active_sessions").json()
        gamma = next(s for s in data if s["session_id"] == "auto-test-gamma")
        assert gamma["nag_enabled"] is True
        assert gamma["nag_interval"] == 10
        assert gamma["nag_message"] == "Check review status"

    def test_dispatch_nag_enabled_present(self, test_client):
        """Every session row carries dispatch_nag_enabled: bool, defaulting to False."""
        data = test_client.get("/api/dao/active_sessions").json()
        assert len(data) >= 1
        for s in data:
            assert "dispatch_nag_enabled" in s, f"missing field on {s['session_id']}"
            assert isinstance(s["dispatch_nag_enabled"], bool)
        # Fixture has no session opted in → all default to False
        assert all(s["dispatch_nag_enabled"] is False for s in data)


class TestHarnessUsageAPI:
    """GET /api/harness_usage summarizes live harness rate-limit telemetry."""

    def test_returns_live_harness_tiles(self, test_client):
        resp = test_client.get("/api/harness_usage")
        assert resp.status_code == 200
        data = resp.json()
        assert "harnesses" in data

        by_harness = {item["harness"]: item for item in data["harnesses"]}
        assert "claude" in by_harness
        assert "codex" in by_harness

    def test_surfaces_codex_rate_limits_and_claude_gap(self, test_client):
        data = test_client.get("/api/harness_usage").json()
        by_harness = {item["harness"]: item for item in data["harnesses"]}

        codex = by_harness["codex"]
        assert codex["available"] is True
        assert codex["session_count"] == 1
        assert codex["state"]["plan_type"] == "pro"
        assert codex["state"]["windows"]["short"]["used_percent"] == 2.0
        assert codex["state"]["windows"]["long"]["used_percent"] == 10.0

        claude = by_harness["claude"]
        assert claude["available"] is False
        assert claude["session_count"] == 4
        assert "reason" in claude


# ── Recent Sessions API ─────────────────────────────────────────────


class TestRecentSessionsAPI:
    """GET /api/dao/recent_sessions returns graph.db session sources."""

    def test_returns_recent_sessions(self, test_client):
        resp = test_client.get("/api/dao/recent_sessions")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) >= 3

    def test_has_required_fields(self, test_client):
        data = test_client.get("/api/dao/recent_sessions").json()
        session = data[0]
        for field in ("id", "type", "date", "title"):
            assert field in session, f"missing field: {field}"

    def test_limit_param_is_deprecated(self, test_client):
        """`limit` is retired in favour of server-side per-type quotas (auto-wyo79).

        Passing it must not raise, and must not shrink the payload below the
        per-type quota budget.
        """
        no_limit = test_client.get("/api/dao/recent_sessions").json()
        with_limit = test_client.get("/api/dao/recent_sessions?limit=2").json()
        assert len(no_limit) == len(with_limit), \
            f"limit=2 changed row count ({len(no_limit)} vs {len(with_limit)})"

    def test_org_scoped_session_cannot_read_another_org(self, test_client, monkeypatch):
        """An org-stamped agent cannot turn ``?org=`` into a cross-org read."""
        from tools.dashboard import server
        from tools.dashboard.api_auth import ApiPrincipal, ApiPrincipalKind

        monkeypatch.setattr(
            server.api_auth,
            "principal_from_request",
            lambda request: ApiPrincipal(
                ApiPrincipalKind.ORG_SESSION, subject="auto-dynbench", org="dynbench",
            ),
        )
        response = test_client.get("/api/dao/recent_sessions?org=anchore")
        assert response.status_code == 403

    def test_selected_org_is_forwarded_to_the_scoped_read(self, test_client, monkeypatch):
        """The ``?org=`` selection scopes the direct per-request read."""
        from tools.dashboard import server

        captured = {}

        def fake_read(limit, sort, since, type_group, org):
            captured.update(sort=sort, since=since, type_group=type_group, org=org)
            return []

        monkeypatch.setattr(server, "_token_org_or_none", lambda request: None)
        monkeypatch.setattr(server.dao_sessions, "get_recent_sessions", fake_read)
        response = test_client.get(
            "/api/dao/recent_sessions?org=dynbench&type=interactive&since=1d"
        )
        assert response.status_code == 200
        assert response.json() == []
        assert captured == {
            "sort": "lastActivity",
            "since": "1d",
            "type_group": "interactive",
            "org": "dynbench",
        }

    def test_history_snapshot_computes_the_bounded_projection_directly(self, test_client, monkeypatch):
        """The page-load list is computed per request: one week of history
        across all orgs plus the ten-row-per-org floor. The background cache
        and its 202-on-cold-key placeholder are gone (operator ruling,
        2026-08-29): an empty 200 body now always means genuinely empty."""
        from tools.dashboard import server

        captured = {}

        def fake_read(limit, sort, since, type_group, org, include_org_floor=False):
            captured.update(
                sort=sort, since=since, type_group=type_group,
                org=org, include_org_floor=include_org_floor,
            )
            return [{"id": "history-row"}]

        monkeypatch.setattr(server.dao_sessions, "get_recent_sessions", fake_read)
        response = test_client.get("/api/dao/recent_sessions?snapshot=1")
        assert response.status_code == 200
        assert response.json() == [{"id": "history-row"}]
        assert captured == {
            "sort": "lastActivity",
            "since": "1w",
            "type_group": "all",
            "org": None,
            "include_org_floor": True,
        }

    def test_history_snapshot_requires_global_operator_authority(self, test_client, monkeypatch):
        """Regression: the all-org bootstrap must not leak through an org token."""
        from tools.dashboard import server

        monkeypatch.setattr(
            server.api_auth,
            "require_global_api_authority",
            lambda request: JSONResponse({"error": "global operator authority required"}, status_code=403),
        )
        response = test_client.get("/api/dao/recent_sessions?snapshot=1")
        assert response.status_code == 403


class TestSessionStatusAPI:
    """GET /api/dao/session_status powers ``graph sessions --status``."""

    def test_returns_live_rows_without_since(self, test_client):
        resp = test_client.get("/api/dao/session_status")
        assert resp.status_code == 200
        data = resp.json()
        assert len(data) == len(SESSIONS_PAGE_SESSIONS)
        assert all(row["is_live"] == 1 for row in data)

    def test_since_includes_recent_dead_rows(self, test_client):
        data = test_client.get("/api/dao/session_status?since=24h").json()
        tmux_names = {row["tmux_name"] for row in data}
        assert "auto-test-alpha" in tmux_names
        assert "auto-recent-alpha" in tmux_names

    def test_invalid_since_returns_400(self, test_client):
        resp = test_client.get("/api/dao/session_status?since=bogus")
        assert resp.status_code == 400
        assert "Invalid duration" in resp.json()["error"]


class TestSessionStatusOrgScope:
    """Organization isolation on the status rows: the operator sees every
    session here, its personal fleet and every organization's roster; an
    org-bound caller only its own organization's, here and elsewhere."""

    LOCAL = [
        {"tmux_name": "auto-local-acme", "type": "container", "project": "acme"},
        {"tmux_name": "auto-local-beta", "type": "container", "project": "beta"},
        {"tmux_name": "host-local", "type": "host", "project": "autonomy"},
    ]
    PERSONAL = {"tmux_name": "host-1@home", "machine_pub": "a1" * 32, "remote": True}
    ROSTERS = {
        "acme": {"tmux_name": "auto-a@peer", "machine_pub": "c1" * 32, "org": "acme",
                 "remote": True},
        "beta": {"tmux_name": "auto-b@peer", "machine_pub": "d1" * 32, "org": "beta",
                 "remote": True},
    }

    def _call(self, monkeypatch, principal):
        import asyncio
        import json
        from types import SimpleNamespace

        from tools.dashboard import api_auth, server, session_presence

        monkeypatch.setattr(server.dao_sessions, "get_session_status_rows",
                            lambda since: [dict(row) for row in self.LOCAL])
        monkeypatch.setattr(session_presence, "remote_status_rows", lambda: [dict(self.PERSONAL)])
        monkeypatch.setattr(
            session_presence, "org_status_rows",
            lambda only_org=None: [dict(row) for org, row in sorted(self.ROSTERS.items())
                                   if only_org in (None, org)])
        monkeypatch.setattr(server, "_remote_subscriptions", None)
        request = SimpleNamespace(
            query_params={"remote": "1"}, headers={}, cookies={},
            state=SimpleNamespace(api_principal=api_auth.ApiPrincipal(*principal)))
        response = asyncio.run(server.api_dao_session_status(request))
        return {row["tmux_name"] for row in json.loads(response.body)}

    def test_an_org_bound_caller_sees_only_its_own_organizations_roster(self, monkeypatch):
        from tools.dashboard.api_auth import ApiPrincipalKind

        seen = self._call(monkeypatch, (ApiPrincipalKind.ORG_SESSION, "auto-x", "acme"))
        # Not beta's, not a personal host session, not the personal fleet.
        assert seen == {"auto-local-acme", "auto-a@peer"}

    def test_the_operator_sees_the_personal_fleet_and_every_roster(self, monkeypatch):
        from tools.dashboard.api_auth import ApiPrincipalKind

        seen = self._call(monkeypatch, (ApiPrincipalKind.OPERATOR_COOKIE,))
        assert seen == {"auto-local-acme", "auto-local-beta", "host-local",
                        "host-1@home", "auto-a@peer", "auto-b@peer"}


# ── Sessions Page HTML ──────────────────────────────────────────────


class TestSessionsPageHTML:
    """/sessions returns the page shell; /pages/sessions has the Alpine template."""

    @pytest.fixture(autouse=True)
    def _no_shared_org(self, monkeypatch):
        # These are claims about a node with no shared organization. The
        # worker's stores are shared across its tests, and an earlier test
        # that created one ("autonomy") would otherwise become the default.
        from tools.graph.schemas import dashboard_shell
        monkeypatch.setattr(dashboard_shell, "shell_default_org", lambda: "")

    def test_sessions_returns_200(self, test_client):
        resp = test_client.get("/sessions")
        assert resp.status_code == 200

    def test_shell_stamps_default_graph_org_for_schema_reads(self, test_client):
        # A node with no shared organization has no shell default (D7, ffac0470):
        # the shell stamps an empty org, meaning "send no X-Graph-Org".
        resp = test_client.get("/beads")
        assert resp.status_code == 200
        assert '<meta name="autonomy-shell-org" content="">' in resp.text

    def test_shell_graph_org_has_no_literal_autonomy_fallback(self, test_client, monkeypatch):
        monkeypatch.delenv("GRAPH_SCOPE", raising=False)
        resp = test_client.get("/beads")
        assert resp.status_code == 200
        assert 'content="autonomy"' not in resp.text.split('name="autonomy-shell-org"', 1)[1][:40]

    def test_has_alpine_component(self, test_client):
        resp = test_client.get("/pages/sessions")
        assert resp.status_code == 200
        html = resp.text
        assert 'sessionsPage()' in html

    def test_has_card_template_with_testid(self, test_client):
        resp = test_client.get("/pages/sessions")
        html = resp.text
        assert 'data-testid="session-card"' in html

    def test_has_topics_binding(self, test_client):
        resp = test_client.get("/pages/sessions")
        html = resp.text
        assert "s.topics" in html
        assert "sc-topic" in html


class TestRecentLoopWiring:
    """The Recent loop uses a div + @click, not an <a> wrapper (auto-ycry3).

    A div + @click lets the merged sc-org sc-actions button stop propagation
    to open the action sheet without triggering the row-level navigation.
    """

    def test_recent_loop_is_a_div_not_an_anchor(self, test_client):
        html = test_client.get("/pages/sessions").text
        # The Recent loop's wrapper carries recent-session-row; it must be a
        # <div ... data-testid="recent-session-row">, not <a ...>.
        import re
        # Search for <a ... recent-session-row — should NOT match
        assert not re.search(
            r"<a[^>]+data-testid=\"recent-session-row\"", html, re.DOTALL
        ), "Recent loop still uses <a href> wrapper; must be a <div @click>"

    def test_recent_loop_uses_click_navigate(self, test_client):
        html = test_client.get("/pages/sessions").text
        # The new <div> must bind @click="navigate(s)"
        assert 'data-testid="recent-session-row"' in html
        # The @click attribute appears as either @click or x-on:click depending
        # on build; normalise by checking for 'navigate(s)' in that neighbourhood.
        import re
        m = re.search(
            r'<div[^>]+@click\s*=\s*"navigate\(s\)"[^>]*data-testid="recent-session-row"',
            html,
            re.DOTALL,
        )
        assert m, "Recent loop div does not bind @click=\"navigate(s)\""


# ── JS Wiring (text analysis of source files) ───────────────────────


class TestSessionsJSWiring:
    """Verify sessions.js and session-store.js contain expected patterns."""

    @pytest.fixture(autouse=True)
    def _load_js(self):
        self.sessions_js = (JS_DIR / "pages" / "sessions.js").read_text()
        self.store_js = (JS_DIR / "lib" / "session-store.js").read_text()

    def test_update_from_store_reads_topics(self):
        # _updateFromStore should read topics from the Alpine store
        assert "s.topics" in self.sessions_js

    def test_seed_sets_topics(self):
        # Session store seed (moved from sessions.js) must set store.topics
        # This is the acceptance test for the topics bug fix
        assert "store.topics" in self.store_js, (
            "session-store.js seed does not set store.topics — topics bug not fixed"
        )

    def test_seed_sets_nag_fields(self):
        # Session store seed must set nagEnabled
        assert "store.nagEnabled" in self.store_js, (
            "session-store.js seed does not set store.nagEnabled"
        )

    def test_navigate_exists(self):
        assert "navigate(" in self.sessions_js

    def test_session_store_has_topics_default(self):
        assert "topics: []" in self.store_js

    def test_org_selection_filters_the_shared_recent_history_locally(self):
        assert "this.selectedOrg = slug;" in self.sessions_js
        assert "localStorage.setItem('sessionsOrgFilter', slug);" in self.sessions_js
        assert "_loadRecentHistory" in self.sessions_js
        assert "snapshot=1" in self.sessions_js
        assert "_fetchRecent" not in self.sessions_js

    def test_recent_history_loading_is_visible_but_nonblocking(self):
        """Regression: a background history fetch had no visible progress state."""
        template = SESSIONS_TEMPLATE.read_text()
        assert 'data-testid="recent-history-loading"' in template
        assert 'x-show="recentLoading"' in template
        assert "Loading history…" in template

    def test_registry_events_update_the_persistent_projection_without_refetching_history(self):
        """Regression: every registry event made an immediate and delayed DAO request."""
        assert "_applyOrBufferRecentRegistry(event && event.detail)" in self.sessions_js
        assert "pendingRegistry" in self.sessions_js
        assert "recent-sessions:changed" in self.sessions_js
        assert "_scheduleRecentRefresh" not in self.sessions_js
        assert "setTimeout(() => this._fetchRecent()" not in self.sessions_js
        assert "activeSessionIds: activeSessionIds || []" in self.store_js
        assert "store.graphSourceId = s.graph_source_id || '';" in self.store_js

    def test_active_projection_precedes_one_background_history_snapshot(self):
        """Regression: Recent loading must not delay the Active section's first paint."""
        assert "window.sessionStoreReady" in self.store_js
        assert "Promise.resolve(window.sessionStoreReady).finally" in self.sessions_js
        assert "nextPaint(function() { _loadRecentHistory(); });" in self.sessions_js

    def test_restart_action_precedes_close_and_calls_atomic_endpoint(self):
        # A remote card offers Close alone, earlier in the file (38a5f46f);
        # the local live menu must still list Restart before its own Close.
        restart = self.sessions_js.index("label: 'Restart Session'")
        assert "label: 'Close Session'" in self.sessions_js[restart:]
        assert "encodeURIComponent(tmux) + '/restart'" in self.sessions_js

class TestSessionsBoardHTML:
    """/sessions/board returns the page shell; /pages/sessions/board mounts the board."""

    def test_board_returns_200(self, test_client):
        resp = test_client.get("/sessions/board")
        assert resp.status_code == 200

    def test_board_fragment_mounts_component_and_partials(self, test_client):
        resp = test_client.get("/pages/sessions/board")
        assert resp.status_code == 200
        html = resp.text
        assert 'x-data="sessionsBoard()"' in html
        # The production card partial and the production viewer partial, not copies.
        assert 'class="session-card-wrap"' in html
        assert "displayEntries" in html
        # The board mounts the production viewer in panel mode. Options are
        # asserted in test_sessions_board.js; this only pins that it IS the
        # shared component rather than a copy.
        assert "sessionViewerPage({" in html and "mode:'panel'" in html

    def test_sessions_fragment_is_unchanged_by_the_board(self, test_client):
        # The board is its own surface: the Sessions fragment carries none of it.
        html = test_client.get("/pages/sessions").text
        assert "sessionsBoard" not in html
        assert "sb-board" not in html
