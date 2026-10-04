"""Session output files are frameable by the dashboard itself, nothing else is widened."""

from starlette.applications import Starlette
from starlette.responses import PlainTextResponse
from starlette.routing import Route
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
