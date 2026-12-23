"""The suggestion routes, and the version check on a note update."""
import pytest

from tools.dashboard.tests.test_api_writes_ops_migration import dashboard_client, orgs_root  # noqa: F401

H = {"X-Graph-Org": "anchore"}


@pytest.fixture
def note(dashboard_client):  # noqa: F811
    r = dashboard_client.post("/api/graph/note", json={"content": "Lock up. Sweep the floor."}, headers=H)
    return r.json()["source_id"]


def suggest(client, note, **kw):
    return client.post("/api/graph/suggestion", headers=H, json={
        "source_id": note, "before": "Sweep the floor.", "after": "Sweep up.", "base_version": 1, **kw})


def act(client, cid, action, **body):
    return client.post(f"/api/graph/suggestion/{cid}/{action}", headers=H, json=body)


def test_suggest_keep_undo(dashboard_client, note):  # noqa: F811
    r = suggest(dashboard_client, note)
    assert r.status_code == 200, r.text
    cid = r.json()["comment_id"]
    assert r.json()["comment"]["suggestion"] == {
        "before": "Sweep the floor.", "after": "Sweep up.", "state": "waiting", "base_version": 1,
        "start": 9, "kept_version": None}
    kept = act(dashboard_client, cid, "keep").json()
    assert (kept["ok"], kept["changed"], kept["new_version"]) == (True, True, 2)
    assert act(dashboard_client, cid, "keep").json()["changed"] is False
    assert dashboard_client.get(f"/api/graph/comment/{cid}", headers=H).json()["suggestion"]["state"] == "kept"
    assert act(dashboard_client, cid, "undo").json()["new_version"] == 3
    late = act(dashboard_client, cid, "keep")
    assert (late.status_code, late.json()["reason"]) == (409, "suggestion_state")


def test_put_back_and_bad_requests(dashboard_client, note):  # noqa: F811
    cid = suggest(dashboard_client, note).json()["comment_id"]
    assert act(dashboard_client, cid, "put-back").json()["comment"]["suggestion"]["state"] == "put_back"
    assert act(dashboard_client, cid, "explode").status_code == 404
    assert act(dashboard_client, "00000000-0000-4000-8000-000000000000", "keep").status_code == 404
    assert suggest(dashboard_client, note, before="Not here").status_code == 400
    assert suggest(dashboard_client, note, base_version="1").status_code == 400
    assert suggest(dashboard_client, note, base_version=9).status_code == 404


def test_update_from_an_old_version_is_a_409_naming_the_current_one(dashboard_client, note):  # noqa: F811
    def update(text, **kw):
        return dashboard_client.post("/api/graph/note/update", headers=H,
                                     json={"source_id": note, "content": text, **kw})
    assert update("one", expected_version=1).json()["new_version"] == 2
    stale = update("two", expected_version=1)
    assert stale.status_code == 409
    assert (stale.json()["reason"], stale.json()["current_version"]) == ("stale_version", 2)
    assert update("three").json()["new_version"] == 3


def test_another_organization_cannot_keep_it(dashboard_client, note):  # noqa: F811
    cid = suggest(dashboard_client, note).json()["comment_id"]
    r = dashboard_client.post(f"/api/graph/suggestion/{cid}/keep", headers={"X-Graph-Org": "autonomy"}, json={})
    assert r.status_code in (404, 409)
    assert dashboard_client.get(f"/api/graph/comment/{cid}", headers=H).json()["suggestion"]["state"] == "waiting"
