"""Dollar accounts: rows, readings, and that one company's trouble is its own."""
import io
import json
import types
import urllib.error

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

    def tick(now=NOW, opened=lambda name: "secret-" + name):
        writes = []

        def upsert(set_id, revision, key, payload, *, org, state):
            accounts.DashboardBillingReadingV1.validate(payload)
            assert "secret" not in json.dumps(payload) and (org, state) == ("personal", "raw")
            rows[set_id][key] = payload
            writes.append(key)
        accounts.tick(updated_at=AT, upsert_by_key=upsert, now=now, opened=opened)
        return writes
    return types.SimpleNamespace(acme=of["acme"], bolt=of["bolt"], accounts=rows[accounts.ACCOUNT_SET_ID], readings=rows[accounts.READING_SET_ID], tick=tick)


def test_without_an_account_nobody_is_asked(two):
    assert two.tick() == [] and two.acme.asked == two.bolt.asked == [] and accounts.shown([{}]) == []


def test_a_second_key_of_a_company_needs_no_code(two):
    two.accounts.update(work={"provider": "acme", "credential": "k1", "label": "Work"}, studio={"provider": "acme", "credential": "k2", "label": "Studio"})
    assert two.tick() == ["studio", "work"] and two.acme.asked == ["secret-k2", "secret-k1"]
    assert [(a["id"], a["name"], a["label"], a["month"]["usd"], a["balance"]) for a in accounts.shown([{}])] == [("studio", "Acme", "Studio", 12.4, None), ("work", "Acme", "Work", 12.4, None)]
    assert accounts.read_at() == {} and accounts.shown([{"acme": {"cost_usd": 0, "cost_unknown": 0}}])[0]["unexplained"] is None        # whose calls they were is not known


def test_one_that_fails_keeps_its_figures_and_leaves_the_others_alone(two):
    two.accounts.update(a={"provider": "acme", "credential": "k"}, b={"provider": "bolt", "credential": "k"})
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
    two.accounts["a"] = {"provider": "acme", "credential": "k"}
    two.acme.says = billing.Failed("down")
    two.tick()
    [a] = accounts.shown()
    assert a["as_of"] is None and a["trouble"]["why"] == "failed" and all(a[f] is None for f in billing.FIGURES) and "can't be read since" in accounts.words(a)


def test_a_company_is_asked_every_quarter_hour_and_written_when_something_changed(two):
    two.accounts["a"] = {"provider": "acme", "credential": "k"}
    assert [two.tick(NOW + s) for s in (0, 600, 900, 1800, 3600)] == [["a"], [], [], [], ["a"]] and len(two.acme.asked) == 4
    assert two.tick(NOW + 9999, opened=lambda name: None) == [] and len(two.acme.asked) == 4         # a locked vault is no trouble of the company's


def test_what_no_recorded_call_accounts_for(two):
    two.accounts["a"] = {"provider": "acme", "credential": "k"}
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


def test_rows_go_through_the_store(graph_db_env, monkeypatch):  # noqa: F811
    monkeypatch.setattr(openrouter, "implied", lambda: "org:or.key")
    assert accounts.accounts() == {"openrouter": {"provider": "openrouter", "credential": "org:or.key"}}        # in use already, without a row
    ops.upsert_by_key(accounts.ACCOUNT_SET_ID, 1, "mine", {"provider": "openrouter", "credential": "or.other", "label": "Mine"}, org="personal", state="raw")
    assert list(accounts.accounts()) == ["mine"]
    monkeypatch.setattr(openrouter, "read", lambda key, **k: {"today": USD(1), "limit": None, "every": "monthly"})
    monkeypatch.setattr(openrouter, "after", lambda *a, **k: None)
    accounts.tick(updated_at=AT, upsert_by_key=ops.upsert_by_key, now=NOW, opened=lambda name: "s")
    assert accounts.readings() == {"mine": {"as_of": NOW, "today": USD(1), "every": "monthly"}}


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


@pytest.mark.parametrize("code, error", [(401, billing.Refused), (403, billing.Refused), (500, billing.Failed)])
def test_an_http_error_names_the_status_and_never_the_key(code, error):
    def refuse(request, timeout):
        raise urllib.error.HTTPError(request.full_url, code, "no", {}, io.BytesIO(b"sk-secret"))
    with pytest.raises(billing.Failed) as e:
        openrouter._get("/key", "sk-secret", opener=refuse)
    assert type(e.value) is error and str(e.value) == f"/key answered HTTP {code}"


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
