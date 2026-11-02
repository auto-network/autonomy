"""auto-r2lpw.11: who may write, replace or delete an organization secret,
at the write API (graph://52d41773-fb9 §5.7).

A new secret is written by a member of the audience its locator names (any
member for the organization; a group's members for a group, decision 7). A
replacement is judged by the EXISTING row's audience, so a member outside it
cannot take the secret over (operator, rows 1 and 4). A secured-layer
generation is accepted only when valid at the frontier it cites. Deletion
follows the same membership; an orphaned group's secrets may be deleted only
by an owner. Unsigned writes to these sets are refused (the narrow slice of
auto-4zzxd, design row 16)."""

from __future__ import annotations

import pytest

from tools.graph import settings_ops
from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID
from tools.graph.schemas.vault_credential import (
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
)
from tools.graph.tests.settings_signing_harness import (  # noqa: F401 -- fixture
    ORG,
    _provider_for,
    founded_org,
)
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import sign_record
from tools.dashboard.tests._member_removal_kit import public_charter
from tools.network.storagekit import groups
from tools.vault import storage_object

HLC0 = (1_800_000_000_000, 0)


class World:
    """A founded organization of A, B, C and an owner O, a group {A, B},
    and a group whose only member S has since left (orphaned)."""

    def __init__(self, founded, monkeypatch):
        self.f = founded
        self.a, self.a_del = founded.member, founded.delegate
        self.b, self.b_del = founded.storage_member()
        self.c, self.c_del = founded.storage_member()
        self.o, self.o_del = founded.storage_member(role="owner")
        self.s, self.s_del = founded.storage_member()
        sim = founded.sim
        self.charters = {}
        self.group = self._charter(self.a, "pair", [self.a, self.b])
        self.orphan = self._charter(self.s, "solo", [self.s])
        founded.sync()
        monkeypatch.setattr(settings_ops, "_vault_sealer", self._sealer)
        self.sim = sim

    def _charter(self, author, name, members):
        # Public placement: this suite judges writes against the public store's fold.
        charter = public_charter(author, name, [author.public_hex],
                                 [m.public_hex for m in members], HLC0)
        self.f.sim.emit(author, groups.ledger_payload(charter))
        self.charters[charter.group_id] = (author, charter)
        return charter.group_id

    def domain(self, group_id=None):
        genesis = self.f.genesis_id
        return organization_content_domain_id(genesis) if group_id is None \
            else groups.group_content_domain_id(genesis, group_id)

    def locator(self, group_id=None, tier="audited"):
        return storage_object.build_locator(
            genesis_id=self.f.genesis_id, domain_id=self.domain(group_id), object_id="o" * 8,
            revision_id="r" * 8, storage_state_id="s" * 8, tier=tier,
            **({"policy_class_id": group_id or self.f.genesis_id,
                "required_policy": "organization"} if tier == "secured" else {}))

    def _sealer(self, **kw):
        return self.locator(kw.get("group_id"), kw.get("tier", "audited"))

    def act_as(self, member, delegate):
        settings_ops.install_signer_provider(
            _provider_for(self.f, key=delegate, persona=member.public_hex))
        authority.forget()

    def remove_from_group(self, member, group_id):
        admin, charter = self.charters[group_id]
        record = groups.make_group_event(admin, charter, "remove", member.public_hex,
                                         (HLC0[0] + 1, 0))
        self.sim.emit(admin, groups.ledger_payload(record))
        self.f.sync()
        authority.forget()

    def leave(self, member):
        self.sim.role_revoke(self.sim.root, member, "member")
        self.f.sync()
        authority.forget()


@pytest.fixture
def world(founded_org, monkeypatch):  # noqa: F811
    return World(founded_org, monkeypatch)


def _audited(key, group_id=None, value="v"):
    return settings_ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, key, {"value": value},
                                     org=ORG, vault_group_id=group_id)


def _secured(member, key, group_id=None, value="v"):
    pending = settings_ops.prepare_persona_write(ORG_VAULT_SECURED_SET_ID, 1, key,
                                                 {"value": value}, org=ORG, vault_group_id=group_id)
    return settings_ops.commit_persona_write(pending, sign_record(member, pending.record))


def _refused(reason, call, *args, **kwargs):
    with pytest.raises(settings_ops.SettingsSignerRefused) as caught:
        call(*args, **kwargs)
    assert caught.value.reason == reason, caught.value.reason


def _live(set_id, key):
    """The key's stored live base rows. Read from the store, not through an
    organization read: a row sealed to a (public) group's domain is no row
    of the organization's audience, so ``read_set`` ignores it
    (graph://912cc9da-fb3 §2d item 5), while the write rules here judge
    exactly the stored row."""
    import json
    from types import SimpleNamespace

    db = settings_ops._open_read(ORG, set_id)
    try:
        rows = db.conn.execute(
            "SELECT id, key, payload FROM settings WHERE set_id = ? AND key = ? "
            "AND supersedes IS NULL AND excludes IS NULL AND id NOT IN "
            "(SELECT excludes FROM settings WHERE excludes IS NOT NULL) "
            "ORDER BY created_at", (set_id, key)).fetchall()
    finally:
        db.close()
    return [SimpleNamespace(id=r[0], key=r[1], payload=json.loads(r[2])) for r in rows]


# ── A3: new secrets ───────────────────────────────────────────────────────


def test_the_audience_a_new_secret_names_decides_who_writes_it(world):
    """Any member writes a new organization secret; only a group's members
    write a new secret in it (decision 7)."""
    world.act_as(world.b, world.b_del)
    assert _audited("pair.key", world.group)
    assert _secured(world.b, "pair.secured", world.group)
    world.act_as(world.c, world.c_del)
    _refused(authority.REFUSED_NOT_AUDIENCE, _audited, "c.key", world.group)
    _refused(authority.REFUSED_NOT_AUDIENCE, _secured, world.c, "c.secured", world.group)
    assert _live(ORG_VAULT_AUDITED_SET_ID, "c.key") == []
    assert _live(ORG_VAULT_SECURED_SET_ID, "c.secured") == []
    assert _audited("org.key")
    assert _secured(world.c, "org.secured")


# ── A3 and S9: replacements are judged by the held row's audience ─────────


def test_a_non_member_cannot_replace_a_group_secret_even_as_an_organization_one(world):
    """S9 and row 6: C, outside {A, B}, replacing A's group secret with a row
    naming the organization's domain is judged by the held row's group."""
    world.act_as(world.a, world.a_del)
    _audited("pair.key", world.group, "one")
    _secured(world.a, "pair.secured", world.group, "one")
    held = _live(ORG_VAULT_AUDITED_SET_ID, "pair.key")[0].payload
    world.act_as(world.c, world.c_del)
    _refused(authority.REFUSED_NOT_AUDIENCE, _audited, "pair.key", None, "mine")
    _refused(authority.REFUSED_NOT_AUDIENCE, _secured, world.c, "pair.secured", None, "mine")
    assert _live(ORG_VAULT_AUDITED_SET_ID, "pair.key")[0].payload == held
    world.act_as(world.b, world.b_del)        # a member of the held row's group may
    _audited("pair.key", world.group, "two")
    assert len(_live(ORG_VAULT_AUDITED_SET_ID, "pair.key")) == 1


def test_a_removed_member_cannot_replace_a_secret_they_wrote(world):
    """B, still in the organization but removed from the group. The row B
    wrote before still resolves: the rule is not in the resolver (row 8)."""
    world.act_as(world.b, world.b_del)
    _audited("pair.key", world.group, "one")
    held = _live(ORG_VAULT_AUDITED_SET_ID, "pair.key")[0].payload
    world.remove_from_group(world.b, world.group)
    _refused(authority.REFUSED_NOT_AUDIENCE, _audited, "pair.key", world.group, "two")
    assert [m.payload for m in _live(ORG_VAULT_AUDITED_SET_ID, "pair.key")] == [held]


def test_an_unsigned_write_to_an_organization_secret_set_is_refused(world):
    """The narrow slice of auto-4zzxd: with no signer held, nothing is stored."""
    from tools.graph.tests.settings_signing_harness import SET_ID

    settings_ops.install_signer_provider(lambda org: None)
    _refused(authority.REFUSED_UNSIGNED, _audited, "org.key")
    assert _live(ORG_VAULT_AUDITED_SET_ID, "org.key") == []
    # Only these sets: an unsigned write elsewhere is auto-4zzxd's to refuse.
    assert settings_ops.write_by_key(SET_ID, 1, "k", {"label": "x"}, org=ORG)


# ── S11: the secured-layer generation ─────────────────────────────────────


def _generation(member, audience, *, wraps=()):
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    with LedgerStore(org_ledger_db_path(ORG)) as store:
        frontier = list(store.heads())
    payload = {"frontier": frontier, "minted_at": "2026-11-01T09:00:00Z",
               "sealing_public_key": "a" * 64, "wraps": list(wraps)}
    pending = settings_ops.prepare_persona_write(
        CLASS_GENERATION_SET_ID, 1, f"{audience}:gen-1", payload, org=ORG)
    return settings_ops.commit_persona_write(pending, sign_record(member, pending.record))


def test_a_generation_is_accepted_from_a_member_and_refused_from_a_non_member(world):
    """No member here publishes an ORG persona recipient, so the exact wrap
    set is empty."""
    world.act_as(world.c, world.c_del)
    _refused(authority.REFUSED_INVALID_GENERATION, _generation, world.c, world.group)
    assert settings_ops.read_owned_set(CLASS_GENERATION_SET_ID, org=ORG).members == []
    world.act_as(world.a, world.a_del)
    assert _generation(world.a, world.group)


def test_a_generation_whose_wraps_differ_from_the_audience_is_refused(world):
    world.act_as(world.a, world.a_del)
    stray = {"factor_id": world.c.public_hex, "factor_type": "organization-persona",
             "role": "single", "public_key": "b" * 64, "wrapped": "x"}
    _refused(authority.REFUSED_INVALID_GENERATION, _generation, world.a, world.group,
             wraps=[stray])


# ── deletion, and S11's orphan half ───────────────────────────────────────


def _row_id(set_id, key):
    [member] = _live(set_id, key)
    return member.id


def test_a_member_deletes_and_a_non_member_cannot(world):
    world.act_as(world.a, world.a_del)
    _audited("pair.key", world.group)
    row = _row_id(ORG_VAULT_AUDITED_SET_ID, "pair.key")
    world.act_as(world.c, world.c_del)
    _refused(authority.REFUSED_NOT_AUDIENCE, settings_ops.remove_setting, row, org=ORG)
    world.act_as(world.b, world.b_del)
    settings_ops.remove_setting(row, org=ORG)
    assert _live(ORG_VAULT_AUDITED_SET_ID, "pair.key") == []


def test_every_removal_path_applies_the_rule(world):
    world.act_as(world.a, world.a_del)
    _audited("pair:key", world.group)
    row = _row_id(ORG_VAULT_AUDITED_SET_ID, "pair:key")
    world.act_as(world.c, world.c_del)
    _refused(authority.REFUSED_NOT_AUDIENCE, settings_ops.remove_raw_settings, [row], org=ORG)
    _refused(authority.REFUSED_NOT_AUDIENCE, settings_ops.remove_settings_by_key_prefix,
             ORG_VAULT_AUDITED_SET_ID, prefix="pair", org=ORG)
    assert len(_live(ORG_VAULT_AUDITED_SET_ID, "pair:key")) == 1


def test_an_owner_deletes_an_orphaned_groups_secret(world):
    world.act_as(world.s, world.s_del)
    _audited("solo.key", world.orphan)
    row = _row_id(ORG_VAULT_AUDITED_SET_ID, "solo.key")
    world.leave(world.s)
    assert groups.group_orphaned(_fold(), world.orphan)
    world.act_as(world.c, world.c_del)
    _refused(authority.REFUSED_ORPHAN_NOT_OWNER, settings_ops.remove_setting, row, org=ORG)
    world.act_as(world.o, world.o_del)
    settings_ops.remove_setting(row, org=ORG)
    assert _live(ORG_VAULT_AUDITED_SET_ID, "solo.key") == []


def test_an_owner_outside_a_live_group_cannot_delete_its_secret(world):
    world.act_as(world.a, world.a_del)
    _audited("pair.key", world.group)
    row = _row_id(ORG_VAULT_AUDITED_SET_ID, "pair.key")
    world.act_as(world.o, world.o_del)
    _refused(authority.REFUSED_NOT_AUDIENCE, settings_ops.remove_setting, row, org=ORG)


def test_an_unsigned_deletion_is_refused(world):
    world.act_as(world.a, world.a_del)
    _audited("org.key")
    row = _row_id(ORG_VAULT_AUDITED_SET_ID, "org.key")
    settings_ops.install_signer_provider(lambda org: None)
    _refused(authority.REFUSED_UNSIGNED, settings_ops.remove_setting, row, org=ORG)


def _fold():
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return store.fold()
