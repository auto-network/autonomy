"""Which organizations the front page shows (page_orgs.py)."""
import pytest

from tools.dashboard.plugins.summary import page_orgs as po
from tools.dashboard.tests.test_jobs import ORG, org  # noqa: F401 — the signed-organization fixture
from tools.graph import settings_ops
from tools.graph.db import GraphDB


class World:
    def __init__(self):
        self.t, self.said, self.here, self.no_row, self.is_ = 0.0, {"page_orgs": (), "unattended_orgs": ()}, ["garden", "tools"], [], {}
        self.orgs = po.PageOrgs(settings=self._said, inventory=lambda: self._fail("inventory") or (self.here, self.no_row),
                                membership=lambda o: self._fail(o) or self.is_.get(o, "member"), clock=lambda: self.t)
        self.broken = set()

    def _fail(self, what):
        if what in self.broken:
            raise OSError(what)

    def _said(self):
        self._fail("settings")
        return self.said

    def now(self):
        self.t += po.KEPT_S
        return self.orgs.now()


@pytest.fixture
def w():
    return World()


def test_all_of_them_and_the_operators_own_space_last(w):
    assert w.now().shown == ("garden", "tools", "personal")
    w.here = []
    assert w.now().shown == ("personal",)
    w.here = ["garden"]                                 # just founded: it appears by itself
    assert w.now().shown == ("garden", "personal")


def test_what_isnt_theirs_is_left_out_and_what_isnt_set_up_is_said(w):
    w.is_ = {"garden": "not set up", "tools": "other"}
    got = w.now()
    assert (got.shown, got.not_set_up, got.unreadable) == (("personal",), ("garden",), ())


def test_the_setting_narrows_it_and_personal_too(w):
    w.said = {"page_orgs": ("tools",), "unattended_orgs": ("tools",)}
    got = w.now()
    assert got.shown == ("tools",) and got.unattended == ("tools",)
    w.said = {"page_orgs": ("elsewhere",), "unattended_orgs": ()}
    assert w.now().shown == () and w.now().known        # none of them is here: nothing, not everything


@pytest.mark.parametrize("what", ["settings", "inventory"])
def test_unreadable_is_the_last_list_and_never_all(w, what):
    w.broken = {what}
    got = w.now()
    assert got.shown == () and not got.known            # at a start: nothing, and it says so
    w.broken = set()
    w.said = {"page_orgs": ("tools",), "unattended_orgs": ()}
    assert w.now().shown == ("tools",)
    w.broken = {what}
    assert w.now().shown == ("tools",) and w.now().known


def test_unattended_is_only_what_is_shown(w):
    w.here = ["garden", "tools", "other", "shell", "broken", "strange"]
    w.is_, w.broken = {"other": "other", "shell": "not set up", "strange": "not known here"}, {"broken"}
    w.said = {"page_orgs": (), "unattended_orgs": ("tools", "other", "shell", "broken", "strange", "gone")}
    assert w.now().unattended == ("tools",)
    w.said = {"page_orgs": ("garden",), "unattended_orgs": ("tools", "garden")}
    assert w.now().unattended == ("garden",)


def test_not_knowing_who_they_are_there_is_said(w):
    """No record of the persona on this machine isn't "not a member"."""
    w.now()
    w.is_ = {"garden": "not known here"}
    got = w.now()
    assert got.not_known_here == ("garden",) and "garden" not in got.shown and not got.complete
    w.t += po.LOST_S                                    # it was theirs; after a day it no longer counts as missing
    assert w.now().complete
    fresh = World()
    fresh.is_ = {"garden": "not known here"}
    assert fresh.now().complete                         # it never was, here: nothing is missing


def test_one_slow_store_holds_up_nobody_who_has_a_list(w):
    import threading
    go, inside = threading.Event(), threading.Event()
    first = w.now()

    def slow(org):
        inside.set()
        assert go.wait(5)
        return "member"
    w.orgs.membership = slow
    w.t += po.KEPT_S
    reader = threading.Thread(target=w.orgs.now)
    reader.start()
    assert inside.wait(5)
    assert w.orgs.now() is first
    go.set()
    reader.join(5)
    assert w.orgs.now() is not first


def test_one_that_cant_be_read_is_neither_missing_nor_unfinished(w):
    w.now()
    w.broken = {"garden"}
    got = w.now()
    assert got.shown == ("garden", "tools", "personal") and not got.complete        # for a minute it stays, as something that can't be told
    w.t += po.HOLDS_S
    got = w.now()
    assert (got.shown, got.unreadable, got.not_set_up) == (("tools", "personal"), ("garden",), ())
    w.broken, w.here, w.no_row = set(), ["tools"], ["garden", "stray"]
    assert w.now().unreadable == ("garden",) and w.now().unreadable == ("garden",)      # it was here; a stray file never was
    w.here, w.no_row = ["garden", "tools"], []
    assert w.now().shown == ("garden", "tools", "personal") and w.now().complete
    w.broken = {"garden"}
    assert "garden" in w.now().shown                    # the minute begins anew


def test_one_failed_look_is_tried_again_at_once(w):
    fails = [OSError("locked")]
    w.orgs.membership = lambda o: (_ for _ in ()).throw(fails.pop()) if o == "garden" and fails else "member"
    assert w.now().complete and w.now().shown == ("garden", "tools", "personal")


def test_a_busy_store_isnt_one_without_it():
    def busy(org):
        raise OSError("database is locked")
    for named in ("", "a"):
        with pytest.raises(po.Unreadable):
            po.holding(po.Orgs(shown=("a",)), busy, named)
    assert po.holding(po.Orgs(shown=("a", "b")), lambda o: o == "b" or busy(o)) == "b"


def test_it_is_asked_again_only_after_a_moment(w):
    w.now()
    w.here = []
    assert w.orgs.now().shown == ("garden", "tools", "personal")


def test_the_real_stores_tell_them_apart(org, tmp_path, monkeypatch):  # noqa: F811
    assert po.membership(ORG) == "member"
    GraphDB.create_org_db("shell", root=tmp_path / "orgs").close()
    assert po.membership("shell") == "not set up"
    from tools.graph.schemas.network_identity import NETWORK_PERSONA_SET_ID
    from tools.graph import org_ops
    ids = [m.id for m in settings_ops.read_owned_set(NETWORK_PERSONA_SET_ID, org=None).members]
    for i in ids:
        db = GraphDB(settings_ops._db_path("personal"))
        db.conn.execute("DELETE FROM settings WHERE id=?", (i,))
        db.conn.commit()
        db.close()
    org_ops._persona_pub_cache.clear()
    assert po.membership(ORG) == "not known here"
    got = po.PageOrgs().now()
    assert (got.shown, got.not_set_up, got.not_known_here) == (("personal",), ("shell",), (ORG,))
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: "ab" * 32)
    assert po.membership(ORG) == "other"                # known here, and the ledger doesn't hold them


@pytest.fixture
def real(org, monkeypatch):  # noqa: F811
    from tools.dashboard.plugins.summary import librarian
    monkeypatch.setattr(librarian, "_SERVICE", librarian.SummaryService(librarian.SettingsStore()))
    return org


def _set(payload, revision=1):
    """A row as another version of the code could have left it."""
    import json
    import sqlite3
    from tools.dashboard.plugins.summary.entrypoints.schemas import CONFIG_KEY, CONFIG_SET_ID
    settings_ops.write_by_key(CONFIG_SET_ID, 1, CONFIG_KEY, {"page_orgs": [ORG]}, org="personal")
    conn = sqlite3.connect(settings_ops._db_path("personal"))
    conn.execute("UPDATE settings SET payload=?, schema_revision=? WHERE set_id=?", (json.dumps(payload), revision, CONFIG_SET_ID))
    conn.commit()
    conn.close()
    GraphDB.close_all_pooled()


def test_never_set_is_all_and_set_is_what_it_says(real):
    assert po.settings() == {"page_orgs": (), "unattended_orgs": ()}
    assert po.PageOrgs().now().shown == (ORG, "personal") and po.PageOrgs().now().unattended == ()
    _set({"page_orgs": [ORG], "unattended_orgs": [ORG]})
    got = po.PageOrgs().now()
    assert got.shown == got.unattended == (ORG,) and got.members == (ORG, "personal")


def test_a_row_of_a_newer_version_still_narrows_it(real):
    _set({"page_orgs": [ORG]}, revision=99)
    assert po.PageOrgs().now().shown == (ORG,)


@pytest.mark.parametrize("payload", ["dropped", {"page_orgs": ORG}, {"page_orgs": {"a": 1}}, {"page_orgs": None}, {"page_orgs": ""}, {"page_orgs": {}}, [ORG]])
def test_a_row_that_cant_be_used_is_never_all(real, monkeypatch, payload):
    """There, but dropped by the resolver, or not in its shape."""
    orgs = po.PageOrgs(clock=iter(range(0, 1000, 10)).__next__)
    _set({"page_orgs": [ORG]})
    assert orgs.now().shown == (ORG,)
    if payload == "dropped":
        monkeypatch.setattr(settings_ops, "read_set", lambda *a, **k: settings_ops.SetMembers(
            members=[], dropped=settings_ops.DropAccounting(beyond_window=1)))
    else:
        _set(payload)
    assert orgs.now().shown == (ORG,)                   # the last list
    fresh = po.PageOrgs().now()
    assert fresh.shown == () and not fresh.known        # at a start: none


def test_the_organization_of_a_thing_is_found_or_refused_never_guessed():
    orgs, has = po.Orgs(shown=("a", "b", "c")), {"b"}.__contains__
    assert po.holding(orgs, has) == "b" == po.holding(orgs, has, "b")
    for named in ("a", "z"):                            # named, but it isn't there: not looked for elsewhere
        with pytest.raises(LookupError):
            po.holding(orgs, has, named)
    with pytest.raises(LookupError):
        po.holding(orgs, lambda o: False)
    with pytest.raises(po.Unclear):
        po.holding(orgs, {"a", "c"}.__contains__)
    assert po.holding(orgs, {"a", "c"}.__contains__, "c") == "c"


def test_what_may_lie_in_one_that_cant_be_read_isnt_missing():
    orgs = po.Orgs(shown=("a", "b"), unreadable=("c",))
    with pytest.raises(po.Unreadable):
        po.holding(orgs, lambda o: False)
    for named in ("", "a"):                             # where it is found, trouble elsewhere doesn't matter
        assert po.holding(orgs, {"a"}.__contains__, named) == "a"
    with pytest.raises(LookupError) as e:
        po.holding(orgs, lambda o: False, "a")
    assert type(e.value) is LookupError                 # named, read, and not there
    with pytest.raises(po.Unreadable):
        po.holding(orgs, {"a"}.__contains__, "c")
    with pytest.raises(po.NotKnownHere):
        po.holding(po.Orgs(shown=("a",), not_known_here=("d",)), {"a"}.__contains__, "d")
    with pytest.raises(po.Unreadable):
        po.holding(po.Orgs(known=False), {"a"}.__contains__, "a")


def test_switching_one_on_leaves_the_others_and_everything_else_in_the_setting(real, monkeypatch):
    monkeypatch.setattr(po, "LIST", po.PageOrgs())
    from tools.dashboard.plugins.summary import librarian
    store = librarian.service().store
    assert po.set_unattended(ORG, True) == (ORG,)                       # nothing was ever set
    assert store.config(strict=True)["status_mode"] == "on" and po.LIST.now().unattended == (ORG,)
    from tools.dashboard.plugins.summary.entrypoints.schemas import CONFIG_KEY, CONFIG_SET_ID
    row = settings_ops.read_set(CONFIG_SET_ID, key_equals=CONFIG_KEY, org="personal", peers=[]).to_dict()[CONFIG_KEY]
    settings_ops.override_setting(row.id, {"status_mode": "manual", "review_on": "compare", "page_orgs": [ORG, "personal"]}, org="personal")
    assert po.set_unattended("personal", True) == (ORG, "personal")
    assert po.set_unattended(ORG, False) == ("personal",)
    got = store.config(strict=True)
    assert (got["status_mode"], got["review_on"], got["page_orgs"], got["unattended_orgs"]) == ("manual", "compare", [ORG, "personal"], ["personal"])
    assert po.LIST.now().unattended == ("personal",)
    monkeypatch.setattr(settings_ops, "read_set", lambda *a, **k: 1 / 0)
    with pytest.raises(ZeroDivisionError):
        po.set_unattended(ORG, True)                    # unreadable: nothing is written over what it says


def test_who_is_told_about_graph_ask_is_who_the_page_shows(real, monkeypatch):
    from agents import primer_renderer
    from tools.dashboard.plugin_api import loader
    manifest = next(p for p in loader.discover() if p.manifest.id == "summary").manifest
    monkeypatch.setattr(po, "LIST", po.PageOrgs())
    assert primer_renderer._skill_orgs(manifest) == [ORG, "personal"]
    monkeypatch.setattr(po, "LIST", po.PageOrgs(settings=lambda: 1 / 0))
    assert primer_renderer._skill_orgs(manifest) == []
    monkeypatch.setattr(po, "shown", lambda: 1 / 0)
    assert primer_renderer._skill_orgs(manifest) == []
