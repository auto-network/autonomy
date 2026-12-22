"""How the page looks: the operator's, on every device; a session of theirs may
change it when asked, within the same ranges, and one step takes it back."""
import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth
from tools.dashboard.plugins.summary import asks, look, runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.tests.test_jobs import org  # noqa: F401  (a store of Settings)


@pytest.fixture
def book(monkeypatch):
    t = {"n": 0}

    def later():
        t["n"] += 60
        return f"2026-12-22T{t['n'] // 3600:02d}:{t['n'] // 60 % 60:02d}:{t['n'] % 60:02d}Z"
    monkeypatch.setattr(asks, "now_iso", later)
    b = look.Look(look.MemoryLook())
    monkeypatch.setattr(runtime, "_LOOK", b)
    return b


def pick(out):
    return {k: v for k, v in out.items() if k not in ("by", "at", "undo")}


def test_only_what_is_named_changes_and_each_change_can_be_taken_back(book):
    assert book.for_page() == {"by": "", "at": None, "undo": False}
    book.change({"voice": "clear"})
    book.change({"light": 0.8, "warmth": 0.25}, by="s1@SJC")
    out = book.for_page()
    assert pick(out) == {"voice": "clear", "light": 0.8, "warmth": 0.25} and out["by"] == "s1@SJC" and out["undo"]
    assert pick(book.undo()) == {"voice": "clear"} and pick(book.undo()) == {}
    assert book.undo()["undo"] is False
    book.change({"light": 0.5})
    assert pick(book.change({"light": None})) == {}                  # back to the page's own


def test_dragging_a_slider_is_one_change(book, monkeypatch):
    book.change({"voice": "lively"})
    monkeypatch.setattr(asks, "now_iso", lambda: "2026-12-22T12:00:00Z")
    for v in (0.1, 0.4, 0.9):
        book.change({"light": v})
    assert pick(book.undo()) == {"voice": "lively"}
    book.change({"light": 0.1})
    book.change({"light": 0.9}, by="s1@SJC")                         # another hand is another change
    assert pick(book.undo())["light"] == 0.1


@pytest.mark.parametrize("raw,why", [
    ({"light": 1.2}, "from 0 to 1"), ({"light": -0.1}, "from 0 to 1"), ({"light": True}, "from 0 to 1"),
    ({"light": "0.5"}, "from 0 to 1"), ({"light": float("nan")}, "from 0 to 1"), ({"voice": "loud"}, "warm, clear, lively"),
    ({"css": "x"}, "There is no css"), ({}, "Say what to change"), (None, "Say what to change")])
def test_anything_else_is_refused_in_plain_words(book, raw, why):
    with pytest.raises(look.BadLook, match=why):
        book.change(raw)
    assert book.store.row == {}


def test_the_history_is_bounded(book):
    for i in range(look.KEPT + 5):
        book.change({"light": i / 100})
    assert len(book.store.row["before"]) == look.KEPT


def test_who_may_change_it(book, monkeypatch):
    from tools.dashboard.dao import dashboard_db
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "machine_label", lambda: "SJC")
    who = {"s": "mine", "org": "anchore"}
    monkeypatch.setattr(api, "_caller_session", lambda request: (who["s"], who["org"]))
    rows = {"mine": {"owner_persona": None}, "theirs": {"owner_persona": "p" * 64}}
    monkeypatch.setattr(dashboard_db, "get_session", lambda name: rows.get(name))
    c = TestClient(Starlette(routes=api.routes))
    r = c.post("/api/summary/look/session", json={"light": 0.3})
    assert r.status_code == 200 and r.json()["look"]["by"] == "mine@SJC"     # any of the operator's organizations
    assert c.get("/api/summary/look/session").json()["look"]["light"] == 0.3
    assert c.post("/api/summary/look/session", json={"light": 3}).status_code == 400
    for s in ("theirs", "unknown"):
        who["s"] = s
        assert c.post("/api/summary/look/session", json={"light": 0.9}).status_code == 403
        assert c.get("/api/summary/look/session").status_code == 403
    operator = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="sid")
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: operator)
    assert c.post("/api/summary/look", json={"voice": "warm"}).json()["look"]["by"] == ""
    assert c.post("/api/summary/look", json={"undo": True}).json()["look"].get("voice") is None


def test_it_lives_in_the_operators_own_settings(org):  # noqa: F811
    from tools.dashboard.plugins.summary.entrypoints.schemas import LOOK_SET_ID
    from tools.graph.schemas.registry import declared_home, declared_writer
    assert declared_home(LOOK_SET_ID) == "personal" and declared_writer(LOOK_SET_ID) == "dashboard"
    b = look.Look(look.SettingsLook())
    b.change({"voice": "clear", "light": 0.8})
    b.change({"weight": 1}, by="s1@SJC")
    assert pick(look.Look(look.SettingsLook()).for_page()) == {"voice": "clear", "light": 0.8, "weight": 1.0}
    assert pick(b.undo()) == {"voice": "clear", "light": 0.8}


def test_the_command(monkeypatch, capsys):
    import argparse

    from tools.dashboard.plugins.summary.entrypoints import cli
    sent = []
    monkeypatch.setattr(cli, "_api", lambda: lambda m, p, b=None: sent.append((m, b)) or {"look": {"voice": "warm", "light": 0.8, "undo": True}})
    p = argparse.ArgumentParser()
    cli.register(p.add_subparsers())
    for argv in (["look", "--light", "0.8", "--voice", "warm"], ["look"], ["look", "--undo"]):
        a = p.parse_args(argv)
        a.func(a)
    assert sent == [("POST", {"voice": "warm", "light": 0.8}), ("GET", None), ("POST", {"undo": True})]
    assert "voice warm, light 0.8" in capsys.readouterr().out
