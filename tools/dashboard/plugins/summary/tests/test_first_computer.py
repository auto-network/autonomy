"""An operator's first computer: it is in the fleet, alone, and nobody has
given it a name. Until 2026-12-23 no answer and no message reached a session
there; every other test's machine has a name, so none saw it."""
import pytest

from tools.dashboard import fleet_enrollment_routes, remote_api, server, session_presence, tmux_route, tmux_send  # noqa: F401  (server first)
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.summary import addresses, librarian, messages, runtime
from tools.dashboard.plugins.summary.tests.test_asks import GOOD
from tools.dashboard.plugins.summary.tests.test_projects import ask_env

ORG, PUB, ID, OTHER, OTHER_ID = "autonomy", "cc33cc33" + "a1" * 28, "2b" * 32, "cc33cc33" + "b7" * 28, "3c" * 32
OLD = "5bf1714937d4"            # what its system calls itself, in Docker the container's id


@pytest.fixture
def f(monkeypatch):
    """The fleet; ``f.names`` is empty. What is typed into a session's window lands in ``f.heard``."""
    class Fleet:
        roster, names, running, elsewhere, heard, sent = {PUB: ID}, {}, {"s1", "s2"}, [], [], []
    f = Fleet()
    f.roster, f.names, f.running, f.elsewhere, f.heard, f.sent = {PUB: ID}, {}, {"s1", "s2"}, [], [], []
    monkeypatch.setattr(session_presence, "local_machine", lambda: session_presence.LocalMachine(PUB, ID))
    monkeypatch.setattr(session_presence, "_active_roster", lambda: dict(f.roster))
    monkeypatch.setattr(session_presence, "_machine_names", lambda: dict(f.names))
    monkeypatch.setattr(session_presence, "ran_on", lambda: {n: {p for p, m in f.elsewhere if m == n} for _p, n in f.elsewhere})
    monkeypatch.setattr(remote_api, "_org_runner", lambda named: None)
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: {"tmux_name": name, "state": "ACTIVE", "label": "The lending desk", "attention": "thinking"} if name in f.running else None)
    monkeypatch.setattr(dashboard_db, "session_names", lambda: set(f.running))
    monkeypatch.setattr(tmux_route, "deliverable", lambda name: name in f.running)

    async def typed(name, text, *a, **k):
        f.heard.append((name, text))

    async def call(target, method, path, body=None, **k):
        f.sent.append((target, path, body))
        return 200, {}, {}
    monkeypatch.setattr(tmux_send, "tmux_send", typed)
    monkeypatch.setattr(remote_api, "call_json", call)
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_run", lambda coro, timeout=None: __import__("asyncio").run(coro))
    f.change = lambda **kw: ([setattr(f, k, v) for k, v in kw.items()], addresses.forget())
    addresses.forget()
    yield f
    addresses.forget()


def test_a_computer_without_a_name_has_an_address_and_it_is_found(f):
    assert runtime.machine_label() == PUB[:12] == addresses.here()
    ref = f"s1@{runtime.machine_label()}"
    assert addresses.at(ref) is None and runtime.session_state(ref) == "working" and runtime.session_name(ref) == "The lending desk"
    assert runtime.deliver(ref, "Block them", "c1") is True and f.heard == [("s1", "Block them")]


def test_the_sessions_running_there_can_be_written_to(f, monkeypatch):
    monkeypatch.setattr(runtime, "_LIVE_SESSIONS", {})
    monkeypatch.setattr(runtime, "own_rows", lambda org, set_id, **k: [(f"persona:{n}", {"state": "ACTIVE", "machine_id": ID, "label": n, "since": 1}) for n in ("s1", "s2")])
    assert [s["ref"] for s in runtime.live_session_rows(ORG)] == [f"s2@{PUB[:12]}", f"s1@{PUB[:12]}"]


@pytest.mark.parametrize("ref", [f"s1@{OLD}", f"s1@{PUB[:12]}", f"s1@{PUB[:12].upper()}", "s1@Attic", f"s1@{PUB}"])
@pytest.mark.parametrize("name", ["", "Attic"])
@pytest.mark.parametrize("second", [False, True])
def test_an_address_written_before_still_finds_its_session(f, ref, name, second):
    """After an update of the container, after it was named, after a second computer joined."""
    if ref == "s1@Attic" and not name:
        return
    f.change(names={ID: name} if name else {}, roster={PUB: ID, **({OTHER: OTHER_ID} if second else {})})
    assert addresses.now(ref) == f"s1@{name or PUB[:12]}" and runtime.deliver(ref, "x", "c") is True and f.heard == [("s1", "x")]


def test_the_other_computer_finds_it_by_the_session_s_own_name(f):
    """Seen from the second one: an address nobody can resolve, and a session that isn't its own."""
    f.change(roster={PUB: ID, OTHER: OTHER_ID}, names={OTHER_ID: "Attic"}, elsewhere=[(OTHER, "s7")])
    assert addresses.now(f"s7@{OLD}") == "s7@Attic"
    assert runtime.deliver(f"s7@{OLD}", "Hello", "c") is True and f.sent[0][0] == (remote_api.FLEET, OTHER) and f.heard == []


def test_never_the_first_that_fits(f):
    third, third_id = "cc33cc33" + "c9" * 28, "4d" * 32
    f.change(roster={PUB: ID, OTHER: OTHER_ID, third: third_id}, names={OTHER_ID: "Attic", third_id: "attic"}, elsewhere=[(OTHER, "s7"), (third, "s7")])
    for ref in (f"s7@{OLD}", "s7@Attic", "s7@cc33cc33"):              # both have one of that name; both are called so; both begin so
        assert addresses.now(ref) == ref and runtime.deliver(ref, "x", "c") is False
    f.change(elsewhere=[(OTHER, "s1")])                                # here and there: nobody, not this one
    assert addresses.now(f"s1@{OLD}") == f"s1@{OLD}" and runtime.deliver(f"s1@{OLD}", "x", "c") is False
    assert f.heard == f.sent == [] and addresses.called(OTHER) == OTHER[:12] and addresses.called(third) == third[:12]
    assert runtime.deliver("nobody@Nowhere", "x", "c") is False


def test_a_question_its_answer_a_message_and_a_name_given_in_between(f, monkeypatch):
    """The whole way, with the real delivery: asked before the update, answered after it, then the computer is named."""
    e = ask_env(monkeypatch)
    monkeypatch.setattr(runtime, "MOCK", False)
    e.svc.deliver = runtime.deliver
    rows = lambda m: [(k, runtime._today(runtime.ASK_SET_ID, dict(v))) for k, v in m]         # noqa: E731 — as own_rows hands them out
    real = e.store.rows
    monkeypatch.setattr(e.store, "rows", lambda *a, **k: rows(real(*a, **k)))
    get = e.store.get
    monkeypatch.setattr(e.store, "get", lambda org, key: (lambda r: r and runtime._today(runtime.ASK_SET_ID, dict(r)))(get(org, key)))
    e.svc.submit(ORG, "s1", f"s1@{OLD}", "Desk", {**GOOD, "id": "early"}, subject="s1@tag")
    e.svc.tick(ORG)
    assert e.svc.answer(ORG, "s1@tag:early", "coord", "", "op")["delivery"] == "delivered"
    assert f.heard[-1][0] == "s1" and "Block them" in f.heard[-1][1]

    mail = messages.MessageService(runtime.MemorySetStore("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"), deliver=runtime.deliver,
                                   follow=lambda org, ref: addresses.now(ref))
    out = mail.send(ORG, to=f"s1@{runtime.machine_label()}", text="Did you get it?", place={"kind": "section", "ref": "a", "about": ""}, by="op",
                    machine_tag=librarian.machine_tag() or "tag")
    assert out["delivered"] is True and "Did you get it?" in f.heard[-1][1]
    f.change(names={ID: "Attic"})
    assert mail.reply(ORG, out["id"], f"s1@{runtime.machine_label()}", "Yes, just now.")["status"] == "ok"       # it answers under its new name
    assert mail.message(ORG, out["key"])["to"] == "s1@Attic"


@pytest.mark.parametrize("name", ["cafebabe", "20261224", "DeadBeef01"])
def test_a_computer_whose_name_reads_like_a_key_is_called_by_its_key(f, name):
    f.change(names={ID: name})
    assert runtime.machine_label() == PUB[:12] and runtime.deliver(f"s1@{runtime.machine_label()}", "x", "c") is True


def test_every_row_is_read_with_today_s_address(f):
    f.change(names={ID: "Attic"})
    for set_id, fields in runtime.ADDRESSED.items():
        assert runtime._today(set_id, {k: f"s1@{OLD}" for k in fields}) == {k: "s1@Attic" for k in fields}
    assert runtime._today(runtime.ASK_SET_ID, {"session_ref": "", "ask": f"s1@{OLD}"}) == {"session_ref": "", "ask": f"s1@{OLD}"}


def test_a_comment_that_looks_while_the_computer_gets_its_name(f):
    """Offered under the old address, taken and answered under the new one."""
    from tools.dashboard.plugins.summary import comments

    class Rows(runtime.MemorySetStore):                                   # as own_rows hands them out
        def rows(self, *a, **k):
            return [(key, runtime._today(runtime.MESSAGE_SET_ID, dict(v))) for key, v in super().rows(*a, **k)]

        def get(self, org, key):
            row = super().get(org, key)
            return row and runtime._today(runtime.MESSAGE_SET_ID, dict(row))
    mail = messages.MessageService(Rows("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"), deliver=runtime.deliver, follow=lambda org, ref: ref)
    people = lambda org: [{"ref": f"{n}@{runtime.machine_label()}", "label": n, "active_at": __import__("time").time(), "state": "working", "passing": True} for n in ("s1", "s2")]  # noqa: E731
    svc = comments.CommentService(mail, people=people, named=lambda org: "", wakes=lambda ref: True, later=lambda go: go())
    out = svc.send(ORG, text="The page is too long.", by="op", machine_tag="tag")
    assert sorted(n for n, _t in f.heard) == ["s1", "s2"]
    f.change(names={ID: "Attic"})
    assert svc.take(ORG, out["key"], "s1@Attic")["status"] == "yours" and svc.take(ORG, out["key"], "s2@Attic") == {"status": "taken", "by": "s1@Attic"}
    f.change(names={ID: "Loft"})
    svc.tick(ORG, "@tag:")
    assert len(f.heard) == 2                                              # nobody is offered it a second time under another address
    assert mail.reply(ORG, out["id"], "s1@Loft", "I'll look at it.")["status"] == "ok"
    kept = runtime._today(runtime.MESSAGE_SET_ID, {"to": f"s1@{OLD}", "comment": {"until": "x"}})
    assert kept == {"to": "s1@Loft", "comment": {"until": "x"}}


def test_nobody_signed_in_yet(f, monkeypatch):
    monkeypatch.setattr(session_presence, "local_machine", lambda: None)
    f.change(roster={})
    from tools.dashboard import vault_open_central
    monkeypatch.setattr(vault_open_central, "this_machine_itself", lambda: OLD)
    assert runtime.machine_label() == OLD and runtime.deliver(f"s1@{OLD}", "x", "c") is True


def test_people_never_read_the_key(f):
    """An approval names the computer as its system does; only the address of a session has the key."""
    from tools.dashboard.vault_open_central import this_machine_label
    assert PUB[:12] not in this_machine_label()


def test_a_dashboard_that_started_before_the_first_sign_in_gets_its_tag_with_it(monkeypatch):
    from tools.network import machine_boot
    monkeypatch.setattr(librarian, "_MACHINE_TAG", None)
    monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: None)
    assert librarian.machine_tag() == "local"
    monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: ID)
    assert librarian.machine_tag() == ID[:12] and librarian.subject("s1") == f"s1@{ID[:12]}"


def test_set_up_asked_restarted_answered(f, monkeypatch):
    """The dashboard starts before anybody has signed in; a question is asked after that; it is started anew, as for an update; then it is answered."""
    from tools.network import machine_boot
    monkeypatch.setattr(librarian, "_MACHINE_TAG", None)
    monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: None)
    e = ask_env(monkeypatch)
    monkeypatch.setattr(runtime, "MOCK", False)
    e.svc.tag, e.svc.deliver = librarian.machine_tag, runtime.deliver
    e.svc.tick(ORG, owner=f"@{librarian.machine_tag()}:")                 # the loop runs, and asks for the tag, before the first sign-in
    monkeypatch.setattr(machine_boot, "machine_id", lambda org=None: ID)
    e.svc.submit(ORG, "s1", f"s1@{runtime.machine_label()}", "Desk", {**GOOD, "id": "q9"}, subject=librarian.subject("s1"))
    e.svc.tick(ORG, owner=f"@{librarian.machine_tag()}:")
    monkeypatch.setattr(librarian, "_MACHINE_TAG", None)                  # started anew
    addresses.forget()
    assert e.svc.answer(ORG, f"s1@{ID[:12]}:q9", "coord", "", "op")["delivery"] == "delivered" and f.heard[-1][0] == "s1"
    assert e.svc.progress(ORG, f"s1@{ID[:12]}:q9", step=1, headline="The block goes on", detail="It is on at the desk from tomorrow.")["status"] != "elsewhere"


def test_in_ones_own_space_ones_own_sessions_are_at_work(monkeypatch):
    """No machine says them to an organization: they stand in this one's record.
    A session of an organization, or of nobody known, is not among them."""
    from tools.dashboard import org_identity
    from tools.dashboard.dao import dashboard_db
    row = lambda name, whose, type="container", state="ACTIVE", **kw: {"tmux_name": name, "whose": whose, "type": type, "state": state, "label": name.title(), "created_at": 1, **kw}
    rows = [row("auto", "personal"), row("newer", "personal", created_at=2, harness="codex"), row("theirs", ORG), row("nobody", org_identity.UNKNOWN_SLUG),
            row("terminal", "personal", "host"), row("job", "personal", "dispatch"), row("starting", "personal", state="LAUNCHING")]
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "machine_label", lambda: "alpha")
    monkeypatch.setattr(dashboard_db, "get_live_sessions", lambda **k: rows)
    monkeypatch.setattr(org_identity, "session_org_slug", lambda r: r["whose"])
    monkeypatch.setattr(runtime, "session_state", lambda ref: "working" if ref == "auto@alpha" else "idle")
    monkeypatch.setattr(runtime, "own_rows", lambda org, set_id, **k: [])
    monkeypatch.setattr(runtime, "_LIVE_SESSIONS", {})
    assert [(s["ref"], s["title"], s["harness"]) for s in runtime.live_session_rows(runtime.PERSONAL)] == [("newer@alpha", "Newer", "codex"), ("auto@alpha", "Auto", "claude")]
    assert {p["ref"]: p["state"] for p in runtime.people_at_work(runtime.PERSONAL)} == {"auto@alpha": "working", "newer@alpha": "idle"}
    assert runtime.live_session_rows(ORG) == []                    # and none of them shows in an organization
