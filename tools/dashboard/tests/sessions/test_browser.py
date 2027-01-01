"""
Browser functional tests for the sessions page.

Tests BEHAVIOR through the user's perspective — not CSS classes or DOM structure.
Uses DASHBOARD_MOCK fixtures for data, agent-browser for interaction.

Every test answers: "Can the user see X?" — not "Does CSS class Y exist?"
"""
import json
import os
import signal
import subprocess
import time
import uuid
from pathlib import Path

import pytest

from tools.dashboard.tests import fixtures
from tools.dashboard.tests._xdist import bind_free_port, worker_test_port
from datetime import datetime, timedelta, timezone

from tools.dashboard.tests.sessions.conftest import (
    SESSIONS_PAGE_SESSIONS,
    RECENT_SESSIONS,
    sessions_page_fixture,
)


def _iso_inline(minutes_ago: int = 0) -> str:
    """Produce an ISO timestamp `minutes_ago` minutes before now."""
    return (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )


TEST_PORT = worker_test_port(8082)


# ── Agent Browser Helpers ─────────────────────────────────────────────

def ab(*args, stdin_text=None, timeout=10):
    """Run agent-browser --json, unwrap response envelope."""
    result = subprocess.run(
        ["agent-browser", "--json"] + list(args),
        capture_output=True, text=True, timeout=timeout,
        input=stdin_text,
    )
    for line in reversed(result.stdout.strip().split("\n")):
        line = line.strip()
        if not line:
            continue
        try:
            parsed = json.loads(line)
            if isinstance(parsed, dict) and "success" in parsed and "data" in parsed:
                return parsed["data"] if not parsed.get("error") else None
            return parsed
        except (json.JSONDecodeError, ValueError):
            pass
    return None


def ab_eval(js):
    """Evaluate JS via stdin IIFE, unwrap {origin, result}."""
    wrapped = f"(() => {{\n{js}\n}})()"
    result = ab("eval", "--stdin", stdin_text=wrapped)
    if isinstance(result, dict) and "result" in result:
        return result["result"]
    return result


def ab_raw(*args, timeout=10):
    return subprocess.run(
        ["agent-browser"] + list(args),
        capture_output=True, text=True, timeout=timeout,
    ).stdout


def ab_eval_until(js, settled, timeout=8.0, interval=0.25):
    """Re-evaluate *js* until ``settled(result)`` holds or *timeout* passes.

    Layout measured right after a viewport change or navigation is still
    settling under a loaded parallel run (the toolbar and desktop transcript
    checks failed in the full sweep and passed alone). The caller asserts on
    the returned result exactly as before; this only waits for it to settle.
    """
    deadline = time.time() + timeout
    result = ab_eval(js)
    while not _safe(settled, result) and time.time() < deadline:
        time.sleep(interval)
        result = ab_eval(js)
    return result


def _safe(predicate, value):
    try:
        return bool(predicate(value))
    except Exception:
        return False


# ── Test Harness ──────────────────────────────────────────────────────

class SessionsTestHarness:
    """Manages test server + fixture + browser for sessions page tests."""

    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.fixture_path = tmp_path / "fixtures.json"
        self.events_file = tmp_path / "events.jsonl"
        # Touch so the mock watcher's .exists() poll finds it immediately
        self.events_file.touch()
        self.proc = None
        self.nonce = uuid.uuid4().hex

    def set_fixture(self, fixture_dict):
        """Swap the fixture data. Mock DAO reads fresh on every request."""
        fixtures.write_fixture(
            {**fixture_dict, "__harness_nonce__": self.nonce}, self.fixture_path
        )

    def start_server(self):
        # Bind a kernel-assigned free port and hand its descriptor to uvicorn
        # via --fd. worker_test_port is worker-index-derived with no session
        # dimension, so two sessions bind the same port and a readiness probe
        # can answer from the other session's server (port-collision report,
        # auto-0812-211339). An OS-assigned port we already hold cannot collide.
        global TEST_PORT

        # static/tailwind.css is built and gitignored. Without it a fresh
        # checkout serves an unstyled page and the layout checks here fail
        # until some other test happens to build it.
        from tools.dashboard.mock_server import _ensure_tailwind_css

        _ensure_tailwind_css()

        sock, TEST_PORT = bind_free_port()

        env = os.environ.copy()
        env["DASHBOARD_MOCK"] = str(self.fixture_path)
        env["DASHBOARD_MOCK_EVENTS"] = str(self.events_file)
        repo_root = str(Path(__file__).resolve().parents[4])
        env["PYTHONPATH"] = repo_root
        # The server's output goes to a FILE, never to an undrained pipe:
        # nothing read the PIPE this used to be, so after enough logging
        # (about twenty classes in) the 64 KB buffer filled, the server's
        # next write blocked its event loop, and every request hung --
        # the "reopen timeouts" of TestLibrarianRecentTitle and
        # TestRecentSessionEndedEvent (auto-v797r). The file is also what
        # to read when a test here fails.
        self.server_log = open(self.tmp / "server.log", "wb")
        self.proc = subprocess.Popen(
            ["python3", "-m", "uvicorn", "tools.dashboard.server:app",
             "--fd", str(sock.fileno())],
            stdout=self.server_log, stderr=subprocess.STDOUT,
            env=env, cwd=repo_root, pass_fds=(sock.fileno(),),
        )
        sock.close()
        import httpx
        # 30s window: uvicorn imports the full server module; under 8-way
        # xdist contention plus per-module Chromium cold boots, 10s is
        # routinely exceeded on a loaded machine.
        for _ in range(60):
            try:
                r = httpx.get(
                    f"http://localhost:{TEST_PORT}/api/_mock/harness-nonce",
                    timeout=1,
                )
                if r.status_code == 200:
                    if r.json().get("nonce") != self.nonce:
                        self.stop()
                        raise RuntimeError(
                            "Mock server identity check failed: reached a "
                            "server that is not ours (nonce mismatch)."
                        )
                    return
            except httpx.HTTPError:
                pass
            time.sleep(0.5)
        self.stop()
        raise RuntimeError("Server failed to start")

    def stop(self):
        if self.proc:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.proc.kill()
        log = getattr(self, "server_log", None)
        if log is not None:
            log.close()

    def open_sessions_page(self):
        ab_raw("close")
        ab_raw("open", f"http://localhost:{TEST_PORT}/sessions",
               "--ignore-https-errors")
        # A cold Chromium under parallel load routinely blows past the old
        # fixed 3s sleep — poll until the page has actually painted either
        # session cards or its explicit empty state.
        deadline = time.time() + 20
        while time.time() < deadline:
            painted = ab_eval("""
                if (!window.Alpine) return false;
                if (document.querySelectorAll('[data-testid="session-card"]').length > 0) return true;
                return (document.body.innerText || '').indexOf('No ') !== -1;
            """)
            if painted is True:
                break
            time.sleep(0.5)
        ab_raw("set", "viewport", "430", "900")
        time.sleep(0.5)

    def card_count(self):
        """Count rendered session cards."""
        return ab_eval("""
            var cards = document.querySelectorAll('[data-testid="session-card"]');
            return cards.length;
        """)

    def card_session_ids(self):
        """Get data-session-id values from all cards."""
        return ab_eval("""
            var cards = document.querySelectorAll('[data-testid="session-card"]');
            return Array.from(cards).map(function(c) { return c.dataset.sessionId; });
        """) or []

    def visible_text(self):
        return ab_eval("return document.body.innerText") or ""

    def store_topics(self, session_id):
        """Read topics from Alpine.store('sessions')[session_id].topics."""
        return ab_eval(f"""
            var sessions = Alpine.store('sessions');
            var s = sessions && sessions['{session_id}'];
            if (s) return s.topics;
            return null;
        """)

    def store_nag(self, session_id):
        """Read nag fields from Alpine store."""
        return ab_eval(f"""
            var sessions = Alpine.store('sessions');
            var s = sessions && sessions['{session_id}'];
            if (s) return {{
                nagEnabled: s.nagEnabled,
                nagInterval: s.nagInterval,
                nagMessage: s.nagMessage
            }};
            return null;
        """)

    def topic_texts(self):
        """Get visible topic text from all sc-topic-item elements."""
        return ab_eval("""
            var items = document.querySelectorAll('.sc-topic-item');
            return Array.from(items).map(function(el) { return el.textContent.trim(); });
        """) or []

    def nag_bells_visible(self):
        """Count visible (active) nag bell indicators."""
        return ab_eval("""
            var bells = document.querySelectorAll('.sc-nag:not(.sc-nag-off)');
            return bells.length;
        """)

    def stats_text(self):
        """Get text content of stats row elements."""
        return ab_eval("""
            var vals = document.querySelectorAll('.sc-t3-val');
            return Array.from(vals).map(function(el) { return el.textContent.trim(); });
        """) or []


# ── Module-scoped fixture ────────────────────────────────────────────

@pytest.fixture(scope="module")
def h(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("sessions")
    harness = SessionsTestHarness(tmp)
    harness.set_fixture(sessions_page_fixture())
    harness.start_server()
    try:
        # try/finally so a setup failure still stops the uvicorn server —
        # a leaked server poisons the next file on this xdist worker.
        harness.open_sessions_page()
        yield harness
    finally:
        ab_raw("close")
        harness.stop()


# ── Tests ────────────────────────────────────────────────────────────


class TestUserCanSeeSessions:
    """When I open /sessions, can I see my active sessions?"""

    def test_cards_render(self, h):
        count = h.card_count()
        assert count >= 5, f"expected 5+ session cards, got {count}"

    def test_session_ids_set(self, h):
        ids = h.card_session_ids()
        assert "auto-test-alpha" in ids
        assert "host-test-delta" in ids

    def test_labels_visible(self, h):
        text = h.visible_text()
        assert "Alpha" in text
        assert "Beta Builder" in text

    def test_host_badge(self, h):
        text = h.visible_text()
        assert "Host" in text

    def test_role_badges(self, h):
        text = h.visible_text()
        assert "Designer" in text
        assert "Builder" in text


class TestSessionOverlayNavigation:
    """Opening a session from the list should preserve the mounted list underneath."""

    def test_open_and_back_preserve_sessions_dom(self, h):
        ab_eval("""
            var card = document.querySelector('[data-testid="session-card"][data-session-id="auto-test-alpha"]');
            if (card) card.dataset.overlayMarker = 'keep';
            navigateTo('/session/autonomy/auto-test-alpha?tmux=auto-test-alpha');
            return true;
        """)
        time.sleep(1.5)

        overlay_state = ab_eval("""
            var layer = document.getElementById('session-view-layer');
            var host = document.getElementById('session-view-host');
            var stack = document.getElementById('page-stack');
            var marked = document.querySelector('#content [data-overlay-marker="keep"]');
            return {
              path: window.location.pathname,
              overlayActive: !!(layer && layer.classList.contains('active')),
              fullscreen: document.body.classList.contains('fullscreen-page'),
              overlayBodyClass: document.body.classList.contains('session-overlay-active'),
              overlayPosition: layer ? getComputedStyle(layer).position : null,
              stackDisplay: stack ? getComputedStyle(stack).display : null,
              markedCardStillMounted: !!marked,
              overlayHostChildren: host ? host.children.length : -1,
            };
        """)
        assert overlay_state["path"] == "/session/autonomy/auto-test-alpha"
        assert overlay_state["overlayActive"], "Session overlay should be active when opened from /sessions"
        assert not overlay_state["fullscreen"], "Overlay navigation should not toggle body.fullscreen-page"
        assert overlay_state["overlayBodyClass"], "Overlay navigation should toggle the stacked mobile overlay body class"
        assert overlay_state["overlayPosition"] != "fixed", "Session overlay layer must not use position:fixed on mobile"
        assert overlay_state["stackDisplay"] == "grid", "Page stack should keep the mounted sessions list and overlay in one grid shell"
        assert overlay_state["markedCardStillMounted"], "Sessions list should remain mounted underneath the overlay"
        assert overlay_state["overlayHostChildren"] >= 1, "Overlay host should contain the mounted session viewer"

        ab_eval("""
            history.back();
            return true;
        """)
        time.sleep(1.0)

        back_state = ab_eval("""
            var layer = document.getElementById('session-view-layer');
            var host = document.getElementById('session-view-host');
            var marked = document.querySelector('#content [data-overlay-marker="keep"]');
            return {
              path: window.location.pathname,
              overlayActive: !!(layer && layer.classList.contains('active')),
              overlayBodyClass: document.body.classList.contains('session-overlay-active'),
              markedCardStillMounted: !!marked,
              overlayHostChildren: host ? host.children.length : -1,
            };
        """)
        assert back_state["path"] == "/sessions"
        assert not back_state["overlayActive"], "Overlay should close on Back"
        assert not back_state["overlayBodyClass"], "Closing the overlay should clear the mobile overlay body class"
        assert back_state["markedCardStillMounted"], "Back should reveal the original sessions DOM instead of rebuilding it"
        # 25c8ec7 fast-paths overlay Back: the viewer stays mounted in the
        # (hidden) host so an immediate re-open is instant. Only a real
        # route() away from /sessions destroys it.
        assert back_state["overlayHostChildren"] >= 1, (
            "Fast-path Back should leave the session viewer mounted in the hidden overlay host"
        )

    def test_desktop_navigation_keeps_dashboard_chrome_visible(self, h):
        ab_raw("set", "viewport", "1280", "900")
        time.sleep(0.5)
        try:
            ab_eval("""
                navigateTo('/session/autonomy/auto-test-alpha?tmux=auto-test-alpha');
                return true;
            """)
            time.sleep(1.5)

            desktop_state = ab_eval_until("""
                var layer = document.getElementById('session-view-layer');
                var content = document.querySelector('main#content');
                var viewer = document.querySelector('main#content .session-viewer');
                var header = document.querySelector('main#content .sv-header');
                var input = document.querySelector('main#content .sv-input');
                var entries = document.querySelector('main#content .sv-entries');
                var contentRect = content ? content.getBoundingClientRect() : null;
                var headerRect = header ? header.getBoundingClientRect() : null;
                var inputRect = input ? input.getBoundingClientRect() : null;
                var entriesRect = entries ? entries.getBoundingClientRect() : null;
                return {
                  path: window.location.pathname,
                  overlayActive: !!(layer && layer.classList.contains('active')),
                  fullscreen: document.body.classList.contains('fullscreen-page'),
                  headerVisible: (function(){ var e=document.querySelector('header'); return !!(e && e.offsetParent !== null); })(),
                  sidebarVisible: (function(){ var e=document.getElementById('sidebar'); return !!(e && e.offsetParent !== null); })(),
                  viewerInContent: !!viewer,
                  inputVisible: !!(input && input.offsetParent !== null),
                  inputInViewport: !!(inputRect && contentRect && inputRect.top >= contentRect.top && inputRect.bottom <= contentRect.bottom),
                  entriesBounded: !!(
                    entriesRect &&
                    headerRect &&
                    inputRect &&
                    entriesRect.top >= (headerRect.bottom - 1) &&
                    entriesRect.bottom <= (inputRect.top + 1)
                  ),
                };
            """, lambda r: r["inputInViewport"] and r["entriesBounded"])
            assert desktop_state["path"] == "/session/autonomy/auto-test-alpha"
            assert not desktop_state["overlayActive"], "Desktop session open should not use the fullscreen overlay"
            assert not desktop_state["fullscreen"], "Desktop session open should not toggle mobile fullscreen mode"
            assert desktop_state["headerVisible"], "Desktop session view should keep the global header visible"
            assert desktop_state["sidebarVisible"], "Desktop session view should keep the sidebar visible"
            assert desktop_state["viewerInContent"], "Desktop session view should render in the main content area"
            assert desktop_state["inputVisible"], "Desktop session view should keep the message composer visible"
            assert desktop_state["inputInViewport"], "Desktop session composer must remain inside the viewport"
            assert desktop_state["entriesBounded"], "Desktop transcript pane must stay bounded between the header and composer"
        finally:
            ab_eval("""
                if (window.location.pathname !== '/sessions') navigateTo('/sessions');
                return true;
            """)
            time.sleep(1.0)
            ab_raw("set", "viewport", "430", "900")
            time.sleep(0.5)

    def test_mobile_session_overlay_worktree_review_stacks_above_viewer(self, h):
        ab_eval("""
            navigateTo('/session/autonomy/auto-test-alpha?tmux=auto-test-alpha');
            return true;
        """)
        time.sleep(1.5)
        try:
            open_state = ab_eval("""
                var reviewBtn = document.querySelector('#session-view-layer [data-testid="session-worktree-review-button"]');
                if (reviewBtn) reviewBtn.click();
                return !!reviewBtn;
            """)
            assert open_state, "Mobile session overlay did not render the worktree review button"
            time.sleep(1.0)

            review_state = ab_eval("""
                var detail = document.querySelector('[data-testid="worktree-commit-detail"]')
                  || document.querySelector('[data-testid="worktree-dirty-detail"]');
                var shell = detail ? detail.querySelector('.worktree-review-shell') : null;
                var pointEl = document.elementFromPoint(Math.floor(window.innerWidth / 2), Math.min(window.innerHeight - 20, 120));
                var topDetail = pointEl && pointEl.closest('[data-testid="worktree-commit-detail"], [data-testid="worktree-dirty-detail"]');
                var wtZ = detail ? getComputedStyle(detail).zIndex : '';
                var svLayer = document.getElementById('session-view-layer');
                var svZ = svLayer ? getComputedStyle(svLayer).zIndex : '';
                return {
                  path: window.location.pathname,
                  detailOpen: !!detail,
                  shellVisible: !!(shell && shell.offsetParent !== null),
                  topmostIsReview: !!topDetail,
                  worktreeOverlayZ: wtZ,
                  sessionLayerZ: svZ,
                };
            """)
            assert review_state["path"] == "/session/autonomy/auto-test-alpha"
            assert review_state["detailOpen"], "Worktree review did not open from the mobile session overlay"
            assert review_state["shellVisible"], "Worktree review shell is not visible after opening"
            assert review_state["topmostIsReview"], "Worktree review should stack above the fullscreen session viewer on mobile"
            assert int(review_state["worktreeOverlayZ"] or 0) > int(review_state["sessionLayerZ"] or 0), (
                "Worktree review overlay z-index must exceed the fullscreen session-view layer"
            )
        finally:
            ab_eval("""
                if (window._worktreeReviewOverlay) {
                  window._worktreeReviewOverlay.selectedCommit = null;
                  window._worktreeReviewOverlay.selectedDirtyRow = null;
                }
                if (window.location.pathname !== '/sessions') history.back();
                return true;
            """)
            time.sleep(1.0)


class TestTopicsRender:
    """Topics from the API appear on session cards."""

    def test_store_has_topics(self, h):
        """Acceptance test: store.topics is populated (not empty default)."""
        topics = h.store_topics("auto-test-alpha")
        assert topics is not None
        assert len(topics) >= 2, f"expected 2+ topics, got {topics}"

    def test_topics_visible_on_cards(self, h):
        topics = h.topic_texts()
        assert len(topics) >= 3, f"expected 3+ topic items visible, got {topics}"

    def test_topic_text_matches_fixtures(self, h):
        topics = h.topic_texts()
        assert "Redesigning session cards" in topics
        assert "Asset pipeline" in topics


class TestNagIndicator:
    """Sessions with active nag show a bell indicator."""

    def test_active_nag_bell_visible(self, h):
        # Gamma has nag_enabled — at least 1 visible (non-off) bell per card
        # Cards have both compact and stats row bells, so count may vary
        count = h.nag_bells_visible()
        assert count >= 1, f"expected at least 1 active nag bell, got {count}"


class TestLiveCardActionsMenu:
    """Live cards expose Restart immediately above destructive Close."""

    def test_restart_is_immediately_above_close(self, h):
        labels = ab_eval("""
            var card = document.querySelector('[data-session-id="auto-test-alpha"]');
            var btn = card && card.querySelector('[data-testid="session-actions-btn"]');
            if (!btn) return null;
            btn.click();
            var store = Alpine.store('actionSheet');
            return store.actions.map(function(action) { return action.label; });
        """)
        try:
            assert labels is not None, "Live session actions button was not found"
            restart = labels.index("Restart Session")
            close = labels.index("Close Session")
            assert close == restart + 1, f"Unexpected live action order: {labels}"
        finally:
            ab_eval("window.actionSheet.dismiss(); return true;")


class TestStatsRow:
    """Turn counts and context tokens appear in stats."""

    def test_turns_visible(self, h):
        text = h.visible_text()
        assert "150" in text or "200" in text or "300" in text

    def test_context_tokens_visible(self, h):
        # 80000 → "80K", 120000 → "120K", 250000 → "250K"
        text = h.visible_text()
        assert "80K" in text or "120K" in text or "250K" in text


class TestStableActiveOrdering:
    """Active cards move only at an explicit ordering boundary."""

    def test_launching_card_enters_active_at_top_and_stays_while_visible(self, h):
        transition = ab_eval("""
            var root = document.querySelector('[x-data="sessionsPage()"]');
            var d = root && root._x_dataStack && root._x_dataStack[0];
            if (!d) return null;
            window.__launchOrderTest = {
              interactive: d.interactive,
              activeOrder: d._activeOrder,
              launchingIds: d._launchingSessionIds,
              activeSortDirection: d.activeSortDirection,
            };
            d.activeSortDirection = 'desc';
            var launched = {
              session_id: 'auto-just-launched',
              type: 'container',
              created_at: Date.now() / 1000 + 100,
              last_activity: 0,
              last_input_at: 0,
              entry_count: -1,
              context_tokens: -1,
              _launching: true,
            };
            d.interactive = d.interactive.concat([launched]);
            d.refreshActiveOrder();
            var whileLaunching = d.sortedInteractive.map(function(s) { return s.session_id; });
            launched._launching = false;
            d._reconcileActiveOrder();
            var afterLaunch = d.sortedInteractive.map(function(s) { return s.session_id; });
            d._reconcileActiveOrder();
            var whileVisible = d.sortedInteractive.map(function(s) { return s.session_id; });
            return {
              whileLaunching: whileLaunching,
              afterLaunch: afterLaunch,
              whileVisible: whileVisible,
            };
        """)
        try:
            assert transition is not None
            assert "auto-just-launched" not in transition["whileLaunching"]
            assert transition["afterLaunch"][0] == "auto-just-launched"
            assert transition["whileVisible"] == transition["afterLaunch"]
        finally:
            ab_eval("""
                var root = document.querySelector('[x-data="sessionsPage()"]');
                var d = root._x_dataStack[0];
                var saved = window.__launchOrderTest;
                d.interactive = saved.interactive;
                d._activeOrder = saved.activeOrder;
                d._launchingSessionIds = saved.launchingIds;
                d.activeSortDirection = saved.activeSortDirection;
                delete window.__launchOrderTest;
                return true;
            """)

    def test_live_activity_does_not_move_cards_until_foreground(self, h):
        before = ab_eval("""
            var root = document.querySelector('[x-data="sessionsPage()"]');
            var d = root && root._x_dataStack && root._x_dataStack[0];
            if (!d) return null;
            d.activeSort = 'lastActivity';
            d.activeSortDirection = 'desc';
            d.refreshActiveOrder();
            var cards = document.querySelectorAll(
              '[data-testid="active-sessions-section"] [data-testid="session-card"]'
            );
            var ids = Array.from(cards).map(function(c) { return c.dataset.sessionId; });
            var target = ids[ids.length - 1];
            window.__stableSortTest = {
              target: target,
              previous: Alpine.store('sessions')[target].lastActivity,
              before: ids,
            };
            Alpine.store('sessions')[target].lastActivity = Date.now() / 1000 + 10000;
            window.dispatchEvent(new CustomEvent('sessions:store-changed', {detail:{reason:'test'}}));
            return window.__stableSortTest;
        """)
        assert before and before["target"]
        time.sleep(0.5)
        while_visible = ab_eval("""
            return Array.from(document.querySelectorAll(
              '[data-testid="active-sessions-section"] [data-testid="session-card"]'
            )).map(function(c) { return c.dataset.sessionId; });
        """)
        assert while_visible == before["before"], (
            "A live activity update reordered cards while the list was visible"
        )

        after = ab_eval("""
            window.dispatchEvent(new CustomEvent('app:navigated', {detail:{path:'/sessions'}}));
            var root = document.querySelector('[x-data="sessionsPage()"]');
            return root._x_dataStack[0].sortedInteractive.map(function(s) { return s.session_id; });
        """)
        assert after[0] == before["target"], "Foregrounding Sessions did not apply the latest order"

        ab_eval("""
            var t = window.__stableSortTest;
            Alpine.store('sessions')[t.target].lastActivity = t.previous;
            var root = document.querySelector('[x-data="sessionsPage()"]');
            root._x_dataStack[0]._updateFromStore();
            root._x_dataStack[0].refreshActiveOrder();
            delete window.__stableSortTest;
            return true;
        """)

    def test_recent_input_and_direction_toggle(self, h):
        descending = ab_eval("""
            var root = document.querySelector('[x-data="sessionsPage()"]');
            var d = root && root._x_dataStack && root._x_dataStack[0];
            if (!d) return null;
            d.activeSort = 'recentInput';
            d.activeSortDirection = 'desc';
            d.refreshActiveOrder();
            return d.sortedInteractive.map(function(s) { return s.session_id; });
        """)
        assert descending[:4] == [
            "auto-test-beta", "host-test-delta", "auto-test-alpha", "auto-test-gamma"
        ]
        assert descending[-1] == "auto-test-epsilon", "A session with no input should be oldest"

        ascending = ab_eval("""
            // The chosen sort again turns it around.
            document.querySelector('[data-testid="active-sort-option-recentInput"]').click();
            var root = document.querySelector('[x-data="sessionsPage()"]');
            var d = root._x_dataStack[0];
            return {
              ids: d.sortedInteractive.map(function(s) { return s.session_id; }),
              label: d.activeSortDirectionTitle(),
            };
        """)
        assert ascending["ids"][0] == "auto-test-epsilon"
        assert "Ascending" in ascending["label"]

        ab_eval("""
            var root = document.querySelector('[x-data="sessionsPage()"]');
            var d = root._x_dataStack[0];
            d.activeSort = 'lastActivity';
            d.activeSortDirection = 'desc';
            localStorage.setItem('sessionsActiveSortDirection', 'desc');
            d._updateFromStore();
            d.refreshActiveOrder();
            return true;
        """)

    def test_the_sheet_offers_every_sort(self, h):
        options = ab_eval("""
            return Array.from(document.querySelectorAll('[data-testid="active-sort-choices"] button'))
              .map(function(o) { return o.textContent.trim(); });
        """)
        assert options == ["Recent Activity", "Recent Input", "Longest Idle", "Most Turns", "Most Context"]


ORGS = """
    var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
    window.__orgs = window.__orgs || {list: d.orgFilterList, selected: d.selectedOrg};
    d.orgFilterList = Array.from({length: %d}, function (_, i) {
      return {slug: 'org-' + i, name: 'Organization ' + i, color: '#10b981', initial: String(i), favicon: null}; });
    d.selectedOrg = '';
    return true;
"""
ORGS_BACK = """
    var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
    if (window.__orgs) { d.orgFilterList = window.__orgs.list; d.pickOrgFilter(''); d.selectedOrg = window.__orgs.selected; delete window.__orgs; }
    d.viewOpen = false; d.showKind('all');
    return true;
"""


class TestTopRow:
    """The top of the page is one row, and a sheet behind the word Sessions."""

    @pytest.mark.parametrize("width", [320, 390, 768, 1440])
    def test_one_row_that_fits(self, h, width):
        ab_raw("set", "viewport", str(width), "900")
        try:
            ab_eval(ORGS % 9)
            row = ab_eval_until("""
                var row = document.querySelector('[data-testid="sessions-page-toolbar"]'), r = row.getBoundingClientRect();
                var parts = Array.from(row.querySelectorAll('h2, .sessions-orgs, .sessions-refresh, .sessions-launch-control > button'));
                var boxes = parts.map(function (e) { return e.getBoundingClientRect(); });
                return {height: r.height, left: r.left, right: r.right, wide: innerWidth,
                        centers: boxes.map(function (b) { return b.top + b.height / 2; }),
                        edges: boxes.map(function (b) { return [b.left, b.right]; }),
                        page: document.documentElement.scrollWidth};
            """, lambda r: r is not None and len(r["edges"]) == 4)
            assert row["height"] == 44, row
            assert max(row["centers"]) - min(row["centers"]) <= 1, row
            for (_, right), (left, _) in zip(row["edges"], row["edges"][1:]):
                assert right <= left + 1, f"Two parts of the row overlap: {row}"
            assert row["edges"][-1][1] <= row["right"] + 1 and row["page"] <= row["wide"], row
        finally:
            ab_eval(ORGS_BACK)
            ab_raw("set", "viewport", "1440", "900")

    @pytest.mark.parametrize("width", [320, 360, 375, 390, 402, 412, 430, 440, 768])
    def test_the_next_organization_shows_by_half(self, h, width):
        ab_raw("set", "viewport", str(width), "844")
        try:
            ab_eval(ORGS % 12)
            shown = ab_eval_until("""
                var row = document.querySelector('.sessions-orgs'), edge = row.getBoundingClientRect().right;
                var all = Array.from(row.querySelectorAll('button > span'));
                if (all.length !== 12 || !row.classList.contains('more-right')) return null;
                return all.map(function (e) { var r = e.getBoundingClientRect(); return Math.max(0, Math.min(1, (edge - r.left) / r.width)); });
            """, lambda r: r is not None and any(0.4 < x < 0.6 for x in r))
            assert shown[0] == 1, shown
        finally:
            ab_eval(ORGS_BACK)
            ab_raw("set", "viewport", "1440", "900")

    def test_many_organizations_slide_and_keep_their_place(self, h):
        ab_raw("set", "viewport", "390", "844")
        try:
            ab_eval(ORGS % 9)
            first = ab_eval_until("""
                var row = document.querySelector('.sessions-orgs'), last = row.querySelectorAll('button')[8];
                if (!last || row.scrollWidth <= row.clientWidth || !row.classList.contains('more-right')) return null;
                var half = (row.clientWidth / row.querySelector('button').offsetWidth) % 1;
                row.scrollLeft = 9999;
                return {at: row.scrollLeft, half: half, touch: getComputedStyle(row).touchAction};
            """, lambda r: r is not None)
            assert first["at"] > 0 and first["touch"] == "pan-x", first
            assert 0.15 < first["half"] < 0.85, f"Nothing shows that more follow: {first}"
            after = ab_eval_until("""
                var row = document.querySelector('.sessions-orgs'), last = row.querySelectorAll('button')[8];
                if (!row.classList.contains('has-one')) { last.click(); return null; }
                return {at: row.scrollLeft, pressed: last.getAttribute('aria-pressed'),
                        picked: Alpine.$data(row).selectedOrg, right: row.classList.contains('more-right')};
            """, lambda r: r is not None)
            assert after == {"at": first["at"], "pressed": "true", "picked": "org-8", "right": False}
            again = ab_eval("""
                document.querySelectorAll('.sessions-orgs button')[8].click();
                return Alpine.$data(document.querySelector('.sessions-orgs')).selectedOrg;
            """)
            assert again == "", "A second tap shows all organizations"
        finally:
            ab_eval(ORGS_BACK)
            ab_raw("set", "viewport", "1440", "900")

    def test_ones_own_organization_has_three_taps_and_the_cards_stay(self, h):
        """All of one's own, the host terminals alone, everything. A hidden card is the same card when it is back."""
        look = """
            var b = document.querySelector('[data-testid="org-filter-option-personal"]');
            if (%s) b.click();
            var cards = Array.from(document.querySelectorAll('[data-testid="active-sessions-section"] [data-testid="session-card"]'));
            window.__cards = window.__cards || cards;
            return new Promise(function (done) { Alpine.nextTick(function () { done({
                shown: cards.filter(function (c) { return c.offsetHeight; }).map(function (c) { return c.dataset.sessionId; }).sort(),
                same: cards.length === window.__cards.length && cards.every(function (c, i) { return c === window.__cards[i]; }),
                pressed: b.getAttribute('aria-pressed'), name: b.getAttribute('aria-label'),
                ring: getComputedStyle(b.querySelector('span')).boxShadow}); }); });
        """
        try:
            ab_eval("""
                var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
                window.__orgs = {list: d.orgFilterList, selected: d.selectedOrg};
                window.__rows = d.interactive.map(function (s) { return [s, s.org, s.type, s.session_type]; });
                d.orgFilterList = [{slug: 'personal', name: 'Rosa Vidal', color: '#7c3aed', initial: 'R', favicon: null, personal: true},
                                   {slug: 'tools', name: 'Tool Library', color: '#3a86c8', initial: 'T', favicon: null, personal: false}];
                d.pickOrgFilter('');
                d.interactive.forEach(function (s, i) { s.org = {slug: i < 2 ? 'personal' : 'tools'}; s.type = i === 0 ? 'host' : 'container'; s.session_type = i === 0 ? 'host' : 'interactive'; });
                return true;
            """)
            ab_eval_until("return !!document.querySelector('[data-testid=\"org-filter-option-personal\"]');", bool)
            everything = ab_eval(look % "false")
            own, hosts, again = (ab_eval(look % "true") for _ in range(3))
            assert len(own["shown"]) == 2 and len(hosts["shown"]) == 1 and set(hosts["shown"]) < set(own["shown"]), (own, hosts)
            assert again["shown"] == everything["shown"] and len(again["shown"]) > 2, again
            assert [x["pressed"] for x in (own, hosts, again)] == ["true", "true", "false"]
            assert hosts["name"] == "Rosa Vidal, host terminals" and own["name"] == again["name"] == "Rosa Vidal"
            assert len({own["ring"], hosts["ring"], again["ring"]}) == 3, "Each step has a ring of its own"
            assert own["same"] and hosts["same"] and again["same"], "A filter built the cards anew"
        finally:
            ab_eval("""
                (window.__rows || []).forEach(function (r) { r[0].org = r[1]; r[0].type = r[2]; r[0].session_type = r[3]; });
                delete window.__rows; delete window.__cards;
                return true;
            """)
            ab_eval(ORGS_BACK)

    @pytest.mark.parametrize("width", [390, 1440])
    def test_the_sheet_opens_fits_and_closes(self, h, width):
        ab_raw("set", "viewport", str(width), "844")
        try:
            ab_eval("document.querySelector('[data-testid=\"sessions-view-button\"]').click(); return true;")
            box = ab_eval_until("""
                var sheet = document.querySelector('[data-testid="sessions-view"]'), b = sheet.getBoundingClientRect();
                if (!b.height || sheet.getAnimations().length) return null;
                var small = Array.from(sheet.querySelectorAll('button')).filter(function (e) { return e.offsetHeight < 44; });
                return {left: b.left, right: b.right, top: b.top, bottom: b.bottom, wide: innerWidth, high: innerHeight, small: small.length};
            """, lambda r: r is not None)
            assert box["left"] >= 0 and box["right"] <= box["wide"] and box["top"] >= 0 and box["bottom"] <= box["high"] + 1, box
            assert box["small"] == 0, "A choice is too small for a finger"
            ab_eval("document.querySelector('[data-testid=\"sessions-view-veil\"]').click(); return true;")
            ab_eval_until("return document.querySelector('[data-testid=\"sessions-view\"]').offsetHeight === 0;", bool)
        finally:
            ab_eval(ORGS_BACK)
            ab_raw("set", "viewport", "1440", "900")

    def test_a_filter_stands_under_the_row_and_a_tap_removes_it(self, h):
        try:
            ab_eval("document.querySelector('[data-testid=\"kind-option-working\"]').click(); return true;")
            chip = ab_eval_until("""
                var c = document.querySelector('[data-testid="chip-kind"]');
                return c && c.offsetHeight ? c.textContent.trim() : null;
            """, lambda r: r is not None)
            assert chip == "Working"
            ab_eval("document.querySelector('[data-testid=\"chip-kind\"]').click(); return true;")
            ab_eval_until("return document.querySelector('[data-testid=\"sessions-chips\"]').offsetHeight === 0;", bool)
        finally:
            ab_eval(ORGS_BACK)


class TestLaunchMenu:
    def test_launch_menu_stays_inside_viewport_with_all_orgs(self, h):
        ab_raw("set", "viewport", "768", "900")
        try:
            ab_eval("""
                var root = document.querySelector('[x-data="sessionsPage()"]');
                root._x_dataStack[0].pickOrgFilter('');
                document.querySelector('[data-testid="session-launch-dropdown"] button').click();
                return true;
            """)
            time.sleep(0.2)
            menu = ab_eval("""
                var root = document.querySelector('[data-testid="session-launch-dropdown"]');
                var panel = root.querySelector('.sessions-launch-menu');
                var r = panel.getBoundingClientRect();
                return {left:r.left, right:r.right, width:r.width, viewport:window.innerWidth};
            """)
            assert menu["width"] > 0, "Create-workspace menu did not open"
            assert menu["left"] >= 0 and menu["right"] <= menu["viewport"]
        finally:
            ab_eval("""
                var button = document.querySelector('[data-testid="session-launch-dropdown"] button');
                var root = button && button.parentElement;
                if (root && root._x_dataStack && root._x_dataStack[0].open) button.click();
                return true;
            """)
            ab_raw("set", "viewport", "1440", "900")


class TestPageGutterAndRowAlignment:
    """One page gutter on both sides; controls in a row share a centerline."""

    @pytest.mark.parametrize("width", [390, 1440])
    def test_toolbar_and_cards_share_both_edges(self, h, width):
        ab_raw("set", "viewport", str(width), "900")
        edges = ab_eval_until("""
            var toolbar = document.querySelector('[data-testid="sessions-page-toolbar"]');
            var launch = toolbar && toolbar.querySelector('[data-testid="session-launch-dropdown"] > button');
            var card = document.querySelector('[data-session-id="auto-test-alpha"]');
            if (!toolbar || !launch || !card || !card.offsetWidth) return null;
            var content = document.getElementById('content').getBoundingClientRect();
            var tr = toolbar.getBoundingClientRect(), lr = launch.getBoundingClientRect();
            var cr = card.getBoundingClientRect();
            var cs = getComputedStyle(document.getElementById('content'));
            return {toolbarLeft: tr.left, cardLeft: cr.left, toolbarRight: tr.right,
                    cardRight: cr.right, launchRight: lr.right, contentLeft: content.left,
                    padLeft: parseFloat(cs.paddingLeft), padRight: parseFloat(cs.paddingRight)};
        """, lambda r: r is not None)
        assert edges is not None
        assert edges["padLeft"] == edges["padRight"], f"Asymmetric page gutter: {edges}"
        assert abs(edges["toolbarLeft"] - edges["cardLeft"]) <= 1, edges
        assert abs(edges["toolbarRight"] - edges["cardRight"]) <= 1, edges
        if width < 768:
            # Mobile: the narrow gutter the + button used to sit at alone.
            assert edges["padLeft"] == 8, edges
            assert abs(edges["launchRight"] - edges["cardRight"]) <= 1, (
                "The create button does not share the cards' right edge: %s" % edges
            )

    def test_section_header_controls_share_a_centerline(self, h):
        ab_raw("set", "viewport", "1440", "900")
        rows = ab_eval_until("""
            var heads = Array.from(document.querySelectorAll('h2'))
              .filter(function (x) { return /^(Recent )?Sessions$/.test(x.textContent.trim()); });
            if (heads.length < 2) return null;
            return heads.map(function (head) {
              var row = head.parentElement;
              return Array.from(row.querySelectorAll('h2, .sort-toggle, button'))
                .filter(function (e) { return e.offsetHeight && e.getClientRects().length; })
                .map(function (e) { var b = e.getBoundingClientRect(); return b.top + b.height / 2; });
            });
        """, lambda r: r is not None)
        assert rows is not None
        for centers in rows:
            assert max(centers) - min(centers) <= 0.5, f"Row controls are misaligned: {centers}"


class TestMachineFilter:
    """The sheet's machine choices list machines running live sessions and
    narrows the cards to one of them."""

    def test_pick_a_machine_to_see_only_its_sessions(self, h):
        ab_raw("set", "viewport", "1440", "900")
        added = ab_eval("""
            var st = Alpine.store('sessions');
            var base = st['auto-test-alpha'];
            if (!base) return null;
            st['auto-test-remote@sjc'] = Object.assign({}, base, {
              entries: [], label: 'Remote on SJC', machine: 'SJC',
              machinePub: 'abc123', machineReachable: true,
            });
            var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
            d._updateFromStore();
            return true;
        """)
        assert added, "Fixture session auto-test-alpha missing from the store"
        try:
            options = ab_eval_until("""
                var opts = Array.from(document.querySelectorAll('[data-testid^="machine-filter-option-"]'))
                  .map(function (b) { return b.dataset.testid.replace('machine-filter-option-', ''); });
                return opts.indexOf('SJC') === -1 ? null : opts;
            """, lambda r: r is not None)
            assert options and options[0] == "all" and "SJC" in options and "@local" in options, options
            state = ab_eval_until("""
                var opt = document.querySelector('[data-testid="machine-filter-option-SJC"]');
                if (opt) opt.click();
                var ids = Array.from(document.querySelectorAll('[data-testid="session-card"]'))
                  .filter(function (c) { return c.offsetHeight; })
                  .map(function (c) { return c.dataset.sessionId; });
                return ids.length === 1 ? ids : null;
            """, lambda r: r is not None)
            assert state == ["auto-test-remote@sjc"], f"SJC filter showed {state}"
        finally:
            ab_eval("""
                var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
                d.pickMachineFilter('');
                delete Alpine.store('sessions')['auto-test-remote@sjc'];
                d._updateFromStore();
                return true;
            """)


    def test_launching_tile_shows_under_any_machine_choice(self, h):
        """A launch on a machine with nothing live has no option to reveal it
        under, so Launching is exempt from the machine filter (auto-vd18w)."""
        ab_raw("set", "viewport", "1440", "900")
        ok = ab_eval("""
            var st = Alpine.store('sessions');
            var base = st['auto-test-alpha'];
            if (!base) return null;
            st['auto-test-remote@sjc'] = Object.assign({}, base, {
              entries: [], label: 'Remote on SJC', machine: 'SJC',
              machinePub: 'abc123', machineReachable: true,
            });
            st['pending-ghost@ashburn'] = Object.assign({}, base, {
              entries: [], label: 'Ghost launch', machine: 'Ashburn',
              _launching: true, startedAt: Date.now(),
            });
            var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
            d._updateFromStore();
            d.pickMachineFilter('SJC');
            return true;
        """)
        assert ok
        try:
            shown = ab_eval_until("""
                var ids = Array.from(document.querySelectorAll('[data-testid="session-card"]'))
                  .filter(function (c) { return c.offsetHeight; })
                  .map(function (c) { return c.dataset.sessionId; });
                return ids.indexOf('auto-test-remote@sjc') === -1 ? null : ids;
            """, lambda r: r is not None)
            assert shown and "pending-ghost@ashburn" in shown, (
                f"The launching tile was hidden by the SJC filter: {shown}"
            )
            assert "auto-test-alpha" not in shown, f"Local live card escaped the filter: {shown}"
        finally:
            ab_eval("""
                var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
                d.pickMachineFilter('');
                var st = Alpine.store('sessions');
                delete st['auto-test-remote@sjc'];
                delete st['pending-ghost@ashburn'];
                d._updateFromStore();
                return true;
            """)


class TestLaunchMenuOrgStrip:
    """Under All Orgs the + menu lists one organization's workspaces at a time."""

    def test_strip_switches_the_listed_organization(self, h):
        ab_raw("set", "viewport", "390", "900")
        seeded = ab_eval("""
            var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
            d.selectedOrg = '';
            d._fetchProjects = function () {};
            d.orgGroups = [
              {org: {slug: 'autonomy', name: 'Autonomy', color: '#6C63FF', initial: 'A', resolved: true},
               projects: [{id: 'autonomy-developer', name: 'Developer', description: 'Core platform'}]},
              {org: {slug: 'anchore', name: 'Anchore', color: '#2D7DD2', initial: 'A', resolved: true},
               projects: [{id: 'ai-recon', name: 'AI Recon', description: 'Recon'},
                          {id: 'widgets-ng', name: 'Widgets NG', description: 'NG'}]},
            ];
            d.launchOrg = 'autonomy';
            document.querySelector('[data-testid="session-launch-dropdown"] > button').click();
            return true;
        """)
        assert seeded
        try:
            first = ab_eval_until("""
                var strip = document.querySelector('[data-testid="launch-org-strip"]');
                if (!strip || !strip.offsetParent) return null;
                var visible = function (sel) {
                  return Array.from(document.querySelectorAll(sel)).filter(function (e) { return e.offsetParent; });
                };
                return {tabs: visible('[data-testid^="launch-org-tab-"]').length,
                        workspaces: visible('[data-testid^="workspace-"]').map(function (b) { return b.dataset.testid; }),
                        headers: visible('.sessions-launch-menu [data-testid="org-header"]').length};
            """, lambda r: r is not None and r["workspaces"])
            assert first == {"tabs": 2, "workspaces": ["workspace-autonomy-developer"], "headers": 0}, first
            second = ab_eval_until("""
                var tab = document.querySelector('[data-testid="launch-org-tab-anchore"]');
                if (tab.getAttribute('aria-selected') !== 'true') tab.click();
                var ws = Array.from(document.querySelectorAll('[data-testid^="workspace-"]'))
                  .filter(function (e) { return e.offsetParent; }).map(function (b) { return b.dataset.testid; });
                return ws.indexOf('workspace-ai-recon') === -1 ? null : ws;
            """, lambda r: r is not None)
            assert second == ["workspace-ai-recon", "workspace-widgets-ng"], second
        finally:
            ab_eval("""
                var b = document.querySelector('[data-testid="session-launch-dropdown"] > button');
                if (document.querySelector('.sessions-launch-menu').offsetParent) b.click();
                return true;
            """)


class TestCardActionsTapTarget:
    def test_org_glyph_button_has_a_finger_sized_hit_area(self, h):
        ab_raw("set", "viewport", "390", "900")
        hits = ab_eval_until("""
            var card = document.querySelector('[data-session-id="auto-test-alpha"]');
            // A card renders one actions button per zoom layout; test the visible one.
            var btn = card && Array.from(card.querySelectorAll('[data-testid="session-actions-btn"]'))
              .find(function (b) { return b.offsetWidth; });
            if (!btn) return null;
            btn.scrollIntoView({block: 'center'});
            var r = btn.getBoundingClientRect(), cx = r.left + r.width / 2, cy = r.top + r.height / 2;
            function hit(dx, dy) {
              var e = document.elementFromPoint(cx + dx, cy + dy);
              return !!(e && e.closest('[data-testid="session-actions-btn"]'));
            }
            return {glyph: r.width, up: hit(0, -18), down: hit(0, 18), right: hit(16, 0),
                    left: hit(-14, 0)};
        """, lambda r: r is not None)
        assert hits is not None
        assert hits["glyph"] <= 16, "The visible glyph should not have grown"
        assert all(hits[k] for k in ("up", "down", "right", "left")), (
            f"Taps near the org glyph miss the actions button: {hits}"
        )

    @pytest.mark.parametrize("zoom", ["compact", "normal"])
    def test_resume_pill_right_edge_resumes(self, h, zoom):
        """The enlarged hit area must not swallow the Resume pill beside it."""
        ab_raw("set", "viewport", "390", "900")
        result = ab_eval_until("""
            var root = document.querySelector('[x-data="sessionsPage()"]');
            var d = root && root._x_dataStack && root._x_dataStack[0];
            if (!d || !d.recent.length) return null;
            if (!window.__resumeSpy) {
              window.__resumeSpy = {calls: 0};
              d.resumeSession = function () { window.__resumeSpy.calls++; };
            }
            d.setZoom('%s');
            d.recent.forEach(function (s) { s.resumable = true; });
            var pill = Array.from(document.querySelectorAll('[data-testid="sc-resume-pill"]'))
              .find(function (p) { return p.offsetWidth; });
            if (!pill) return null;
            pill.scrollIntoView({block: 'center'});
            var r = pill.getBoundingClientRect();
            var target = document.elementFromPoint(r.right - 1, r.top + r.height / 2);
            var before = window.__resumeSpy.calls;
            if (target) target.click();
            var sheet = Alpine.store('actionSheet');
            return {onPill: !!(target && target.closest('[data-testid="sc-resume-pill"]')),
                    resumed: window.__resumeSpy.calls > before,
                    menuOpened: !!(sheet && sheet.open)};
        """ % zoom, lambda r: r is not None)
        try:
            assert result is not None, "No visible Resume pill on a resumable recent card"
            assert result["onPill"] and result["resumed"], (
                f"A tap on the Resume pill's right edge did not resume: {result}"
            )
            assert not result["menuOpened"], f"The tap opened the actions menu: {result}"
        finally:
            ab_eval("""
                if (window.actionSheet) window.actionSheet.dismiss();
                var d = document.querySelector('[x-data="sessionsPage()"]')._x_dataStack[0];
                d.setZoom('normal');
                return true;
            """)


class TestRecentSessions:
    """Recent sessions section shows historical sessions."""

    def test_remote_resume_shows_the_full_refusal_until_retry(self, h):
        fixture = sessions_page_fixture()
        fixture["recent_sessions"] = [{
            "id": "remote-resumable",
            "type": "session",
            "title": "Remote history",
            "tmux_session": "auto-remote@SJC",
            "machine": "SJC",
            "project": "[autonomy]",
            "resumable": True,
            "last_activity_at": _iso_inline(minutes_ago=1),
        }]
        h.set_fixture(fixture)
        try:
            h.open_sessions_page()
            ab_raw("set", "viewport", "390", "844")
            assert ab_eval_until(
                """return [...document.querySelectorAll('[data-testid="recent-session-row"] [data-testid="sc-resume-pill"]')]
                    .some(button => button.getClientRects().length);""", bool)
            assert ab_eval("""
                const fetchBefore = window.fetch;
                window.resumeAttempts = [];
                window.remoteRefusal = "Couldn’t fetch the code. Git: Could not read from remote repository. Check the repository address and try again.";
                window.fetch = (url, options) => {
                  if (!url.startsWith('/api/session/') || !url.endsWith('/resume')) return fetchBefore(url, options);
                  window.resumeAttempts.push([url, options.method]);
                  return Promise.resolve(new Response(JSON.stringify({error: window.remoteRefusal}), {status: 409}));
                };
                [...document.querySelectorAll('[data-testid="recent-session-row"] [data-testid="sc-resume-pill"]')].find(button => button.getClientRects().length).click();
                return true;
            """)
            measure = """
                const error = document.querySelector('[data-testid="recent-session-row"] [data-testid="sc-resume-error"]');
                if (!error || error.textContent !== window.remoteRefusal) return null;
                const rect = error.getBoundingClientRect();
                return {attempts: window.resumeAttempts, fits: rect.width > 0
                    && rect.left >= 0 && rect.right <= innerWidth
                    && error.scrollWidth <= error.clientWidth && error.scrollHeight <= error.clientHeight};
            """
            result = ab_eval_until(measure, bool)
            assert result == {
                "attempts": [["/api/session/auto-remote%40SJC/resume", "POST"]], "fits": True,
            }, ab_eval("""
                return {attempts: window.resumeAttempts, errors: [...document.querySelectorAll('[data-testid="sc-resume-error"]')]
                    .map(error => error.textContent), recent: document.querySelector('[data-testid="recent-sessions-section"]').innerText};
            """)
            time.sleep(3.2)
            assert ab_eval(measure)["fits"]
            assert ab_eval("""
                document.querySelector('[data-testid="recent-session-row"] [data-testid="sc-resume-error"]').scrollIntoView({block: 'center'});
                return innerWidth === 390 && innerHeight === 844;
            """)
            ab_raw("screenshot", "/workspace/output/recent-remote-resume.png")
        finally:
            h.set_fixture(sessions_page_fixture())
            ab_raw("set", "viewport", "1440", "900")
            h.open_sessions_page()

    def test_heading_visible(self, h):
        text = h.visible_text()
        assert "Recent Sessions" in text

    def test_entries_visible(self, h):
        text = h.visible_text()
        # Recent session titles from fixture
        assert "alpha history" in text.lower() or "beta history" in text.lower()


class TestRecentCardActionsMenu:
    """Recent cards use an actions menu triggered by the org icon (auto-ycry3).

    Resume is a menu entry now — no standalone green button on the card. The
    org-icon slot opens `window.actionSheet` with Resume + Open entries.
    """

    def test_no_standalone_resume_button_on_recent_cards(self, h):
        """data-testid='resume-btn' must not appear inside recent-session-row."""
        count = ab_eval("""
            var recent = document.querySelectorAll('[data-testid="recent-session-row"]');
            var c = 0;
            recent.forEach(function(row) {
              if (row.querySelector('[data-testid="resume-btn"]')) c++;
            });
            return c;
        """)
        assert count == 0, f"Found {count} standalone Resume button(s) on Recent cards"

    def test_recent_cards_have_session_actions_btn(self, h):
        """Every Recent card exposes the merged sc-org sc-actions button."""
        count = ab_eval("""
            var recent = document.querySelectorAll('[data-testid="recent-session-row"]');
            var n = 0;
            recent.forEach(function(row) {
              if (row.querySelector('[data-testid="session-actions-btn"]')) n++;
            });
            return {recent: recent.length, with_btn: n};
        """)
        assert count["recent"] > 0, "No recent-session-row elements rendered"
        assert count["with_btn"] == count["recent"], (
            f"Only {count['with_btn']}/{count['recent']} Recent cards carry the "
            "session-actions-btn"
        )

    def test_recent_loop_uses_div_not_anchor(self, h):
        """The Recent loop emits <div> rows, not <a href> rows."""
        tag = ab_eval("""
            var rows = document.querySelectorAll('[data-testid="recent-session-row"]');
            if (rows.length === 0) return null;
            return rows[0].tagName.toUpperCase();
        """)
        assert tag == "DIV", f"Expected DIV row, got {tag}"


class TestRecentSortHasDuration:
    """Sort dropdown includes Duration (auto-ycry3)."""

    def test_duration_option_exists(self, h):
        """The Recent sort toggle must list Duration as a selectable option.

        The dropdown options are only emitted into the DOM once the toggle is
        open, so click the trigger first, then read the menu contents.
        """
        # Click the toggle to open its menu, then read the rendered options.
        result = ab_eval("""
            var btn = document.querySelector('[data-testid="recent-sort-toggle"]');
            if (btn) btn.click();
            return btn ? true : false;
        """)
        assert result, "recent-sort-toggle button not found"
        # Give Alpine a tick to render the menu
        import time as _t
        _t.sleep(0.5)
        options = ab_eval("""
            var menu = document.querySelector('[data-testid="recent-sort-toggle-menu"]');
            if (!menu) return [];
            return Array.from(menu.querySelectorAll('.sort-option'))
              .map(function(n) { return n.textContent.trim(); });
        """) or []
        found_duration = any("Duration" in (t or "") for t in options)
        assert found_duration, f"Duration option not rendered; got options={options!r}"
        # Dismiss the menu so it doesn't affect subsequent tests
        ab_eval("""
            var btn = document.querySelector('[data-testid="recent-sort-toggle"]');
            if (btn) btn.click();
            return true;
        """)


class TestLibrarianRecentTitle:
    """Librarian recent cards render a meaningful title (auto-ycry3).

    The raw process name ('librarian-review_report-PID-JOBID') must not be the
    card's displayed label. When the target bead is resolvable, the label
    reads '{type} · {bead_id}'.
    """

    @pytest.fixture(scope="class")
    @classmethod
    def librarian_fixture_ready(cls, h):
        fixture = sessions_page_fixture()
        fixture["recent_sessions"] = list(fixture["recent_sessions"]) + [
            {
                "id": "src-lib-recent",
                "type": "session",
                "session_type": "librarian",
                "title": "librarian-review_report-12345-deadbeef",
                "project": "autonomy",
                "tmux_session": "librarian-review_report-12345-deadbeef",
                "librarian_type": "review_report",
                "librarian_target_bead_id": "auto-targetx",
                "librarian_target_bead_title": "Fix X behaviour",
                "last_activity_at": _iso_inline(minutes_ago=5),
                "created_at": _iso_inline(minutes_ago=25),
                "entry_count": 7,
                "context_tokens": 2500,
            }
        ]
        h.set_fixture(fixture)
        h.open_sessions_page()
        time.sleep(2)
        yield
        # Restore default fixture after the class finishes
        h.set_fixture(sessions_page_fixture())
        h.open_sessions_page()

    def test_librarian_title_is_not_raw_process_name(self, h, librarian_fixture_ready):
        """The visible title must NOT match the raw `librarian-...` pattern."""
        titles = ab_eval("""
            var rows = document.querySelectorAll('[data-testid="recent-session-row"]');
            return Array.from(rows).map(function(row) {
              var t = row.querySelector('.sc-title');
              return t ? t.textContent.trim() : '';
            });
        """) or []
        offenders = [t for t in titles if t.startswith("librarian-")]
        assert not offenders, (
            f"Librarian cards still show raw process names: {offenders!r}"
        )


class TestEmptyState:
    """When there are no sessions, show an appropriate message."""

    def test_empty_message_shown(self, h):
        h.set_fixture(fixtures.empty_sessions())
        h.open_sessions_page()
        time.sleep(2)
        text = h.visible_text()
        assert any(msg in text for msg in (
            "No active sessions",
            "No recent sessions",
            "No sessions found",
            "No sessions",
        ))

    def test_state_restored(self, h):
        h.set_fixture(sessions_page_fixture())
        h.open_sessions_page()
        time.sleep(2)
        count = h.card_count()
        assert count >= 5


class TestRecentSessionEndedEvent:
    """A closing card moves directly from Active to Recent over SSE."""

    def test_terminal_event_inserts_the_closed_card_at_recent_top(self, h):
        assert "auto-test-alpha" in h.card_session_ids()

        fixtures.append_mock_event(
            h.events_file,
            "session:ended",
            {
                "id": "src-ended-alpha",
                "tmux_session": "auto-test-alpha",
                "title": "Alpha — card redesign",
                "session_type": "interactive",
                "type": "container",
                "is_live": False,
                "project": "[autonomy]",
                "org": "autonomy",
                "created_at": _iso_inline(minutes_ago=10),
                "last_activity_at": _iso_inline(),
                "ended_at": _iso_inline(),
                "entry_count": 150,
                "context_tokens": 80000,
                "resumable": True,
            },
        )

        deadline = time.time() + 5
        recent_ids = []
        while time.time() < deadline:
            recent_ids = ab_eval("""
                return Array.from(document.querySelectorAll('[data-testid="recent-session-row"]'))
                  .map(function(row) { return row.dataset.sessionId; });
            """) or []
            if recent_ids and recent_ids[0] == "auto-test-alpha":
                break
            time.sleep(0.25)

        assert recent_ids and recent_ids[0] == "auto-test-alpha", (
            "The terminal SSE payload did not place the closed session first in Recent; "
            f"got {recent_ids!r}"
        )
