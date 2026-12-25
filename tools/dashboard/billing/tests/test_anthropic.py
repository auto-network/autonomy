"""Anthropic's cost report, against a server that answers as the real one is documented to."""
import http.server
import json
import threading
import urllib.parse
from datetime import datetime, timezone

import pytest

from tools.dashboard import billing
from tools.dashboard.billing import anthropic
from tools.dashboard.tests.test_harness_usage_settings import graph_db_env  # noqa: F401

ADMIN = "sk-ant-admin-invented"


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc)


@pytest.fixture
def company(monkeypatch):
    """``days``: {day: cents}; ``complete``: up to when; ``answer``: something else instead."""
    class Handler(http.server.BaseHTTPRequestHandler):
        days, complete, answer, asked = {}, None, None, []

        def log_message(self, *a):
            pass

        def do_GET(self):
            url = urllib.parse.urlparse(self.path)
            q = dict(urllib.parse.parse_qsl(url.query))
            self.asked.append(q)
            code, body = Handler.answer or self.report(url.path, q)
            self.send_response(code)
            self.end_headers()
            self.wfile.write(body if isinstance(body, bytes) else json.dumps(body).encode())

        def report(self, path, q):
            if self.headers.get("x-api-key") != ADMIN:
                return 401, {"type": "error", "error": {"type": "authentication_error", "message": "invalid x-api-key"}}
            if path != "/v1/organizations/analytics/cost" or "analytics-usage-cost-2026-08-24" not in self.headers.get("anthropic-beta", "") or not self.headers.get("anthropic-version"):
                return 404, {"type": "error", "error": {"type": "not_found_error", "message": "Not found"}}
            since, until = (datetime.fromisoformat(q[k].replace("Z", "+00:00")).replace(hour=0, minute=0, second=0) for k in ("starting_at", "ending_at"))      # both ends round down
            if (until - since).days > 31:
                return 400, {"type": "error", "error": {"type": "invalid_request_error", "message": "at most 31 days"}}
            rows = [{"starting_at": f"{d}T00:00:00Z", "ending_at": f"{d}T23:59:59Z", "group": {}, "cost": {"currency": "USD", "amount": f"{c:.6f}", "list_amount": "9999.000000", "requests": 3}}
                    for d, c in sorted(Handler.days.items(), reverse=True) if since <= at(d) < until]
            return 200, {"data": rows if Handler.complete else [], "has_more": False, "next_page": None, "data_refreshed_at": Handler.complete}
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setattr(anthropic, "BASE", f"http://127.0.0.1:{server.server_address[1]}")
    yield Handler
    server.shutdown()


def read(now, key=ADMIN, **account):
    return anthropic.read(key, account=account, now=at(now).timestamp())


def test_cost_alone_in_dollars_up_to_when_the_report_is_complete(company):
    company.days, company.complete = {"2026-11-30": 99999, "2026-12-01": 1000, "2026-12-24": 155.5, "2026-12-25": 85}, "2026-12-25T13:10:00Z"
    got = read("2026-12-25T18:00:00")
    assert got == {"as_of": int(at("2026-12-25T13:10:00").timestamp()), "today": billing.figure(0.85), "month": billing.figure(12.405)}
    assert company.asked[-1]["starting_at"] == "2026-12-01T00:00:00Z" and company.asked[-1]["ending_at"] == "2026-12-26T00:00:00Z"        # so that today is in it


def test_what_is_left_of_a_monthly_credit_is_an_estimate(company):
    company.days, company.complete = {"2026-11-19": 5000, "2026-11-20": 2000, "2026-12-02": 1720, "2026-12-20": 300}, "2026-12-25T13:10:00Z"
    got = read("2026-12-10T18:00:00", credit_usd=100.0, credit_day=20)
    assert got["balance"] == {"usd": 62.8, "from": "estimated"} and got["resets_at"] == "2026-12-20T00:00:00Z" and got["month"]["usd"] == 17.2 and got["every"] == "monthly"
    got = read("2026-12-25T18:00:00", credit_usd=100.0, credit_day=20)
    assert got["balance"]["usd"] == 97 and got["resets_at"] == "2027-01-20T00:00:00Z" and got["month"]["usd"] == 20.2                      # given anew
    assert read("2026-12-25T18:00:00", credit_usd=2.0, credit_day=20)["balance"]["usd"] == 0


@pytest.mark.parametrize("now, day", [("2026-12-31T23:59:00", 1), ("2026-12-27T12:00:00", 28), ("2026-03-27T12:00:00", 28), ("2026-01-31T12:00:00", 28), ("2028-02-28T12:00:00", 28)])
def test_no_question_is_longer_than_the_31_days_it_may_be(company, now, day):
    company.complete = now + "Z"
    assert read(now, credit_usd=100.0, credit_day=day)["balance"]["usd"] == 100


def test_what_has_not_arrived_is_not_nothing(company):
    company.days, company.complete = {"2026-12-31": 700}, "2026-12-31T22:00:00Z"
    got = read("2027-01-01T02:00:00")
    assert got["today"] is None and got["month"] is None and got["as_of"] == at("2026-12-31T22:00:00").timestamp()
    company.complete = "2027-01-01T01:00:00Z"
    assert read("2027-01-01T02:00:00")["today"]["usd"] == 0                      # complete, and nothing was spent
    company.complete = None
    assert read("2027-01-01T02:00:00", credit_usd=100.0, credit_day=1) == {}


@pytest.mark.parametrize("answer, error", [
    (None, billing.Refused), ((403, {"error": {"message": "read:analytics"}}), billing.Refused), ((404, {}), billing.Failed), ((529, {}), billing.Failed), ((200, b"<html>"), billing.Failed),
    ((200, {"data": None}), billing.Failed), ((200, {"data": [], "has_more": True}), billing.Failed), ((200, {"data": [{"starting_at": "2026-12-01T00:00:00Z"}], "data_refreshed_at": "2026-12-25T00:00:00Z"}), billing.Failed)])
def test_what_goes_wrong_is_told_apart_and_never_with_the_key(company, answer, error):
    """An ordinary key is refused as a wrong one is."""
    company.answer = answer
    with pytest.raises(billing.Failed) as e:
        read("2026-12-25T18:00:00", key="sk-ant-api-ordinary")
    assert type(e.value) is error and "sk-ant" not in str(e.value) and e.value.__cause__ is None


def test_nobody_there(monkeypatch):
    monkeypatch.setattr(anthropic, "BASE", "http://127.0.0.1:9")
    with pytest.raises(billing.Failed, match="URLError"):
        read("2026-12-25T18:00:00")


def test_an_account_from_its_row_to_the_page(company, graph_db_env, monkeypatch):  # noqa: F811
    from tools.dashboard.billing import accounts, openrouter
    from tools.graph import ops
    monkeypatch.setattr(openrouter, "implied", lambda: None)
    company.days, company.complete = {"2026-12-24": 3720}, "2026-12-25T13:10:00Z"
    ops.upsert_by_key(accounts.ACCOUNT_SET_ID, 1, "work", {"provider": "anthropic", "credential": "billing.anthropic.work", "label": "Work", "credit_usd": 100.0, "credit_day": 1}, org="personal", state="raw")
    accounts.tick(updated_at="", upsert_by_key=ops.upsert_by_key, now=at("2026-12-25T18:00:00").timestamp(), opened=lambda name, own: ADMIN)
    [a] = accounts.shown()
    assert (a["name"], a["label"], a["balance"], a["month"]["usd"], a["today"]["usd"], a["limit"], a["credit"]) == ("Anthropic", "Work", {"usd": 62.8, "from": "estimated"}, 37.2, 0, None, 100)
    assert accounts.words(a).startswith("Anthropic Work: $0.00 today, $37.20 this month, no limit, balance about $62.80 (read 12-25 13:10Z)")
