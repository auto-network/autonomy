"""A set-up that was left half-way: the front page says so and has the way on (runtime.setup_left)."""
import pytest

from tools.dashboard import onboarding_state, server  # noqa: F401  (server first: its import resets the process's signer)
from tools.dashboard.plugins.summary import runtime
from tools.graph import credential_import, harness_credentials

NEW, WORKED, LOST = {"id": "a", "sessions": "none"}, {"id": "b"}, {"id": "c", "trouble": "unreadable"}


@pytest.fixture
def s(monkeypatch):
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_ASSISTANT", (float("-inf"), None))
    found = {"record": {}, "usable": [], "locked": (), "asked": []}
    monkeypatch.setattr(onboarding_state, "read_state", lambda: dict(found["record"]))
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)

    def accounts(harness, *, org=None, strict=False, **_kw):
        assert strict is True                   # else unreadable would read as none
        found["asked"].append((harness, org))
        if (org or "own") in found["locked"]:
            raise RuntimeError("the vault is locked")
        return [x for x in found["usable"] if x == (harness, org)]
    monkeypatch.setattr(harness_credentials, "list_accounts", accounts)
    for name in ("run_import", "import_claude", "import_codex", "import_grok"):       # looking at a sign-in that is merely found goes out
        monkeypatch.setattr(credential_import, name, lambda *a, **k: pytest.fail("the front page looked for sign-ins"), raising=False)
    return found


CLAUDE, SHARED = ("claude", None), ("codex", "a")
DONE = {"finished_at": "2026-12-23T21:00:00Z", "org_step": "created"}


@pytest.mark.parametrize("record,usable,orgs,says", [
    ({}, [], [NEW], {"open": True}),                                            # led away by an invitation, back here
    ({"org_step": "skipped"}, [], [NEW], {"open": True}),
    (DONE, [], [NEW], {"open": False}),                                         # finished, and nothing can start
    ({}, [CLAUDE], [NEW], None), (DONE, [CLAUDE], [NEW], None), (DONE, [SHARED], [NEW], None),      # one can start: that is what the page offers
    ({}, [], [WORKED], None), ({}, [CLAUDE], [WORKED], None),                 # in use for months, from before there was a record
    ({"org_step": "created"}, [], [NEW, WORKED], None),                         # founded an organization and went to work
    ({"vault_remote_unlock": "allowed"}, [], [WORKED], None),
    ({}, [], [NEW, LOST], None), ({}, [], [], None)])                           # not known is not "never"
def test_what_is_said_and_when(s, record, usable, orgs, says):
    s.update(record=record, usable=usable)
    assert runtime.setup_left(orgs) == says


def test_what_can_not_be_told_is_not_said(s, monkeypatch):
    monkeypatch.setattr(onboarding_state, "read_state", lambda: 1 / 0)
    assert runtime.setup_left([NEW]) == {"open": False}                         # the assistant is missing all the same
    monkeypatch.setattr(runtime, "_ASSISTANT", (float("-inf"), None))
    s["locked"] = ("own",)
    assert runtime.setup_left([NEW]) is None                                    # locked: nobody knows, nothing is said
    s.update(locked=("a",))
    monkeypatch.setattr(runtime, "_ASSISTANT", (float("-inf"), None))
    assert runtime.setup_left([NEW]) is None
    s["usable"] = [CLAUDE]
    monkeypatch.setattr(runtime, "_ASSISTANT", (float("-inf"), None))
    assert runtime.assistant_connected(("a",)) is True


def test_the_files_are_not_read_at_every_drawing_nor_where_there_are_sessions(s, monkeypatch):
    clock = [100.0]
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock[0])
    s["record"] = DONE
    runtime.setup_left([WORKED])
    assert s["asked"] == []
    for _ in range(5):
        runtime.setup_left([NEW])
    assert len(s["asked"]) == 6                                                  # three assistants, here and in the organization
    clock[0] += runtime.ASSISTANT_S
    s["usable"] = [CLAUDE]
    assert runtime.setup_left([NEW]) is None                # connected: it is gone by itself


def test_an_organization_without_a_key_here_is_one_somebody_still_has_to_finish_joining(monkeypatch):
    from tools.dashboard import org_storage_delegate
    clock, rows = [100.0], [{"org": "a", "status": "missing"}, {"org": "b", "status": "ready"}, {"org": "c", "status": "expired"}]
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_KEYLESS", (float("-inf"), (), float("-inf"), "", frozenset()))
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(org_storage_delegate, "status", lambda warm, now_ms: {"organizations": rows})
    asked, status = [], org_storage_delegate.status
    monkeypatch.setattr(org_storage_delegate, "status", lambda **k: asked.append(1) or status(**k))
    assert runtime.without_keys(("a", "b")) == {"a"} and len(asked) == 1
    rows[0]["status"] = "ready"
    clock[0] += 3.5
    assert runtime.without_keys(("a", "b")) == frozenset() and len(asked) == 2  # finished: gone within seconds
    clock[0] += 200
    assert runtime.without_keys(("a", "b")) == frozenset() and len(asked) == 2  # nothing missing: asked seldom
    rows.append({"org": "e", "status": "missing"})
    assert runtime.without_keys(("a", "b", "e")) == {"e"} and len(asked) == 3   # let into another one: at once
    monkeypatch.setattr(org_storage_delegate, "status", lambda **k: 1 / 0)
    clock[0] += 60
    assert runtime.without_keys(("a", "b", "e")) == frozenset()


def test_after_a_joining_the_content_comes_later_than_the_organization(monkeypatch):
    """Asked the moment it appears, it can't be told yet whether a key is missing; that is asked again soon, not after five minutes."""
    from tools.dashboard import org_storage_delegate
    clock, asked = [100.0], []
    rows = [{"org": "old", "status": "unprepared"}, {"org": "a", "status": "unprepared"}]
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_KEYLESS", (float("-inf"), (), float("-inf"), "", frozenset()))
    monkeypatch.setattr(runtime.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(org_storage_delegate, "status", lambda **k: asked.append(clock[0]) or {"organizations": rows})

    def after(s):
        clock[0] += s
        return runtime.without_keys(("old", "a"))
    assert after(0) == after(5) == frozenset() and len(asked) == 1
    rows[1]["status"] = "missing"                                               # the content is here
    assert after(6) == {"a"}
    assert after(4) == after(4) == {"a"}                                        # a sign-in that came too early changes nothing: it stays
    rows[1]["status"] = "ready"
    assert after(4) == frozenset()
    clock[0] += runtime.ARRIVING_S
    n = len(asked)                                                              # one that is never prepared is not named, and asked about once a minute
    after(0), after(20), after(20), after(15)
    assert len(asked) == n + 1
    after(10)
    assert len(asked) == n + 2


@pytest.fixture
def second(monkeypatch):
    """A second computer: what waits for one more sign-in, what isn't complete yet, how often it was asked."""
    from tools.dashboard import org_first_copy, org_sync_channels
    s = {"clock": 100.0, "waiting": [], "incomplete": set(), "asked": 0}

    def waiting():
        s["asked"] += 1
        if s["waiting"] is None:
            raise RuntimeError("a ledger can't be read")
        return s["waiting"]
    monkeypatch.setattr(runtime, "MOCK", False)
    monkeypatch.setattr(runtime, "_SIGN_IN", (float("-inf"), (), "", ()))
    monkeypatch.setattr(runtime.time, "monotonic", lambda: s["clock"])
    monkeypatch.setattr(org_sync_channels, "waiting_for_sign_in", waiting)
    monkeypatch.setattr(org_first_copy, "incomplete", lambda org: org in s["incomplete"])
    return s


def test_one_more_sign_in_is_named_and_goes_within_seconds(second):
    assert runtime.sign_in_again(("a", "b")) == ()
    second["waiting"] = ["b", "not shown"]
    second["clock"] += 30
    assert runtime.sign_in_again(("a", "b")) == () and second["asked"] == 1       # nothing named: asked once a minute
    second["clock"] += 31
    assert runtime.sign_in_again(("a", "b")) == ("b",) and second["asked"] == 2
    assert runtime.sign_in_again(("a", "b")) == ("b",) and second["asked"] == 2
    second["waiting"] = []
    second["clock"] += 5
    assert runtime.sign_in_again(("a", "b")) == () and second["asked"] == 3
    second["waiting"] = ["c"]
    assert runtime.sign_in_again(("a", "b", "c")) == ("c",)                       # one that comes to the page: at once
    second["waiting"] = None
    second["clock"] += 5
    assert runtime.sign_in_again(("a", "b", "c")) == ()


def test_what_comes_first_is_said_first(second):
    second["waiting"], second["incomplete"] = ["a", "b"], {"b"}
    assert runtime.sign_in_again(("a", "b"), joining=True) == () and second["asked"] == 0
    assert runtime.sign_in_again(("a", "b")) == ()
    second["incomplete"] = set()
    second["clock"] += 10
    assert runtime.sign_in_again(("a", "b")) == ("a", "b")                        # complete: now this one


@pytest.fixture
def page(monkeypatch):
    """The page over two organizations and the operator's own space; *had*: where a session has run."""
    had = set()
    quiet = {"topics": [{"id": "quiet", "asks": []}], "messages": []}
    monkeypatch.setattr(runtime, "orgs_now", lambda: runtime.page_orgs.Orgs(shown=("acorn", "birch", runtime.PERSONAL), members=("acorn", "birch"), unattended=()))
    monkeypatch.setattr(runtime, "_org_state", lambda org, seen, now: {"id": org, **{k: list(v) for k, v in quiet.items()}})
    monkeypatch.setattr(runtime, "never_a_session", lambda org: org not in had)
    monkeypatch.setattr(runtime, "no_project_yet", lambda org: True)
    monkeypatch.setattr(runtime, "without_keys", lambda shown: frozenset({"birch"}))
    monkeypatch.setattr(runtime, "assistant_connected", lambda orgs=(): True)

    def look(*ran, **kw):
        had.clear()
        had.update(ran)
        s = runtime.build_state(kw or None)
        return [o["id"] for o in s["orgs"]], s["selected"]["org"], {o["id"] for o in s["orgs"] if o.get("joining")}
    return look


def test_the_page_opens_where_a_session_is(page):
    assert page() == (["acorn", "birch"], "acorn", {"birch"})                   # nobody has worked anywhere
    assert page(runtime.PERSONAL) == (["acorn", "birch", "personal"], "personal", {"birch"})      # the first session is their own
    assert page("birch")[:2] == (["acorn", "birch"], "birch")
    assert page("acorn", "birch", runtime.PERSONAL)[:2] == (["acorn", "birch"], "acorn")          # a quiet space of their own stays away, as before
    assert page("birch", org="acorn")[1] == "acorn"                             # what they chose stands


def test_the_page_carries_it_only_when_nobody_is_still_joining(page, monkeypatch):
    asked = []
    monkeypatch.setattr(runtime, "sign_in_again", lambda shown, joining: asked.append(joining) or (() if joining else ("acorn",)))
    page()
    assert "sign_in" not in runtime.build_state(None)
    monkeypatch.setattr(runtime, "without_keys", lambda shown: frozenset())
    assert runtime.build_state(None)["sign_in"] == ["acorn"] and asked == [True, True, False]
