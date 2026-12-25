"""The operator's newest screenshots beside the photo button (auto-3k832): only
their own sign-in, only the last ten minutes, only pictures."""
import re
import time
from datetime import datetime, timezone

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse, StreamingResponse
from starlette.testclient import TestClient

from tools.dashboard import api_auth, dropbox_routes
from tools.dashboard.plugins.summary.entrypoints import api

PNG = b"\x89PNG\r\n\x1a\n" + b"x" * 20
OPERATOR = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")


@pytest.fixture
def box(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_DROPBOX_DIR", str(tmp_path / "dropbox"))
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(dropbox_routes, "_peers", dict)
    monkeypatch.setattr(dropbox_routes, "_local_name", lambda: "alpha")
    who = {"is": OPERATOR}
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: who["is"])

    def put(age=0, mime="image/png", name="a private name.png"):
        at = datetime.fromtimestamp(time.time() - age, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
        monkeypatch.setattr(dropbox_routes, "_utc_now", lambda: at)
        return dropbox_routes.store_object(PNG, content_type=mime, original_filename=name)["id"]
    c = TestClient(Starlette(routes=[*api.routes, *dropbox_routes.ROUTES]))
    c.put_, c.who = put, who
    c.ids = lambda: [s["id"] for s in c.get("/api/summary/shots").json()["shots"]]
    return c


def test_the_last_ten_minutes_newest_first_and_nothing_else_about_them(box):
    old, five, now = box.put_(601), box.put_(300), box.put_(5)
    r = box.get("/api/summary/shots")
    assert box.ids() == [now, five] and old not in r.text and r.headers["cache-control"] == "no-store"
    assert [set(s) for s in r.json()["shots"]] == [{"id", "at", "mime"}] * 2 and "private name" not in r.text and "alpha" not in r.text
    assert all(re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", s["at"]) for s in r.json()["shots"])      # as every browser reads it


@pytest.mark.parametrize("mime", ["image/svg+xml", "application/octet-stream", "image/tiff"])
def test_only_pictures_that_can_t_be_anything_else(box, mime):
    it = box.put_(5, mime)
    assert box.ids() == [] and box.get(f"/api/summary/shots/{it}").status_code == 404


def test_one_picture_and_only_one_of_the_list(box):
    old, late, now = box.put_(3600), box.put_(700), box.put_(5)
    r = box.get(f"/api/summary/shots/{now}")
    assert (r.status_code, r.content, r.headers["content-type"], r.headers["x-content-type-options"]) == (200, PNG, "image/png", "nosniff")
    assert box.get(f"/api/summary/shots/{late}").status_code == 200         # shown a moment ago, and they looked at it before they tapped
    for other in (old, now[:12], "0" * 32, "..%2f..%2fauth.db"):
        assert box.get(f"/api/summary/shots/{other}").status_code == 404


@pytest.mark.parametrize("kind, status", [("LOCAL_SESSION", 403), ("ORG_SESSION", 403), ("REMOTE_MACHINE", 403), ("COMPATIBILITY", 401)])
def test_nobody_but_the_operator_s_own_sign_in(box, kind, status):
    it = box.put_(5)
    box.who["is"] = api_auth.ApiPrincipal(getattr(api_auth.ApiPrincipalKind, kind), subject="s1")
    assert [box.get(p).status_code for p in ("/api/summary/shots", f"/api/summary/shots/{it}")] == [status, status]


def test_the_sessions_dropbox_is_as_closed_to_the_browser_as_before(box):
    it = box.put_(5)
    assert [box.get(p).status_code for p in ("/api/dropbox", f"/api/dropbox/{it}")] == [401, 401]


def test_from_the_other_computer_too_and_one_that_is_away_hides_nothing(box, monkeypatch):
    here, there = box.put_(100), "f" * 32
    at = datetime.fromtimestamp(time.time() - 3, timezone.utc).isoformat(timespec="microseconds").replace("+00:00", "Z")
    monkeypatch.setattr(dropbox_routes, "_peers", lambda: {"pub1": "beta", "pub2": "gone"})

    async def listed(pub, limit):
        return [{"id": there, "created_at": at, "content_type": "image/jpeg"}] if pub == "pub1" else None

    async def got(pub, identifier):
        return ("record", "pieces") if pub == "pub1" and identifier == there else None

    async def body():
        yield PNG
    monkeypatch.setattr(dropbox_routes, "_peer_list", listed)
    monkeypatch.setattr(dropbox_routes, "_peer_get", got)
    monkeypatch.setattr(dropbox_routes, "_peer_file", lambda record, pieces: StreamingResponse(body(), media_type="text/html"))
    assert box.ids() == [there, here]
    r = box.get(f"/api/summary/shots/{there}")
    assert (r.status_code, r.content, r.headers["content-type"], r.headers["x-content-type-options"]) == (200, PNG, "image/jpeg", "nosniff")     # as the list said, not as that computer says now

    async def two(identifier, only_here=False):
        return JSONResponse({"error": "x"}, status_code=409, headers={"X-Theirs": "1"})
    monkeypatch.setattr(dropbox_routes, "one", two)
    r = box.get(f"/api/summary/shots/{there}")
    assert r.status_code == 409 and "x-theirs" not in r.headers and "fetched right now" in r.json()["error"]
