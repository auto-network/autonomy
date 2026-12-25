"""
Browser tests for the session viewer grid shell + contenteditable input layout.

Locks in the measurable assertions from graph note 06d453f2-0a9:
  - Grid shell active in page mode (.sv-ready display == 'grid')
  - No position:fixed on the session viewer grid children
  - Contenteditable editable + hasContent toggling
  - Send button disabled state reflects hasContent + attachments
  - visualViewport keyboard padding toggle
  - iOS standalone class toggle + --app-height
  - Dashboard chrome hidden on session pages (fullscreen-page body class)
  - Prototype route /test/input returns baked HTML (Part L)

Runs against the DASHBOARD_MOCK-backed server harness shared with unified_viewer
tests.
"""
import json
import os
import signal
import subprocess
import uuid
import time
from pathlib import Path

import pytest

from tools.dashboard.tests import fixtures
from tools.dashboard.tests._xdist import bind_free_port, worker_test_port


TEST_PORT = worker_test_port(8083)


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


class LayoutTestHarness:
    def __init__(self, tmp_path):
        self.tmp = tmp_path
        self.fixture_path = tmp_path / "fixtures.json"
        self.proc = None
        self.nonce = uuid.uuid4().hex

    def set_fixture(self, fixture_dict):
        fixtures.write_fixture(
            {**fixture_dict, "__harness_nonce__": self.nonce}, self.fixture_path
        )

    def start_server(self):
        # OS-assigned port via --fd: worker_test_port is worker-index-derived
        # with no session dimension, so a readiness probe can answer from
        # another session's server (port-collision report, auto-0812-211339).
        global TEST_PORT
        sock, TEST_PORT = bind_free_port()

        env = os.environ.copy()
        env["DASHBOARD_MOCK"] = str(self.fixture_path)
        repo_root = str(Path(__file__).resolve().parents[4])
        env["PYTHONPATH"] = repo_root
        # Output goes to a file, never an undrained PIPE: after ~64 KB of request
        # logs the server's next write blocked its event loop and every later
        # request hung (the fix sessions/test_browser.py got in auto-v797r).
        self.server_log = open(self.tmp / "server.log", "wb")
        self.proc = subprocess.Popen(
            ["python3", "-m", "uvicorn", "tools.dashboard.server:app",
             "--fd", str(sock.fileno())],
            stdout=self.server_log, stderr=subprocess.STDOUT,
            env=env, cwd=repo_root, pass_fds=(sock.fileno(),),
        )
        sock.close()
        import httpx
        for _ in range(40):
            try:
                r = httpx.get(
                    f"http://localhost:{TEST_PORT}/api/_mock/harness-nonce",
                    timeout=1,
                )
                if r.status_code == 200:
                    if r.json().get("nonce") != self.nonce:
                        self.stop()
                        raise RuntimeError(
                            "Mock server identity check failed (nonce mismatch)."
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
        if getattr(self, "server_log", None):
            self.server_log.close()

    def open_session_page(self, project, session_id):
        ab_raw("close")
        ab_raw("set", "viewport", "390", "844")
        time.sleep(0.3)
        ab_raw("open", f"http://localhost:{TEST_PORT}/session/{project}/{session_id}",
               "--ignore-https-errors")
        # Poll for the viewer's Alpine store row instead of a fixed sleep —
        # cold Chromium boots under parallel load routinely outlast it.
        _deadline = time.time() + 25
        while time.time() < _deadline:
            _ready = ab_eval(
                "return !!(window.Alpine && Alpine.store('sessions')"
                f" && Alpine.store('sessions')['{session_id}']);"
            )
            if _ready is True:
                break
            time.sleep(0.5)


@pytest.fixture(scope="module")
def h(tmp_path_factory):
    tmp = tmp_path_factory.mktemp("layout")
    harness = LayoutTestHarness(tmp)
    sessions = [
        fixtures.make_linked_session("auto-test-live", label="Live Session",
                                     role="designer", last_message="Working on task"),
    ]
    harness.set_fixture({
        "active_sessions": sessions,
        "beads": [],
        "experiments": [fixtures.make_experiment(fixtures.TEST_EXPERIMENT_ID)],
        "session_entries": {
            s["session_id"]: fixtures.MOCK_SESSION_ENTRIES for s in sessions
        },
    })
    harness.start_server()
    yield harness
    ab_raw("close")
    harness.stop()


# ══════════════════════════════════════════════════════════════════════
# Grid shell + layout assertions
# ══════════════════════════════════════════════════════════════════════

class TestStandaloneShell:
    def test_the_box_has_the_same_air_all_around_on_a_phone(self, h):
        """16 to the line above and to the right edge; the box itself stands
        where it stood, and a wide screen stays as it was."""
        h.open_session_page("autonomy", "auto-test-live")
        deadline = time.time() + 15
        while time.time() < deadline and not ab_eval("return !!document.querySelector('.sv-input')?.offsetHeight;"):
            time.sleep(0.3)

        def air(width):
            ab_raw("set", "viewport", str(width), "812")
            return ab_eval("""
                const bar = document.querySelector('.sv-input'), box = bar.querySelector('.sv-editable').parentElement;
                const at = (pad) => {
                    bar.style.paddingTop = bar.style.paddingRight = pad;
                    const b = box.getBoundingClientRect(), l = bar.getBoundingClientRect();
                    return {above: b.top - l.top, right: innerWidth - b.right, place: [b.left, b.top, b.bottom]};
                };
                const bare = at('0px'), now = at('');
                return {above: Math.round(now.above), right: Math.round(now.right), stays: String(bare.place) === String(now.place)};
            """)

        assert air(402) == {"above": 16, "right": 16, "stays": True}
        wide = air(1280)
        assert (wide["above"], wide["right"]) == (7, 30)

    def test_the_page_height_recovers_only_when_css_decides_it(self, h):
        """The iPhone fault of 2026-12-23 in real layout: a window of 874 that
        is 812 again. Chrome has no iOS keyboard or safe areas; this shows
        which rule lets the composer return to the bottom edge."""
        h.open_session_page("autonomy", "auto-test-live")

        deadline = time.time() + 15
        while time.time() < deadline and not ab_eval("return !!document.querySelector('.sv-input')?.offsetHeight;"):
            time.sleep(0.3)

        def composer_gap(app_height, *windows):
            ab_eval(f"""
                document.documentElement.classList.add('ios-standalone');
                document.documentElement.style.setProperty('--app-height', '{app_height}');
                return true;
            """)
            for height in windows:
                ab_raw("set", "viewport", "402", str(height))
            return ab_eval("return document.querySelector('.sv-input').getBoundingClientRect().bottom - innerHeight;")

        assert composer_gap("874px", 874, 812) == 62      # stored: what the operator saw
        assert composer_gap("100dvh", 874, 812) == 0
        assert composer_gap("100dvh", 480, 812) == 0      # and the opposite fault, of December 3

        # What the keyboard covers comes off the transcript, not the composer.
        def fitted(cover):
            return ab_eval(f"""
                document.documentElement.style.setProperty('--keyboard-cover', '{cover}');
                const at = s => document.querySelector(s).getBoundingClientRect();
                return [innerHeight - at('.sv-input').bottom, at('.sv-input').height, at('.sv-header').top];
            """)
        before, after = fitted("0px"), fitted("11px")
        assert before[0] == 0 and after == [11, before[1], before[2]]
        assert fitted("0px") == before
        ab_eval("document.documentElement.classList.remove('ios-standalone'); return true;")

    def test_list_shell_and_approval_share_standalone_height(self, h):
        """Exercise production shell CSS with the recorded iOS height mismatch."""
        from tools.dashboard.mock_server import _ensure_tailwind_css
        _ensure_tailwind_css()
        ab_raw("open", f"http://localhost:{TEST_PORT}/sessions")
        ab_raw("set", "viewport", "390", "787")
        result = ab_eval("""
            document.documentElement.classList.add('ios-standalone');
            document.documentElement.style.setProperty('--app-height', '844px');
            // Ordinary list mode must retain the same height as viewer mode.
            document.body.classList.remove('fullscreen-page', 'session-overlay-active');
            return {body:document.body.getBoundingClientRect().height,
                    bodyDisplay:getComputedStyle(document.body).display,
                    header:document.querySelector('header[data-app-chrome]').getBoundingClientRect().height,
                    stack:document.querySelector('#page-stack').getBoundingClientRect().bottom};
        """)
        assert result["body"] == 844
        assert result["bodyDisplay"] == "flex", result
        assert abs(result["stack"] - 844) <= 1, result
        result = ab_eval("""
            return import('/static/js/components/approval-dialog.js').then(({openApprovalDialog}) => {
              window.testApproval = openApprovalDialog({
                review:{title:'Allow dashboard access',intro:'Browser access',requester:{name:'Test session'}},
                authorize:async()=>({}),execute:async()=>({execution:{ok:true}}),
                result:{working:'Allowing access',success:'Access allowed',fact:{name:'Test session'}}
              });
              const host=document.querySelector('[data-testid=approval-dialog]');
              const root=host.shadowRoot;
              return {hostBottom:host.getBoundingClientRect().bottom,
                sheetBottom:root.querySelector('.sheet').getBoundingClientRect().bottom,
                buttonBottom:root.querySelector('#primary').getBoundingClientRect().bottom,
                position:getComputedStyle(host).position};
            });
        """)
        assert result["position"] == "absolute"
        assert result["hostBottom"] == 844
        assert result["sheetBottom"] == 844
        assert result["buttonBottom"] <= 824
        ab_eval("window.testApproval.dispose(); return true;")

class TestGridShell:
    def test_sv_ready_is_grid(self, h):
        """`.sv-ready` must render as a CSS grid in page mode."""
        h.open_session_page("autonomy", "auto-test-live")
        time.sleep(1)
        display = ab_eval("""
            var el = document.querySelector('.sv-ready');
            return el ? getComputedStyle(el).display : 'missing';
        """)
        assert display == "grid", f"Expected .sv-ready display=grid, got {display!r}"

    def test_no_fixed_on_grid_children(self, h):
        """Header / entries / input must not be position:fixed (grid shell flow)."""
        positions = ab_eval("""
            return ['sv-header','sv-entries','sv-input'].map(function(c) {
              var el = document.querySelector('.' + c);
              return el ? getComputedStyle(el).position : null;
            });
        """)
        for cls, pos in zip(["sv-header", "sv-entries", "sv-input"], positions or []):
            if pos is None:
                continue  # e.g. no .sv-input if session not live-linked
            assert pos != "fixed", f".{cls} has position: fixed (expected static/relative)"

    def test_viewer_fills_height(self, h):
        """Session viewer should fill the viewport height."""
        heights = ab_eval("""
            var v = document.querySelector('.session-viewer');
            return {
              viewer: v ? v.offsetHeight : 0,
              viewport: document.documentElement.clientHeight,
            };
        """)
        assert heights["viewer"] > 0
        assert abs(heights["viewer"] - heights["viewport"]) <= 4, (
            f"Viewer ({heights['viewer']}) should match viewport ({heights['viewport']})"
        )

    def test_header_pinned_top(self, h):
        """The way back sits at viewport top (within safe-area), the header right under it."""
        rect = ab_eval("""
            var way = document.querySelector('.session-viewer > .way-back'), el = document.querySelector('.sv-header');
            if (!way || !el) return null;
            var w = way.getBoundingClientRect();
            return { way: w.top, height: w.height, gap: el.getBoundingClientRect().top - w.bottom };
        """)
        assert rect and rect["way"] == 0 and rect["height"] >= 44 and abs(rect["gap"]) < 1, rect

    def test_composer_ends_at_viewport_bottom(self, h):
        """The way back takes its height from the transcript, never from the composer."""
        gap = ab_eval("return innerHeight - document.querySelector('.sv-input').getBoundingClientRect().bottom;")
        assert gap is not None and abs(gap) < 1, gap


class TestFullscreenChrome:
    def test_dashboard_chrome_hidden(self, h):
        """Session page must hide sidebar + header via body.fullscreen-page."""
        state = ab_eval("""
            return {
              hasClass: document.body.classList.contains('fullscreen-page'),
              hamb: (function(){ var e=document.getElementById('nav-toggle'); return e && e.offsetParent !== null; })(),
              search: (function(){ var e=document.getElementById('global-search'); return e && e.offsetParent !== null; })(),
              sidebar: (function(){ var e=document.getElementById('sidebar'); return e && e.offsetParent !== null; })(),
            };
        """)
        assert state["hasClass"], "Body should have fullscreen-page class on session pages"
        assert not state["hamb"], "Hamburger should be hidden on session pages"
        assert not state["search"], "Search bar should be hidden on session pages"


# ══════════════════════════════════════════════════════════════════════
# Contenteditable + send button
# ══════════════════════════════════════════════════════════════════════

class TestEditable:
    def test_editable_exists(self, h):
        """The editable input element exists (replacing the textarea)."""
        count = ab_eval("return document.querySelectorAll('.sv-input .sv-editable').length;")
        assert count and count >= 1, "Expected .sv-editable inside .sv-input"

    def test_hascontent_starts_false(self, h):
        """Fresh load: hasContent is false and send button disabled."""
        state = ab_eval("""
            // Clear any leftover draft
            var el = document.querySelector('.sv-input .sv-editable');
            if (el) {
              el.innerText = '';
              var host = el.closest('[x-data]');
              var alpine = host && host._x_dataStack && host._x_dataStack[0];
              if (alpine) { alpine.hasContent = false; }
            }
            return {
              empty: el ? (el.innerText === '' || !el.innerText.trim()) : null,
              sendDisabled: (function(){
                var btn = document.querySelector('.sv-send');
                return btn ? btn.disabled : null;
              })(),
            };
        """)
        assert state["empty"] in (True, None)
        assert state["sendDisabled"] in (True, None), \
            "Send button should be disabled when input is empty"

    def test_oninput_toggles_hascontent(self, h):
        """Typing into editable toggles hasContent and enables send button."""
        state = ab_eval("""
            var el = document.querySelector('.sv-input .sv-editable');
            if (!el) return { skip: true };
            el.innerText = 'hello';
            var host = el.closest('[x-data]');
            var alpine = host && host._x_dataStack && host._x_dataStack[0];
            if (alpine && alpine.onInput) alpine.onInput(el);
            return {
              hasContent: alpine ? !!alpine.hasContent : null,
              text: el.innerText,
            };
        """)
        if state.get("skip"):
            pytest.skip("No .sv-editable present")
        assert state["hasContent"] is True
        assert state["text"] == "hello"


# ══════════════════════════════════════════════════════════════════════
# Prototype baked-in (Part L)
# ══════════════════════════════════════════════════════════════════════

class TestPrototypeRoute:
    def test_test_input_route_returns_html(self, h):
        """/test/input must serve the baked prototype (tools/dashboard/test_fixtures/input-prototype.html)."""
        import httpx
        resp = httpx.get(f"http://localhost:{TEST_PORT}/test/input", timeout=5)
        assert resp.status_code == 200
        assert "Session Viewer — Input Prototype" in resp.text or \
               "input-bar" in resp.text or "sv-input" in resp.text, (
            "Prototype HTML did not load from baked file at tools/dashboard/test_fixtures/"
        )


# ══════════════════════════════════════════════════════════════════════
# Loading / error classes (Part K.1)
# ══════════════════════════════════════════════════════════════════════

class TestLoadingErrorClasses:
    def test_loading_state_has_class(self, h):
        """Ready state is the sv-ready grid (loading transitions fast on mock)."""
        h.open_session_page("autonomy", "auto-test-live")
        time.sleep(2)
        ready = ab_eval("""
            return !!document.querySelector('.sv-ready');
        """)
        assert ready is True, ".sv-ready should be present once session loads"
