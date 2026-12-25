"""The front page when nothing is happening: what stands there, and a session
started with one sentence."""
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.responses import JSONResponse
from starlette.testclient import TestClient

from tools.dashboard import server
from tools.dashboard.plugins.summary import messages, quiet, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.plugins.summary.tests.test_projects import ask_env

ORG = "autonomy"


def found(name="Desk", *blocking):
    return SimpleNamespace(name=name, blocking=[SimpleNamespace(name=b, subject=b) for b in blocking])


@pytest.fixture(autouse=True)
def patient(monkeypatch):
    monkeypatch.setattr(quiet, "WAIT_S", 10)            # here the first answer is waited for


def make(**kw):
    calls = []
    f = {"workspaces": lambda org: ["desk", "van"], "ready": lambda org, w: calls.append(w) or found(), "assistant": lambda: True, **kw}
    return quiet.Starts(**f), calls


def test_where_a_session_can_start_is_asked_before_they_write():
    s, calls = make()
    assert s.of(ORG) == {"can": True, "workspace": "desk"} == s.of(ORG) and calls == ["desk"]       # kept for some seconds
    s.forget()
    assert s.of(ORG)["can"] and calls == ["desk", "desk"]


def test_the_page_never_waits_it_shows_the_last_answer_and_asks_behind_it(monkeypatch):
    go, t, why = threading.Event(), [0.0], [()]
    s, _ = make(ready=lambda org, w: go.wait(10) and found("Desk", *why[0]), workspaces=lambda org: ["desk"], clock=lambda: t[0])
    monkeypatch.setattr(quiet, "WAIT_S", 0.05)
    began = time.monotonic()
    assert s.of(ORG) == {"can": True, "workspace": ""} == s.of(ORG) and time.monotonic() - began < 2      # not known yet: nothing is refused
    go.set()
    for _ in range(200):
        if s.of(ORG)["workspace"]:
            break
        time.sleep(0.02)
    assert s.of(ORG) == {"can": True, "workspace": "desk"}
    go.clear()
    t[0], why[0] = 60.0, ("key",)
    assert s.of(ORG) == {"can": True, "workspace": "desk"}                      # old, and asked anew
    go.set()
    for _ in range(200):
        if not s.of(ORG)["can"]:
            break
        time.sleep(0.02)
    assert s.of(ORG)["can"] is False and s.now(ORG)["can"] is False


def test_what_they_have_just_put_right_is_not_said_again(patient):  # noqa: F811
    """The last answer may be from long before they connected an assistant."""
    t, there = [0.0], [False]
    s, _ = make(assistant=lambda: there[0], workspaces=lambda org: ["desk"], clock=lambda: t[0])
    assert s.of(ORG)["needs"] == "assistant"
    t[0], there[0] = 900.0, True
    assert s.of(ORG) == {"can": True, "workspace": "desk"}


@pytest.mark.parametrize("images, why", [
    ({"state": "ready"}, ""), (None, ""), ({"state": "building", "started_at": None}, "This computer gets ready for sessions, which takes about 10 minutes."),
    ({"state": "building", "started_at": "2026-12-23T20:00:00+00:00"}, "This computer gets ready for sessions, about 8 minutes left."),
    ({"state": "building", "started_at": "2026-12-23T19:40:00+00:00"}, "This computer gets ready for sessions, only a little longer."),
    ({"state": "failed", "reason": "Your sessions could not be prepared: this computer has too little free disk space."},
     "Your sessions could not be prepared: this computer has too little free disk space. It tries again by itself."),
])
def test_on_a_new_computer_it_says_how_long_the_sessions_take_to_be_ready(images, why):
    now = quiet.datetime.fromisoformat("2026-12-23T20:02:00+00:00").timestamp()
    assert quiet.why_not_prepared(images, now) == why
    out = make(images=lambda: {"state": "building", "started_at": None})[0].of(ORG)
    assert out["can"] is False and "gets ready for sessions" in out["why"]


@pytest.mark.parametrize("kw, why", [
    ({"assistant": lambda: False}, quiet.NO_ASSISTANT),
    ({"workspaces": lambda org: []}, quiet.NO_WORKSPACE),
    ({"ready": lambda org, w: found("The desk", "GitHub key")}, "“The desk” still needs “GitHub key” on this computer before a session can start."),
])
def test_where_none_can_start_it_says_why(kw, why):
    out = make(**kw)[0].of(ORG)
    assert out["can"] is False and out["why"] == why and out.get("needs") == ("assistant" if why == quiet.NO_ASSISTANT else None)


def test_an_organization_of_their_own_gets_its_first_workspace_with_the_first_sentence():
    none = {"workspaces": lambda org: []}
    assert make(**none, founded=lambda org: True)[0].of(ORG) == {"can": True, "workspace": "", "makes": True}
    assert make(**none, founded=lambda org: False)[0].of(ORG) == {"can": False, "why": quiet.NO_WORKSPACE}         # one they only joined
    from tools.graph.schemas.workspace import WorkspaceV2
    row = quiet.plain_workspace("Harbor Library", "codex")
    WorkspaceV2.validate(row)
    assert row["name"] == "Harbor Library" and row["harness"] == "codex" and row["network_host"] is False and not {"env", "mounts", "repos"} & set(row)


def test_one_that_is_ready_is_taken_and_what_cannot_be_told_refuses_nothing():
    assert make(ready=lambda org, w: found("x", *([] if w == "van" else ["key"])))[0].of(ORG) == {"can": True, "workspace": "van"}

    def broken(*a):
        raise OSError("database is locked")
    assert make(ready=broken)[0].of(ORG)["can"] and make(workspaces=broken)[0].of(ORG)["can"] and make(assistant=lambda: None)[0].of(ORG)["can"]


def test_lately_comes_from_the_overview_or_else_from_the_projects():
    ago = lambda at: {"1": 60.0, "2": 86400.0, "3": 90 * 86400.0}[at]     # noqa: E731
    p = {"a": {"name": "Lending", "status_at": "2", "status": {"changed": [{"text": "Reminders go out"}, {"text": "Old", "at": "3"}]}}}
    assert quiet.lately(None, p, ago) == [{"what": "Reminders go out", "who": "Lending", "at": "2", "more": ""}]
    assert [x["what"] for x in quiet.lately({"status_at": "1", "status": {"done": [{"text": "Hours are up"}]}}, p, ago)] == ["Hours are up"]
    assert quiet.lately(None, {}, ago) == []


def test_what_others_wrote_is_shown_though_nobody_here_has_it_written(monkeypatch):
    """The switch says who writes summaries. An old one says nothing about now."""
    from tools.dashboard.plugins.summary import asks
    now, old = asks.now_iso(), time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - 20 * 86400))
    rows = {"overview": {"name": "x", "status": {"where": "The desk is ready.", "done": []}, "status_at": now}}
    monkeypatch.setattr(runtime, "MOCK", False)
    svc = SimpleNamespace(mode=lambda: "off", load=lambda org: rows)
    monkeypatch.setattr(runtime, "overview_service", lambda: svc)
    monkeypatch.setattr(runtime, "status_service", lambda: svc)
    monkeypatch.setattr(runtime, "aim_of", lambda org: "")
    monkeypatch.setattr(runtime, "session_to_ask", lambda *a: None)
    monkeypatch.setattr(runtime, "name_links", lambda *a: None)
    got = runtime.page_overview(ORG)
    assert got["where"] == "The desk is ready." and "run" not in got and list(runtime.page_projects(ORG)) == ["overview"]
    rows["overview"]["status_at"] = old
    assert runtime.page_overview(ORG) is None and runtime.page_projects(ORG) == {}


@pytest.fixture
def web(monkeypatch):
    e = ask_env(monkeypatch)
    e.started, e.heard, e.state = [], [], "LAUNCHING"

    async def create(body, request=None, *, workspace_org=None, primer_text=None, provenance=None, **kw):
        if e.started and e.started[-1] == "refuse":
            return JSONResponse({"error": "secret detail"}, status_code=502)
        e.started.append((body["project"], workspace_org, provenance["launched_by"], primer_text))
        return JSONResponse({"tmux_name": f"auto-{len(e.started)}"})
    e.msgs = messages.MessageService(runtime.MemorySetStore("SessionMessageV1"), runtime.MemorySetStore("SessionMessageReplyV1"),
                                     deliver=lambda ref, text, cid: e.state == "ACTIVE" and bool(e.heard.append((ref, text)) or True))
    monkeypatch.setattr(server, "_create_session_from_body", create)
    monkeypatch.setattr(api, "_operator_guard", lambda request: None)
    monkeypatch.setattr(runtime, "_MESSAGES", e.msgs)
    monkeypatch.setattr(runtime, "_COMMENTS", None)
    monkeypatch.setattr(runtime, "_STARTS", make()[0])
    monkeypatch.setattr(runtime, "_STARTING_ONE", {})
    monkeypatch.setattr(runtime, "_starting", lambda name: e.state == "LAUNCHING")
    e.say = lambda text="Look at the shed roof.", n="1798062062242.1.330223212782", org=ORG: e.client.post("/api/summary/start", json={"org": org, "text": text, "n": n})
    with TestClient(Starlette(routes=api.routes)) as e.client:
        yield e


def test_one_sentence_starts_one_session_and_reaches_it_once_it_runs(web):
    r = web.say()
    assert r.status_code == 200 and web.started == [("desk", ORG, "front-page", None)] and web.heard == []
    row = web.msgs.message(ORG, r.json()["key"])
    assert row["text"] == "Look at the shed roof." and row["to"].startswith("auto-1@") and row["place"]["kind"] == "overview"
    assert web.say().json()["repeat"] is True and len(web.started) == 1                 # the page asked again: no second session
    web.state = "ACTIVE"
    for _ in range(40):
        if web.heard:
            break
        time.sleep(0.1)
    assert len(web.heard) == 1 and "Look at the shed roof." in web.heard[0][1] and "graph ask reply" in web.heard[0][1]


def test_twice_at_once_and_after_a_failure_it_is_the_same_workspace(web, monkeypatch):
    made, there = [], []
    monkeypatch.setattr(runtime, "make_workspace", lambda org: made.append(org) or there.append("harbor") or "harbor")
    monkeypatch.setattr(runtime, "document_workspace", lambda org: "")
    monkeypatch.setattr(runtime, "_STARTS", make(workspaces=lambda org: list(there), founded=lambda org: True)[0])
    assert runtime.starts().of(ORG)["makes"] and made == []                    # opening the page makes nothing
    web.started.append("refuse")
    assert web.say().status_code == 409 and made == [ORG]
    web.started.clear()
    with ThreadPoolExecutor(2) as pool:
        got = [f.result() for f in [pool.submit(web.say, n=f"179806206224{i}.1.33022321278{i}") for i in (1, 2)]]
    assert [r.status_code for r in got] == [200, 200] and made == [ORG] and {s[0] for s in web.started} == {"harbor"}


def test_the_page_says_how_far_it_is(web, monkeypatch):
    key = web.say().json()["key"]
    line = lambda: next(x for x in runtime.page_comments(ORG) if x["id"] == f"msg:{key}")       # noqa: E731
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_here", lambda ref: ref.partition("@")[0])
    monkeypatch.setattr(runtime, "live_session_rows", lambda org: [])
    monkeypatch.setattr(runtime, "session_name", lambda ref: "")
    assert line()["started"] == {"state": "starting"}
    web.state = "FAILED"
    monkeypatch.setattr(server, "_start_failure", lambda row: {"reason": "This computer has too little free disk space.", "needs": None})
    assert line()["started"] == {"state": "failed", "why": "This computer has too little free disk space."}
    monkeypatch.setattr(server, "_start_failure", lambda row: None)
    assert line()["started"] == {"state": "has"}
    web.msgs.reply(ORG, key.rpartition(":")[2], web.msgs.message(ORG, key)["to"], "Two tiles are loose.")
    assert "started" not in line() and line()["replies"][0]["text"] == "Two tiles are loose."


def test_none_can_start_or_it_is_refused(web, monkeypatch):
    monkeypatch.setattr(runtime, "_STARTS", make(workspaces=lambda org: [])[0])
    r = web.say()
    assert r.status_code == 409 and r.json()["error"] == quiet.NO_WORKSPACE and web.started == [] and web.msgs.current(ORG) == []
    monkeypatch.setattr(runtime, "_STARTS", make()[0])
    web.started.append("refuse")
    r = web.say()
    assert r.status_code == 409 and "secret detail" not in r.text and "back in the box" in r.json()["error"] and web.msgs.current(ORG) == []
    assert web.say(text="  ").status_code == 400 and web.say(org="nobody").status_code == 404
    assert web.client.post("/api/summary/start", json={"org": ORG}).status_code == 400


def test_a_key_named_only_in_the_environment_doesnt_keep_a_session_from_starting(monkeypatch):
    """The Workspaces page counts such a key as needed, but the session starts
    without it (and is told so): the front page starts in the same workspace
    as before. A missing secret FILE still refuses."""
    from tools.graph.schemas.workspace import env_credential_findings, vault_link_findings
    from tools.graph.schemas import vault_definition

    monkeypatch.setattr(vault_definition, "read_definition", lambda org, name: None)

    key_only = env_credential_findings({"T": "credential:lantern:map-token"}, "lantern",
                                       exists=lambda k: False, org_exists=lambda o, n: False)
    file_missing = vault_link_findings([{"vault": "map-config", "path": "/etc/map.json"}], "lantern",
                                       exists=lambda k: False)
    assert [f.kind for f in key_only] == ["missing_vault_credential"]
    spaces = {"desk": SimpleNamespace(name="Desk", blocking=key_only),
              "van": SimpleNamespace(name="Van", blocking=[])}
    s, _ = make(ready=lambda org, w: spaces[w])
    assert s.of(ORG) == {"can": True, "workspace": "desk"}                     # the first, as before
    s.forget()
    spaces["desk"] = SimpleNamespace(name="Desk", blocking=key_only + file_missing)
    assert s.of(ORG) == {"can": True, "workspace": "van"}                      # the file refuses
    s.forget()
    spaces["van"] = SimpleNamespace(name="Van", blocking=key_only)
    spaces["desk"] = SimpleNamespace(name="Desk", blocking=file_missing)
    assert s.of(ORG)["workspace"] == "van"
    s.forget()
    spaces["van"] = SimpleNamespace(name="Van", blocking=key_only + file_missing)
    said = s.of(ORG)
    assert said["can"] is False and "map-config" in said["why"]                # the reason is the file, not the key
