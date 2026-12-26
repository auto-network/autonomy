"""The person's choice of their Auto's figure and voice (auto_choice.py)."""
import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from tools.dashboard import auto_choice
from tools.graph import settings_ops


@pytest.fixture
def rows(monkeypatch):
    kept = {}
    monkeypatch.setattr(settings_ops, "read_set_key", lambda s, k, **kw: {"payload": kept[k]} if k in kept else None)

    def write(set_id, rev, key, row, *, org):
        assert (set_id, org) == ("dashboard.auto.choice", "personal")
        kept[key] = row
    monkeypatch.setattr(settings_ops, "write_by_key", write)
    return kept


@pytest.fixture
def client(rows, monkeypatch):
    monkeypatch.setattr(auto_choice.api_auth, "require_global_api_authority", lambda request: None)
    return TestClient(Starlette(routes=auto_choice.routes))


def test_nothing_chosen_yet(client):
    assert client.get("/api/auto/choice").json() == {"figure": "", "voice": "", "aloud": False}


def test_one_can_be_changed_without_the_other(client):
    client.put("/api/auto/choice", json={"figure": "flame", "voice": "pip"})
    assert client.put("/api/auto/choice", json={"voice": "gus"}).json() == {"figure": "flame", "voice": "gus", "aloud": False}
    assert client.get("/api/auto/choice").json() == {"figure": "flame", "voice": "gus", "aloud": False}


@pytest.mark.parametrize("body", [{}, [], {"voice": 3}, {"voice": "../x"}, {"voice": "A"}, {"voice": "pip", "on": True}, {"aloud": 1}, {"aloud": "yes"}, {"voice": "a" * 33}])
def test_anything_else_is_refused_and_nothing_is_kept(client, rows, body):
    assert client.put("/api/auto/choice", json=body).status_code == 400
    assert not rows


def test_only_the_person_at_the_dashboard(rows, monkeypatch):
    monkeypatch.setattr(auto_choice.api_auth, "require_global_api_authority",
                        lambda request: JSONResponse({"error": "no"}, status_code=403))
    client = TestClient(Starlette(routes=auto_choice.routes))
    assert client.get("/api/auto/choice").status_code == 403
    assert client.put("/api/auto/choice", json={"voice": "pip"}).status_code == 403
    assert not rows


def test_the_row_is_personal_and_fits_its_schema():
    from tools.graph.schemas.dashboard_auto import DashboardAutoChoiceV1
    DashboardAutoChoiceV1.validate({"figure": "flame", "voice": "pip"})


def test_speaking_is_off_until_it_is_switched_on_and_leaves_the_rest(client):
    client.put("/api/auto/choice", json={"voice": "pip"})
    assert client.put("/api/auto/choice", json={"aloud": True}).json() == {"figure": "", "voice": "pip", "aloud": True}
    assert client.put("/api/auto/choice", json={"voice": "gus"}).json()["aloud"] is True
