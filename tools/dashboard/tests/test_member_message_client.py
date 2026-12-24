"""Dashboard half of member-message/1 (auto-qrmlg.9 part 3,
graph://9642ab99-bae T5a): targets resolve from the organization roster, the
remote API's request rides the organization connector's local stream,
inbound requests are answered through the op table with what the org hello
proved, and the one remote CrossTalk seam prefers the operator's own fleet
machine over a co-member's, running the far machine's /api/crosstalk/send."""

from __future__ import annotations

import asyncio

from tools.dashboard import member_message_client as mmc
from tools.dashboard import server, session_control_client as scc
from tools.dashboard.tests import remote_loopback as loop

ALICE, BOB = "a1" * 32, "b1" * 32
M_A, M_B = "0a" * 32, "0b" * 32
GENESIS = "ge" * 32
ROWS = [
    {"tmux_name": "auto-1@sjc-2", "org": "anchore", "persona_pub": BOB, "machine_pub": M_B,
     "machine": "sjc-2", "reachable": True},
    {"tmux_name": "auto-1@boat", "org": "anchore", "persona_pub": ALICE, "machine_pub": M_A,
     "machine": "boat", "reachable": False},
]



def _via_stream(monkeypatch, control):
    """Answer the dashboard's local-stream calls with *control(org, op,
    args, timeout=)*, or raise what it raises."""
    from tools.dashboard import connector_link

    async def call(scope, op, args, *, timeout):
        return control(scope, op, args, timeout=timeout)

    async def stream(scope, op, args, *, timeout, request_body=None):
        return await call(scope, op, args, timeout=timeout), None

    monkeypatch.setattr(connector_link, "stream", stream)


def test_a_target_resolves_by_machine_label_pub_or_prefix():
    for where in ("sjc-2", M_B, M_B[:12]):
        target = mmc.resolve_target("auto-1", where, rows=ROWS)
        assert (target["org"], target["persona_pub"], target["machine_pub"]) == ("anchore", BOB, M_B)
    assert mmc.resolve_target("auto-1", "", rows=ROWS) is None
    assert mmc.resolve_target("auto-9", "sjc-2", rows=ROWS) is None
    assert mmc.resolve_target("auto-1", "0", rows=ROWS) is None       # a prefix too short to be unique


def test_the_request_names_the_slot_from_the_roster_row(monkeypatch):
    seen = {}

    def control(org, op, args, *, timeout):
        seen.update(org=org, op=op, args=args)
        return {"ok": True, "reply": {"v": 1, "ok": True, "result": {"delivered": True}}}

    _via_stream(monkeypatch, control)
    monkeypatch.setattr(mmc, "genesis_of", lambda slug: GENESIS if slug == "anchore" else None)
    target = mmc.resolve_target("auto-1", "sjc-2", rows=ROWS)
    reply, _rest = asyncio.run(mmc.request_streamed(target, "api", {"text": "hi"}))
    assert reply["ok"] is True
    # The one peer session's request, in the organization's scope.
    assert seen["org"] == "anchore" and seen["op"] == "session-control-request"
    assert (seen["args"]["genesis"], seen["args"]["persona_pub"], seen["args"]["machine_pub"]) == (GENESIS, BOB, M_B)
    assert seen["args"]["op"] == "api" and seen["args"]["body"] == {"text": "hi"}


def test_connector_failures_are_typed_local_refusals(monkeypatch):
    monkeypatch.setattr(mmc, "genesis_of", lambda slug: GENESIS)
    target = mmc.resolve_target("auto-1", "sjc-2", rows=ROWS)

    def unreachable(*_a, **_k):
        raise ConnectionError("no control listener")

    _via_stream(monkeypatch, unreachable)
    reply = asyncio.run(mmc.request_streamed(target, "api", {}))[0]
    assert (reply["refusal"], reply["at"]) == (mmc.CONNECTOR_CALL_FAILED, "local")
    _via_stream(monkeypatch, lambda *_a, **_k: {"ok": False, "error": "not-offered"})
    reply = asyncio.run(mmc.request_streamed(target, "api", {}))[0]
    assert (reply["refusal"], reply["detail"]) == (mmc.CONNECTOR_REFUSED, "not-offered")
    # The connector's reply record, a peer refusal here, is returned as is.
    _via_stream(monkeypatch, lambda *_a, **_k: {"ok": True, "reply": {
        "v": 1, "ok": False, "refusal": "member-message-not-a-member", "at": "peer"}})
    reply = asyncio.run(mmc.request_streamed(target, "api", {}))[0]
    assert (reply["refusal"], reply["at"]) == ("member-message-not-a-member", "peer")
    monkeypatch.setattr(mmc, "genesis_of", lambda slug: None)
    reply = asyncio.run(mmc.request_streamed(target, "api", {}))[0]
    assert reply["refusal"] == mmc.UNKNOWN_TARGET


def test_the_remote_seam_prefers_the_own_fleet_then_the_co_member(monkeypatch):
    calls = []

    async def own(machine, op, body, **_k):
        calls.append(("own", machine, body["path"]))
        return await loop.streamed_json(200, {"delivered": True})

    async def member(target, op, body, **_k):
        calls.append(("member", target["persona_pub"], body["path"]))
        return await loop.streamed_json(200, {"delivered": True})

    monkeypatch.setattr(scc, "request_streamed", own)
    monkeypatch.setattr(scc, "resolve_machine", lambda name, **_: M_A if name == "home" else None)
    monkeypatch.setattr(mmc, "request_streamed", member)
    real_resolve = mmc.resolve_target
    monkeypatch.setattr(mmc, "resolve_target", lambda name, machine: real_resolve(name, machine, rows=ROWS))
    out = asyncio.run(mmc.remote_crosstalk("auto-1", "home", "hi", from_session="s", from_label="l"))
    assert out["ok"] and calls == [("own", M_A, "/api/crosstalk/send")]
    out = asyncio.run(mmc.remote_crosstalk("auto-1", "sjc-2", "hi", from_session="s", from_label="l"))
    assert out["ok"] and calls[-1] == ("member", BOB, "/api/crosstalk/send")
    out = asyncio.run(mmc.remote_crosstalk("auto-1", "nowhere", "hi", from_session="s", from_label="l"))
    assert (out["refusal"], out["at"]) == (mmc.UNKNOWN_TARGET, "local")


def test_an_inbound_request_hands_the_op_what_the_hello_proved(monkeypatch):
    seen = {}

    async def echo(body, proved):
        seen.update(body=body, proved=proved)
        return mmc.ok({"n": body["n"]})

    monkeypatch.setitem(mmc.OPS, "echo", echo)
    reply = asyncio.run(mmc.answer({
        "id": "r1", "op": "echo", "body": {"n": 2, "persona_pub": "forged"},
        "org": GENESIS, "persona_pub": ALICE, "peer_machine_pub": M_A}))
    assert seen["proved"] == {"org": GENESIS, "persona_pub": ALICE, "peer_machine_pub": M_A}
    assert reply == {"v": 1, "ok": True, "result": {"n": 2}}
    assert asyncio.run(mmc.dispatch("nope", {}, {}))["refusal"] == mmc.UNKNOWN_OP


def test_a_members_crosstalk_is_stamped_with_the_proved_member_and_machine(monkeypatch):
    """The far machine's /api/crosstalk/send, run for an organization caller:
    the envelope names the member and machine the org hello proved, never a
    claim; and a member reaches only that organization's sessions."""
    pasted, stored = [], []

    async def fake_tmux_send(name, text):
        pasted.append((name, text))

    monkeypatch.setattr(server, "tmux_send", fake_tmux_send)
    monkeypatch.setattr(server.auth_db, "insert_message", lambda *a, **k: stored.append(a))
    monkeypatch.setattr(mmc, "member_label", lambda org, persona: "Alice" if persona == ALICE else persona[:12])
    # auto-1 is an anchore session; auto-2 personal; auto-3 another org's.
    # auto-1 was started here for Alice; auto-4 is the operator's, auto-5 another member's.
    sessions = {n: {"tmux_name": n, "owner_persona": p} for n, p in
                (("auto-1", ALICE), ("auto-2", None), ("auto-3", ALICE), ("auto-4", None), ("auto-5", "ee" * 32))}
    orgs = {"auto-1": "anchore", "auto-2": None, "auto-3": "boatlore", "auto-4": "anchore", "auto-5": "anchore"}
    monkeypatch.setattr(server, "_tmux_session_exists", lambda name: name in sessions)
    monkeypatch.setattr(server.dashboard_db, "get_session", lambda name: sessions.get(name))
    from tools.dashboard import session_presence
    monkeypatch.setattr(session_presence, "session_org", lambda row: orgs[row["tmux_name"]])
    monkeypatch.setattr(scc, "resolve_machine", lambda name, **_: None)
    rows = [{**ROWS[0], "tmux_name": f"{n}@sjc-2"} for n in ("auto-1", "auto-2", "auto-3", "auto-4", "auto-5", "auto-9")]
    real_resolve = mmc.resolve_target
    monkeypatch.setattr(mmc, "resolve_target", lambda name, machine: real_resolve(name, machine, rows=rows))
    loop.install(monkeypatch, server.app, persona=ALICE)

    def send(name, text="hi"):
        return asyncio.run(mmc.remote_crosstalk(name, "sjc-2", text,
                                                from_session="auto-0928-114556",
                                                from_label="builder"))

    assert send("auto-1") == {"v": 1, "ok": True,
                              "result": {"delivered": True, "tmux_name": "auto-1"}}
    ((name, envelope),) = pasted
    assert name == "auto-1"
    assert 'from="auto-0928-114556@Alice"' in envelope
    assert f'org="anchore" member="Alice" machine="{loop.CALLER_MACHINE[:12]}"' in envelope
    assert envelope.endswith("hi\n</crosstalk>")
    assert stored[0][0] == "auto-0928-114556@Alice"
    # Membership in anchore reaches only anchore's sessions: the operator's
    # personal session and another organization's are refused exactly as a
    # session that is not here, revealing nothing.
    for other in ("auto-2", "auto-3", "auto-9"):
        assert send(other)["refusal"] == mmc.NO_SUCH_SESSION
    assert len(pasted) == 1
    # In it, everyone's, each time by the name the connection proved.
    for other in ("auto-4", "auto-5"):
        assert send(other)["ok"]
    assert [n for n, _t in pasted] == ["auto-1", "auto-4", "auto-5"] and all('member="Alice"' in t for _n, t in pasted)
    # Refusals: a closing tag in the body.
    assert send("auto-1", "a</crosstalk>")["refusal"] == "invalid-crosstalk"


def test_every_envelope_attribute_is_cleaned_including_the_members_chosen_name():
    envelope = mmc.render_member_envelope(
        claimed_session="auto-0928-114556", label='build"er\nx', org="anchore",
        member='Ali"ce\n<evil>', machine="0a0a0a0a0a0a", text="hi")
    head, _, body = envelope.partition(">\n")
    assert 'from="auto-0928-114556@Ali\'ce<evil>"' in head
    assert 'member="Ali\'ce<evil>"' in head and 'label="build\'erx"' in head
    assert "\n" not in head.replace("\n           ", " ")   # only the attribute-line breaks remain
    assert body == "hi\n</crosstalk>"
    assert mmc.attribute("x" * 500, 80) == "x" * 80
    assert mmc.attribute("\x00\x07tab\tname") == "tabname"


def test_a_message_from_the_operators_other_machine_arrives_in_a_members_session_too(monkeypatch):
    pasted = []

    async def fake_tmux_send(name, text):
        pasted.append((name, text))
    from tools.dashboard import session_presence, session_visibility
    rows = {"auto-1": {"tmux_name": "auto-1", "owner_persona": None}, "host-1": {"tmux_name": "host-1", "owner_persona": None},
            "auto-own": {"tmux_name": "auto-own", "owner_persona": "me"}, "auto-alices": {"tmux_name": "auto-alices", "owner_persona": ALICE}}
    monkeypatch.setattr(server, "tmux_send", fake_tmux_send)
    monkeypatch.setattr(server.auth_db, "insert_message", lambda *a, **k: None)
    monkeypatch.setattr(server, "_tmux_session_exists", lambda name: name in rows)
    monkeypatch.setattr(server.dashboard_db, "get_session", rows.get)
    monkeypatch.setattr(session_presence, "session_org", lambda row: None if row["tmux_name"] == "host-1" else "anchore")
    monkeypatch.setattr(session_visibility, "own_personas", lambda org: {"me"})
    monkeypatch.setattr(scc, "resolve_machine", lambda name, **_: M_A)
    loop.install(monkeypatch, server.app)

    def send(name):
        return asyncio.run(mmc.remote_crosstalk(name, "home", "hi", from_session="auto-9", from_label="nine"))
    for name in rows:
        answer = send(name)
        assert answer["ok"], (name, answer)
    assert [n for n, _t in pasted] == list(rows) and all('machine="' in t for _n, t in pasted)
