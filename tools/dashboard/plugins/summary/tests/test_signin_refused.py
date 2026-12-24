"""The front page's line about a sign-in that is no longer accepted: once for
each account, over all of the operator's computers."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import api_auth, refused_signin
from tools.dashboard.dao import dashboard_db
from tools.dashboard.plugins.summary import runtime
from tools.dashboard.plugins.summary.entrypoints import api
from tools.dashboard.tests.test_liveness_sweep import db  # noqa: F401
from tools.graph import harness_credentials as hv

B = "b2" * 32


@pytest.fixture
def signed(db, monkeypatch):  # noqa: F811
    """Two accounts of the operator's, signed in at 1,000; sessions that began at 2,000."""
    made, refused = {"a1": 1_000.0, "a2": 1_000.0}, {"a1"}
    monkeypatch.setattr(hv, "list_public", lambda harness, org=None: [hv.Account(harness, k, source=org or hv.PERSONAL, public={
        "alias": n, "credential_state": "refresh_failed" if k in refused else "ok", **({"error": hv.REFUSED} if k in refused else {}), "setup_expires_at": (made[k] + hv.SETUP_TOKEN_TTL.total_seconds()) * 1000}) for k, n in (("a1", "Work"), ("a2", "Private"))])
    monkeypatch.setattr(hv, "organization_slugs", lambda: ["acorn"] if put.shared else [])
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "machine_label", lambda: "Here")
    monkeypatch.setattr(runtime, "_SIGNINS", {})

    def put(name, account="a1", blocked="signed_out", state="ACTIVE", label="", shared=None):
        dashboard_db.insert_session(tmux_name=name, session_type="container", project="acorn")
        dashboard_db.note_session_account(name, account, since=2_000.0)
        dashboard_db.get_conn().execute("UPDATE tmux_sessions SET state=?, blocked=?, label=?, harness='claude', account_selection=? WHERE tmux_name=?",
                                        (state, blocked, label, json.dumps({"source": shared}) if shared else None, name))
        dashboard_db.get_conn().commit()
    put.made, put.refused, put.shared = made, refused, False
    return put


def test_once_for_each_account_with_the_sessions_that_cannot_answer(signed):
    signed("s1", label="Lending desk"), signed("s2"), signed("s3", blocked=""), signed("s4", blocked="full"), signed("s5", state="ENDED")
    (one,) = runtime.refused_signins()
    assert (one["name"], one["account"], one["shared"], one["renewed"], one["href"]) == ("Claude", "", False, False, "/welcome?assistant=1&renew=claude&account=a1")
    assert sorted((s["ref"], s["title"]) for s in one["sessions"]) == [("s1@Here", "Lending desk"), ("s2@Here", "s2")]
    signed("s6", account="a2")
    assert len(runtime.refused_signins()) == 1                              # refused once: not yet the account's
    signed.refused.add("a2")
    assert [(x["account"], len(x["sessions"])) for x in runtime.refused_signins()] == [("Private", 1), ("Work", 2)]        # by name once there are two


def test_signed_in_anew_and_started_again(signed):
    signed("s1")
    signed.made["a1"] = 3_000.0
    signed.refused.clear()
    (one,) = runtime.refused_signins()
    assert one["renewed"] is True and "href" not in one
    dashboard_db.note_session_account("s1", "a1", since=4_000.0)
    assert runtime.refused_signins() == []


def test_one_account_is_one_line_and_its_own_state_decides():
    a = {"id": "a1", "harness": "claude", "name": "Claude", "account": "Work", "shared": False}
    old, new = {**a, "renewed": False, "sessions": [{"session": "s1", "title": "One"}]}, {**a, "renewed": True, "sessions": [{"session": "s2", "title": "Two"}]}
    (one,) = refused_signin.joined([a], [("Here", [new]), ("Away", [old])])
    assert (one["renewed"], [s["ref"] for s in one["sessions"]], one["account"]) == (False, ["s1@Away"], "") and "href" in one
    (one,) = refused_signin.joined([], [("Here", [new]), ("Away", [old])])
    assert (one["renewed"], [s["ref"] for s in one["sessions"]]) == (True, ["s2@Here"]) and "href" not in one
    assert refused_signin.joined([], [("Away", [old])]) == [] and refused_signin.joined([a], [])[0]["sessions"] == []
    two = refused_signin.joined([{**a, "id": "a2", "account": "Private"}], [("Here", [new])])
    assert [(y["account"], y["renewed"]) for y in two] == [("Private", False), ("Work", True)]


def test_a_shared_one_is_not_theirs_to_renew(signed):
    signed.shared = True
    assert [x["shared"] for x in runtime.refused_signins()] == [False]          # somebody's shared one that nobody here waits for is no news
    signed("s1", shared="acorn")
    signed.refused.clear()
    signed.refused.add("a1")
    (one,) = [x for x in runtime.refused_signins() if x["shared"]]
    assert one["shared"] is True and "href" not in one


def test_no_box_to_begin_a_session_that_would_be_refused_too(signed, monkeypatch):
    from agents import session_launcher, workspace_settings
    taken = SimpleNamespace(refused=True)
    monkeypatch.setattr(session_launcher, "choose", lambda harness: (taken, {}))
    monkeypatch.setattr(workspace_settings, "_workspaces_in_org", lambda org: {"w": SimpleNamespace(harness="codex" if org == "birch" else "claude")})

    def box(renewed=False):
        orgs = [{"id": o, "quiet": {"lately": [], "start": {"can": True, "workspace": "w"}}} for o in ("acorn", "birch")]
        runtime._no_start_on_a_refused_one(orgs, [{"id": "a1", "harness": "claude", "renewed": renewed, "shared": False}])
        return ["start" in o["quiet"] for o in orgs]
    assert box() == [False, True] and box(renewed=True) == [True, True]     # Codex isn't concerned
    taken.refused = False                                                   # the launcher takes another one
    assert box() == [True, True]
    monkeypatch.setattr(session_launcher, "choose", lambda harness: 1 / 0)
    assert box() == [True, True]


def test_another_computer_answers_for_its_own_and_only_when_a_session_there_is_refused(signed, monkeypatch):
    from tools.dashboard import remote_api, server
    from tools.dashboard.plugins.summary import addresses
    signed("s1", label="Lending desk")
    asked, latest = [], {f"s9@{B}": {"blocked": ""}}

    async def call(target, method, path, **kw):
        asked.append((target, path))
        return 200, {"signins": [{"id": "a1", "harness": "claude", "name": "Claude", "account": "Work", "shared": False, "renewed": False, "sessions": [{"session": "s9", "title": "Phone app"}]}]}, None
    monkeypatch.setattr(remote_api, "call_json", call)
    monkeypatch.setattr(runtime, "_run", lambda coro, timeout: asyncio.run(coro))
    monkeypatch.setattr(addresses, "called", lambda pub: "Away")
    monkeypatch.setattr(server, "_remote_subscriptions", SimpleNamespace(latest=lambda: latest))
    assert [s["ref"] for s in runtime.refused_signins()[0]["sessions"]] == ["s1@Here"] and asked == []
    latest[f"s9@{B}"] = {"blocked": "signed_out"}
    for _ in range(3):
        (one,) = runtime.refused_signins()
    assert [s["ref"] for s in one["sessions"]] == ["s1@Here", "s9@Away"] and asked == [((remote_api.FLEET, B), "/api/summary/signins/local")]

    async def broken(*a, **k):
        raise OSError("away")
    monkeypatch.setattr(remote_api, "call_json", broken)
    monkeypatch.setattr(runtime, "SIGNINS_S", 0.0)
    assert len(runtime.refused_signins()[0]["sessions"]) == 2               # what it said last stands
    latest.clear()
    assert [s["ref"] for s in runtime.refused_signins()[0]["sessions"]] == ["s1@Here"]


def test_the_page_stands_without_it(signed, monkeypatch):
    signed("s1")
    monkeypatch.setattr(refused_signin, "here", lambda: 1 / 0)
    assert runtime.refused_signins() == []


@pytest.mark.parametrize("kind, status", [("OPERATOR_COOKIE", 200), ("REMOTE_MACHINE", 200), ("ORG_SESSION", 403)])
def test_whose_accounts_they_are_is_told_to_the_operators_computers_only(signed, monkeypatch, kind, status):
    signed("s1")
    monkeypatch.setattr(api, "MOCK", False)
    monkeypatch.setattr(api_auth, "principal_from_request", lambda request: SimpleNamespace(kind=api_auth.ApiPrincipalKind[kind], org="acorn", org_bound=kind == "ORG_SESSION"))
    got = asyncio.run(getattr(api.get_signins_local, "__wrapped__", api.get_signins_local)(None))
    assert got.status_code == status and (b"s1" in got.body) == (status == 200)


def test_it_starts_again_with_the_account_that_was_signed_in_to_again(signed):
    signed("s1"), signed("s2", account="a2", blocked=""), signed("s3", shared="acorn")
    kept = lambda name: refused_signin.kept(dashboard_db.get_session(name))  # noqa: E731
    assert kept("s1") == {} and refused_signin.kept(None) == {}              # still refused: the start takes another
    signed.made["a1"] = 3_000.0
    assert kept("s1") == {}                                                  # signed in again, and refused again
    signed.refused.clear()
    assert kept("s1") == {"account_id": "a1"} and kept("s2") == {}
    assert kept("s3") == {"account_id": "a1", "account_org": "acorn"}
    dashboard_db.note_session_account("s1", "a1", since=4_000.0)
    assert kept("s1") == {}                                                  # started since: nothing to keep
