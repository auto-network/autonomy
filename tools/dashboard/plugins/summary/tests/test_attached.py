"""Photos and files with what the operator writes (OD-132)."""
import pytest

from tools.dashboard.plugins.summary import attached, runtime
from tools.dashboard.plugins.summary.tests import browser
from tools.dashboard.plugins.summary.tests.test_messages import KEY, m, routes  # noqa: F401  (fixtures)

PHOTO = {"name": "shed.png", "path": "/tmp/shed.png", "rel_path": ".uploads/shed.png", "mime": "image/png", "session": "s1@alpha", "size": 3}


def test_on_the_page_in_chromium():
    assert "PASS front page attachments" in browser.run("attach")


def test_a_message_carries_its_photo_to_the_session_and_shows_it_on_the_page(routes):  # noqa: F811
    r = routes.post("message", {"to": {"ref": "s1@alpha"}, "ask": KEY, "text": "This one", "files": [PHOTO]})
    assert r.status_code == 200 and r.json()["delivered"] is True
    said = routes.out[-1][1]
    assert "This one" in said and "\n/tmp/shed.png\n" in said and "/api/session/s1@alpha/output/.uploads/shed.png" in said
    assert runtime.build_state()["orgs"][0]["messages"][0]["files"] == [
        {"name": "shed.png", "href": "/api/session/s1@alpha/output/.uploads/shed.png", "image": True}]


def test_a_photo_needs_no_words_and_a_message_needs_one_of_them(routes):  # noqa: F811
    to = {"to": {"ref": "s1@alpha"}}
    assert routes.post("message", {**to, "text": "", "files": [PHOTO]}).status_code == 200
    assert "no words" in routes.out[-1][1]
    assert routes.post("message", {**to, "text": " ", "files": []}).status_code == 400


def test_an_answer_carries_it_too(routes):  # noqa: F811
    r = routes.post("answer", {"ask": KEY, "option": "own-words", "text": "", "files": [PHOTO, PHOTO]})
    assert r.status_code == 200, r.text
    card = next(a for t in runtime.build_state()["orgs"][0]["topics"] for a in t["asks"] if a["id"] == KEY)
    assert card["answer"]["text"] == "2 photos" and len(card["answer"]["files"]) == 2


@pytest.mark.parametrize("bad", [
    "x", [1], [{**PHOTO, "path": ""}], [{**PHOTO, "session": ""}], [{**PHOTO, "rel_path": "/etc/passwd"}],
    [{**PHOTO, "rel_path": "../other/x"}], [{**PHOTO, "path": "/tmp/a\nrm"}], [PHOTO] * 11])
def test_only_what_an_upload_answered_is_taken(routes, bad):  # noqa: F811
    with pytest.raises(ValueError):
        attached.clean(bad)
    n = len(routes.out)
    assert routes.post("message", {"to": {"ref": "s1@alpha"}, "text": "Hi", "files": bad}).status_code == 400 and len(routes.out) == n
