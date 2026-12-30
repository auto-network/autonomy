"""Session output files are frameable by the dashboard itself, nothing else is widened."""

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Mount, Route
from starlette.testclient import TestClient

from tools.dashboard.server import _CSPMiddleware


def _client():
    async def ok(request):
        return PlainTextResponse("x")
    app = Starlette(routes=[Route("/{path:path}", ok)])
    app.add_middleware(_CSPMiddleware)
    return TestClient(app)


def test_session_output_file_may_be_framed_by_the_dashboard_only():
    csp = _client().get("/api/session/auto-x/output/.attachments/1/a.sh").headers["content-security-policy"]
    assert "frame-ancestors 'self'" in csp
    assert "frame-ancestors 'none'" not in csp


def test_other_session_routes_and_pages_still_refuse_framing():
    client = _client()
    for path in ("/api/session/auto-x/tail", "/api/session/auto-x", "/sessions", "/api/session/x/outputs/y"):
        assert "frame-ancestors 'none'" in client.get(path).headers["content-security-policy"], path


def _client_typed(media_type):
    from starlette.responses import Response

    async def ok(request):
        return Response(b"x", media_type=media_type)
    app = Starlette(routes=[Route("/{path:path}", ok)])
    app.add_middleware(_CSPMiddleware)
    return TestClient(app)


def test_a_session_file_is_sandboxed_framed_or_opened_in_a_tab():
    """A shared HTML page runs as an opaque origin, never as the dashboard
    (and so may keep its type when another machine forwards it)."""
    csp = _client_typed("text/html").get(
        "/api/session/auto-x/output/.attachments/1/poc.html").headers["content-security-policy"]
    directives = [d.strip() for d in csp.split(";")]
    sandbox = next(d for d in directives if d.startswith("sandbox"))
    assert "allow-scripts" in sandbox and "allow-same-origin" not in sandbox
    assert "frame-ancestors 'self'" in csp


def test_a_pdf_is_not_sandboxed():
    """A sandboxed document cannot host the browser's PDF viewer."""
    csp = _client_typed("application/pdf").get(
        "/api/session/auto-x/output/report.pdf").headers["content-security-policy"]
    assert "sandbox" not in csp and "frame-ancestors 'self'" in csp


def test_front_page_may_be_framed_by_the_dashboard_only():
    """The app hosts /summary in a same-origin frame (app.js
    renderSummaryFragment); neighbouring paths stay unframeable."""
    client = _client()
    csp = client.get("/summary").headers["content-security-policy"]
    assert "frame-ancestors 'self'" in csp
    for path in ("/summary/x", "/summaries", "/api/summary/state"):
        assert "frame-ancestors 'none'" in client.get(path).headers["content-security-policy"], path


def test_the_front_page_alone_draws_pictures_made_in_the_browser():
    """A photo's preview before it is sent is a blob: address; the policy forbade
    it, and the preview was an empty frame."""
    client = _client()
    def images(path):
        return next(d for d in client.get(path).headers["content-security-policy"].split("; ") if d.startswith("img-src"))
    assert images("/summary") == "img-src 'self' data: blob:"
    for path in ("/", "/sessions", "/api/attachment/x", "/missions/x", "/api/session/auto-x/output/a.html"):
        assert images(path) == "img-src 'self' data:", path


def test_only_the_apps_own_frame_gets_the_page_by_itself():
    """Opened by its address, by a reload or by '/' it is the whole app: by itself
    it has no header, no menu and no way anywhere."""
    from tools.dashboard.plugins.summary.entrypoints.api import summary_page
    client = TestClient(Starlette(routes=[Route("/summary", summary_page)]))
    def whole(url, **headers):
        text = client.get(url, headers=headers).text
        assert ('<header data-app-chrome' in text) != ('page/seam.js' in text)
        return '<header data-app-chrome' in text
    document, frame = {"Sec-Fetch-Dest": "document"}, {"Sec-Fetch-Dest": "iframe"}
    for url in ("/summary", "/summary?home=1", "/summary?note=n1"):
        assert whole(url) and whole(url, **document)
    assert not whole("/summary?frame=1") and not whole("/summary?frame=1&note=n1", **frame)
    assert not whole("/summary", **frame)               # an app loaded before the frame had an address of its own
    assert whole("/summary?frame=1", **document)        # that address, typed
    other = {"Sec-Fetch-Dest": "empty"}                 # something in between asked in the frame's place
    assert not whole("/summary?frame=1", **other) and whole("/summary", **other)


def test_the_page_in_the_frame_says_that_it_was_touched_before_it_loads_anything():
    from tools.dashboard.plugins.summary.entrypoints.api import summary_page
    text = TestClient(Starlette(routes=[Route("/summary", summary_page)])).get("/summary?frame=1").text
    head = text[:text.index("<body")]
    scripts = head.split("<script")[1:]
    says = [n for n, one in enumerate(scripts) if "parent.HOME_TOUCHED=true" in one]
    assert len(says) == 1
    assert all(what in scripts[says[0]] for what in ("pointerdown", "touchstart", "keydown"))
    # What stands before it runs from the page itself: no script there has to be fetched first.
    assert all(one.startswith(">") for one in scripts[:says[0] + 1])


def test_the_app_router_knows_the_front_page():
    """A link followed inside the app never reaches the server, so a page the
    router does not know shows "Page not found" even though the URL serves."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    assert "path === '/summary'" in (root / "static" / "app.js").read_text()


def test_the_front_page_keeps_the_app_header():
    """The front page sits under the app's own header: its menu and profile
    buttons stay, with one status between them."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[1]
    base = (root / "templates" / "base.html").read_text()
    app = (root / "static" / "app.js").read_text()
    assert 'id="front-page-status"' in base
    hidden = base[base.index("body.front-page #global-search-control"):].split("{")[0]
    assert "#nav-toggle" not in hidden and "#identity-indicator" not in hidden
    assert "header.getBoundingClientRect()" in app and "host.style.top" in app
    assert "SUMMARY_NEXT" in (root / "plugins/summary/page/summary-view.html").read_text()


def test_after_an_update_the_page_never_runs_with_scripts_from_before():
    """Each script is asked for by the version of what the page is made of, and a
    copy is kept only as long as the server says that it is still the current one."""
    import re
    from tools.dashboard import server
    from tools.dashboard.plugins.summary.entrypoints.api import summary_page
    text = TestClient(Starlette(routes=[Route("/summary", summary_page)])).get("/summary?frame=1", headers={"Sec-Fetch-Dest": "iframe"}).text
    scripts = re.findall(r'<script src="([^"]+)"', text)
    assert len(scripts) == 13 and all(s.endswith(f".js?v={server._page_version()}") for s in scripts), scripts
    # The first is the dashboard's own, not the plugin's: its versioned address may be kept, since the version moves with the file.
    shared, *scripts = scripts
    assert shared.startswith("/static/js/lib/outside-link.js?")
    static = TestClient(Starlette(routes=[Mount("/static", app=server._VersionedStatic(directory=str(server.STATIC_DIR)))]))
    assert static.get(shared).status_code == 200
    mounts = [r for r in server._build_plugin_routes() if str(getattr(r, "path", "")).startswith("/static/plugins/summary")]
    client = TestClient(Starlette(routes=mounts))
    for url in (*scripts, scripts[0].split("?")[0]):
        got = client.get(url)
        assert got.status_code == 200 and got.headers["cache-control"] == "no-cache", url
        assert client.get(url, headers={"If-None-Match": got.headers["etag"]}).status_code == 304
