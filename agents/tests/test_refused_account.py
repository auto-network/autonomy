"""A refused sign-in is a state of the account: written in one place, asked in
one place (auto-gq26e). Against a real open vault."""
from __future__ import annotations

import random

import pytest

from agents import session_launcher as sl
from tools.dashboard import harness_accounts, refused_signin
from tools.dashboard.tests.test_liveness_sweep import db  # noqa: F401 -- fixture
from tools.dashboard.dao import dashboard_db
from tools.graph import harness_credentials as hv
from tools.graph.schemas import harness_account as schema
from tools.graph.tests.test_harness_credentials import warm_vault  # noqa: F401 -- fixture

FAR, PAIR = "9999999999999", {"access": "at-1", "refresh": "rt-1", "expires": "9999999999999"}
ISSUED = hv.parse_iso("2026-12-01T00:00:00Z").timestamp()


@pytest.fixture
def two(warm_vault, monkeypatch):  # noqa: F811
    """Work has both kinds of sign-in, as after an import; Private a setup token."""
    hv.write_account("claude", "w", {"alias": "Work", "setup": "sk-w", "setup_minted_at": "2026-12-01T00:00:00Z", **PAIR})
    hv.write_account("claude", "p", {"alias": "Private", "setup": "sk-p", "setup_minted_at": "2026-12-01T00:00:00Z"})
    monkeypatch.setattr(sl, "_usage_rows", lambda harness: [])


def refuse(account="w", began=ISSUED + 60, harness="claude"):
    hv.note_answer(harness, account, refused=True, began=began)


def state(account="w", harness="claude"):
    a = next(a for a in hv.list_public(harness) if a.id == account)
    return a.refused, a.public["credential_state"]


def picked(**kw):
    return {(c.id if (c := sl.choose("claude", rng=random.Random(i), **kw)[0]) else None) for i in range(12)}


def test_it_is_a_state_every_version_knows(two):
    refuse()
    assert state() == (True, "refresh_failed") and "refresh_failed" in schema.CREDENTIAL_STATES


def test_the_launcher_takes_another_one_while_there_is_one(two):
    assert picked() == {"w", "p"}
    refuse()
    assert picked() == {"p"}                                                # its token's date alone would have let it pass
    assert picked(account_id="w") == {"w"} and picked(alias="Work") == {"w"}    # named: it starts, and the session says why it can't answer
    assert harness_accounts.check_account("claude", "w") is None
    rows = {r["account_id"]: r for r in harness_accounts.account_rows("claude")} if hasattr(harness_accounts, "account_rows") else {}
    assert not rows or rows["w"]["refused"] and rows["w"]["launchable"] and not rows["w"]["recommended"]
    refuse("p")
    assert picked() == {"w", "p"}                                           # none is left: as before


def test_a_renewal_of_the_other_pair_says_nothing_for_the_token(two):
    """The refresh every few hours and the import at the dashboard's start both write that there is no error."""
    refuse()
    hv.write_account("claude", "w", {**PAIR, "access": "at-2", "refresh": "rt-2", "refreshed_at": "2026-12-24T22:00:00Z", "error": None})
    assert state() == (True, "refresh_failed")
    hv.write_account("claude", "w", {**PAIR, "access": "at-3", "error": "invalid_grant"})
    assert state()[0] is True
    hv.write_account("claude", "w", {"alias": "Office"})
    hv.write_account("claude", "w", {"setup": "sk-w", "setup_minted_at": "2026-12-24T00:00:00Z", "error": None})        # the same old token found again
    assert state() == (True, "refresh_failed")


def test_a_new_sign_in_ends_it(two):
    refuse()
    hv.write_account("claude", "w", {"setup": "sk-new", "setup_minted_at": "2026-12-24T22:00:00Z"})
    assert state() == (False, "ok") and picked() == {"w", "p"}


def test_where_sessions_run_on_the_pair_a_new_pair_ends_it(warm_vault):  # noqa: F811
    hv.write_account("claude", "b", {"alias": "B", **PAIR})
    hv.write_account("codex", "c", {"id": "i", **PAIR})
    for harness, account in (("claude", "b"), ("codex", "c")):
        refuse(account, harness=harness)
        assert state(account, harness) == (True, "refresh_failed") and sl.choose(harness)[0].id == account      # the only one
        hv.write_account(harness, account, {**PAIR, "error": None})             # the same one again
        assert state(account, harness)[0] is True
        hv.write_account(harness, account, {**PAIR, "access": "at-9", "error": None})
        assert state(account, harness) == (False, "ok")


def test_beside_a_setup_token_that_has_run_out_the_pair_is_what_counts(warm_vault):  # noqa: F811
    hv.write_account("claude", "r", {"alias": "R", "setup": "sk-r", "setup_minted_at": "2024-01-01T00:00:00Z", **PAIR})
    refuse("r", began=ISSUED)
    assert state("r")[0] is True
    hv.write_account("claude", "r", {**PAIR, "access": "at-9", "error": None})
    assert state("r") == (False, "ok")


def test_a_session_from_before_the_new_sign_in_says_nothing_of_it(two):
    refuse(began=ISSUED - 60)
    assert state() == (False, "ok")
    refuse()
    hv.note_answer("claude", "w", refused=False, began=ISSUED - 60)
    assert state()[0] is True
    hv.note_answer("claude", "w", refused=False, began=ISSUED + 60)
    assert state() == (False, "ok")


def test_one_refusal_is_not_enough_and_an_answer_between_starts_anew(two, db, monkeypatch):  # noqa: F811
    monkeypatch.setattr(refused_signin, "_in_a_row", {})
    monkeypatch.setattr(refused_signin, "_looked", {})
    for name in ("s1", "s2", "old"):
        dashboard_db.insert_session(tmux_name=name, session_type="container", project="acorn")
        dashboard_db.note_session_account(name, "w", since=ISSUED + (60 if name != "old" else -60))
    no, yes = {"type": "assistant_text", "api_error": "authentication_failed"}, {"type": "assistant_text", "content": "Yes."}

    def heard(*said, by="s1"):
        refused_signin.heard({**dashboard_db.get_session(by), "harness": "claude"}, list(said))
        refused_signin._notes.submit(lambda: None).result(10)
        return state()[0]
    assert heard(no) is False and heard({"type": "user"}, {"type": "assistant_text", "api_error": "overloaded_error"}) is False
    assert heard(yes) is False and heard(no) is False
    assert heard(no, by="s2") is True                                       # the second in a row, of another session
    assert heard(no) is True and [a["id"] for a in refused_signin.accounts()] == ["w"]
    assert heard(yes) is False and refused_signin.accounts() == []
    assert heard(no, no, by="old") is False                                 # it hears of the sign-in before
    assert heard(no) is False and heard(no) is True                         # which doesn't count toward the new one, nor hide it
    hv.write_account("claude", "w", {"error": None}, answered=True)         # the version before clears it when it renews the pair
    assert state()[0] is False and heard(yes, by="old") is False
    assert heard(no) is True                                                # still no answer: said again with the next one
    hv.write_account("claude", "w", {"setup": "sk-new", "setup_minted_at": "2026-12-02T00:00:00Z"})
    dashboard_db.note_session_account("s1", "w", since=ISSUED + 2 * 86400)
    assert heard(no) is False and heard(no, by="s2") is False               # a new sign-in begins at nought; s2 has the old one
    assert heard(no) is True
    assert refused_signin.told({**dashboard_db.get_session("s1"), "harness": "claude", "blocked": "signed_out"})["state"] == "refused"
