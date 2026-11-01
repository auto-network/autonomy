"""Shared L2 harness for organization vault tests: a founded multi-member
organization (the storagekit ``World``), a test-only organization-homed vaulted
set, and the production seams a member's dashboard uses to seal, provision and
open.

A plain module, not a test file: pytest imports test files under a name rooted
at the first directory without ``__init__.py`` (``vault.tests...``), so a test
importing another test module by its full name loads it twice and registers
its schema twice. Every importer reaches this module under one name.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

_SK = Path(__file__).resolve().parents[2] / "network" / "storagekit" / "tests"
sys.path.insert(0, str(_SK))

# Load the storagekit multi-member org harness under a unique name — a bare
# ``import conftest`` resolves to the repo-root conftest, not this one.
_spec = importlib.util.spec_from_file_location("sk_org_conftest", _SK / "conftest.py")
_sk = importlib.util.module_from_spec(_spec)
sys.modules["sk_org_conftest"] = _sk
_spec.loader.exec_module(_sk)
World = _sk.World  # noqa: E402

from tools.graph.schemas.registry import (  # noqa: E402
    SettingSchema, field, home, keyed_per_entity, publication_band, vaulted,
)
from tools.network.storagekit.keycontrol import KeyControlStore  # noqa: E402
from tools.vault.key_holder import VaultKeyCache, build_key_holder, _scoped_db  # noqa: E402
from tools.vault.storage_object import open_revision  # noqa: E402
from tools.vault.unlock import open_generation_keys  # noqa: E402


TEST_SET = "test.vault.org.audited"
ORG = "acme"


@home("organization")
@publication_band(max="raw")
@keyed_per_entity(key_strategy="setting_name")
@vaulted("audited")
class _OrgVaultedTestSet(SettingSchema):
    """A test-only org-homed vaulted set, so the sealer routes to an org store."""

    set_id = TEST_SET
    schema_revision = 1
    value: str = field(required=True, description="the secret")


def _ledger_provider(world):
    def provider(_set_id, _org):
        return (
            world.fold(),
            lambda heads: world.fold(heads=list(heads)),
            world.ancestry,
        )
    return provider


def _member_reads(locator, kem_private):
    """What a member holding *kem_private* can read at *locator*, or None.

    Exactly the login-recovery path: open every grant addressed to this
    member's credential into generation keys, then read the revision. A member
    with no grant for the revision's generation recovers nothing for it and
    cannot open — which is what removal must produce."""
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        gens = open_generation_keys(kem_private, kc.accepted_grants(), kc.states)
    cache = VaultKeyCache()
    for state_id, generation_key in gens.items():
        cache.add(state_id, generation_key)
    control = build_key_holder(cache)(set_id=TEST_SET, org=ORG)
    try:
        return open_revision(
            locator, holdings=control.holdings, content_store=control.content_store
        )
    except Exception:
        return None


def _admission_dashboard(monkeypatch, world, grantor, cache):
    """The approver's dashboard seams, as its unlock leaves them.

    Provisioning then runs the PRODUCTION helper that ``claim_service.admit``
    and the sign-in repair both call; only its process seams — the shared
    key cache, the storage author and the fold — point at this world."""
    from tools.dashboard import unlock_routes

    monkeypatch.setattr(unlock_routes, "_VAULT_CACHE", {"cache": cache})
    monkeypatch.setattr(unlock_routes, "_agent_delegate", lambda org: grantor)
    monkeypatch.setattr(
        unlock_routes, "_fold_for", lambda slug: _ledger_provider(world)(TEST_SET, slug)
    )
    return lambda: unlock_routes.provision_organization_members(ORG)


def _publish(world, persona):
    """The member publishes their KEM credential into key control."""
    with KeyControlStore(_scoped_db(TEST_SET, ORG)) as kc:
        kc.accept_credential(world.principals[persona.public_hex]["credential"])


# ── the organization lifecycle (auto-r2lpw.13) ─────────────────────────────
#
# One organization whose ledger is replayed through admissions and removals,
# with every kind of secret written and opened at each step through the
# production paths: settings_ops writes (signed by a member's storage delegate
# for audited secrets, by the member's persona for secured ones and for
# secured-layer generations), the production sealer, key-control
# provisioning, the real key holder, and policy_class.open_cek with the
# member's ORG persona anchor. The ledger is the testkit Sim, synced into the
# organization's own store so the write API and the secured layer judge
# against it (graph://52d41773-fb9 §8).

import json as _json  # noqa: E402
import os as _os  # noqa: E402
import sqlite3 as _sqlite3  # noqa: E402

from tools.graph import settings_ops as _ops  # noqa: E402
from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID  # noqa: E402
from tools.graph.schemas.vault_credential import (  # noqa: E402
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
)
from tools.network.idkit import KeyPair  # noqa: E402
from tools.network.ledger.projections import organization_content_domain_id  # noqa: E402
from tools.network.ledger.store import LedgerStore, org_ledger_db_path  # noqa: E402
from tools.network.ledger.tests.conftest import Sim  # noqa: E402
from tools.network.settingskit import authority as _authority  # noqa: E402
from tools.network.settingskit.envelope import sign_record  # noqa: E402
from tools.network.storagekit import credentials as _credentials  # noqa: E402
from tools.network.storagekit import groups as _groups  # noqa: E402
from tools.network.storagekit import storage_delegate_scopes  # noqa: E402
from tools.vault import org_secured_layer as _layer  # noqa: E402
from tools.vault.key_sealer import build_vault_sealer  # noqa: E402
from tools.vault.policy_class import ORGANIZATION_POLICY, _mint_generation, open_cek  # noqa: E402
from tools.vault.recipients import ORGANIZATION_PERSONA_RECIPIENT, PublishedRecipient  # noqa: E402
from tools.vault.root_anchor import org_persona_class_recipient  # noqa: E402
from tools.vault.storage_object import open_revision_for_member, parse_locator  # noqa: E402

LIFECYCLE_ORG_UUID = "11111111-1111-4111-8111-111111111111"
_HLC0 = (1_800_000_000_000, 0)


class LifecycleOrg(World):
    """A founded organization, on disk, whose members act through their own
    storage delegate and persona. Built on the storagekit ``World`` seams
    (``fold``, ``ancestry``, ``frontier``, ``remove``) with one ``Sim``, which
    a caller may supply (the L3 run hands in the one the registry commits).

    ``on_membership(org, persona, admitted)`` runs after every admission,
    re-admission and removal, so a layer can check its own view of
    membership (L3: the registry admits or refuses that member)."""

    def __init__(self, tmp_path, *, sim=None, on_membership=None):
        from tools.graph.db import GraphDB

        orgs = tmp_path / "orgs"
        orgs.mkdir(parents=True, exist_ok=True)
        GraphDB.close_all_pooled()
        GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
        GraphDB.create_org_db(ORG, root=orgs, org_id=LIFECYCLE_ORG_UUID).close()
        self.sim = sim or Sim(org=LIFECYCLE_ORG_UUID)
        self.gen = self.sim.genesis_id
        self.dom = organization_content_domain_id(self.gen)
        self.principals, self.claims, self.snapshots, self.feed = {}, {}, {}, []
        self.scopes = storage_delegate_scopes(self.dom)
        self.on_membership = on_membership or (lambda org, persona, admitted: None)
        self.class_keys: dict = {}          # (audience, gen_id) -> class key, as the minting browser holds it
        self.generations: dict = {}         # audience -> [gen_id, ...] in minting order
        for role in ("owner", "member"):
            self.sim.role_define(self.sim.root, role, scope_set=[*self.scopes, "link:publish"],
                                 requires="self")
        self.cache = VaultKeyCache()
        self.actor = None
        _ops.set_vault_sealer(build_vault_sealer(
            self.cache, lambda org: self.principals[self.actor.public_hex]["delegate"],
            _ledger_provider(self)))

    # -- membership ---------------------------------------------------------

    def admit(self, role: str = "member", seed_index: int = 0) -> KeyPair:
        """Invite and claim, the claim carrying the member's version-2
        credential (its ORG persona class recipient); then the member's
        storage delegate and the credential's publication into key control."""
        persona = KeyPair.generate()
        anchor = _os.urandom(32)
        credential, kem_private = _credentials.build(
            persona, self.gen, bytes(range(seed_index, seed_index + 32)), [self.gen], _HLC0,
            org_persona_class_recipient=org_persona_class_recipient(anchor)[1])
        self.principals[persona.public_hex] = {
            "keypair": persona, "credential": credential, "kem_private": kem_private,
            "held": {}, "anchor": anchor, "role": role,
        }
        self._claim(persona)
        delegate = KeyPair.generate()
        self.sim.delegate(persona, delegate, self.scopes, ttl=10 ** 12)
        self.principals[persona.public_hex]["delegate"] = delegate
        with KeyControlStore(_scoped_db(ORG_VAULT_AUDITED_SET_ID, ORG)) as kc:
            kc.accept_credential(credential)
        self._changed(persona, True)
        return persona

    def _claim(self, persona):
        p = self.principals[persona.public_hex]
        invite_key = KeyPair.generate()
        invite = self.sim.invite(self.sim.root, p["role"], invite_key=invite_key)
        self.claims[persona.public_hex] = self.sim.emit(invite_key, {
            "type": "member.claim", "invite_ref": invite, "persona_pub": persona.public_hex,
            "profile": {}, "approvals": [], "kem_credential": p["credential"].to_dict(),
        })
        assert self.fold().valid.get(self.claims[persona.public_hex]), \
            self.fold().reasons.get(self.claims[persona.public_hex])

    def readmit(self, persona):
        """The same persona, a fresh invite and claim (matrix M8)."""
        self._claim(persona)
        self._changed(persona, True)

    def remove(self, persona, parents=None):
        event = super().remove(persona, parents=parents)
        self._changed(persona, False)
        return event

    def add_machine(self, persona) -> KeyPair:
        """A second dashboard of an existing member: its own storage delegate
        over the member's own credential (the member's root reaches it)."""
        delegate = KeyPair.generate()
        self.sim.delegate(persona, delegate, self.scopes, ttl=10 ** 12)
        self.sync()
        return delegate

    def charter(self, author, name, members) -> str:
        charter = _groups.create_charter(author, name, [author.public_hex],
                                         [m.public_hex for m in members], _HLC0)
        self.sim.emit(author, _groups.ledger_payload(charter))
        self.sync()
        return charter.group_id

    def sync(self):
        """Append every ledger event the organization's store does not hold."""
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            store.append_bundle(list(self.sim.ledger.events()))
        _authority.forget()

    def _changed(self, persona, admitted):
        self.sync()
        self.on_membership(self, persona, admitted)

    # -- acting as a member ---------------------------------------------------

    def act_as(self, persona, delegate=None):
        """This process now holds *persona*'s signing context (its storage
        delegate, or *delegate* for another of the member's machines)."""
        self.actor = persona
        key = delegate or self.principals[persona.public_hex]["delegate"]
        _ops.install_signer_provider(lambda org: _ops.SigningContext(
            key=key, terminal_persona=persona.public_hex, genesis_id=self.gen) if org == ORG else None)
        _authority.forget()

    def provision(self) -> int:
        """The production provisioning call, run as the acting member's
        dashboard (the same call admission and sign-in repair make)."""
        from tools.dashboard import unlock_routes

        held_cache = dict(unlock_routes._VAULT_CACHE)
        unlock_routes._VAULT_CACHE.clear()
        unlock_routes._VAULT_CACHE["cache"] = self.cache
        original = (unlock_routes._agent_delegate, unlock_routes._fold_for)
        unlock_routes._agent_delegate = lambda org: self.principals[self.actor.public_hex]["delegate"]
        unlock_routes._fold_for = lambda slug: _ledger_provider(self)(ORG_VAULT_AUDITED_SET_ID, slug)
        try:
            return unlock_routes.provision_organization_members(ORG)
        finally:
            unlock_routes._agent_delegate, unlock_routes._fold_for = original
            unlock_routes._VAULT_CACHE.clear()
            unlock_routes._VAULT_CACHE.update(held_cache)

    # -- the secured layer (what the member's browser does) -------------------

    def _recipients(self, audience):
        fold = self.fold()
        members = _layer._audience_members(fold, audience)
        return [PublishedRecipient(m.persona, ORGANIZATION_PERSONA_RECIPIENT, _layer._recipient(m))
                for m in members.values() if _layer._recipient(m)]

    def _publish_generation(self, audience, gen_id, class_key, minted_at):
        generation = _mint_generation(ORGANIZATION_POLICY, self._recipients(audience),
                                      audience, gen_id, class_key).to_dict()
        row = {"frontier": self.frontier(), "minted_at": minted_at,
               "sealing_public_key": generation["sealing_public_key"],
               "wraps": generation["wraps"]}
        pending = _ops.prepare_persona_write(CLASS_GENERATION_SET_ID, 1, f"{audience}:{gen_id}",
                                             row, org=ORG)
        return _ops.commit_persona_write(pending, sign_record(self.actor, pending.record))

    def reconcile(self):
        """The acting member's browser after a membership change
        (secured-layer.js reconcileAudiences): for each audience, mint the
        first generation, extend the current one to a newcomer, or cycle it
        when it still wraps someone who has left."""
        audiences = [self.gen] + sorted(self.fold().groups)
        for audience in audiences:
            expected = {r.factor_id for r in self._recipients(audience)}
            gens = self.generations.setdefault(audience, [])
            valid = _layer._valid_generations(ORG, _layer._ledger_fold_at(ORG)).get(audience)
            current = valid[-1][2] if valid else None
            wrapped = {w["factor_id"] for w in current["wraps"]} if current else set()
            if not expected or wrapped == expected:
                continue
            if current is None or wrapped - expected:            # first, or cycle
                gen_id = f"gen-{len(gens) + 1:02d}"
                key = _os.urandom(32)
                minted_at = f"2026-11-01T{10 + len(gens):02d}:00:00Z"
                gens.append(gen_id)
                self.class_keys[(audience, gen_id)] = (key, minted_at)
            else:                                                 # extend
                gen_id = gens[-1]
            key, minted_at = self.class_keys[(audience, gen_id)]
            self._publish_generation(audience, gen_id, key, minted_at)

    # -- writes --------------------------------------------------------------

    def write_audited(self, key, value, group=None):
        return _ops.write_by_key(ORG_VAULT_AUDITED_SET_ID, 1, key, {"value": value},
                                 org=ORG, vault_group_id=group)

    def write_secured(self, key, value, group=None):
        pending = _ops.prepare_persona_write(ORG_VAULT_SECURED_SET_ID, 1, key, {"value": value},
                                             org=ORG, vault_group_id=group)
        return _ops.commit_persona_write(pending, sign_record(self.actor, pending.record))

    def locator(self, set_id, key):
        conn = _sqlite3.connect(org_ledger_db_path(ORG))
        try:
            row = conn.execute(
                "SELECT payload FROM settings WHERE set_id=? AND key=? "
                "AND supersedes IS NULL AND excludes IS NULL", (set_id, key)).fetchone()
        finally:
            conn.close()
        return None if row is None else _json.loads(row[0])

    def revision(self, set_id, key):
        """The live row's locator, kept so a later step can open an older revision."""
        return self.locator(set_id, key)

    # -- the member's personal secret (the control) ---------------------------

    def write_personal(self, persona, key, value):
        """*persona*'s own personal audited secret, in the personal store."""
        from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION
        from tools.vault.personal_object import derive_delegate_audited_recipient
        from tools.vault.store import VaultStore

        private_hex, public_hex = derive_delegate_audited_recipient(
            self.principals[persona.public_hex]["anchor"])
        with VaultStore(_scoped_db(VAULT_AUDITED_SET_ID, None)) as store:
            store.put_delegate_audited_recipient(public_hex)
        self.principals[persona.public_hex]["personal_key"] = private_hex
        return _ops.add_setting(VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION, key,
                                {"value": value}, org=None)

    def reads_personal(self, persona, key):
        from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID

        _ops.set_personal_delegate_audited_key(self.principals[persona.public_hex]["personal_key"])
        try:
            [member] = [m for m in _ops.read_set(VAULT_AUDITED_SET_ID, org=None,
                                                 key_equals=key).members if m.key == key]
            return None if member.payload is None else member.payload["value"]
        finally:
            _ops.set_personal_delegate_audited_key(None)

    # -- opening as a member --------------------------------------------------

    def _control(self, persona, set_id):
        with KeyControlStore(_scoped_db(set_id, ORG)) as kc:
            gens = open_generation_keys(self.principals[persona.public_hex]["kem_private"],
                                        kc.accepted_grants(), kc.states)
        cache = VaultKeyCache()
        for state_id, generation_key in gens.items():
            cache.add(state_id, generation_key)
        return build_key_holder(cache)(set_id=set_id, org=ORG)

    def opens_audited(self, persona, locator):
        """What *persona* reads at an audited *locator* with their own grants, or None."""
        control = self._control(persona, ORG_VAULT_AUDITED_SET_ID)
        try:
            return open_revision(locator, holdings=control.holdings,
                                 content_store=control.content_store)["value"]
        except Exception:  # noqa: BLE001 — no grant, no read
            return None

    def opens_secured(self, persona, locator, *, storage_of=None):
        """What *persona* opens at a secured *locator*: storage grants for the
        sealed revision, then the class key from their own ORG persona anchor
        (their root unlock). None when either is missing. *storage_of* lends
        another member's storage grants, so the class layer is judged alone."""
        control = self._control(storage_of or persona, ORG_VAULT_SECURED_SET_ID)
        try:
            sealed = open_revision_for_member(locator, holdings=control.holdings,
                                              content_store=control.content_store)
            ref = parse_locator(locator)
            record = _layer.current_class(ORG, sealed.policy_class_id)
            cek = open_cek(record, {persona.public_hex: self.principals[persona.public_hex]["anchor"]},
                           sealed.sealed_cek, genesis_id=ref["genesis_id"],
                           setting_name=ref["object_id"], required_policy=ORGANIZATION_POLICY)
            return open_revision(locator, holdings=control.holdings,
                                 content_store=control.content_store, content_key=cek)["value"]
        except Exception:  # noqa: BLE001 — no grant or no wrap, no open
            return None


def _refused(call, *args, **kwargs):
    """The refusal's reason: the write API's signer reason, or ``"storage"``
    when the storage layer refuses to seal into a domain the author is not a
    member of (before any row is signed)."""
    from tools.network.storagekit.acceptance import AuthorityError

    try:
        call(*args, **kwargs)
    except _ops.SettingsSignerRefused as refused:
        return refused.reason
    except AuthorityError:
        return "storage"
    raise AssertionError(f"{call.__name__} was not refused")


def run_lifecycle(org: LifecycleOrg) -> dict:
    """The one scenario (graph://52d41773-fb9 §8; bead auto-r2lpw.13): O the
    founder and owner, never in the group; members A, B, C. Each assertion
    names its Appendix A row. Returns the members, for a layer's own checks."""
    o = org.admit(role="owner", seed_index=10)
    a, b = org.admit(seed_index=20), org.admit(seed_index=30)
    org.act_as(a)
    group = org.charter(a, "pair", [a, b])
    org.reconcile()

    def wraps(audience):
        valid = _layer._valid_generations(ORG, _layer._ledger_fold_at(ORG))[audience]
        return {w["factor_id"] for w in valid[-1][2]["wraps"]}

    # S1: each audience's first generation wraps exactly its members.
    assert wraps(org.gen) == {o.public_hex, a.public_hex, b.public_hex}
    assert wraps(group) == {a.public_hex, b.public_hex}

    # A writes every kind of secret (rows 3, 8): audited and secured for the
    # organization, audited and secured for the group, and a personal one.
    org.write_audited("org.audited", "o-1")
    org.write_secured("org.secured", "s-1")
    org.write_audited("pair.audited", "ga-1", group)
    org.write_secured("pair.secured", "gs-1", group)
    org.write_personal(a, "a.personal", "p-1")
    loc = {k: org.locator(s, k) for s, k in (
        (ORG_VAULT_AUDITED_SET_ID, "org.audited"), (ORG_VAULT_SECURED_SET_ID, "org.secured"),
        (ORG_VAULT_AUDITED_SET_ID, "pair.audited"), (ORG_VAULT_SECURED_SET_ID, "pair.secured"))}

    def personal_unaffected():                                 # row 9, at every step
        assert org.reads_personal(a, "a.personal") == "p-1"

    # M1, S4: each member opens what its audiences hold, with its own factor.
    for m in (o, a, b):
        assert org.opens_audited(m, loc["org.audited"]) == "o-1"
        assert org.opens_secured(m, loc["org.secured"]) == "s-1"
    for m in (a, b):
        assert org.opens_audited(m, loc["pair.audited"]) == "ga-1"
        assert org.opens_secured(m, loc["pair.secured"]) == "gs-1"
    assert org.opens_audited(o, loc["pair.audited"]) is None          # O is not in the group
    assert org.opens_secured(o, loc["pair.secured"]) is None
    personal_unaffected()

    # Admit C. A's dashboard provisions and A's browser extends (M2, S5:
    # history FULL, row 10).
    c = org.admit(seed_index=40)
    org.act_as(a)
    assert org.provision() >= 1
    org.reconcile()
    assert c.public_hex in wraps(org.gen) and c.public_hex not in wraps(group)
    assert org.opens_audited(c, loc["org.audited"]) == "o-1"
    assert org.opens_secured(c, loc["org.secured"]) == "s-1"
    # S9: C, a current member outside the group, opens nothing of the group's
    # and cannot write to it (row 11, A3).
    assert org.opens_audited(c, loc["pair.audited"]) is None
    assert org.opens_secured(c, loc["pair.secured"]) is None
    org.act_as(c)
    not_member = _authority.REFUSED_NOT_AUDIENCE
    # Re-addressed to the organization, the seal succeeds and the write API's
    # rule refuses by the held row's audience; sealed into the group's own
    # domain, storage refuses C first.
    assert _refused(org.write_audited, "pair.audited", "c-1") == not_member
    assert _refused(org.write_secured, "pair.secured", "c-1") == not_member
    assert _refused(org.write_secured, "pair.secured", "c-1", group) == "storage"
    assert _refused(org.write_audited, "pair.new", "c-1", group) == "storage"
    assert org.opens_audited(b, org.locator(ORG_VAULT_AUDITED_SET_ID, "pair.audited")) == "ga-1"
    personal_unaffected()

    # M3: A seals more; the newcomer reads it.
    org.act_as(a)
    org.write_audited("org.later", "o-2")
    assert org.opens_audited(c, org.locator(ORG_VAULT_AUDITED_SET_ID, "org.later")) == "o-2"

    # M10: A adds a machine. Its dashboard writes with its own delegate, and
    # A, on either machine, and the other members read.
    machine = org.add_machine(a)
    org.act_as(a, machine)
    org.write_audited("org.from-machine", "m-1")
    at = org.locator(ORG_VAULT_AUDITED_SET_ID, "org.from-machine")
    assert all(org.opens_audited(m, at) == "m-1" for m in (o, a, b, c))
    personal_unaffected()

    # Remove B (rows 12, 13). A's browser cycles the generations that still
    # wrap B, and A reseals and writes new secrets.
    org.remove(b)
    org.act_as(a)
    org.reconcile()
    assert b.public_hex not in wraps(org.gen) | wraps(group)
    org.write_audited("org.audited", "o-1b")
    org.write_secured("org.secured", "s-1b")
    org.write_audited("pair.audited", "ga-1b", group)
    org.write_secured("pair.secured", "gs-1b", group)
    org.write_secured("pair.new", "gn-1", group)
    after = {k: org.locator(s, k) for s, k in (
        (ORG_VAULT_AUDITED_SET_ID, "org.audited"), (ORG_VAULT_SECURED_SET_ID, "org.secured"),
        (ORG_VAULT_AUDITED_SET_ID, "pair.audited"), (ORG_VAULT_SECURED_SET_ID, "pair.secured"),
        (ORG_VAULT_SECURED_SET_ID, "pair.new"))}
    # M4, M5, S6, S9: B opens no resealed or new revision; A opens all.
    for name, at in after.items():
        opens = org.opens_secured if "secured" in name or name == "pair.new" else org.opens_audited
        assert opens(b, at) is None, name
        assert opens(a, at) is not None, name
    # S6, the class layer alone: even with storage access (A's grants), B's
    # own factor opens no secured revision sealed after the cycle, while it
    # still opens one sealed before it.
    for name in ("org.secured", "pair.secured", "pair.new"):
        assert org.opens_secured(b, after[name], storage_of=a) is None, name
    assert org.opens_secured(b, loc["pair.secured"], storage_of=a) == "gs-1"
    # M6, row 14: what B held before the removal still opens for B.
    assert org.opens_audited(b, loc["org.audited"]) == "o-1"
    assert org.opens_secured(b, loc["pair.secured"]) == "gs-1"
    personal_unaffected()

    # Re-admit B (row 15, M8): B is back in the group (its events still name
    # B), and after provisioning and extension opens everything, including
    # what was sealed while B was away.
    org.readmit(b)
    org.act_as(a)
    assert org.provision() >= 1
    org.reconcile()
    assert b.public_hex in wraps(group)
    for name, at in after.items():
        opens = org.opens_secured if "secured" in name or name == "pair.new" else org.opens_audited
        assert opens(b, at) is not None, name
    personal_unaffected()

    # Row 16 / M9 (B rotates its member credential and re-wraps) waits for
    # auto-biqme, by the coordinator's ruling of 2026-11-01.

    # Remove A and B: the group is orphaned (row 17, M11, S11). A non-owner
    # cannot delete its secrets; O, the owner outside the group, can.
    org.remove(a)
    org.remove(b)
    assert _groups.group_orphaned(org.fold(), group)
    rows = {k: _ops._existing_base_id(s, 1, k, ORG) for s, k in (
        (ORG_VAULT_AUDITED_SET_ID, "pair.audited"), (ORG_VAULT_SECURED_SET_ID, "pair.secured"),
        (ORG_VAULT_SECURED_SET_ID, "pair.new"))}
    org.act_as(c)
    assert _refused(_ops.remove_setting, rows["pair.audited"], org=ORG) \
        == _authority.REFUSED_ORPHAN_NOT_OWNER
    org.act_as(o)
    for row_id in rows.values():
        _ops.remove_setting(row_id, org=ORG)
    assert all(org.locator(s, k) is None for s, k in (
        (ORG_VAULT_AUDITED_SET_ID, "pair.audited"), (ORG_VAULT_SECURED_SET_ID, "pair.secured")))
    personal_unaffected()
    return {"o": o, "a": a, "b": b, "c": c, "group": group}
