"""One line of "You asked for", talked about: messages, "Check this" and "Dismiss" (lines.py)."""
import pytest

from tools.dashboard.plugins.summary import asked, asks, lines, runtime, seen
from tools.dashboard.plugins.summary.entrypoints import api, cli
from tools.dashboard.plugins.summary.tests.test_asked import q, repo  # noqa: F401
from tools.dashboard.plugins.summary.tests.test_say import A, p  # noqa: F401
from tools.dashboard.plugins.summary.tests.test_several_orgs import ORG, org, page  # noqa: F401
from tools.dashboard.plugins.summary.tests.test_two_machines import SKEWS, Copy, World

REAL_CALLER = api._caller_session

WHERE = ("open", "today", "earlier")


@pytest.fixture
def l(q, monkeypatch):  # noqa: E741, F811
    """A line of s1's; the sessions in q.ended have ended. s9 answers for the organization."""
    q.ended = set()
    monkeypatch.setattr(runtime, "session_ended", lambda name: name in q.ended)
    runtime.answering_store().write(A, "me", {"session": "s9@alpha", "at": "x"})
    q.rid = q.took().json()["id"]
    q.svc.clock = runtime.message_service().clock = q.reqs.clock

    def item(rid=None):
        return next(((k, x) for k in WHERE for x in (q.card() or {}).get(k, []) if x["id"] == (rid or q.rid)), (None, None))
    q.item, q.x = item, lambda: item()[1]
    q.topic = lambda: next(t["id"] for t in runtime.build_state()["orgs"][0]["topics"] if t.get("asked"))
    q.do = lambda what, **kw: q.post("line", {"line": q.rid, "topic": q.topic(), "do": what, **kw})
    q.write = lambda text, **kw: q.post("message", {"line": q.rid, "topic": q.topic(), "text": text, "about": "whatever the page says", "to": {"ref": "anyone@x"}, **kw})
    q.checked = lambda text="It is right as it stands.", rid=None, **kw: q.post(f"took/{rid or q.rid}/checked", {"text": text, **kw})
    return q


def number(i):
    return f"1766500000000.{i}.a7c3e1"


def test_what_they_write_on_a_line_and_the_reply_are_its_conversation(l):
    assert l.x()["to"]["ref"] == "s1@alpha" and "talk" not in l.x() and "check" not in l.x()
    assert l.write("I think this is there already.").json()["status"] == "sent"
    ref, text = l.out[-1]
    assert ref == "s1@alpha" and "A button to add a photo" in text and "whatever the page says" not in text and f"graph ask took {l.rid} --no-longer" in text
    assert [(x["who"], x["text"]) for x in l.x()["talk"]["lines"]] == [("you", "I think this is there already.")]
    mid = text.partition("graph ask reply ")[2].split()[0]
    assert l.post(f"message/{mid}/reply", {"text": "Not yet, only the drawing is."}).status_code == 200
    t = l.x()["talk"]
    assert [(x["who"], x["text"]) for x in t["lines"]] == [("you", "I think this is there already."), ("them", "Not yet, only the drawing is.")]
    assert t["seen_at"] is None and l.post("seen", {"ask": t["seen_key"], "at": t["lines"][-1]["at"]}).status_code == 200
    assert l.x()["talk"]["seen_at"] == t["lines"][-1]["at"]


def test_a_line_keeps_its_conversation_when_its_text_changes(l):
    l.write("With two photos at once.")
    l.post(f"took/{l.rid}", {"line": "A button to add photos"})
    assert l.x()["line"] == "A button to add photos" and len(l.x()["talk"]["lines"]) == 1


def test_words_written_before_messages_named_their_line_are_still_there(l):
    runtime.message_service().send(A, to="s1@alpha", text="Said earlier.", place={"kind": "line", "ref": l.topic(), "about": l.x()["line"]}, by="op", machine_tag="tag")
    assert [x["text"] for x in l.x()["talk"]["lines"]] == ["Said earlier."]


@pytest.mark.parametrize("say,found,stands,part", [
    ({"still": True}, "still", "Heard", "open"), ({"begun": True}, "changed", "Being built", "open"), ({"waits_for": "after the box"}, "changed", "Heard \u00b7 after the box", "open"),
    ({"result": "your card has a button"}, "changed", "Done \u00b7 your card has a button", "today"), ({"no_longer": "the box has one"}, "over", "No longer needed: the box has one", "earlier")])
def test_a_check_is_one_request_and_one_answer_that_says_one_of_three(l, say, found, stands, part):
    assert l.do("check", n=number(1)).json()["check"]["state"] == "asked" and l.x()["check"]["state"] == "asked"
    assert [l.do("check", n=number(i)).json()["status"] for i in (1, 2)] == ["asked", "asked"]          # sent again, tapped again
    told = [t for r, t in l.out if r == "s1@alpha" and "check one line" in t]
    assert len(told) == 1 and "\u201cHeard\u201d" in told[0] and f"graph ask checked {l.rid}" in told[0] and "talk" not in l.x()
    assert l.checked("I looked it up.", **say).status_code == 200
    where, x = l.item()
    assert x["check"]["found"] == found and "state" not in x["check"] and (where, x["stands"]) == (part, stands)
    assert [(y["who"], y["text"]) for y in x["talk"]["lines"]] == [("them", "I looked it up.")] and x["talk"]["seen_at"] is None
    assert l.checked(**say).status_code == 404                                                           # it was answered


@pytest.mark.parametrize("say", [{}, {"still": True, "begun": True}, {"still": True, "no_longer": "why"}, {"no_longer": "why", "begun": True}, {"text": "", "still": True},
                                 {"text": "See auto-ab12c.", "still": True}, {"text": "x" * 201, "still": True}, {"waits_for": "y" * 61}])
def test_an_answer_that_does_not_say_one_of_three_in_one_sentence_ends_nothing(l, say):
    l.do("check")
    before = l.x()
    assert l.checked(**{"text": "I looked.", **say}).status_code == 400 and l.x() == before


def test_changed_means_that_the_line_says_something_else(l):
    l.post(f"took/{l.rid}", {"begun": True})
    l.do("check")
    r = l.checked(begun=True)
    assert r.status_code == 400 and "as it was" in r.json()["error"] and l.x()["check"]["state"] == "asked"


def test_a_reply_in_words_leaves_the_check_open(l):
    l.do("check")
    mid = runtime.message_service().view(A)[-1][0].rpartition(":")[2]
    r = l.post(f"message/{mid}/reply", {"text": "It is fine."})
    assert r.status_code == 400 and f"graph ask checked {l.rid}" in r.json()["error"] and l.x()["check"]["state"] == "asked"


def test_without_an_answer_for_a_quarter_of_an_hour_it_says_so_and_they_can_ask_again(l):
    l.do("check")
    l.now += 14 * 60
    assert l.x()["check"]["state"] == "asked"
    l.now += 2 * 60
    assert l.x()["check"]["state"] == "late" and l.write("Hello?").status_code == 200
    l.x()
    l.now += 16 * 60
    assert l.do("check").json()["status"] == "asked" and sum("check one line" in t for _r, t in l.out) == 2
    assert l.checked(still=True).status_code == 200 and l.x()["check"]["found"] == "still"


def test_a_check_that_never_got_through_is_not_delivered_after_a_newer_one(l, monkeypatch):
    mail, got = runtime.message_service(), []
    mail.deliver = lambda ref, text, cid: False
    l.do("check")
    assert l.x()["check"]["state"] == "waiting" and l.do("check").json()["check"]["state"] == "waiting"
    l.now += 16 * 60
    assert l.x()["check"]["state"] == "late"
    mail.deliver = lambda ref, text, cid: got.append(text) or True
    monkeypatch.setattr(asks, "now_iso", lambda: "2026-12-23T00:16:05Z")
    assert l.do("check").json()["check"]["state"] == "asked"
    l.now += 120
    mail.tick(A, "@tag:")
    assert sum("check one line" in t for t in got) == 1


def test_a_message_that_waits_is_as_good_as_a_check(l):
    l.write("I think this is there already.")
    assert l.x()["check"]["state"] == "asked" and l.do("check").json()["status"] == "asked" and not any("check one line" in t for _r, t in l.out)
    l.now += 16 * 60
    assert "check" not in l.x() and l.do("check").json()["status"] == "asked" and any("check one line" in t for _r, t in l.out)


def test_it_goes_to_whoever_is_there_and_never_nowhere(l, monkeypatch):
    l.ended = {"s1"}
    assert l.x()["to"]["ref"] == "s9@alpha"
    l.do("check")
    ref, text = l.out[-1]
    assert ref == "s9@alpha" and "s1@alpha" in text and "has ended" in text
    l.who = "s2"
    assert l.checked(still=True).status_code == 404
    l.who = "s9"
    assert l.checked("It is being made.", begun=True).status_code == 200 and l.x()["stands"] == "Being built"
    l.write("Good.")
    assert l.out[-1][0] == "s9@alpha" and "has ended" in l.out[-1][1]


def test_the_session_of_its_section_comes_before_the_one_that_answers_for_everything(l, monkeypatch):
    l.ended, n = {"s1"}, len(l.out)
    state = runtime.build_state
    monkeypatch.setattr(runtime, "build_state", lambda *a: (lambda s: ([t.update(source={"kind": "session", "ref": "s5@alpha"}) for o in s["orgs"] for t in o["topics"]], s)[1])(state(*a)))
    l.write("Is this yours?")
    assert l.out[n][0] == "s5@alpha"


def test_with_nobody_at_all_nothing_is_sent_and_it_can_still_be_dismissed(l):
    l.ended = {"s1", "s9"}
    n = len(l.out)
    assert "to" not in l.x() and l.write("Hello?").status_code == 409 and l.do("check").status_code == 409
    assert l.do("dismiss").status_code == 200 and l.item()[0] == "earlier" and runtime.message_service().view(A) == [] and len(l.out) == n


def test_dismissed_it_leaves_the_list_at_once_and_its_session_is_told_after_the_time_to_undo(l):
    l.took(line="A second thing")
    n = len(l.out)
    assert l.do("dismiss", n=number(1)).json() == {"status": "dismissed", "undo_s": asks.UNDO_S} == l.do("dismiss", n=number(1)).json()
    where, x = l.item()
    assert (where, x["stands"], x["over"]) == ("earlier", "You dismissed this", "you") and len(l.out) == n
    l.now += 120
    runtime.message_service().tick(A, "@tag:")
    runtime.message_service().tick(A, "@tag:")
    assert [r for r, _t in l.out[n:]] == ["s1@alpha"] and "has dismissed" in l.out[-1][1] and "commit what you have" in l.out[-1][1] and "talk" not in l.x()
    for path, body in ((f"took/{l.rid}", {"begun": True}), (f"took/{l.rid}", {"declined": "No."})):       # nobody argues it back in
        r = l.post(path, body)
        assert r.status_code == 400 and "stays closed" in r.json()["error"]
    assert l.do("check").json()["status"] == "closed" and "The operator dismissed this" in str(l.get("took").json())


@pytest.mark.parametrize("told", [False, True])
def test_undo_brings_it_back_and_the_session_hears_of_both_or_of_neither(l, told):
    n = len(l.out)
    l.do("dismiss")
    if told:
        l.now += 120
        runtime.message_service().tick(A, "@tag:")
    assert l.do("undo").json()["status"] == "ok" and l.item()[0] == "open" and l.x()["stands"] == "Heard"
    l.now += 120
    runtime.message_service().tick(A, "@tag:")
    assert ["still wants" in t for _r, t in l.out[n:]] == ([False, True] if told else [])
    assert l.post(f"took/{l.rid}", {"begun": True}).status_code == 200
    l.do("dismiss")
    assert l.item()[0] == "earlier"                                             # and again


def test_what_is_live_already_still_says_so_when_it_was_dismissed(l):
    l.post(f"took/{l.rid}", {"result": "your card has a button"})
    l.do("dismiss")
    assert l.item()[0] == "earlier" and l.x()["stands"].startswith("Done") and runtime.message_service().view(A) == []


def test_when_they_say_it_is_not_needed_its_session_closes_it_and_it_stays_readable(l):
    l.write("We don't need this any more.")
    assert l.post(f"took/{l.rid}", {"no_longer": "the box has one"}).json()["state"] == "declined"
    where, x = l.item() if l.card() else (None, None)
    assert (where, x["stands"], x["over"], len(x["talk"]["lines"])) == ("earlier", "No longer needed: the box has one", "it", 1)
    assert l.post(f"took/{l.rid}", {"begun": True}).status_code == 400 and l.took(no_longer="x").status_code == 400
    assert l.post(f"took/{l.rid}", {"no_longer": "y", "begun": True}).status_code == 400


def test_a_closed_line_does_not_bring_back_a_dismissed_list(l):
    l.took(line="A second thing")
    assert l.post("dismiss", {"ask": "asked:" + l.topic(), "at": l.card()["at"]}).status_code == 200 and l.card() is None
    l.post(f"took/{l.rid}", {"no_longer": "the box has one"})
    assert l.card() is None


def test_the_mark_lives_as_long_as_its_line(l, monkeypatch):
    l.do("dismiss")
    monkeypatch.setattr(runtime, "_changed_since", lambda: "9999")
    runtime.seen_book().mark("msg:gone", "2026-01-01T00:00:00Z")
    runtime.flush_seen()
    runtime.seen_book().mark("msg:gone2", "2026-01-01T00:00:00Z")
    runtime.flush_seen()
    assert set(k for k in runtime.seen_book().all() if k.startswith(lines.AWAY)) == {lines.AWAY + l.rid} and l.item()[0] == "earlier"


def test_only_the_operator_checks_and_dismisses(l, monkeypatch):
    from tools.dashboard import api_auth
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject="s1"))
    assert {l.do(x).status_code for x in ("check", "dismiss", "undo")} == {403} and l.item()[0] == "open"


def test_only_the_session_they_asked_answers_a_check_and_cannot_hand_the_line_on(l, monkeypatch):
    """Who calls is known from its own credential; everybody else is told that there is nothing to answer."""
    before = l.reqs.store.rows(A)
    assert l.checked().status_code == 404                                       # nobody was asked
    l.do("check")
    for l.who in ("s2", "s9"):
        assert l.checked("It is right.", still=True, session="s1").status_code == 404 and l.x()["check"]["state"] == "asked"
    l.who = "s1"                                                                # the same name in another organization
    with monkeypatch.context() as there:
        there.setattr(api, "_caller_session", lambda request: ("s1", "elsewhere"))
        assert l.checked("It is right.", still=True).status_code in (403, 404) and l.x()["check"]["state"] == "asked"
    assert l.checked("It is somebody else's.", session="s2").status_code == 400 and l.reqs.store.rows(A) == before          # naming one is no answer
    assert l.checked(still=True, session="s2").status_code == 200 and l.reqs.store.rows(A)[0][1]["session_ref"] == before[0][1]["session_ref"]
    assert l.checked(still=True).status_code == 404                             # once


def test_a_check_is_answered_with_a_sessions_credential_and_nothing_else(page, monkeypatch):  # noqa: F811
    """Over signed Settings: not from the operator's browser, not from another machine, not without a token, and not by another organization's session."""
    rid = page("s1", "POST", "took", {"line": "A bell at the desk", "words": "Please put a bell at the desk."})[1]["id"]
    to = next(r["session_ref"] for k, r in runtime.asked_service().store.rows(ORG) if k.endswith(rid))
    runtime.message_service().send(ORG, to=to, text="Check this", by="op", machine_tag="tag", place={"kind": "check", "ref": rid, "about": "A bell at the desk"})
    before = {o: (runtime.asked_service().store.rows(o), runtime.message_service().answers.rows(o)) for o in (ORG, "personal")}
    answer, path = {"text": "It is right.", "still": True, "session": "s1", "org": ORG}, f"took/{rid}/checked"
    for who in ("operator", "machine"):
        assert page(who, "POST", path, answer)[0] in (401, 403), who
    assert page("p1", "POST", path + "?org=" + ORG, answer)[0] == 404
    with monkeypatch.context() as real:
        real.setattr(api, "_caller_session", REAL_CALLER)                       # nobody's token, as the server itself judges it
        assert page("s1", "POST", path, answer)[0] in (401, 403)
    assert before == {o: (runtime.asked_service().store.rows(o), runtime.message_service().answers.rows(o)) for o in (ORG, "personal")}
    assert page("s1", "POST", path, answer)[0] == 200


@pytest.mark.parametrize("body", [{"do": "check"}, {"line": "x", "do": "check"}, {"line": "00000000", "do": "other"}, []])
def test_what_names_no_line_does_nothing(l, body):
    assert l.post("line", body).status_code == 400


def test_a_line_that_is_nowhere_is_not_found(l):
    assert l.post("line", {"line": "00000000", "do": "check"}).status_code == 404


def test_the_command_ends_the_check(l, monkeypatch, capsys):
    import argparse
    monkeypatch.setattr(cli, "_api", lambda: lambda how, path, body=None: l.post(path.partition("/api/summary/")[2], body).json())
    parser = argparse.ArgumentParser()
    cli.register(parser.add_subparsers())
    l.do("check")
    for words in (["checked", l.rid], ["checked", l.rid, "It is done.", "--done"]):
        with pytest.raises(SystemExit):
            cli.cmd_ask(parser.parse_args(["ask", *words]))
    cli.cmd_ask(parser.parse_args(["ask", "checked", l.rid, "It waits for the box.", "--waits-for", "after the box"]))
    assert l.x()["stands"] == "Heard \u00b7 after the box" and l.x()["check"]["found"] == "changed" and "check is done" in capsys.readouterr().out


@pytest.mark.parametrize("home,sjc", SKEWS)
def test_between_two_machines_each_row_has_one_writer(monkeypatch, home, sjc):
    w, org = World(monkeypatch, home, sjc), "autonomy"
    for m in (w.home, w.sjc):
        m.requests, m.book = Copy(m, "SessionRequestV1"), seen.SeenBook(seen.MemorySeenStore())
        m.asked = asked.AskedService(m.requests, code=type("C", (), {"read": lambda self: ({}, {}, {})})(), tasks=asked.Tasks(lambda o, ids: {}), message=lambda o, i: None,
                                     clock=lambda m=m: m.now().timestamp(), closed=lambda m=m: lines.closed_marks(m.book.all()), about=lambda o, rid, m=m: lines.asked_about(m.mail, o, rid))
        m.mail.compose[lines.CHECK] = lines.compose_check(lambda m=m: m.asked, lambda m=m: m.mail)

    def sync():
        w.settle()
        for k, r in w.sjc.requests.rows(org):
            w.home.requests.rows_[k] = r
    w.at(w.sjc)
    rid = w.sjc.asked.take(org, "s1@SJC", "sjc", line="A bell at the desk", words="Could you put a bell there?")["id"]
    sync()
    w.at(w.home)
    v = w.home.asked.one(org, rid)
    assert lines.check(w.home.mail, org, v, topic="p", to="s1@SJC", by="op", machine_tag="home", n=number(1))["status"] == "asked"
    sync()
    w.at(w.sjc)
    assert lines.answer(w.sjc.asked, w.sjc.mail, org, "s1@SJC", rid, "It is being made.", still=False, begun=True)["status"] == "ok"
    sync()
    said = lines.said_of(w.home.mail.current(org), {rid: ("p", "A bell at the desk")})[rid]
    assert lines.for_page(said, w.home.now().timestamp())["found"] == "changed" and asked.says(w.home.asked.one(org, rid)) == "Being built"
    assert w.one_writer_each() and sum("check one line" in t for _r, t in w.heard) == 1
