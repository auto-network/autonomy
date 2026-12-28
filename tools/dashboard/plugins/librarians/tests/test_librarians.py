"""The framework, from a log on disk to a stored result, with a real engine address."""
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from types import SimpleNamespace

import pytest

from tools.dashboard.plugins.librarians import engines, passwords, run, sources
from tools.dashboard.plugins.librarians.entrypoints import schemas
from tools.dashboard.plugins.librarians.librarian import Batch, Block, Found, Librarian, Piece, Question, blocks

UUID = "0a1b2c3d-0000-4000-8000-00000000000a"
SECRET = "Lantern-violet-" + "1987!"
LINE = "password: copper-" + "lantern-42x"


class Rows:
    """The Settings store, held to the schemas."""

    def __init__(self):
        self.all = {}

    def get(self, set_id, key, org):
        row = self.all.get((org, set_id, key))
        return json.loads(json.dumps(row)) if row else None

    def put(self, set_id, key, row, org):
        cls = {schemas.SETUP_SET_ID: schemas.LibrarianSetupV1, schemas.FINDING_SET_ID: schemas.LibrarianFindingV1, schemas.DAY_SET_ID: schemas.LibrarianDayV1}[set_id]
        cls.validate(row)
        self.all[(org, set_id, key)] = json.loads(json.dumps(row))

    def rows(self, set_id, org):
        return self.of(set_id)

    def of(self, set_id):
        return {k[2]: v for k, v in self.all.items() if k[1] == set_id}


class Engine:
    """A server that speaks the OpenAI-compatible call. ``says`` maps words in the text to the reply."""

    def __init__(self):
        self.asked, self.reply, self.status, self.refuses, self.probed, self.blind = [], {"secrets": []}, 200, None, 0, False
        outer = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "0")
                self.end_headers()

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                outer.asked.append(body)
                text = body["messages"][1]["content"]
                if text == passwords.PROBE[0]:           # not among ``asked``: every run begins with it
                    outer.asked.pop()
                    outer.probed += 1
                reply = {"secrets": [{"value": passwords.PROBE[1], "kind": "x"}]} if text == passwords.PROBE[0] and not outer.blind else outer.reply(text) if callable(outer.reply) else outer.reply
                out = json.dumps({"id": f"r{len(outer.asked)}", "model": "stand-in", "choices": [{"message": {"content": reply if isinstance(reply, str) else json.dumps(reply)}}],
                                  "usage": {"prompt_tokens": 100, "completion_tokens": 7}}).encode()
                self.send_response(500 if outer.refuses and outer.refuses in text else outer.status)
                self.send_header("Content-Length", str(len(out)))
                self.end_headers()
                self.wfile.write(out)

            def log_message(self, *a):
                pass
        self.server = HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.row = {"endpoint": f"http://127.0.0.1:{self.server.server_port}/v1", "model": "stand-in", "at_once": 2, "yields_to_dictation": True}


@pytest.fixture
def engine():
    e = Engine()
    yield e
    e.server.shutdown()
    e.server.server_close()


@pytest.fixture
def desk(tmp_path, engine):
    """One session with a real log on this computer, and the runner as the dashboard wires it."""
    from tools.dashboard.dao import dashboard_db
    before = dashboard_db._active_path if dashboard_db._ready else None
    dashboard_db.init_db(tmp_path / "dashboard.db")
    log = tmp_path / "logs" / f"{UUID}.jsonl"
    log.parent.mkdir()
    log.write_text("")
    dashboard_db.insert_session("auto-1-here", "container", "/w", jsonl_path=str(log), session_uuid=UUID)
    d = SimpleNamespace(rows=Rows(), log=log, engine=engine, calls=[], admitted=[], allowed=True, dictating=False, now=1_798_000_000.0)

    def write(*entries):
        with open(log, "a", encoding="utf-8") as fh:
            for n, e in enumerate(entries):
                fh.write(json.dumps({"uuid": f"m{time.monotonic_ns()}{n}", "timestamp": "2027-01-02T03:04:05Z", "sessionId": UUID, **e}) + "\n")
    d.said = lambda text: write({"type": "assistant", "message": {"id": f"a{time.monotonic_ns()}", "role": "assistant", "content": [{"type": "text", "text": text}]}})
    d.asked = lambda text: write({"type": "user", "message": {"role": "user", "content": text}})
    d.runner = run.Runner(d.rows, admit=lambda use, org: d.admitted.append((use, org)) or (d.allowed, "its limit"),
                          record=lambda call, use, org: d.calls.append((call, use, org)), dictating=lambda: d.dictating, key=lambda: b"k" * 32,
                          machine=lambda: "alpha", clock=lambda: d.now)
    d.rows.put(schemas.SETUP_SET_ID, "engine", engine.row, "machine")
    d.rows.put(schemas.SETUP_SET_ID, "secrets", {"on": True}, "machine")
    yield d
    dashboard_db.init_db(before)


def tick(d, librarian=passwords.SECRETS):
    d.now += librarian.every_s
    return d.runner.tick(librarian)


def found(d):
    return d.rows.of(schemas.FINDING_SET_ID)


# ---- from the log to the row

def test_a_password_in_a_new_line_of_a_log_becomes_one_row_without_it(desk):
    desk.said("The old " + LINE)
    assert tick(desk) == "nothing new"                   # it begins where the log ends now
    desk.engine.reply = lambda text: {"secrets": [{"value": SECRET, "kind": "router login"}] if SECRET in text else []}
    desk.asked(f"Try {SECRET} on the router page.\nIt worked yesterday.")
    desk.said("I will.")
    assert tick(desk) == "read"
    [(key, row)] = found(desk).items()
    assert key.startswith("secrets:") and row["state"] == "new" and row["keep"]["kind"] == "router login" and row["keep"]["length"] == len(SECRET)
    assert set(row["keep"]) == {"kind", "by", "length"}
    [place] = row["places"]
    assert place["session"] == "auto-1-here" and place["file"] == str(desk.log) and (place["start"], place["length"]) == (4, len(SECRET))
    line = desk.log.read_bytes()[place["line_at"]:].split(b"\n")[0]
    assert SECRET.encode() in line                      # the place leads back to it
    assert SECRET not in json.dumps(list(desk.rows.all.values()))
    body = desk.engine.asked[0]
    assert body["model"] == "stand-in" and body["response_format"]["json_schema"]["schema"] == passwords.SCHEMA and "I will." in body["messages"][1]["content"]


def test_what_was_read_is_not_read_again_and_the_same_secret_is_one_row(desk):
    tick(desk)
    desk.said(LINE)
    tick(desk)
    asked = len(desk.engine.asked)
    assert tick(desk) == "nothing new" and len(desk.engine.asked) == asked
    desk.said(f"Again, {LINE} please")
    tick(desk)
    [(_key, row)] = found(desk).items()
    assert len(row["places"]) == 2


def test_the_days_figures_and_the_cost(desk):
    tick(desk)
    desk.said(LINE)
    tick(desk)
    desk.said("nothing here")
    tick(desk)
    [(key, day)] = desk.rows.of(schemas.DAY_SET_ID).items()
    assert key.endswith(":alpha:secrets") and (day["runs"], day["found"], day["calls"], day["unread"]) == (2, 1, 4, 0) and day["characters"] > 30
    call, use, _org = desk.calls[0]
    assert use == "librarian.secrets" and call["paid_by"] == "local" and call["cost_usd"] is None and (call["input_tokens"], call["output_tokens"]) == (100, 7)


# ---- when it stops

def test_off_not_due_and_over_its_limit(desk):
    tick(desk)
    desk.said(LINE)
    assert desk.runner.tick(passwords.SECRETS) == "not due"
    desk.allowed = False
    assert tick(desk) == "its limit" and not found(desk)
    desk.allowed = True
    desk.rows.put(schemas.SETUP_SET_ID, "secrets", {"on": False}, "machine")
    assert tick(desk) == "off"
    desk.rows.put(schemas.SETUP_SET_ID, "secrets", {"on": True}, "machine")
    assert tick(desk) == "read" and len(found(desk)) == 1        # it had waited


@pytest.mark.parametrize("trouble", ["away", "dictating", "no engine"])
def test_text_waits_when_nobody_can_read_it(desk, trouble):
    tick(desk)
    desk.said("Try Lantern on the router page")
    port = desk.engine.row["endpoint"]
    if trouble == "away":
        desk.rows.put(schemas.SETUP_SET_ID, "engine", {**desk.engine.row, "endpoint": "http://127.0.0.1:9/v1"}, "machine")
    elif trouble == "no engine":
        desk.rows.put(schemas.SETUP_SET_ID, "engine", {**desk.engine.row, "endpoint": ""}, "machine")
    else:
        desk.dictating = True
    assert tick(desk).startswith("waits: ")
    [(_k, day)] = desk.rows.of(schemas.DAY_SET_ID).items()
    assert day["waited"] == 1
    desk.engine.status, desk.dictating = 200, False
    desk.rows.put(schemas.SETUP_SET_ID, "engine", {**desk.engine.row, "endpoint": port}, "machine")
    before = len(desk.engine.asked)
    assert tick(desk) == "read"
    assert any("Try Lantern" in a["messages"][1]["content"] for a in desk.engine.asked[before:])


def test_an_engine_that_answers_but_finds_nothing_reads_nothing(desk):
    """Seen with a real one: it thought until its reply was full, and every password would have passed unread."""
    tick(desk)
    desk.said("password: copper-" + "lantern-42x")
    desk.engine.blind = True
    for answer in ({"secrets": []}, "", "I think the user wants"):
        desk.engine.reply = answer
        assert tick(desk).startswith("waits: the model didn't pass its test") and not desk.engine.asked and not found(desk)
    desk.engine.blind = False
    desk.engine.reply = {"secrets": []}
    assert tick(desk) == "read" and len(found(desk)) == 1 and len(desk.engine.asked) == 1
    assert tick(desk) == "nothing new" and desk.engine.probed == 4        # without new text nobody is tested


def test_thinking_is_switched_off_in_both_ways(desk):
    tick(desk)
    desk.said("anything")
    tick(desk)
    assert desk.engine.asked[0]["reasoning_effort"] == "none" and desk.engine.asked[0]["chat_template_kwargs"] == {"enable_thinking": False}


def test_a_locked_vault_reads_nothing(desk):
    def locked():
        raise engines.Away("the vault is locked")
    tick(desk)
    desk.said(LINE)
    desk.runner.key = locked
    assert tick(desk) == "waits: the vault is locked" and not desk.engine.asked


def test_one_reply_that_cannot_be_read_does_not_hold_up_the_others(desk):
    tick(desk)
    desk.engine.reply = lambda text: "Certainly!" if "first" in text else {"secrets": [{"value": SECRET, "kind": "x"}]}
    desk.said("first " + "a b c d " * 800)
    desk.said(f"second {SECRET}")
    assert tick(desk) == "read"
    [(_k, day)] = desk.rows.of(schemas.DAY_SET_ID).items()
    assert day["unread"] >= 1 and len(found(desk)) == 1


def test_a_run_that_breaks_off_is_repeated_from_its_last_batch(desk):
    """Results first, then the position: nothing is lost, and nothing doubled."""
    tick(desk)
    desk.said(LINE)
    put, broken = desk.rows.put, [True]

    class Source:
        def read(self, name):
            for batch in sources.SessionLogs().read(name):
                yield Batch(batch.pieces, lambda: 1 / 0, batch.of, batch.at) if broken[0] else batch
    librarian = Librarian("secrets", "x", 3600, Source(), rules=passwords.rules)
    with pytest.raises(ZeroDivisionError):
        tick(desk, librarian)
    broken[0] = False
    assert put and tick(desk, librarian) == "read"
    [(_k, row)] = found(desk).items()
    assert len(row["places"]) == 1


def test_a_result_that_was_stored_and_not_dealt_with_comes_again(desk):
    got, broken = [], [True]

    def deal(rows):
        got.append([r["key"] for r in rows])
        if broken[0]:
            raise OSError("Central is away")
        for r in rows:
            row = desk.rows.get(schemas.FINDING_SET_ID, r["key"], "machine")
            desk.rows.put(schemas.FINDING_SET_ID, r["key"], {**row, "state": "asked"}, "machine")
    librarian = Librarian("secrets", "x", 3600, sources.SessionLogs(), rules=passwords.rules, found=deal)
    tick(desk, librarian)
    desk.said(LINE)
    assert tick(desk, librarian) == "read"
    broken[0] = False
    assert tick(desk, librarian) == "nothing new"           # no new text, and still it is given again
    tick(desk, librarian)
    assert len(got) == 2 and got[0] == got[1]


def test_a_text_the_engine_never_answers_holds_up_only_its_own_log_and_not_for_good(desk, tmp_path):
    from tools.dashboard.dao import dashboard_db
    other = tmp_path / "logs2" / (UUID[:-1] + "b.jsonl")
    other.parent.mkdir()
    other.write_text("")
    dashboard_db.insert_session("auto-2-here", "container", "/w", jsonl_path=str(other), session_uuid=other.stem)
    tick(desk)
    desk.said("the bad text. " + LINE)
    line = {"type": "user", "uuid": "u1", "timestamp": "2027-01-02T03:04:05Z", "message": {"role": "user", "content": "the good text"}}
    other.write_text(json.dumps(line) + "\n")
    bad = lambda: sum("bad text" in a["messages"][1]["content"] for a in desk.engine.asked)      # noqa: E731
    desk.engine.refuses = "bad text"
    for n in range(1, run.TRIES + 1):
        assert tick(desk) == "read"
        assert bad() == n and any("good text" in a["messages"][1]["content"] for a in desk.engine.asked)
        assert len(found(desk)) == (n == run.TRIES)          # then at least what the patterns saw
    desk.said("and what comes after it")
    tick(desk)
    assert bad() == run.TRIES and "comes after" in desk.engine.asked[-1]["messages"][1]["content"]
    assert [d["unread"] for d in desk.rows.of(schemas.DAY_SET_ID).values()] == [1]


def test_a_first_start_that_broke_off_begins_again(desk, monkeypatch):
    """It must not read old logs: only the marker, written last, says that it has begun."""
    from tools.dashboard.dao import dashboard_db
    conn = dashboard_db.get_conn()
    conn.execute("INSERT INTO librarian_positions VALUES ('secrets', '/another/log.jsonl', 12)")
    conn.commit()
    desk.said(LINE)
    assert tick(desk) == "nothing new" and not found(desk)
    desk.said("later")
    tick(desk)
    assert not found(desk) and len(desk.engine.asked) == 1


def test_dockers_own_networks_are_asked_for(monkeypatch):
    outs = iter(["n1\nn2\n", "172.17.0.0/16 \n172.18.0.0/16 fd00::/64 \n"])
    monkeypatch.setattr(engines, "_NETWORKS", (float("-inf"), ()))
    monkeypatch.setattr(engines.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=next(outs)))
    assert engines.on_this_computer("http://172.18.0.9/v1") and not engines.on_this_computer("http://172.19.0.9/v1")

    def gone(*a, **kw):
        raise FileNotFoundError("docker")
    monkeypatch.setattr(engines, "_NETWORKS", (float("-inf"), ()))
    monkeypatch.setattr(engines.subprocess, "run", gone)
    assert not engines.on_this_computer("http://172.18.0.9/v1") and engines.on_this_computer("http://127.0.0.1/v1")


# ---- the engine

@pytest.mark.parametrize("address,ok", [("http://127.0.0.1:8080/v1", True), ("http://localhost:1/v1", True), ("http://172.17.0.4:8000/v1", True), ("http://172.20.0.4:8000/v1", False), ("http://8.8.8.8/v1", False),
                                        ("http://192.168.1.20:11434/v1", False), ("https://openrouter.ai/api/v1", False), ("http://no-such-host.invalid/v1", False)])
def test_only_an_engine_on_this_computer_is_asked(address, ok, monkeypatch):
    monkeypatch.setattr(engines, "docker_networks", lambda: (engines.ipaddress.ip_network("172.17.0.0/16"),))
    if "openrouter" in address:                          # without the network
        monkeypatch.setattr(engines.socket, "getaddrinfo", lambda *a: [(0, 0, 0, "", ("104.18.2.115", 0))])
    assert engines.on_this_computer(address) == ok
    if not ok:
        q = Question("p", {}, lambda r, b: [])
        with pytest.raises(engines.Away):
            engines.ask(q, ["text"], engine={"endpoint": address, "model": "m"}, on_call=lambda c: None)


def test_a_question_for_the_plan_goes_there_and_never_from_one_to_the_other():
    from tools.dashboard.plugins.summary import plan_review
    from tools.summaryview.contract import RenderResult

    class Plan:
        def __init__(self, *, model, timeout):
            self.model = model

        def render_all(self, primer, texts):
            res = RenderResult(output='{"ok": true}', renderer="p", model=self.model)
            res.paid_by = "plan"
            return [res for _ in texts]

    class Refuses(Plan):
        def render_all(self, primer, texts):
            raise plan_review.PlanUnavailable("no account")
    calls = []
    q = Question("p", {}, lambda r, b: [], by="plan", model="claude-sonnet-5-6")
    assert engines.ask(q, ["a", "b"], engine=None, on_call=calls.append, plan=Plan) == [{"ok": True}] * 2
    assert {c["paid_by"] for c in calls} == {"plan"}
    with pytest.raises(engines.Away):
        engines.ask(q, ["a"], engine={"endpoint": "http://127.0.0.1:1/v1"}, on_call=calls.append, plan=Refuses)


# ---- the parts

def test_blocks_keep_organizations_and_sessions_apart_and_lose_no_text():
    p = lambda text, of="s1", org="a": Piece(text, {"of": of}, org)      # noqa: E731
    got = blocks([p("one"), p("two"), p("three", "s2"), p("four", "s2", "b"), p("x" * 950 + "END")], 400)
    assert [b.text for b in got[:3]] == ["one\n\ntwo", "three", "four"] and all(len(b.text) <= 400 for b in got)
    joined = got[3].pieces[0].text
    for b in got[4:]:
        joined = joined[:b.pieces[0].place["at_char"]] + b.pieces[0].text
    assert joined == "x" * 950 + "END"


def test_fingerprints_differ_between_computers_and_librarians(desk):
    one = desk.runner.fingerprint("secrets", "x")
    assert desk.runner.fingerprint("other", "x") != one
    desk.runner.key = lambda: b"2" * 32
    assert desk.runner.fingerprint("secrets", "x") != one


def test_a_microphone_is_noticed_while_its_sound_comes(monkeypatch):
    from tools.dashboard import voice_hush
    monkeypatch.setattr(voice_hush, "_SOUND_AT", float("-inf"))
    assert not voice_hush.dictating()
    voice_hush.Hush("").heard(b"\0" * 640)               # also where there is no speech service
    assert voice_hush.dictating() and not voice_hush.dictating(within=0)


def test_every_librarian_has_a_name_a_use_and_a_schema():
    from tools.dashboard.plugins.librarians import service
    names = [one.name for one in service.librarians()]
    assert names == sorted(set(names)) and all(n.replace("-", "").isalpha() and n.islower() for n in names)
