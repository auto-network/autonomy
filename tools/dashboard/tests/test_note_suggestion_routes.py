"""The suggestion routes, and the version check on a note update."""
import pytest

from tools.dashboard.tests.test_api_writes_ops_migration import dashboard_client, orgs_root  # noqa: F401
from tools.graph.db import GraphDB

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


def test_a_document_shows_each_suggestion_where_it_is_now(dashboard_client):  # noqa: F811
    text = "## Closing up\n\nLock up. Sweep the floor.\n\n1. **Go.** Then rest. \n"
    note = dashboard_client.post("/api/graph/note", json={"content": text}, headers=H).json()["source_id"]

    def document(**params):
        return dashboard_client.get(f"/api/graph/note/{note}/document", params=params, headers=H).json()
    d = document()
    assert (d["title"], d["lines"], d["version"], d["suggestions"]) == (
        "Closing up", ["Lock up.", "Sweep the floor."], 1, [])
    sweep, rest = d["blocks"][1]["sentences"][1], d["blocks"][2]["sentences"][1]
    first = suggest(dashboard_client, note, start=sweep["start"]).json()["comment_id"]
    second = suggest(dashboard_client, note, before="Then rest.", after="Then go home.", start=rest["start"],
                     content="Friendlier").json()["comment_id"]
    act(dashboard_client, first, "keep")
    d = document()
    now = {s["id"]: s for s in d["suggestions"]}
    sweep, rest = d["blocks"][1]["sentences"][1], d["blocks"][2]["sentences"][1]
    assert (now[first]["state"], now[first]["at"], now[first]["end"]) == ("kept", sweep["start"], sweep["end"])
    assert (now[second]["state"], now[second]["said"], now[second]["at"]) == ("waiting", "Friendlier", rest["start"])
    dashboard_client.post("/api/graph/note/update", headers=H, json={"source_id": note, "content": "Gone."})
    assert {(s["at"], s["end"]) for s in document()["suggestions"]} == {(None, None)}
    assert set(document(preview=1)) == {"note", "org", "version", "title", "lines"}


def test_a_document_of_another_organization_or_of_nothing_is_not_found(dashboard_client, note):  # noqa: F811
    for path, org in ((note, "autonomy"), ("00000000-0000-4000-8000-000000000000", "anchore")):
        assert dashboard_client.get(f"/api/graph/note/{path}/document", headers={"X-Graph-Org": org}).status_code == 404


def test_a_note_published_to_others_shows_its_text_and_not_its_discussion(dashboard_client, note, orgs_root):  # noqa: F811
    suggest(dashboard_client, note, content="Not ready to say this outside")
    db = GraphDB(orgs_root / "anchore.db")
    db.conn.execute("UPDATE sources SET publication_state = 'published' WHERE id = ?", (note,))
    db.commit()
    db.close()
    mine, theirs = (dashboard_client.get(f"/api/graph/note/{note}/document", headers={"X-Graph-Org": org})
                    for org in ("anchore", "autonomy"))
    assert [s["said"] for s in mine.json()["suggestions"]] == ["Not ready to say this outside"]
    assert theirs.status_code == 200 and theirs.json()["blocks"] == mine.json()["blocks"]
    assert theirs.json()["suggestions"] == [] and "outside" not in theirs.text
