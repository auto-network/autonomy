"""Dollar accounts: rows, readings, and that one company's trouble is its own."""
import http.server
import json
import threading
import types

import pytest

from tools.dashboard import billing
from tools.dashboard.billing import accounts, openrouter
from tools.dashboard.tests.test_harness_usage_settings import graph_db_env  # noqa: F401
from tools.graph import ops
from tools.graph.schemas.registry import SchemaValidationError

NOW, AT, USD = 1_798_200_000, "2026-12-25T12:00:00Z", billing.figure


class Company(types.SimpleNamespace):
    """One that says what it is told to, and remembers who asked."""

    def __init__(self, name, says):
        super().__init__(asked=[], says=says, describe=lambda: {"name": name, "icon": "<svg/>", "key": "a key"})

    def read(self, key, *, account, now):
        self.asked.append(key)
        if isinstance(self.says, Exception):
            raise self.says
        return dict(self.says)


@pytest.fixture
def two(graph_db_env, monkeypatch):  # noqa: F811
    of = {"acme": Company("Acme", {"today": USD(1), "month": USD(12.4)}), "bolt": Company("Bolt", {"today": USD(0.5), "balance": USD(3)})}
    monkeypatch.setattr(billing, "PROVIDERS", dict.fromkeys(of, ""))
    monkeypatch.setattr(billing, "provider", of.__getitem__)
    monkeypatch.setattr(accounts, "_rows", lambda set_id: rows[set_id])
    rows = {accounts.ACCOUNT_SET_ID: {}, accounts.READING_SET_ID: {}}

    def tick(now=NOW, opened=lambda name, own: "secret-" + name):
        writes = []

        def upsert(set_id, revision, key, payload, *, org, state):
            accounts.DashboardBillingReadingV1.validate(payload)
            assert "secret" not in json.dumps(payload) and (org, state) == ("personal", "raw")
            rows[set_id][key] = payload
            writes.append(key)
        accounts.tick(updated_at=AT, upsert_by_key=upsert, now=now, opened=opened)
        return writes
    def add(*names, company="acme", **more):
        for name in names:
            rows[accounts.ACCOUNT_SET_ID][name] = {"provider": company, "credential": billing.credential_name(company, name), **more}
    return types.SimpleNamespace(add=add, acme=of["acme"], bolt=of["bolt"], accounts=rows[accounts.ACCOUNT_SET_ID], readings=rows[accounts.READING_SET_ID], tick=tick)


def test_without_an_account_nobody_is_asked(two):
    assert two.tick() == [] and two.acme.asked == two.bolt.asked == [] and accounts.shown([{}]) == []


def test_a_second_key_of_a_company_needs_no_code(two):
    two.add("work", label="Work"), two.add("studio", label="Studio")
    assert two.tick() == ["studio", "work"] and two.acme.asked == ["secret-billing.acme.studio", "secret-billing.acme.work"]
    assert [(a["id"], a["name"], a["label"], a["month"]["usd"], a["balance"]) for a in accounts.shown([{}])] == [("studio", "Acme", "Studio", 12.4, None), ("work", "Acme", "Work", 12.4, None)]
    assert accounts.read_at() == {} and accounts.shown([{"acme": {"cost_usd": 0, "cost_unknown": 0}}])[0]["unexplained"] is None        # whose calls they were is not known


def test_one_that_fails_keeps_its_figures_and_leaves_the_others_alone(two):
    two.add("a"), two.add("b", company="bolt")
    two.tick()
    two.acme.says = billing.Refused("/cost answered HTTP 401")
    assert two.tick(NOW + 1000) == ["a"]
    two.tick(NOW + 2000)
    a, b = accounts.shown()
    assert a["today"]["usd"] == 1 and a["as_of"] == NOW and a["trouble"] == {"since": NOW + 1000, "why": "refused"} and b["trouble"] is None
    two.acme.says = RuntimeError("a fault of ours")
    two.bolt.says = {"today": USD(0.7)}
    two.tick(NOW + 3000)
    assert accounts.shown()[1]["today"]["usd"] == 0.7                                   # it was asked although the first one broke
    two.acme.says = {"today": USD(2)}
    two.tick(NOW + 4000)
    a = accounts.shown()[0]
    assert a["trouble"] is None and a["today"]["usd"] == 2 and a["month"] is None        # not told any more is not the old figure


def test_the_first_read_that_fails_says_so_without_a_figure(two):
    two.add("a")
    two.acme.says = billing.Failed("down")
    two.tick()
    [a] = accounts.shown()
    assert a["as_of"] is None and a["trouble"]["why"] == "failed" and all(a[f] is None for f in billing.FIGURES) and "can't be read since" in accounts.words(a)


def test_a_company_is_asked_every_quarter_hour_and_written_when_something_changed(two):
    two.add("a")
    assert [two.tick(NOW + s) for s in (0, 600, 900, 1800, 3600)] == [["a"], [], [], [], ["a"]] and len(two.acme.asked) == 4


def test_a_locked_vault_is_no_trouble_and_a_missing_key_is(two):
    from tools.dashboard import own_key

    def locked(name, own):
        raise own_key.Locked("the vault is locked")
    two.add("a")
    two.tick()
    assert two.tick(NOW + 9999, opened=locked) == [] and accounts.shown()[0]["trouble"] is None
    two.tick(NOW + 9999, opened=lambda name, own: None)
    assert accounts.shown()[0]["trouble"] == {"since": NOW + 9999, "why": "no-key"} and accounts.shown()[0]["today"]["usd"] == 1 and len(two.acme.asked) == 1


@pytest.mark.parametrize("name", ["github.token", "billing.bolt.a", "billing.acme.other", "org:billing.acme.a", ""])
def test_a_row_that_names_another_key_opens_nothing_and_asks_nobody(two, name):
    """However it came here: another company's key goes to none but that one."""
    two.accounts["a"] = {"provider": "acme", "credential": name}
    opened = []
    two.tick(opened=lambda key, own: opened.append(key) or "secret")
    assert opened == [] and two.acme.asked == [] and accounts.shown()[0]["trouble"]["why"] == "no-key"


def test_a_second_key_leaves_the_one_in_use_as_it_is(two):
    """It stays on the page, and what hangs on it is changed by its own readings alone."""
    followed = []
    two.acme.implied, two.acme.after = lambda: "org:acme.key", lambda reading, **k: followed.append(reading["today"]["usd"])
    two.add("studio")
    assert two.tick() == ["acme", "studio"] and [a["id"] for a in accounts.shown()] == ["acme", "studio"] and followed == [1]
    two.accounts["acme"] = two.accounts.pop("studio")
    two.accounts["mine"] = {"provider": "acme", "credential": "org:acme.key"}
    assert sorted(accounts.accounts()) == ["acme", "mine"]                                # a row about that very key takes its place
    del two.accounts["mine"]
    assert sorted(accounts.accounts()) == ["acme", "acme-in-use"]


def test_a_preset_name_without_a_key_is_no_account(two):
    """As on every new computer."""
    two.acme.implied = lambda: "org:acme.key"
    assert two.tick(opened=lambda name, own: None) == [] and accounts.shown() == []
    two.tick()
    two.tick(NOW + 5000, opened=lambda name, own: None)
    assert accounts.shown()[0]["trouble"]["why"] == "no-key"                              # it was there, and is gone


def test_a_first_reading_that_fails_keeps_the_figures_from_before(two):
    two.acme.implied, two.acme.before = lambda: "org:acme.key", lambda: {"as_of": NOW - 60, "today": USD(0.25)}
    two.acme.says = billing.Failed("down")
    two.tick()
    [a] = accounts.shown()
    assert a["today"]["usd"] == 0.25 and a["as_of"] == NOW - 60 and a["trouble"]["why"] == "failed"


def test_what_no_recorded_call_accounts_for(two):
    two.add("a")
    two.tick()
    assert accounts.read_at() == {"acme": NOW}
    said = lambda *costs: accounts.shown([None if c is None else {"acme": {"cost_usd": c, "cost_unknown": 0}} for c in costs])[0]["unexplained"]     # noqa: E731
    assert (said(0.2, 0.3), said(5), said(0.2, None)) == (0.5, 0.0, None) and accounts.shown()[0]["unexplained"] is None


@pytest.mark.parametrize("row", [{"provider": "nobody", "credential": "k"}, {"provider": "openrouter"}, {"provider": "openrouter", "credential": "k", "credit_usd": 100},
                                 {"provider": "openrouter", "credential": "k", "credit_usd": 0, "credit_day": 1}, {"provider": "openrouter", "credential": "k", "credit_usd": 5, "credit_day": 31}])
def test_a_row_that_makes_no_account_is_refused(row):
    from tools.graph.schemas.registry import validate_payload
    with pytest.raises(SchemaValidationError):
        validate_payload(accounts.ACCOUNT_SET_ID, 1, row)


def test_rows_go_through_the_store_and_only_the_dashboard_writes_them(graph_db_env, monkeypatch):  # noqa: F811
    from tools.graph import settings_ops
    monkeypatch.setattr(openrouter, "implied", lambda: "org:or.key")
    assert accounts.accounts() == {"openrouter": {"provider": "openrouter", "credential": "org:or.key"}}        # in use already, without a row
    row = {"provider": "openrouter", "credential": "billing.openrouter.mine", "label": "Mine"}
    with settings_ops.generic_write(), pytest.raises(Exception, match="(?i)dashboard"):                         # as graph set does in a terminal
        ops.upsert_by_key(accounts.ACCOUNT_SET_ID, 1, "mine", row, org="personal", state="raw")
    ops.upsert_by_key(accounts.ACCOUNT_SET_ID, 1, "mine", row, org="personal", state="raw")
    assert sorted(accounts.accounts()) == ["mine", "openrouter"]
    monkeypatch.setattr(openrouter, "read", lambda key, **k: {"today": USD(1), "limit": None, "every": "monthly"})
    monkeypatch.setattr(openrouter, "after", lambda *a, **k: None)
    accounts.tick(updated_at=AT, upsert_by_key=ops.upsert_by_key, now=NOW, opened=lambda name, own: "s")
    assert accounts.readings() == {name: {"as_of": NOW, "read_at": NOW, "today": USD(1), "every": "monthly"} for name in ("mine", "openrouter")}


def test_a_company_that_is_hours_behind_is_not_asked_all_the_time(two):
    two.add("a")
    two.acme.says = {"as_of": NOW - 5 * 3600, "month": USD(3)}
    two.tick(), two.tick(NOW + 600)
    assert len(two.acme.asked) == 1 and accounts.shown()[0]["as_of"] == NOW - 5 * 3600 and accounts.read_at() == {"acme": NOW - 5 * 3600}


def test_only_an_accounts_own_key_may_be_one_that_no_session_gets(monkeypatch):
    from agents import session_launcher
    from tools.dashboard import own_key
    from tools.graph import settings_ops
    monkeypatch.setattr(own_key, "read", {"billing.acme.work": "sk-admin", "site.password": "hunter2"}.get)
    monkeypatch.setattr(session_launcher, "_resolve_credential", {"org:acme.key": "sk-used"}.get)          # which gives none that is for the dashboard alone
    monkeypatch.setattr(settings_ops, "_vault_key_holder", object())
    assert accounts._open("billing.acme.work", own=True) == "sk-admin" and accounts._open("org:acme.key", own=False) == "sk-used"
    assert accounts._open("site.password", own=False) is None
    monkeypatch.setattr(settings_ops, "_vault_key_holder", None)
    with pytest.raises(own_key.Locked):
        accounts._open("org:acme.key", own=False)


def test_a_setting_that_names_another_key_as_the_one_in_use_opens_it_no_further_than_a_session_could(two):
    two.acme.implied, asked = lambda: "site.password", []
    two.tick(opened=lambda name, own: asked.append((name, own)))
    assert asked == [("site.password", False)] and two.acme.asked == []


@pytest.mark.parametrize("name", ["Work", "a:b", "a b", "", "-a", "a" * 41, "../x"])
def test_an_accounts_name_is_plain(two, name):
    from tools.graph.schemas.registry import validate_key
    with pytest.raises(SchemaValidationError):
        validate_key(accounts.ACCOUNT_SET_ID, 1, name)
    validate_key(accounts.ACCOUNT_SET_ID, 1, "work-2")
    two.add(name)                                       # and one that came here all the same
    two.tick()
    assert accounts.accounts() == {} and two.acme.asked == []


def test_openrouter_is_there_before_its_first_reading(graph_db_env, monkeypatch):  # noqa: F811
    """Right after an update, and while the machine that reads is the older one."""
    from tools.dashboard import openrouter_usage as oru
    monkeypatch.setattr(openrouter, "implied", lambda: "k")
    monkeypatch.setattr(oru, "tell_operator", lambda spend: None)
    assert accounts.shown() == [] and accounts.read_at() == {}
    reading = {"today": USD(0.25), "month": USD(2.5), "limit": USD(40), "left_of_limit": USD(37.5), "balance": USD(60), "every": "monthly", "limit_by": "workspace"}
    oru.follow(reading, updated_at=AT, upsert_by_key=ops.upsert_by_key)
    [a] = accounts.shown([{"openrouter": {"cost_usd": 0.07, "cost_unknown": 0}}])
    assert {k: a[k] for k in reading} == reading and a["unexplained"] == 0.18 and accounts.read_at() == {"openrouter": 1_798_200_000.0}


@pytest.fixture
def server():
    """Answers what ``says`` has for the path, and keeps the headers it got."""
    class Handler(http.server.BaseHTTPRequestHandler):
        says, got = {}, []

        def log_message(self, *a):
            pass

        def do_GET(self):
            self.got.append((self.path, self.headers.get("Authorization")))
            code, headers, body = self.says[self.path]
            self.send_response(code)
            for k, v in headers.items():
                self.send_header(k, v)
            self.end_headers()
            self.wfile.write(body)
    s = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=s.serve_forever, daemon=True).start()
    Handler.at = f"http://127.0.0.1:{s.server_address[1]}"
    yield Handler
    s.shutdown()


@pytest.mark.parametrize("answer, error, words", [
    ((401, {}, b"sk-secret"), billing.Refused, "/x answered HTTP 401"), ((403, {}, b""), billing.Refused, "/x answered HTTP 403"), ((500, {}, b""), billing.Failed, "/x answered HTTP 500"),
    ((200, {"Content-Length": "99"}, b"{"), billing.Failed, "/x: IncompleteRead"), ((200, {}, b"<html>"), billing.Failed, "/x: JSONDecodeError")])
def test_what_goes_wrong_is_told_apart_and_never_with_the_key(server, answer, error, words):
    server.says["/x"] = answer
    with pytest.raises(billing.Failed) as e:
        billing.ask(server.at + "/x", {"Authorization": "Bearer sk-secret"}, what="/x")
    assert type(e.value) is error and str(e.value) == words and e.value.__cause__ is None


@pytest.mark.parametrize("code", [301, 302, 307, 308])
def test_no_redirect_takes_the_key_along(server, code):
    server.got.clear()
    server.says.update({"/x": (code, {"Location": server.at + "/elsewhere"}, b""), "/elsewhere": (200, {}, b"{}")})
    with pytest.raises(billing.Failed, match=f"HTTP {code}"):
        billing.ask(server.at + "/x", {"Authorization": "Bearer sk-secret"}, what="/x")
    assert [path for path, _ in server.got] == ["/x"]


def test_every_company_says_who_it_is_and_no_page_or_route_knows_one():
    from pathlib import Path
    for name in billing.PROVIDERS:
        about = billing.provider(name).describe()
        assert about["name"] and about["key"] and about["icon"].startswith("<svg") and "http" not in about["icon"] and "<script" not in about["icon"]
    tokens = Path(billing.__file__).parents[1] / "plugins" / "tokens"
    for file in ("page.html", "page.js", "week.py", "ledger_read.py", "entrypoints/api.py", "entrypoints/cli.py"):
        text = (tokens / file).read_text().lower()
        assert not [n for n in billing.PROVIDERS if n in text], file


def test_the_words_for_a_terminal():
    a = {"name": "OpenRouter", "label": None, "as_of": 1772713800, "today": USD(0.25), "month": USD(2.5), "limit": USD(40), "left_of_limit": USD(37.5), "balance": billing.figure(60, billing.ESTIMATED),
         "every": "monthly", "limit_by": "workspace", "unexplained": 0.18, "trouble": None}
    assert accounts.words(a) == ("OpenRouter: $0.25 today, $2.50 this month, $37.50 left of $40.00 monthly (workspace), balance about $60.00; "
                                 "$0.18 of today is not explained by a recorded call (read 03-05 12:30Z)")
