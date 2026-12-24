"""Beginning an unfinished set-up again and finishing it exclude each other:
one of the two happens, whole, and the other is told so."""
from __future__ import annotations

import sqlite3

import pytest

from tools.dashboard import first_setup, identity_routes, own_name, start_again, unfinished_setup
from tools.dashboard.tests.test_first_setup import fresh  # noqa: F401 - fixture
from tools.dashboard.tests.test_setup_new_order import (  # noqa: F401 - fixture
    PASSWORD,
    Browser,
    _again,
    _begun,
    _key,
    _wait_for_the_end,
    dashboard,
)


def _rows(store: str) -> list:
    from tools.graph.db import _org_db_path
    with sqlite3.connect(_org_db_path(store)) as conn:
        return sorted(conn.execute("SELECT set_id, key, payload FROM settings").fetchall())


def _second_browser(first) -> Browser:
    """The same person at the final address: the hold and the sign-in came along."""
    other = Browser(first.base)
    other.local, other.cookies = dict(first.local), dict(first.cookies)
    return other


def test_no_password_is_saved_once_the_name_is_being_given_back(dashboard, monkeypatch):  # noqa: F811
    _begun(dashboard)
    other, said = _second_browser(dashboard), []

    def give_back(**_kw):
        said.append(other.open(("savePassword", PASSWORD))[0])
        return "free"
    monkeypatch.setattr(own_name, "give_back", give_back)
    answer = _again(dashboard)
    _wait_for_the_end(dashboard)
    assert said and said[0] != {"ok": True}
    assert answer.status_code == 200 and identity_routes._personal_member() is None


@pytest.mark.parametrize("before", start_again.STORES)
def test_no_password_is_saved_while_the_stores_are_put_back(dashboard, monkeypatch, before):  # noqa: F811
    _begun(dashboard)
    other, said, real = _second_browser(dashboard), [], start_again._put_back

    def put_back(store):
        if store == before and not said:
            said.append(other.open(("savePassword", PASSWORD))[0])
        real(store)
    monkeypatch.setattr(own_name, "give_back", lambda **_kw: "none")
    monkeypatch.setattr(start_again, "_put_back", put_back)
    answer = _again(dashboard)
    _wait_for_the_end(dashboard)
    assert said and said[0] != {"ok": True}
    assert answer.status_code == 200 and identity_routes._personal_member() is None


def test_a_password_that_is_stored_ends_beginning_again(dashboard, monkeypatch):  # noqa: F811
    """Asked between the store of the password and its answer: nothing changes."""
    _begun(dashboard)
    machine, answers, given, real = _rows("machine"), [], [], identity_routes._onto_the_disk

    def onto_the_disk():
        answers.append(_again(dashboard).status_code)
        real()
    monkeypatch.setattr(identity_routes, "_onto_the_disk", onto_the_disk)
    monkeypatch.setattr(own_name, "give_back", lambda **kw: "none" if kw.get("only_ask") else given.append(True) or "free")
    assert _second_browser(dashboard).open(("savePassword", PASSWORD))[0] == {"ok": True}
    assert answers == [409] and given == []
    assert not unfinished_setup.held(_key()) and _rows("machine") == machine


def test_nothing_stays_in_any_table(dashboard, monkeypatch):  # noqa: F811
    from tools.graph.db import _org_db_path

    _begun(dashboard)
    real, late = start_again._shut_the_stores, []

    def shut():
        if not late:
            late.append(True)
            with sqlite3.connect(_org_db_path("personal")) as conn:
                conn.execute("INSERT INTO root_anchors VALUES ('late', 'late')")
        real()
    monkeypatch.setattr(start_again, "_shut_the_stores", shut)
    start_again.start_again()
    _wait_for_the_end(dashboard)
    with sqlite3.connect(_org_db_path("personal")) as conn:
        assert late and conn.execute("SELECT * FROM root_anchors").fetchall() == []


def test_the_connections_are_stopped_once_more_at_the_end(dashboard, monkeypatch):  # noqa: F811
    from tools.dashboard import link_serving_supervisor

    done, real = [], start_again._put_back

    class Supervisor:
        def stop_all(self):
            done.append("stopped")
    _begun(dashboard)
    monkeypatch.setattr(own_name, "give_back", lambda **_kw: "none")
    monkeypatch.setattr(link_serving_supervisor, "get_supervisor", lambda *_a, **_kw: Supervisor())
    monkeypatch.setattr(start_again, "_put_back", lambda store: (done.append(store), real(store)))
    start_again.start_again()
    _wait_for_the_end(dashboard)
    assert done[0] == done[-1] == "stopped" and "personal" in done


def test_what_was_here_before_the_key_does_not_keep_it_from_beginning_again(dashboard, monkeypatch):  # noqa: F811
    from tools.dashboard.dao import auth_db

    auth_db.insert_token("0" * 64, "a-session", None)
    assert auth_db.any_session_started()
    monkeypatch.setattr(first_setup, "local_door_open", lambda: True)
    _begun(dashboard)
    answer = _again(dashboard)
    _wait_for_the_end(dashboard)
    assert answer.status_code == 200 and identity_routes._personal_member() is None
