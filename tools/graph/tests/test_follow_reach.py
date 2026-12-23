"""Which organizations a followed organization is visible to (graph://b2aebf55, F1).

A follow names the organizations whose reads include it. No other
organization's read finds anything of it, however the read asks, and its
Settings take part in no organization's resolution.
"""
from __future__ import annotations

import argparse
import json

import pytest

from tools.graph import cross_org, follow_cmd, ops, settings_ops
from tools.graph.db import GraphDB, _ORG_TYPE_CACHE
from tools.graph.models import Source, Thought
from tools.graph.schemas import SchemaValidationError
from tools.graph.schemas.org_follow import (
    ORG_FOLLOW_REVISION, ORG_FOLLOW_SET_ID, OrgFollowV1,
)

SLUG = "feed"
FEED_ID = "11111111-2222-3333-4444-555555555555"
CHOSEN_ID = "aaaaaaaa-0000-4000-8000-000000000001"
OTHER_ID = "aaaaaaaa-0000-4000-8000-000000000002"
NOTE_ID = "0198aaaa-bbbb-7ccc-8ddd-eeeeeeeeeeee"
CONTRACT = "autonomy.capability.contract"


def _payload(**extra) -> dict:
    return {
        "org_uuid": FEED_ID, "rendezvous": "https://relay.example/l/tok",
        "link_pub": "ab" * 32, "enabled": True,
        "added_at": "2026-12-23T00:00:00Z", **extra,
    }


def _follow(**extra) -> None:
    settings_ops.upsert_by_key(
        ORG_FOLLOW_SET_ID, ORG_FOLLOW_REVISION, SLUG, _payload(**extra), org=None)


@pytest.fixture
def env(tmp_path, monkeypatch):
    orgs = tmp_path / "orgs"
    orgs.mkdir()
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()
    GraphDB.create_org_db("chosen", type_="shared", org_id=CHOSEN_ID).close()
    GraphDB.create_org_db("other", type_="shared", org_id=OTHER_ID).close()
    # Filled as the follow loop fills it: rows first, read-only afterwards.
    db = GraphDB.create_org_db(SLUG, type_="followed", org_id=FEED_ID)
    db.insert_source(Source(
        id=NOTE_ID, type="note", platform="local",
        title="zebrafish run book", file_path="note:zebrafish", metadata={},
        publication_state="published"))
    db.insert_thought(Thought(
        source_id=NOTE_ID, content="zebrafish run book", role="user", turn_number=1))
    db.conn.execute(
        "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
        "publication_state, created_at, updated_at) VALUES(?,?,?,?,?,?,?,?)",
        ("0198aaaa-0000-7000-8000-000000000001", CONTRACT, 1, "issue_tracker",
         json.dumps({"name": "issue_tracker", "version": 1, "summary": "s", "ops": []}),
         "canonical", "2026-12-23T00:00:00Z", "2026-12-23T00:00:00Z"))
    db.commit()
    db.close()
    yield orgs
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()


def _finds(org: str) -> dict[str, bool]:
    """Every way a read of *org* could come upon the followed note."""
    return {
        "peers": SLUG in cross_org.resolve_peers(org, None),
        "named peers": SLUG in cross_org.resolve_peers(org, [SLUG, "other"]),
        "search": bool(ops.search("zebrafish", org=org)),
        "search one": bool(ops.search("zebrafish", org=org, only_org=SLUG)),
        "list": any(r["id"] == NOTE_ID for r in ops.list_sources(org=org)),
        "list one": bool(ops.list_sources(org=org, only_org=SLUG)),
        "get": ops.get_source(NOTE_ID, org=org) is not None,
        "resolve": ops.resolve_source_strict(NOTE_ID, org=org) is not None,
    }


def test_only_the_chosen_organization_finds_it(env):
    _follow(organizations=[CHOSEN_ID])
    assert all(_finds("chosen").values()), _finds("chosen")
    assert not any(_finds("other").values()), _finds("other")


def test_every_organization_finds_it_when_the_follow_says_so(env):
    _follow(organizations=["*"])
    assert all(_finds("chosen").values())
    assert all(_finds("other").values())


def test_a_follow_that_names_nobody_is_visible_to_nobody(env):
    _follow()
    assert not any(_finds("chosen").values())
    _follow(organizations=[])
    assert not any(_finds("chosen").values())


def test_a_mirror_without_a_follow_row_is_visible_to_nobody(env):
    assert not any(_finds("chosen").values())


def test_a_subscription_that_names_it_does_not_open_it(env):
    _follow(organizations=[CHOSEN_ID])
    settings_ops.add_setting(
        cross_org.PEER_SUBSCRIPTION_SET_ID, 1, "other", {"peers": [SLUG]}, org="personal")
    assert not any(_finds("other").values())


def test_the_personal_store_is_named_like_an_organization(env):
    _follow(organizations=[CHOSEN_ID])
    assert SLUG not in cross_org.resolve_peers("personal", None)
    _follow(organizations=["personal"])
    assert SLUG in cross_org.resolve_peers("personal", None)
    assert SLUG not in cross_org.resolve_peers("chosen", None)


def test_the_organizations_stay_when_the_mirror_is_kept(env):
    _follow(organizations=[CHOSEN_ID])
    follow_cmd.cmd_follow_remove(argparse.Namespace(target=SLUG, keep_mirror=True))
    assert all(_finds("chosen").values())
    assert not any(_finds("other").values())


def test_its_settings_count_nowhere(env):
    _follow(organizations=["*"])
    for org in ("chosen", "other"):
        assert settings_ops.read_set(CONTRACT, org=org).members == []
        assert settings_ops.read_set(CONTRACT, org=org, peers=[SLUG]).members == []
        assert settings_ops.read_set_key(CONTRACT, "issue_tracker", org=org) is None
        assert CONTRACT not in settings_ops.list_set_ids(org=org)
        assert settings_ops.get_setting(
            "0198aaaa-0000-7000-8000-000000000001", org=org) is None
    # The mirror's own rows are still there for whoever reads the mirror itself.
    assert len(settings_ops.read_set(CONTRACT, org=SLUG, peers=[]).members) == 1


def test_autonomys_own_link_reaches_every_organization_without_a_list(env, monkeypatch):
    """Rows written before the field existed: Autonomy's committed link only,
    recognised by its key and not by the id a link claims."""
    monkeypatch.setattr(cross_org, "_platform_follow", lambda: (FEED_ID, "ab" * 32))
    _follow()
    assert all(_finds("other").values())
    monkeypatch.setattr(cross_org, "_platform_follow", lambda: (FEED_ID, "cd" * 32))
    assert not any(_finds("other").values())


@pytest.mark.parametrize("bad", ["chosen", [""], [1], ["*", CHOSEN_ID], ["not an id"]])
def test_the_list_is_checked(bad):
    with pytest.raises(SchemaValidationError):
        OrgFollowV1.validate(_payload(organizations=bad))


# ── the command ──────────────────────────────────────────────


def _add(monkeypatch, **kw):
    monkeypatch.setattr(follow_cmd, "_fetch_envelope", lambda base, token, **_: {
        "target_type": "org:follow", "org": FEED_ID, "meta": {"org": SLUG}})
    follow_cmd.cmd_follow_add(argparse.Namespace(
        target="https://relay.example/l/tok#" + "ab" * 32, **kw))


def _row():
    return settings_ops.read_set_key(
        ORG_FOLLOW_SET_ID, SLUG, org=None, peers=[])["payload"]


def test_add_asks_for_whom(env, monkeypatch, capsys):
    with pytest.raises(SystemExit):
        _add(monkeypatch)
    assert "--for" in capsys.readouterr().err
    assert settings_ops.read_set_key(ORG_FOLLOW_SET_ID, SLUG, org=None, peers=[]) is None


def test_add_stores_the_organizations_ids(env, monkeypatch):
    _add(monkeypatch, for_orgs=["chosen", "personal"])
    assert _row()["organizations"] == [CHOSEN_ID, "personal"]
    assert not any(_finds("other").values())


def test_add_refuses_an_organization_that_is_not_here(env, monkeypatch):
    for name in ("nobody", SLUG):
        with pytest.raises(SystemExit):
            _add(monkeypatch, for_orgs=[name])


def test_for_changes_it_afterwards(env, monkeypatch, capsys):
    _add(monkeypatch, for_orgs=["chosen"])
    follow_cmd.cmd_follow_for(argparse.Namespace(target=SLUG, for_orgs=["other"]))
    assert _row()["organizations"] == [OTHER_ID]
    assert _row()["link_pub"] == "ab" * 32
    follow_cmd.cmd_follow_for(argparse.Namespace(target=SLUG, for_orgs=["all"]))
    assert _row()["organizations"] == ["*"]
    follow_cmd.cmd_follow_list(argparse.Namespace())
    assert "visible to: every organization" in capsys.readouterr().out


# ── a store that can't say what it is ────────────────────────


def _forget_type(slug):
    import sqlite3

    from tools.graph.db import _org_db_path

    conn = sqlite3.connect(_org_db_path(slug))
    conn.execute("DELETE FROM orgs")
    conn.commit()
    conn.close()
    GraphDB.close_all_pooled()
    _ORG_TYPE_CACHE.clear()


def test_an_own_organization_with_a_damaged_type_stays_readable(env):
    ops.create_note("wallaby plan", org="other")
    note = ops.search("wallaby", org="other")[0]["source_id"]
    ops.promote_source(note, "published", org="other")
    _forget_type("other")
    assert ops.search("wallaby", org="other")
    assert ops.search("wallaby", org="chosen")
    assert "other" in cross_org.resolve_setting_peers("chosen", None)


def test_a_mirror_with_a_damaged_type_stays_out(env):
    _follow(organizations=[CHOSEN_ID])
    _forget_type(SLUG)
    assert not any(_finds("other").values()), _finds("other")
    assert all(_finds("chosen").values())
    assert SLUG not in cross_org.resolve_setting_peers("chosen", None)


def test_following_again_takes_the_new_link(env, monkeypatch):
    """Somebody published a new link: the same organization, another key."""
    _add(monkeypatch, for_orgs=["chosen"])
    follow_cmd.cmd_follow_add(argparse.Namespace(
        target="https://relay.example/l/new#" + "cd" * 32, for_orgs=["other"]))
    assert _row()["link_pub"] == "cd" * 32
    assert _row()["organizations"] == [OTHER_ID]
    assert [m.key for m in follow_cmd._follow_rows()] == [SLUG]


@pytest.mark.parametrize("keep", [True, False])
def test_following_again_after_it_was_stopped(env, monkeypatch, keep):
    _add(monkeypatch, for_orgs=["chosen"])
    follow_cmd.cmd_follow_remove(argparse.Namespace(target=SLUG, keep_mirror=keep))
    assert follow_cmd._follow_rows() == []
    _add(monkeypatch, for_orgs=["other"])
    assert [m.payload["organizations"] for m in follow_cmd._follow_rows()] == [[OTHER_ID]]
    assert SLUG in cross_org.resolve_peers("other", None)
    assert SLUG not in cross_org.resolve_peers("chosen", None)
