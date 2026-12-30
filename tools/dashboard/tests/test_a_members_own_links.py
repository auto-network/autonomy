"""What a share link opens on its member's computer is decided by their own
rows: another member's row for the same link changes nothing there. A design,
slides or a mission of this computer is opened by its own member's links only.

The store, the ledger, the signatures and the rule for arriving rows are the
real ones (the fixture of the published addresses)."""
from __future__ import annotations

import asyncio
import json
import uuid

import pytest

from agents import design_db
from tools.dashboard import (
    design_shares, link_approvals, link_channel_key, link_operations,
    link_requirements, link_rows, link_serving, org_membership_routes,
)
from tools.dashboard.dao import mission_control_db
from tools.dashboard.plugins.mission_control import compose, relay_publisher
from tools.dashboard.tests.test_a_members_own_addresses import ORG, org  # noqa: F401
from tools.graph import settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_LINK_CHANNEL_KEY_SET_ID as KEYS, NETWORK_LINK_GRANT_REVISION, NETWORK_LINK_GRANT_SET_ID as GRANTS,
)

ID, TOKEN, OTHER_ID, OTHER_TOKEN = "a1" * 16, "b2" * 16, "c3" * 16, "d4" * 16
NOTE, OTHER_NOTE, INVITE = str(uuid.uuid4()), str(uuid.uuid4()), "e5" * 32


def _grant(who, target=NOTE, kind="note", grant_id=ID, token=TOKEN, **more):
    return {"grant_id": grant_id, "target_uuid": target, "target_type": kind, "meta": {}, "token": token,
            "subject": {"kind": "operator", "id": who}, "issued_at": "2026-12-30T10:00:00Z",
            "url": f"https://auto.network/l/{token}", "channel_pub": "ab" * 32, **more}


@pytest.fixture
def link(org, tmp_path, monkeypatch):  # noqa: F811
    monkeypatch.setattr(design_db, "DB_PATH", tmp_path / "designs.db")
    monkeypatch.setattr(design_db, "_initialized", False)
    monkeypatch.setattr(mission_control_db, "DB_PATH", tmp_path / "missions.db")
    design_db.init_db()

    def link(who, key=ID, **what):
        org.write(who, GRANTS, key, _grant(who, **what), revision=NETWORK_LINK_GRANT_REVISION)
    return link


def _opens(token=TOKEN, grant_id=ID):
    """The target as every way to a link's content has it."""
    found = link_serving.check_grant(token, org=ORG, grant_id=grant_id)
    assert found == link_serving.check_grant(token, org=ORG)
    return found and found["target_uuid"]


def _layer(org, link_id, column, payload):  # noqa: F811
    held = link_rows.grant(ORG, TOKEN)
    db = settings_ops._open(ORG)
    try:
        db.conn.execute(
            "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state,signed_at,signing_key,"
            f"signature,{column},terminal_persona) VALUES(?,?,?,?,?,'raw',1,'k','s',?,?)",
            (column, GRANTS, NETWORK_LINK_GRANT_REVISION, link_id, json.dumps(payload), held.id, org.bob))
        db.conn.commit()
    finally:
        db.close()


def test_a_link_opens_what_its_member_shares(org, link):  # noqa: F811
    link(org.ann)
    link(org.bob, target=OTHER_NOTE)                                  # the same link, newer
    assert _opens() == NOTE
    link(org.bob, key=OTHER_ID, target=OTHER_NOTE, grant_id=OTHER_ID)     # another key, the link's token
    assert _opens() == NOTE
    link(org.bob, key=TOKEN, target=OTHER_NOTE, grant_id=OTHER_ID)
    assert _opens() == NOTE
    _layer(org, ID, "supersedes", {"target_uuid": OTHER_NOTE})
    _layer(org, ID, "excludes", {})
    assert _opens() == NOTE


def test_a_link_from_before_the_grant_ids(org, link):  # noqa: F811
    link(org.ann, key=TOKEN, grant_id=None)
    link(org.bob, key=OTHER_ID, target=OTHER_NOTE, grant_id=OTHER_ID)
    link(org.bob, key=TOKEN, target=OTHER_NOTE, grant_id=None)
    assert _opens(grant_id=None) == NOTE


def test_every_reader_has_the_members_own_row(org, link):  # noqa: F811
    link(org.ann, kind="org:join", invite_ref=INVITE)
    for key in (ID, OTHER_ID, TOKEN):
        link(org.bob, key=key, kind="org:join", invite_ref=INVITE, target=OTHER_NOTE,
             url="https://auto.network/l/" + "f" * 32, bearer="ef" * 32)
    link(org.bob, key="f6" * 16, grant_id="f6" * 16, token="f7" * 16, kind="org:join", invite_ref=INVITE,
         url="https://auto.network/l/" + "f7" * 16, bearer="ef" * 32)
    mine = _grant(org.ann, kind="org:join", invite_ref=INVITE)
    assert link_approvals._cached_grant(TOKEN, ORG) == mine
    assert link_operations._grant_row(ID, ORG) == mine
    assert link_approvals.published_token("org:join", NOTE, ORG) == TOKEN
    assert org_membership_routes._link_grants(ORG)[INVITE]["url"] == mine["url"]
    assert [m.payload["token"] for m in link_rows.grants(ORG)] == [TOKEN, "f7" * 16]


def test_the_lists_show_a_link_once_as_its_member_made_it(org, link):  # noqa: F811
    link(org.ann)
    for key in (ID, OTHER_ID):
        link(org.bob, key=key, target=OTHER_NOTE)
    assert [g["target_uuid"] for g in design_shares.active_grants(ORG)] == [NOTE]
    link(org.bob, key=OTHER_ID, target=OTHER_NOTE, grant_id=OTHER_ID, token=OTHER_TOKEN)
    assert {g["target_uuid"] for g in design_shares.active_grants(ORG)} == {NOTE, OTHER_NOTE}


def test_the_members_other_computer_changes_it(org, link):  # noqa: F811
    link(org.ann)
    link(org.bob, target=OTHER_NOTE)
    new = str(uuid.uuid4())
    link(org.ann, target=new)
    assert _opens() == new


def test_another_members_note_link_opens_here(org, link):  # noqa: F811
    link(org.bob)
    assert _opens() == NOTE
    link(org.ann)                                   # and one that two members wrote
    assert _opens() == NOTE
    org.me = org.bob
    assert _opens() == NOTE


def test_an_unsigned_row_is_this_members(org, link):  # noqa: F811
    link(org.ann)
    db = settings_ops._open(ORG)
    db.conn.execute("UPDATE settings SET signed_at=NULL, signing_key=NULL, signature=NULL, terminal_persona=NULL "
                    "WHERE set_id=?", (GRANTS,))
    db.conn.commit()
    db.close()
    link(org.bob, target=OTHER_NOTE)
    assert _opens() == NOTE


def test_an_ended_link_opens_nothing(org, link, monkeypatch):  # noqa: F811
    link(org.ann)
    for key in (ID, OTHER_ID):
        link(org.bob, key=key, target=OTHER_NOTE, token=OTHER_TOKEN if key == ID else TOKEN)
    dropped = []
    monkeypatch.setattr(link_channel_key, "drop_channel_key", lambda key, org: dropped.append(key) or True)
    assert link_approvals._drop_cached_grant(TOKEN, ORG) == {"grant_cleanup": True, "key_cleanup": True}
    assert dropped == [ID] and _opens() is None and link_approvals._cached_grant(TOKEN, ORG) is None
    assert link_rows.grants(ORG) == []


def _write(sql, *values):
    db = settings_ops._open(ORG)
    try:
        db.conn.execute(sql, values)
        db.conn.commit()
    finally:
        db.close()


@pytest.mark.parametrize("state", ["curated", "published", "canonical"])
def test_a_row_of_another_member_that_cannot_be_removed_keeps_no_link_from_ending(org, link, monkeypatch, state):  # noqa: F811
    link(org.ann)
    for key in (ID, OTHER_ID):
        link(org.bob, key=key, target=OTHER_NOTE)
    _write("UPDATE settings SET publication_state=? WHERE set_id=? AND terminal_persona=?", state, GRANTS, org.bob)
    assert _opens() == NOTE
    dropped = []
    monkeypatch.setattr(link_channel_key, "drop_channel_key", lambda key, org: dropped.append(key) or True)
    assert link_approvals._drop_cached_grant(TOKEN, ORG) == {"grant_cleanup": True, "key_cleanup": True}
    assert dropped == [ID] and org.ann not in {m.terminal_persona for m in link_rows.grants(ORG)}


def test_a_row_of_ones_own_that_cannot_be_removed_is_told(org, link):  # noqa: F811
    link(org.ann)
    _write("UPDATE settings SET publication_state='published' WHERE set_id=?", GRANTS)
    assert link_approvals._drop_cached_grant(TOKEN, ORG) == {"grant_cleanup": False, "key_cleanup": False}


def test_the_key_of_each_of_ones_own_rows_goes(org, link, monkeypatch):  # noqa: F811
    link(org.ann)
    link(org.ann, key=TOKEN, bearer="ef" * 32)      # an invitation's earlier second row
    link(org.bob, key=OTHER_ID)                     # and another's, under the id of a link that isn't this one
    keys = {ID, OTHER_ID}
    monkeypatch.setattr(link_channel_key, "drop_channel_key", lambda key, org: key in keys and not keys.remove(key))
    assert link_approvals._drop_cached_grant(TOKEN, ORG) == {"grant_cleanup": True, "key_cleanup": True}
    assert keys == {OTHER_ID} and link_rows.grants(ORG) == []


def test_ones_own_design_link_in_the_personal_space(org, link):  # noqa: F811
    design = _design("personal")
    settings_ops.upsert_by_key(GRANTS, NETWORK_LINK_GRANT_REVISION, ID,
                               _grant(org.ann, target=design, kind="design"), org="personal")
    for space in ("personal", None):                # no organization is the personal space
        assert link_serving.check_grant(TOKEN, org=space, grant_id=ID)["target_uuid"] == design


def test_the_links_key_is_its_members(org, link, monkeypatch):  # noqa: F811
    link(org.ann)
    seen = []
    real = settings_ops.read_set_key

    def read(*a, **k):
        seen.append(real(*a, **k))
        return seen[-1]
    monkeypatch.setattr(settings_ops, "read_set_key", read)
    held = {"kind": "sealed"}
    for who in (org.ann, org.bob):
        db = settings_ops._open(ORG)
        org.at += 1
        db.conn.execute(
            "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state,signed_at,signing_key,"
            "signature,terminal_persona) VALUES(?,?,1,?,?,'raw',?,'k','s',?)",
            (who, KEYS, ID, json.dumps(held), org.at, who))
        db.conn.commit()
        db.close()
    monkeypatch.setattr(settings_ops, "held_in_organization", lambda payload: True, raising=False)
    with pytest.raises(link_channel_key.ChannelKeyUnavailable):       # sealed for nobody: only whose row it is
        link_channel_key.channel_key_for(ID, ORG)
    assert [row["id"] for row in seen] == [org.ann]


def test_what_a_link_requires_is_told_by_its_members_rows(org, link):  # noqa: F811
    link(org.ann)
    db = settings_ops._open(ORG)
    try:
        before = link_requirements.settings_addresses(db.conn, GRANTS, ID, org.ann)
        link(org.bob, target=OTHER_NOTE)
        assert link_requirements.settings_addresses(db.conn, GRANTS, ID, org.ann) == before and len(before) == 1
    finally:
        db.close()


# ── designs, slides, missions: this computer's own stores ─────


def _ask(token, **message):
    handler = link_serving.make_grant_handler(ORG)
    return json.loads(asyncio.run(handler(token, json.dumps({"v": 1, **message}).encode())).partition(b"\n")[0])["status"]


def _design(of):
    return design_db.create_design(title=f"The pelican {of}", variants=[{"id": "main", "html": "<p>pelican</p>"}], org=of)


@pytest.mark.parametrize("kind", ["design", "present"])
@pytest.mark.parametrize("of", [ORG, "beta", "personal", None])
def test_a_design_is_opened_by_its_own_members_links_only(org, link, kind, of):  # noqa: F811
    design = _design(of)
    link(org.bob, key=OTHER_ID, grant_id=OTHER_ID, token=OTHER_TOKEN, target=design, kind=kind)
    assert _opens(OTHER_TOKEN, OTHER_ID) is None
    assert _ask(OTHER_TOKEN, op="fetch") == "unavailable"
    link(org.ann, target=design, kind=kind)
    assert _opens() == design
    assert _ask(TOKEN, op="fetch") == "ok"
    link(org.bob, target=_design("beta" if of != "beta" else ORG), kind=kind)
    assert _opens() == design
    org.gone(org.ann)                       # nor when the member's own row is gone
    assert _opens() is None and _ask(TOKEN, op="fetch") == "unavailable"


def test_a_mission_is_opened_read_and_written_by_its_own_members_links_only(org, link, monkeypatch):  # noqa: F811
    reached = []

    async def handler(who, mission, body):
        reached.append((who, mission))
        return {"done": True}
    monkeypatch.setattr(link_serving, "_write_dispatch", lambda kind: handler)
    monkeypatch.setattr(link_serving, "_read_dispatch", lambda kind: handler)
    monkeypatch.setattr(compose, "compose_screen", lambda mission, **how: b"<p>pond</p>")
    mission = mission_control_db.create_mission("The pond", org=ORG)["mission_id"]
    guest = {"meta": {"participant_id": "guest"}, "target": mission, "kind": "mission"}
    ways = ({"op": "fetch"}, {"op": "read", "body": {}}, {"op": "write", "body": {}}, {"op": "subscribe"})
    link(org.bob, key=OTHER_ID, grant_id=OTHER_ID, token=OTHER_TOKEN, **guest)
    assert [_ask(OTHER_TOKEN, **way) for way in ways] == ["unavailable"] * 4
    assert reached == [] and relay_publisher.mission_tokens(mission, org=ORG) == []
    link(org.ann, **guest)
    assert [_ask(TOKEN, **way) for way in ways] == ["ok"] * 4
    assert reached == [("guest", mission)] * 2 and relay_publisher.mission_tokens(mission, org=ORG) == [ID]
