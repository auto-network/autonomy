"""``/api/diag/layout`` stores measurements only, only when switched on."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard import layout_recordings as lr
from tools.graph.db import GraphDB

RECORDER_JS = (
    Path(__file__).resolve().parents[1] / "static/js/lib/layout-recorder.js"
).read_text(encoding="utf-8")


def sign_in(monkeypatch, kind):
    monkeypatch.setattr(
        lr.api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(kind))


@pytest.fixture
def client(tmp_path, monkeypatch):
    GraphDB.close_all_pooled()
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    for name in ("GRAPH_DB", "GRAPH_API", "GRAPH_ORG"):
        monkeypatch.delenv(name, raising=False)
    GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
    GraphDB.close_all_pooled()
    monkeypatch.setattr(lr.feature_flags, "is_enabled", lambda name: name == lr.FLAG)
    sign_in(monkeypatch, api_auth.ApiPrincipalKind.OPERATOR_COOKIE)
    yield TestClient(Starlette(routes=lr.routes))
    GraphDB.close_all_pooled()


def recording(reason="composer-low", **row):
    values = {name: 0 for name in lr.COLUMNS}
    values.update({"ev": "resize", "pg": "session", "ih": 812, "ah": 874, "cb": 874, **row})
    return {
        "reason": reason, "page_age_ms": 1200, "early": [[3, "parse", 402, 874]],
        "screen": {"w": 402, "h": 874, "dpr": 3}, "columns": lr.COLUMNS,
        "rows": [[values[name] for name in lr.COLUMNS]],
    }


def test_a_recording_is_stored_and_read_back(client):
    assert client.post("/api/diag/layout", json=recording(),
                       headers={"user-agent": "phone"}).json() == {"ok": True}
    body = client.get("/api/diag/layout").json()
    saved = body["recordings"][0]
    assert dict(zip(saved["columns"], saved["rows"][0]))["cb"] == 874
    assert (saved["reason"], saved["user_agent"]) == ("composer-low", "phone")
    assert saved["early"] == [[3, "parse", 402, 874]]


def test_nothing_is_stored_while_the_flag_is_off(client, monkeypatch):
    monkeypatch.setattr(lr.feature_flags, "is_enabled", lambda name: False)
    assert client.post("/api/diag/layout", json=recording()).status_code == 403
    assert client.get("/api/diag/layout").json() == {"enabled": False, "recordings": []}


@pytest.mark.parametrize("kind", [
    kind for kind in api_auth.ApiPrincipalKind
    if kind is not api_auth.ApiPrincipalKind.OPERATOR_COOKIE
])
def test_only_the_operators_sign_in_may_post(client, monkeypatch, kind):
    client.post("/api/diag/layout", json=recording("composer-low"))
    sign_in(monkeypatch, kind)
    assert client.post("/api/diag/layout", json=recording("baseline")).status_code == 403
    saved = client.get("/api/diag/layout").json()["recordings"]
    assert [r["reason"] for r in saved] == ["composer-low"]


@pytest.mark.parametrize("change", [
    {"pg": "a session name"}, {"ev": "typed text"}, {"ih": "812"}, {"cb": True}, {"ih": {}},
])
def test_a_row_holding_anything_but_measurements_is_refused(client, change):
    assert client.post("/api/diag/layout", json=recording(**change)).status_code == 400
    assert client.get("/api/diag/layout").json()["recordings"] == []


def test_a_phone_on_the_previous_version_is_still_heard(client):
    body = recording()
    body["columns"] = lr.COLUMNS[:-1]
    body["rows"] = [row[:-1] for row in body["rows"]]
    assert client.post("/api/diag/layout", json=body).json() == {"ok": True}
    assert client.get("/api/diag/layout").json()["recordings"][0]["columns"] == lr.COLUMNS[:-1]


def test_other_unexpected_shapes_are_refused(client):
    for body in (
        [], {}, {**recording(), "reason": "words"}, {**recording(), "rows": []},
        {**recording(), "columns": ["text"]},
        {**recording(), "columns": ["t"] * len(lr.COLUMNS)}, {**recording(), "columns": [[]]}, {**recording(), "early": [[1, "x", 2, 3]]},
        {**recording(), "screen": {"w": 1, "h": 2, "dpr": 3, "note": "x"}},
    ):
        assert client.post("/api/diag/layout", json=body).status_code == 400
    too_big = client.post("/api/diag/layout", content=b" " * (lr.MAX_BODY_BYTES + 1))
    assert too_big.status_code == 413


def test_a_frequent_reason_never_pushes_out_a_rare_one(client, monkeypatch):
    monkeypatch.setattr(lr, "MAX_PER_REASON", 2)
    client.post("/api/diag/layout", json=recording("composer-low"))
    for _ in range(4):
        client.post("/api/diag/layout", json=recording("baseline"))
    reasons = [r["reason"] for r in client.get("/api/diag/layout?limit=40").json()["recordings"]]
    assert sorted(reasons) == ["baseline", "baseline", "composer-low"]


def test_the_phone_and_the_server_agree_on_the_vocabulary():
    def listed(name):
        return re.findall(r"'([a-z0-9]+)'", re.search(rf"var {name} = \[(.*?)\];", RECORDER_JS, re.S)[1])

    assert listed("COLUMNS") == lr.COLUMNS
    assert set(listed("PAGES")) | {"front", "other"} == lr.PAGES
    reasons = set(re.findall(r"'([a-z]+(?:-[a-z]+)+)'", RECORDER_JS))
    assert lr.REASONS - {"baseline"} <= reasons


def test_the_recorder_never_changes_the_page_it_measures():
    """Its only DOM write is the hidden zero-size probe."""
    assert RECORDER_JS.count("appendChild") == 2
    assert "setProperty" not in RECORDER_JS and "classList" not in RECORDER_JS
    assert set(re.findall(r"(\w+)\.style\.cssText", RECORDER_JS)) == {"box", "el"}
