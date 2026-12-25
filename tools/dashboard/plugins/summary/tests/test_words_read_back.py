"""Each text the front page sends into a session is made here by the code that
makes it, and read back by graph attention (tools/graph/attention.py). Around
the operator's words nothing of ours may stay, and what is ours alone may not
count as theirs. Whoever changes a sentence there and fails here: change
_FRAMES or _OURS as well."""
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.summary import better, comments, documents, lines, messages, recheck, runtime
from tools.dashboard.plugins.summary.tests.test_asks import GOOD, Env
from tools.graph import attention

WORDS = ["Yes: on Saturday.", "Two things:\n\n1. the \u201cbig\u201d drill\n2. the ladder", "Your reply shows there, I think. (ask me)"]
PHOTO = [{"name": "p.png", "path": "/tmp/p.png", "rel_path": "p.png", "mime": "image/png", "session": "s1@alpha"}]
PLACES = {
    "a section": ({"kind": "section", "ref": "a", "about": ""}, "page"),
    "the card of a section": ({"kind": "section", "ref": "a", "about": "", "inside": True}, "page"),
    "a line": ({"kind": "line", "ref": "a", "about": "The door is painted"}, "page"),
    "a request": ({"kind": "line", "ref": "a", "about": "A new door", "line": "r1", "of": "s0@alpha"}, "page"),
    "a question": ({"kind": "card", "ref": "s1@tag:q1", "about": "Which day?"}, "card"),
    "an answer taken back": ({"kind": "card", "ref": "s1@tag:q1", "about": "Which day?", "taken_back": "2026-12-20T10:00:00Z"}, "card"),
    "to Auto": ({"kind": "overview", "ref": "", "about": ""}, "auto"),
    "a passage": ({"kind": "passage", "ref": "n1", "title": "Rules", "source": "They said: no.", "paragraph": {"source": "They said: no. Never."},
                   "waiting": "Perhaps.", "part": "Perhaps."}, "page"),
    "a whole document": ({"kind": "passage", "ref": "n1", "title": "Rules", "source": "", "everything": True, "aloud": True}, "page"),
}


def _sent(place, text, files=None, **row):
    out = []
    svc = messages.MessageService(runtime.MemorySetStore("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"),
                                  deliver=lambda ref, msg, cid: out.append(msg) or True)
    svc.section_name = lambda org, ref: "Desk"
    svc.compose["passage"] = documents.compose
    svc._try("autonomy", "s1@tag:0a1b2c3d", {**svc._row("s1@alpha", text, place, "op", "2026-12-20T10:00:00Z", None, files), **row})
    return out[0]


@pytest.mark.parametrize("files", [None, PHOTO])
@pytest.mark.parametrize("text", WORDS)
@pytest.mark.parametrize("name", PLACES)
def test_a_message_is_read_back_whole_with_its_id_and_nothing_around_it(name, text, files):
    place, where = PLACES[name]
    said = attention.read(_sent(place, text, files))
    assert (said.kind, said.text) == ("framed", text)
    if name != "to Auto":                           # that one is found by its words
        assert said.mid == "0a1b2c3d"
    if name != "a question":                        # its row says so (attention.page_lines); the text doesn't
        assert said.where == where


@pytest.mark.parametrize("text", WORDS)
def test_a_comment_offered_and_one_handed_over(text):
    row = {"text": text, "files": PHOTO}
    said = attention.read(comments.CommentService.words("s1@tag:0a1b2c3d", row))
    assert (said.kind, said.text, said.mid) == ("framed", text, "0a1b2c3d")
    handed = attention.read(_sent({"kind": "section", "ref": "a", "about": ""}, text, comment={"offered": [{"ref": "s1@alpha"}], "handed_at": "2026-12-20T10:10:00Z"}))
    assert (handed.kind, handed.text, handed.mid) == ("framed", text, "0a1b2c3d")


def _asked(**answer):
    e = Env()
    e.submit(GOOD)
    e.svc.tick("autonomy")
    row = e.store.get("autonomy", "s1@tag:q1")
    row["answer"] = {"option": "own-words", "label": "x", "at": "2026-12-20T10:00:00Z", "asked": row["ask"], "work": {"plan_needed": True}, **answer}
    return e, row


@pytest.mark.parametrize("old", [None, {"option": "coord", "label": "Block them"}, {"option": "coord", "label": "Block them", "begun": True}])
@pytest.mark.parametrize("text", WORDS)
def test_an_answer_and_a_changed_one(text, old):
    e, row = _asked(text=text, files=PHOTO, **({"instead_of": old} if old else {}))
    e.svc._deliver_to_session("autonomy", "s1@tag:q1", row)
    said = attention.read(e.sent[-1])
    assert (said.kind, said.text, said.ask, said.about, said.where) == ("framed", text, "q1", GOOD["ask"], "card")


def test_what_the_page_says_itself_is_never_theirs(monkeypatch):
    texts = {}
    e, row = _asked(dismissal=True, text="")
    e.svc._deliver_to_session("autonomy", "s1@tag:q1", row)
    texts["dismissed"] = e.sent[-1]
    for name, was in (("taken back", {}), ("brought back", {"dismissal": True})):
        e.svc._tell_undone(row, {"delivery": "delivered", "label": "Block them", "at": "2026-12-20T10:00:00Z", **was})
        texts[name] = e.sent[-1]
    card = {**row, "created_at": "2026-12-20T10:00:00Z", "session_ref": "s1@alpha"}
    texts["still open"], texts["still open, two"] = recheck.message([card], 1.8e9), recheck.message([card, card], 1.8e9)
    monkeypatch.setattr(recheck, "quiet_since", lambda r: 1.0)
    for name, rows in (("no words", [("k", card)]), ("no words, two", [("k", card), ("k2", card)])):
        gone = []
        svc = SimpleNamespace(deliver=lambda ref, text, cid: gone.append(text))     # not delivered: nothing else is needed
        recheck.Rechecks._remind(SimpleNamespace(svc=svc), "autonomy", "s1@alpha", rows, {"up": True}, 2.0)
        texts[name] = gone[0]
    monkeypatch.setattr(better, "_unmet", lambda *_: card)
    for wrote in (True, False):
        unmet = {"org": "autonomy", "text": "Neither", "place": {"about": "Which day?", "ref": "k", "wrote": wrote}}
        texts[f"better, {wrote}"], texts["better, again"] = better.compose(None)(unmet, "m"), better.remind(None)(unmet, "m")
    monkeypatch.setattr(lines.asked, "says", lambda v: "Being built")
    line = {"id": "r1", "line": "A new door", "over": ""}
    asked_ = lambda: SimpleNamespace(one=lambda org, ref: line)                      # noqa: E731
    none = lambda: SimpleNamespace(current=lambda org: [])                           # noqa: E731
    texts["check"] = lines.compose_check(asked_, none)({"org": "a", "place": {"ref": "r1", "about": "A new door"}}, "m")
    texts["wanted again"] = lines.compose_closed(asked_)({"org": "a", "place": {"ref": "r1", "about": "A new door", "back": True}}, "m")
    line["over"] = "you"
    texts["closed"] = lines.compose_closed(asked_)({"org": "a", "place": {"ref": "r1", "about": "A new door"}}, "m")
    texts["opened"] = documents.brief({"note": "n1", "title": "Rules"})
    texts["librarian"] = "[Summary librarian] " + "Your question was sent back"
    assert all(texts.values()) and {k: attention.read(v).kind for k, v in texts.items()} == {k: "notice" for k in texts}
