"""auto-r2lpw.11: who may write, replace or delete an organization secret,
at the write API (graph://52d41773-fb9 §5.7).

A new secret is written by a member of the audience its locator names: the
organization. A secret group's rows live inside the group
(graph://912cc9da-fb3 §2b), judged by its members
(tools/vault/tests/test_private_group_content.py), so a write naming any
other group is refused here. A secured-layer generation is accepted only when
valid at the frontier it cites. Unsigned writes to these sets are refused
(the narrow slice of auto-4zzxd, design row 16)."""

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
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import sign_record
from tools.network.storagekit import groups
from tools.vault import storage_object
from tools.vault.key_sealer import VaultSealerNotReady
from tools.vault.tests.org_vault_harness import retired_public_charter

HLC0 = (1_800_000_000_000, 0)


class World:
    """A founded organization of A, B, C and an owner O."""

    def __init__(self, founded, monkeypatch):
        self.f = founded
        self.a, self.a_del = founded.member, founded.delegate
        self.b, self.b_del = founded.storage_member()
        self.c, self.c_del = founded.storage_member()
        self.o, self.o_del = founded.storage_member(role="owner")
        founded.sync()
        monkeypatch.setattr(settings_ops, "_vault_sealer", self._sealer)
        self.sim = founded.sim

    def retired_group(self, author, members):
        """A public charter on the ledger: the residue of the retired public
        placement. Returns its group id."""
        charter = retired_public_charter(author, "pair", members)
        self.sim.emit(author, groups.ledger_payload(charter))
        self.f.sync()
        authority.forget()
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


def test_a_write_naming_a_group_outside_the_private_view_stores_nothing(world):
    """Public placement is retired (graph://912cc9da-fb3 D1): a write naming
    a secret group that is not a private group this dashboard's view holds
    -- here a public charter on the ledger, one of whose members is the
    writer -- is refused, audited or secured, and nothing is stored."""
    group = world.retired_group(world.a, [world.a, world.b])
    world.act_as(world.a, world.a_del)
    with pytest.raises(VaultSealerNotReady):
        _audited("pair.key", group)
    with pytest.raises(VaultSealerNotReady):
        _secured(world.a, "pair.secured", group)
    assert _live(ORG_VAULT_AUDITED_SET_ID, "pair.key") == []
    assert _live(ORG_VAULT_SECURED_SET_ID, "pair.secured") == []
    assert _audited("org.key")
    assert _secured(world.a, "org.secured")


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


def test_a_generation_whose_wraps_differ_from_the_audience_is_refused(world):
    world.act_as(world.a, world.a_del)
    stray = {"factor_id": KeyPair.generate().public_hex, "factor_type": "organization-persona",
             "role": "single", "public_key": "b" * 64, "wrapped": "x"}
    _refused(authority.REFUSED_INVALID_GENERATION, _generation, world.a, world.f.genesis_id,
             wraps=[stray])


# ── deletion ──────────────────────────────────────────────────────────────


def _row_id(set_id, key):
    [member] = _live(set_id, key)
    return member.id


def test_an_unsigned_deletion_is_refused(world):
    world.act_as(world.a, world.a_del)
    _audited("org.key")
    row = _row_id(ORG_VAULT_AUDITED_SET_ID, "org.key")
    settings_ops.install_signer_provider(lambda org: None)
    _refused(authority.REFUSED_UNSIGNED, settings_ops.remove_setting, row, org=ORG)


