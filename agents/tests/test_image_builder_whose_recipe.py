"""Which workspace images are built by themselves: the person's own recipe, in an
organization they trust fully. Real stores and real signatures."""
from __future__ import annotations

import pytest

from agents import image_builder, organization_trust
from agents.workspace_settings import PROVISION_SET_ID, resolve_provision
from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.network.fleet_sync.tests.test_org_channel_routing import Member
from tools.network.fleet_sync.tests.test_own_entries_from_members import persons_two, pull
from tools.network.fleet_sync.tests.test_signed_settings_boundary import _event_rows
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.storagekit import storage_delegate_scopes

ORG = "alpha"


class Shed:
    """Ann with two computers and Bob with one, in one organization."""

    def __init__(self, tmp_path, monkeypatch):
        self.patch, self.sim = monkeypatch, Sim()
        self.ann, self.bob = KeyPair.generate(), KeyPair.generate()
        scopes = storage_delegate_scopes(organization_content_domain_id(self.sim.genesis_id))
        self.sim.role_define(self.sim.root, "member", scope_set=scopes, requires="self")
        self.delegates = {}
        for who in (self.ann, self.bob):
            self.sim.claim(self.sim.invite(self.sim.root, "member", invite_key=who), who, who)
            self.delegates[who.public_hex] = KeyPair.generate()
            self.sim.delegate(who, self.delegates[who.public_hex], scopes, ttl=60_000)
        members = [self.ann.public_hex, self.bob.public_hex]
        self.home, self.lost = persons_two(tmp_path, "home", "lost", persona=self.ann, members=members)
        self.friend = Member(tmp_path, "friend", self.bob, members)
        for one in (self.home, self.lost, self.friend):
            self.add(one, list(_event_rows(self.sim, None)))

    def add(self, member, rows):
        db = GraphDB(member.alpha)
        try:
            db.conn.executemany("INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state) VALUES(?,?,?,?,?,?)", rows)
            db.conn.commit()
        finally:
            db.close()

    def at(self, member, person):
        """What runs next runs on *member*'s computer, as *person*."""
        self.patch.setenv("AUTONOMY_ORGS_DIR", str(member.orgs_dir))
        GraphDB.close_all_pooled(); authority.forget()
        context = settings_ops.SigningContext(key=self.delegates[person.public_hex], terminal_persona=person.public_hex,
                                              genesis_id=self.sim.genesis_id)
        settings_ops.install_signer_provider(lambda org: context if org == ORG else None)


@pytest.fixture
def shed(tmp_path, monkeypatch):
    monkeypatch.setattr(settings_ops, "_SIGNER_PROVIDER", None)
    monkeypatch.setattr(org_ops, "_persona_pub_cache", {})
    made = Shed(tmp_path, monkeypatch)
    made.full = True
    monkeypatch.setattr(organization_trust, "is_full", lambda org: made.full if org == ORG else 1 / 0)
    monkeypatch.setattr(org_ops, "persona_pub_for_org", lambda genesis: (
        made.ann.public_hex if genesis == made.sim.genesis_id else None))
    made.at(made.home, made.ann)
    yield made
    authority.forget(); GraphDB.close_all_pooled()


def recipe(shed, key, *, at=None, by=None, org=ORG, dockerfile="FROM autonomy-session\n"):
    shed.at(at or shed.home, by or shed.ann)
    return settings_ops.add_setting(PROVISION_SET_ID, 1, key, {"dockerfile": dockerfile}, org=org)


def why(shed, key):
    shed.at(shed.home, shed.ann)
    return image_builder.not_by_itself(ORG, key, resolve_provision(key, org=ORG)["dockerfile"])


def test_the_persons_own_recipe_is_built_by_itself(shed):
    recipe(shed, "mine")
    assert why(shed, "mine") is None
    # Written on another computer of theirs: the same persona.
    recipe(shed, "from-the-laptop", at=shed.lost)
    shed.at(shed.home, shed.ann)
    pull(shed.home, shed.lost, as_member=False)
    assert settings_ops.written_by(PROVISION_SET_ID, "from-the-laptop", org=ORG) == [
        (shed.ann.public_hex, {"dockerfile": "FROM autonomy-session\n"})]
    assert why(shed, "from-the-laptop") is None


def test_another_members_recipe_is_not(shed):
    recipe(shed, "theirs", at=shed.friend, by=shed.bob)
    pull(shed.home, shed.friend)
    assert why(shed, "theirs") == "its recipe is another member's"


def test_nor_the_persons_own_with_another_members_row_beside_or_over_it(shed):
    recipe(shed, "beside")
    recipe(shed, "beside", at=shed.friend, by=shed.bob)
    pull(shed.home, shed.friend)
    assert why(shed, "beside") == "its recipe is another member's"
    mine = recipe(shed, "over")
    shed.at(shed.home, shed.bob)                    # as his row would lie here
    settings_ops.override_setting(mine, {"dockerfile": "FROM elsewhere\n"}, org=ORG)
    assert why(shed, "over") == "its recipe is another member's"


def test_a_recipe_of_the_persons_own_store_is_theirs_whatever_lies_under_it(shed):
    recipe(shed, "shadowed", at=shed.friend, by=shed.bob)
    pull(shed.home, shed.friend)
    shed.at(shed.home, shed.ann)
    settings_ops.add_setting(PROVISION_SET_ID, 1, "shadowed", {"startup_script": "#!/bin/sh\n"}, org="personal")
    assert why(shed, "shadowed") == "its recipe is another member's"        # it shadows no Dockerfile
    recipe(shed, "own-variant", at=shed.friend, by=shed.bob)
    pull(shed.home, shed.friend)
    shed.at(shed.home, shed.ann)
    settings_ops.add_setting(PROVISION_SET_ID, 1, "own-variant", {"dockerfile": "FROM mine\n"}, org="personal")
    assert why(shed, "own-variant") is None
    # One that no longer counts makes nobody else's recipe theirs, whatever it says.
    recipe(shed, "once", at=shed.friend, by=shed.bob, dockerfile="FROM same\n")
    pull(shed.home, shed.friend)
    shed.at(shed.home, shed.ann)
    old = settings_ops.add_setting(PROVISION_SET_ID, 1, "once", {"dockerfile": "FROM same\n"}, org="personal")
    settings_ops.override_setting(old, {"dockerfile": "FROM own\n"}, org="personal")
    assert why(shed, "once") is None
    assert image_builder.not_by_itself(ORG, "once", "FROM same\n") == "its recipe is another member's"
    assert image_builder.not_by_itself("personal", "anything", "FROM x") is None


def test_what_is_built_is_what_stands_in_the_persons_rows(shed):
    """The recipe was read a moment before its rows are looked at."""
    recipe(shed, "mine")
    shed.at(shed.home, shed.ann)
    assert image_builder.not_by_itself(ORG, "mine", "FROM elsewhere\n") == "its recipe changed while it was read"


def test_an_unsigned_one_is_theirs_only_before_the_organization_signs(shed, monkeypatch):
    shed.add(shed.home, [("plain", PROVISION_SET_ID, 1, "unsigned", '{"dockerfile": "FROM autonomy-session\\n"}', "raw")])
    assert why(shed, "unsigned") == "its recipe is not signed"
    monkeypatch.setattr(organization_trust, "_ids_of", lambda org: (None, "made-here"))
    assert why(shed, "unsigned") is None


def test_none_in_an_organization_that_is_not_trusted_fully_or_that_cannot_be_told(shed, monkeypatch):
    recipe(shed, "mine")
    shed.full = False
    assert why(shed, "mine") == "the organization is not trusted fully"

    def cannot(org):
        raise organization_trust.CantTell(org)
    monkeypatch.setattr(organization_trust, "is_full", cannot)
    assert why(shed, "mine") == "it can't be told whether it may be (CantTell)"


def test_nothing_is_built_when_the_rows_cannot_be_read_or_the_persona_is_unknown(shed, monkeypatch):
    recipe(shed, "mine")
    with monkeypatch.context() as unknown:
        unknown.setattr(org_ops, "persona_pub_for_org", lambda genesis: None)
        assert why(shed, "mine") == "its recipe is another member's"
    monkeypatch.setattr(settings_ops, "written_by", lambda *a, **k: 1 / 0)
    assert why(shed, "mine").startswith("it can't be told")
