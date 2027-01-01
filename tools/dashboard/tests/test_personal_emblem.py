"""The icon of the person's own workspace (personal_emblem.py)."""
import re
from urllib.parse import unquote
from xml.etree import ElementTree

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from tools.dashboard import org_identity, personal_emblem
from tools.graph import settings_ops


@pytest.fixture
def rows(monkeypatch):
    kept = {}
    monkeypatch.setattr(settings_ops, "read_set_key", lambda s, k, **kw: {"payload": kept[k]} if k in kept else None)

    def write(set_id, rev, key, row, *, org):
        assert (set_id, org) == ("dashboard.personal.emblem", "personal")
        kept[key] = row
    monkeypatch.setattr(settings_ops, "write_by_key", write)
    monkeypatch.setattr(personal_emblem, "photo", lambda: "")
    return kept


@pytest.fixture
def client(rows, monkeypatch):
    monkeypatch.setattr(personal_emblem.api_auth, "require_global_api_authority", lambda request: None)
    return TestClient(Starlette(routes=personal_emblem.routes))


def test_the_fingerprint_stands_there_until_one_is_chosen(client):
    assert client.get("/api/personal/emblem").json() == {"icon": "fingerprint", "color": "plain", "photo": ""}


def test_icon_and_color_are_chosen_one_by_one_and_the_organization_shows_them(client):
    client.put("/api/personal/emblem", json={"icon": "star"})
    assert client.put("/api/personal/emblem", json={"color": "violet"}).json() == {"icon": "star", "color": "violet"}
    shown = unquote(org_identity.resolve_org_identity("personal")["favicon"])
    assert personal_emblem.library()["paths"]["star"] in shown and "#7c5ce0" in shown


@pytest.mark.parametrize("body", [{}, [], {"icon": 3}, {"icon": "../x"}, {"color": "#fff"}, {"icon": "star", "on": True}, {"icon": None}])
def test_anything_else_is_refused_and_nothing_is_kept(client, rows, body):
    assert client.put("/api/personal/emblem", json=body).status_code == 400
    assert not rows


def test_an_icon_that_this_version_does_not_know_shows_as_the_first(client, rows):
    rows["mine"] = {"icon": "from-tomorrow", "color": "glitter"}
    assert client.get("/api/personal/emblem").json() == {"icon": "fingerprint", "color": "plain", "photo": ""}


def test_only_the_person_at_the_dashboard(rows, monkeypatch):
    monkeypatch.setattr(personal_emblem.api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({"error": "no"}, status_code=403))
    client = TestClient(Starlette(routes=personal_emblem.routes))
    assert client.get("/api/personal/emblem").status_code == 403
    assert client.put("/api/personal/emblem", json={"icon": "star"}).status_code == 403


def test_every_icon_in_every_color_is_a_picture():
    known = personal_emblem.library()
    ids = [i["id"] for g in known["groups"] for i in g["icons"]]
    assert len(ids) == len(set(ids)) and all(re.fullmatch(r"[a-z][a-z0-9-]*", i) for i in ids)
    for icon in ids:
        for color in known["colors"]:
            image = personal_emblem.picture({"icon": icon, "color": color})
            ElementTree.fromstring(unquote(image.removeprefix("data:image/svg+xml,")))
            assert not set(image) & set('"<>#')


def test_the_photo_can_be_chosen_while_there_is_one(client, rows, monkeypatch):
    assert client.put("/api/personal/emblem", json={"icon": "photo"}).status_code == 400 and not rows
    monkeypatch.setattr(personal_emblem, "photo", lambda: "/api/attachment/me?org=personal")
    assert client.get("/api/personal/emblem").json()["photo"] == "/api/attachment/me?org=personal"
    assert client.put("/api/personal/emblem", json={"icon": "photo"}).status_code == 200
    assert personal_emblem.shown() == "/api/attachment/me?org=personal"
    monkeypatch.setattr(personal_emblem, "photo", lambda: "")      # the photo is removed: the first icon again
    assert personal_emblem.shown() == personal_emblem.picture(personal_emblem.library()["default"])
