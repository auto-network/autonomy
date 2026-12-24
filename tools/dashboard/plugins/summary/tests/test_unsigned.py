"""What this dashboard can't sign is refused before it is written (auto-y5vsm).

The page reads only signed rows. Until 2026-12-23 a write without a signer, as
with a locked vault, was accepted: the row was not shown, and it had taken the
place of the signed one. Everything here goes through the real routes into
Settings of a signed organization."""
import asyncio
import logging
import sqlite3
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard.plugins.summary import asks, librarian, messages, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.entrypoints.schemas import ANSWER_SET_ID, ASK_SET_ID, MESSAGE_SET_ID
from tools.dashboard.plugins.summary.tests.test_asks import GOOD
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 — the signed-organization fixture
from tools.graph import settings_ops
from tools.graph.db import GraphDB

KEY = "s1@tag:q1"


def n(i):
    return f"1766500000000.{i}.a7c3e1"


@pytest.fixture
def d(org, monkeypatch):  # noqa: F811
    sent, now = [], {"t": 0.0}
    svc = asks.AskService(runtime.SettingsAskStore(), notify=lambda ref, t: True, deliver=lambda ref, msg, cid: sent.append(msg) or True,
                          reviewer=None, answers=runtime.SettingsAnswers())
    real = svc.clock
    svc.clock = lambda: real() + now["t"]
    said = messages.MessageService(runtime._SetStore(MESSAGE_SET_ID), runtime._SetStore("session.message.reply"),
                                   deliver=lambda ref, msg, cid: sent.append(msg) or True)
    for name, value in {"_ASKS": svc, "_MESSAGES": said, "_SUCCESSION": None, "orgs_now": lambda: runtime.page_orgs.Orgs(shown=(ORG,), members=(ORG,), unattended=(ORG,)), "bind_loop": lambda loop: None,
                        "machine_label": lambda: "alpha", "_overview_topic": lambda org, s: {}, "session_ended": lambda name: False,
                        "writable_sessions": lambda state: {"s1@alpha": ORG}, "live_session_rows": lambda org: []}.items():
        monkeypatch.setattr(runtime, name, value)
    monkeypatch.setattr(librarian, "machine_tag", lambda: "tag")
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(api, "_session_label", lambda session: "Builder")
    monkeypatch.setattr(api, "_caller_session", lambda request: ("s1", ORG))
    who = {"kind": api_auth.ApiPrincipalKind.OPERATOR_COOKIE}
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: api_auth.ApiPrincipal(who["kind"], subject="sid"))
    signer = settings_ops._SIGNER_PROVIDER
    http = TestClient(Starlette(routes=api.routes))

    def rows():
        path = settings_ops._db_path(ORG)
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as c:
            return c.execute("SELECT id, set_id, key, payload, signature, updated_at FROM settings ORDER BY id").fetchall()

    def lock(warm=False):
        settings_ops.install_signer_provider(lambda o: None)
        monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: warm)
    d = SimpleNamespace(svc=svc, said=said, sent=sent, now=now, http=http, rows=rows, lock=lock, who=who,
                        open=lambda: settings_ops.install_signer_provider(signer),
                        post=lambda path, body: http.post("/api/summary/" + path, json=body))
    assert d.post("ask", {**GOOD, "id": "q1"}).json()["status"] == "review"
    svc.tick(ORG)
    assert svc.card(ORG, KEY)["state"] == "shown"
    return d


def answered(d):
    assert d.post("answer", {"ask": KEY, "option": "coord", "n": n(90)}).json()["status"] == "answered"


#: what they do -> (path, body, what must have happened before, how it is seen afterwards)
DONE = {
    "an answer": ("answer", {"ask": KEY, "option": "coord", "n": n(1)}, None, lambda d: d.svc.card(ORG, KEY)["answer"]["option"] == "coord"),
    "a message": ("message", {"to": {"ref": "s1@alpha"}, "text": "When?", "n": n(2)}, None,
                  lambda d: [r["text"] for _k, r in d.said.view(ORG)] == ["When?"]),
    "a dismissal": ("dismiss", {"ask": KEY, "asked": GOOD["ask"], "n": n(3)}, None, lambda d: d.svc.card(ORG, KEY)["dismissed"] is True),
    "a taking back": ("revert", {"ask": KEY, "only": n(90), "n": n(4)}, answered, lambda d: d.svc.card(ORG, KEY)["state"] == "shown"),
}


@pytest.mark.parametrize("what", DONE)
def test_without_a_signer_it_waits_and_arrives_once_when_there_is_one(d, what):
    path, body, before, happened = DONE[what]
    if before:
        before(d)
    was, told, card = d.rows(), len(d.sent), d.svc.card(ORG, KEY)
    d.lock()
    for _ in range(3):
        r = d.post(path, body)
        assert (r.status_code, r.json()["status"]) == (503, "locked") and "vault is locked" in r.json()["error"]
    assert d.rows() == was and len(d.sent) == told and d.svc.card(ORG, KEY) == card              # nothing of it stays, nothing vanished
    d.open()
    d.svc.tick(ORG)
    assert d.svc.card(ORG, KEY) == card                                                         # nor does it count later by itself
    first, again = d.post(path, body), d.post(path, body)
    assert first.status_code == again.status_code == 200 and "repeat" not in first.json() and again.json()["repeat"] is True
    assert happened(d) and all(r[4] for r in d.rows() if r[1] in (ASK_SET_ID, ANSWER_SET_ID, MESSAGE_SET_ID))
    d.now["t"] += asks.UNDO_S + 1
    d.svc.tick(ORG)
    d.svc.tick(ORG)
    assert len(d.sent) == told + 1


def test_a_question_is_refused_in_words_and_can_be_asked_again(d):
    was = d.rows()
    d.lock()
    d.who["kind"] = api_auth.ApiPrincipalKind.ORG_SESSION
    r = d.post("ask", {**GOOD, "id": "q2"})
    assert (r.status_code, r.json()["status"]) == (503, "locked") and r.json()["error"].startswith("Nothing was stored") and d.rows() == was
    d.open()
    assert d.post("ask", {**GOOD, "id": "q2"}).json()["status"] == "review" and d.svc.store.get(ORG, "s1@tag:q2")


def test_the_reason_said_is_the_reason_known(d):
    d.lock(warm=True)                                   # the vault is open, and there is no signer all the same
    r = d.post(*DONE["an answer"][:2])
    assert (r.status_code, r.json()["status"]) == (503, "unsaved") and "vault" not in r.json()["error"]


def test_a_signer_the_organization_refuses_is_no_locked_vault(d, monkeypatch):
    from tools.network.settingskit import boundary
    monkeypatch.setattr(boundary, "check_signer", lambda *a, **kw: SimpleNamespace(ok=False, reason="signer_unknown", persona=None))
    monkeypatch.setattr(settings_ops, "personal_delegate_audited_is_warm", lambda: False)
    was = d.rows()
    r = d.post(*DONE["an answer"][:2])
    assert (r.status_code, r.json()["status"]) == (503, "unsaved") and d.rows() == was


def test_nothing_is_delivered_that_could_not_be_noted(d):
    """Delivered and not written down, it would be delivered at every pass."""
    svc, up = d.svc, {"yes": False}
    svc.deliver = lambda ref, msg, cid: up["yes"] and (d.sent.append(msg) or True)
    answered(d)
    assert svc.card(ORG, KEY)["answer"]["delivery"] == "waiting"
    up["yes"], d.now["t"] = True, asks.DELIVERY_RETRY_S + 60
    d.lock()
    for _ in range(3):
        with pytest.raises(settings_ops.SettingsUnsigned):
            svc.tick(ORG)
    assert d.sent == []
    d.open()
    svc.tick(ORG)
    svc.tick(ORG)
    assert len(d.sent) == 1 and svc.card(ORG, KEY)["answer"]["delivery"] == "delivered"


def test_a_message_as_well(d):
    up = {"yes": False}
    d.said.deliver = lambda ref, msg, cid: up["yes"] and (d.sent.append(msg) or True)
    d.post(*DONE["a message"][:2])
    up["yes"], real = True, d.said.clock
    d.said.clock = lambda: real() + asks.DELIVERY_RETRY_S + 60
    d.lock()
    with pytest.raises(settings_ops.SettingsUnsigned):
        d.said.tick(ORG, "@tag:")
    assert d.sent == []
    d.open()
    d.said.tick(ORG, "@tag:")
    d.said.tick(ORG, "@tag:")
    assert len(d.sent) == 1


def test_the_loop_rests_while_nothing_can_be_signed_and_goes_on_by_itself(d, monkeypatch, caplog):
    caplog.set_level(logging.INFO)
    calls = []
    for name in ("status_service", "overview_service", "waiting_service", "attention_service", "rechecks", "asked_service", "message_service", "comment_service", "succession"):
        monkeypatch.setattr(runtime, name, lambda name=name: SimpleNamespace(tick=lambda *a, **kw: calls.append(name), refresh_tasks=lambda org: calls.append(name)))
    monkeypatch.setattr(runtime, "ask_service", lambda: SimpleNamespace(tick=lambda org, owner: calls.append("asks")))
    monkeypatch.setattr(runtime, "refresh_previews", lambda org: calls.append("previews"))
    monkeypatch.setattr(runtime, "status_mode", lambda: "manual")
    monkeypatch.setattr(runtime, "flush_seen", lambda: calls.append("seen"))
    monkeypatch.setattr(api.asked, "RUNNING", SimpleNamespace(read=lambda: None))
    d.lock()

    async def passes(k):
        for _ in range(k):
            api._kick()
            await asyncio.sleep(0.15)

    async def go():
        task = asyncio.create_task(api.ask_librarian_loop())
        await asyncio.sleep(0.15)
        await passes(3)
        held = list(calls)
        d.open()
        await passes(2)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        return held
    held = asyncio.run(go())
    assert held and set(held) == {"seen"}                        # what the operator has seen is their own, and unsigned by design
    assert {"asks", "message_service", "asked_service"} <= set(calls)
    lines = [r.getMessage() for r in caplog.records if r.levelno >= logging.WARNING and r.getMessage().startswith("summary:")]
    assert len(lines) == 2 and "rests" in lines[0] and "locked" in lines[0] and "goes on" in lines[1], lines


def test_an_overview_that_was_accepted_is_kept_until_it_can_be_signed(d, monkeypatch):
    store = librarian.SettingsStore()
    monkeypatch.setattr(librarian, "RETRY_S", 0.05)
    monkeypatch.setattr(store, "config", lambda: {**librarian.config_defaults(), "min_interval_s": 0.2})

    async def go():
        svc = librarian.SummaryService(store, renderers=(None, None))
        assert (await svc.submit(ORG, "s1", "# One"))["status"] == "stored"
        assert (await svc.submit(ORG, "s1", "# Two"))["status"] == "coalesced"
        d.lock()
        with pytest.raises(settings_ops.SettingsUnsigned):
            await svc.submit(ORG, "s1", "# Three")
        await asyncio.sleep(0.5)
        assert [r["markdown"] for r in store.revisions(ORG, "s1")] == ["# One"]
        d.open()
        await asyncio.sleep(0.4)
        assert [r["markdown"] for r in store.revisions(ORG, "s1")] == ["# One", "# Two"]
    asyncio.run(go())


def test_a_session_page_that_could_not_be_signed_is_made_later_by_itself(d, monkeypatch):
    store, made = librarian.SettingsStore(), []
    monkeypatch.setattr(librarian, "RETRY_S", 0.05)
    monkeypatch.setattr(store, "config", lambda strict=False: {**librarian.config_defaults(), "debounce_s": 0})

    async def go():
        svc = librarian.SummaryService(store, renderers=(None, None))
        monkeypatch.setattr(svc, "render_once", lambda org, s: (store.ready(org), made.append(s)))
        d.lock()
        worker = asyncio.create_task(svc.worker())
        svc.notify(ORG, "s1")
        await asyncio.sleep(0.3)
        assert made == []
        d.open()
        await asyncio.sleep(0.3)
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)
    asyncio.run(go())
    assert made == ["s1"]


def test_the_operators_own_space_is_written_as_before(d):
    """Unsigned by design: it has no ledger and no other member."""
    d.lock()
    row = d.svc.store.get(ORG, KEY)
    assert runtime.not_writable("personal") == ""
    runtime.write_row(ASK_SET_ID, 1, "s2@tag:q7", row, org="personal")
    assert [m.key for m in settings_ops.read_set(ASK_SET_ID, org="personal", peers=[]).members] == ["s2@tag:q7"]


def test_an_organization_that_is_not_founded_yet_takes_no_question(d):
    GraphDB.create_org_db("seedlings", root=settings_ops._db_path(ORG).parent if hasattr(settings_ops._db_path(ORG), "parent")
                          else __import__("pathlib").Path(settings_ops._db_path(ORG)).parent, org_id="22222222-2222-4222-8222-222222222222").close()
    with pytest.raises(settings_ops.SettingsUnsigned) as e:
        runtime.write_row(ASK_SET_ID, 1, "s1@tag:q1", d.svc.store.get(ORG, KEY), org="seedlings")
    assert e.value.reason == "not_founded" and settings_ops.read_set(ASK_SET_ID, org="seedlings", peers=[]).members == []


def test_no_other_way_to_write_an_organizations_row():
    """Every write of the plugin goes through runtime.write_row, or into the
    operator's own space."""
    import re
    from pathlib import Path
    root = Path(runtime.__file__).parent
    loose = []
    for f in sorted([*root.glob("*.py"), *(root / "entrypoints").glob("*.py")]):
        text = f.read_text()
        for m in re.finditer(r"\b(write_by_key|upsert_by_key|add_setting|override_setting)\(", text):
            call = text[m.start():m.start() + 200].split("\n\n")[0]
            before = text[:m.start()].rsplit("\n", 2)[-2]
            if 'org="personal"' not in call and "signed_only()" not in before:
                loose.append(f"{f.name}: {call.splitlines()[0]}")
    assert loose == []
