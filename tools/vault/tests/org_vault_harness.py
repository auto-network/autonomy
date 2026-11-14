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
from tools.vault.key_holder import (  # noqa: E402
    VaultKeyCache, _scoped_db, build_key_holder, register_key_holder,
)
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
# production paths:
#   - production founding (the founder derived from a root seed);
#   - settings_ops writes, signed by a member's storage delegate for audited
#     secrets and by the member's persona for secured ones;
#   - the production sealer and provisioning;
#   - each member's dashboard unlocking its own grants;
#   - the real key holder, and policy_class.open_cek with the member's ORG
#     persona anchor.
# Secured-layer generations are minted, extended and cycled by the browser's
# own module (secured-layer.js, run through node) against the real vault
# routes served on a local port. The ledger is the testkit Sim, continued from
# the founded ledger and synced into the organization's own store, so the
# write API and the secured layer judge against it (graph://52d41773-fb9 §8).

import json as _json  # noqa: E402
import os as _os  # noqa: E402
import socket as _socket  # noqa: E402
import sqlite3 as _sqlite3  # noqa: E402
import subprocess as _subprocess  # noqa: E402
import threading as _threading  # noqa: E402
import time as _time  # noqa: E402

from tools.graph import settings_ops as _ops  # noqa: E402
from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID  # noqa: E402
from tools.graph.schemas.vault_credential import (  # noqa: E402
    ORG_VAULT_AUDITED_SET_ID,
    ORG_VAULT_SECURED_SET_ID,
)
from tools.network.idkit import KeyPair  # noqa: E402
from tools.network.idkit.persona import derive_persona  # noqa: E402
from tools.network.ledger.found import found_org_ledger  # noqa: E402
from tools.network.ledger.ledger import Ledger  # noqa: E402
from tools.network.ledger.projections import organization_content_domain_id  # noqa: E402
from tools.network.ledger.store import LedgerStore, org_ledger_db_path  # noqa: E402
from tools.network.ledger.tests.conftest import Sim  # noqa: E402
from tools.network.settingskit import authority as _authority  # noqa: E402
from tools.network.settingskit.envelope import sign_record  # noqa: E402
from tools.network.storagekit import credentials as _credentials  # noqa: E402
from tools.network.storagekit import groups as _groups  # noqa: E402
from tools.network.storagekit import storage_delegate_scopes  # noqa: E402
from tools.vault import org_secured_layer as _layer  # noqa: E402
from tools.vault.key_sealer import PrivateWriter, build_vault_sealer  # noqa: E402
from tools.vault.policy_class import ORGANIZATION_POLICY, open_cek  # noqa: E402
from tools.vault.root_anchor import (  # noqa: E402
    create_org_persona_anchor,
    open_root_anchor,
    org_persona_anchor_id,
    org_persona_class_recipient,
)
from tools.vault.storage_object import open_revision_for_member, parse_locator  # noqa: E402

LIFECYCLE_ORG_UUID = "11111111-1111-4111-8111-111111111111"
_T0 = 1_700_000_000_000
_HLC0 = (_T0, 0)
_REPO = Path(__file__).resolve().parents[3]
_RECONCILE_VECTOR = (_REPO / "tools/dashboard/static/js/ceremony/node/"
                     "secured-layer-reconcile-vector.mjs")
_GENERATION_FIELDS = {"class_id", "gen_id", "frontier", "minted_at", "sealing_public_key", "wraps"}
_WRAP_FIELDS = {"factor_id", "factor_type", "role", "public_key", "wrapped"}


class _Recorder:
    """ASGI middleware: every request body the dashboard routes receive."""

    def __init__(self, app, sink):
        self.app, self.sink = app, sink

    async def __call__(self, scope, receive, send):
        async def recorded():
            message = await receive()
            if message["type"] == "http.request":
                self.sink.append((scope.get("path"), message.get("body", b"")))
            return message
        await self.app(scope, recorded if scope["type"] == "http" else receive, send)


class LifecycleOrg(World):
    """A founded organization, on disk, whose members act through their own
    dashboard: a storage delegate, a key cache unlocked from their own
    grants, and their persona. Built on the storagekit ``World`` seams
    (``fold``, ``ancestry``, ``frontier``, ``remove``).

    ``on_membership(org, persona, admitted)`` runs after the founding and
    after every admission, re-admission and removal, so a layer can check
    its own view of membership (L3: the registry admits or refuses that
    member)."""

    def __init__(self, tmp_path, monkeypatch, *, org_uuid=LIFECYCLE_ORG_UUID, on_membership=None,
                 legacy_founder=False):
        from tools.graph.db import GraphDB

        orgs = tmp_path / "orgs"
        orgs.mkdir(parents=True, exist_ok=True)
        GraphDB.close_all_pooled()
        GraphDB.create_org_db("personal", type_="personal", path=orgs / "personal.db").close()
        GraphDB.create_org_db(ORG, root=orgs, org_id=org_uuid).close()
        self.principals, self.claims, self.snapshots, self.feed = {}, {}, {}, []
        self.on_membership = on_membership or (lambda org, persona, admitted: None)
        self.dashboards: dict = {}           # persona -> its own dashboard's key cache
        self.views: dict = {}                # persona -> its own dashboard's private view
        self.random_seen: list = []          # every 32-byte value the browser drew
        self.bodies: list = []               # every request body the routes received
        self._monkeypatch = monkeypatch
        self._tmp = tmp_path
        self._machine = "founder"
        self.founder = self._found(org_uuid, legacy=legacy_founder)
        self.sim.role_define(self.sim.root, "member", scope_set=[*self.scopes, "link:publish"],
                             requires="self")
        self._serve_routes()
        self._changed(self.founder, True)

    # -- founding and membership -------------------------------------------------

    @staticmethod
    def _identity(seed, genesis_id):
        """A member's root-derived identity in the organization *genesis_id*:
        the persona, the ORG persona class anchor (sealed to the root) and
        the anchor's seed."""
        root = KeyPair.from_private_hex(seed.hex())
        anchor, anchor_seed = create_org_persona_anchor(
            root, genesis_id=genesis_id, created_at="2026-11-01T00:00:00Z")
        assert open_root_anchor(anchor, seed) == anchor_seed
        return derive_persona(seed, genesis_id), anchor, anchor_seed

    def _found(self, org_uuid, legacy=False):
        """Production founding, with the founder's root seed, then the Sim
        continued from that ledger. The founder's claim carries a version-2
        credential naming its ORG persona class recipient, from the anchor
        minted for the new genesis (auto-j7zm6), as every member's does.

        *legacy*: founded as every organization was before auto-j7zm6: a
        version-1 credential and no ORG persona anchor at all. ``"none"``:
        founded before claims carried a credential at all (the credential-free
        founding): the claim has none, and the founder's counter-0
        credential lives only in key control, as sign-in provisioning
        publishes it (``signon_preparation.organization_encryption_recovery``:
        authority heads the genesis, the genesis HLC)."""
        from tools.network.ledger import found as _found_mod

        seed, org_root = _os.urandom(32), KeyPair.generate()
        minted = {}

        def recipient(genesis_id):
            minted["identity"] = self._identity(seed, genesis_id)
            return org_persona_class_recipient(minted["identity"][2])[1]

        with LedgerStore(org_ledger_db_path(ORG)) as store, self._monkeypatch.context() as mp:
            if legacy:
                mp.setattr(_found_mod, "_recipient", lambda _r, genesis_id: None)
            founded = found_org_ledger(store, org_id=org_uuid, org_root=org_root,
                                       personal_root_seed=seed, now=_T0,
                                       org_persona_recipient=recipient,
                                       kem_seed=None if legacy == "none"
                                       else _credentials.derive_kem_seed(seed))
            events = store.events()
            genesis_hlc = store.get(founded.genesis_id).hlc.to_list()
        credential, kem_private = founded.kem_credential, founded.kem_private_key
        if legacy == "none":
            assert credential is None
            persona = derive_persona(seed, founded.genesis_id)
            provisioned, kem_private = _credentials.build(
                persona, founded.genesis_id, _credentials.derive_kem_seed(seed),
                [founded.genesis_id], tuple(genesis_hlc))
            credential = provisioned.to_dict()
            minted["identity"] = (persona, None, None)
        elif legacy:
            assert credential["version"] == 1
            minted["identity"] = (derive_persona(seed, founded.genesis_id), None, None)
        self.sim = sim = Sim.__new__(Sim)
        sim.root, sim.ledger, sim._ts, sim.recovery_key = org_root, Ledger(), _T0 + 10_000, None
        sim.ledger.ingest(events)
        sim.genesis_id = self.gen = founded.genesis_id
        self.dom = organization_content_domain_id(self.gen)
        self.scopes = storage_delegate_scopes(self.dom)
        founder, anchor, anchor_seed = minted["identity"]
        assert founder.public_hex == founded.founder_persona_pub
        self.principals[founder.public_hex] = {
            "keypair": founder, "credential": credential,
            "kem_private": kem_private, "held": {}, "seed": seed,
            "anchor": anchor, "anchor_seed": anchor_seed, "role": "owner",
        }
        self.claims[founder.public_hex] = founded.founder_claim_id
        self._delegate(founder)
        return founder

    def _delegate(self, persona):
        delegate = KeyPair.generate()
        self.sim.delegate(persona, delegate, self.scopes, ttl=10 ** 12)
        self.principals[persona.public_hex]["delegate"] = delegate
        with KeyControlStore(_scoped_db(ORG_VAULT_AUDITED_SET_ID, ORG)) as kc:
            kc.accept_credential(self.principals[persona.public_hex]["credential"])
        return delegate

    def admit(self, role: str = "member", seed_index: int = 0, *, legacy=False) -> KeyPair:
        """Invite and claim; the claim carries the member's version-2
        credential, which publishes its ORG persona class recipient. With
        *legacy*, a version-1 credential and no ORG persona anchor, as every
        member admitted before auto-j7zm6 holds."""
        seed = _os.urandom(32)
        if legacy:
            persona, anchor, anchor_seed = derive_persona(seed, self.gen), None, None
        else:
            persona, anchor, anchor_seed = self._identity(seed, self.gen)
        credential, kem_private = _credentials.build(
            persona, self.gen, _credentials.derive_kem_seed(seed), [self.gen], _HLC0,
            org_persona_class_recipient=None if legacy
            else org_persona_class_recipient(anchor_seed)[1])
        self.principals[persona.public_hex] = {
            "keypair": persona, "credential": credential.to_dict(), "kem_private": kem_private,
            "held": {}, "seed": seed, "anchor": anchor, "anchor_seed": anchor_seed, "role": role,
        }
        self._claim(persona)
        self._delegate(persona)
        self._changed(persona, True)
        return persona

    def _claim(self, persona):
        p = self.principals[persona.public_hex]
        # Key-bound to the persona, which signs its own claim (auto-q9f2v).
        invite = self.sim.invite(self.sim.root, p["role"], invite_key=persona)
        claim = self.sim.emit(persona, {
            "type": "member.claim", "invite_ref": invite, "persona_pub": persona.public_hex,
            "profile": {}, "approvals": [], "kem_credential": p["credential"],
        })
        assert self.fold().valid.get(claim), self.fold().reasons.get(claim)
        self.claims[persona.public_hex] = claim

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

    def charter_private(self, author, name, members, *, hlc=_HLC0):
        """*author* (acting) charters a PRIVATE group: the signed charter is
        sealed into the envelope pool from the author's dashboard, as the
        Central ceremony will (B6). Returns the charter. The group id derives
        from the charter, so a second charter of one name needs its own *hlc*
        (the browser's is its clock)."""
        charter = _groups.create_charter(author, name, [author.public_hex],
                                         [m.public_hex for m in members], hlc)
        self._emit_private(author, charter)
        return charter

    def group_change(self, author, charter, op, subject):
        """*author* (acting) signs a private group add or remove into the pool;
        a removal is followed by the remover's rewrite of the group, as the
        dashboard runs it after the removal (graph://cf0d6b23-7ee)."""
        self._emit_private(author, _groups.make_group_event(
            author, charter, op, subject.public_hex, (self.sim.next_ts(), 0)))
        if op == "remove":
            self.view.rewrite_group(charter.group_id, self._author, self.cache)

    def _emit_private(self, author, record):
        from tools.network.ledger.events import make_event
        from tools.network.ledger.hlc import HLC

        self.view.refresh()
        # What the dashboard's sign step hands out (PrivateView.event_parents):
        # the organization's heads, plus the group's own for an add or remove.
        group_id = getattr(record, "charter_id", None) if getattr(record, "op", None) else None
        parents = set(self.view.event_parents(group_id))
        # Past every parent's HLC, as a ledger event must be (content entries
        # carry their writer's clock).
        newest = max((self.view.events[p].hlc if p in self.view.events
                      else self.sim.ledger.get(p).hlc for p in parents),
                     key=lambda h: (h.ts, h.count), default=HLC(0))
        event = make_event(author, _groups.ledger_payload(record), parents,
                           newest.tick(self.sim.next_ts()))
        self.view.emit_event(event, self._author)

    def write_group(self, tier, key, value, group):
        """The acting dashboard writes *value* into private *group* through
        the write API (``write_by_key``; a secured row signed by the member's
        persona in their browser). Returns the live row's storage state."""
        write = self.write_audited if tier == "audited" else self.write_secured
        write(key, value, group=group)
        set_id = ORG_VAULT_AUDITED_SET_ID if tier == "audited" else ORG_VAULT_SECURED_SET_ID
        return self.view.get(self.cache, set_id, key).header.storage_state_id

    def replicated_counts(self) -> dict:
        """Rows of the replicated key-control and content tables."""
        from tools.vault.db_content_store import DbContentStore

        with KeyControlStore(org_ledger_db_path(ORG)), DbContentStore(org_ledger_db_path(ORG)):
            pass  # both create their tables on open
        conn = _sqlite3.connect(org_ledger_db_path(ORG))
        try:
            return {t: conn.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in (
                "keycontrol_state", "keycontrol_grant", "keycontrol_bridge",
                "vault_content_objects", "vault_content_bodies")}
        finally:
            conn.close()

    def charter_retired(self, author, members) -> str:
        """A PUBLIC charter by *author* on the organization ledger: residue of
        the retired public placement (graph://912cc9da-fb3 §2g). Returns its
        group id."""
        charter = retired_public_charter(author, "legacy-public", members)
        self.sim.emit(author, _groups.ledger_payload(charter))
        self.sync()
        return charter.group_id

    def write_residue(self, author, key, value, members) -> str:
        """The residue of the retired public placement, as it lies on every
        replica: a public charter (:meth:`charter_retired`) and an
        organization-store row *key* (written by the acting member) whose
        locator names that group's content domain. Returns the public
        group's id."""
        group_id = self.charter_retired(author, members)
        self.write_audited(key, value)
        locator = self.locator(ORG_VAULT_AUDITED_SET_ID, key)
        foreign = with_domain(locator, _groups.group_content_domain_id(self.gen, group_id))
        conn = _sqlite3.connect(org_ledger_db_path(ORG))
        try:
            conn.execute("UPDATE settings SET payload=? WHERE set_id=? AND key=?",
                         (_json.dumps(foreign), ORG_VAULT_AUDITED_SET_ID, key))
            conn.commit()
        finally:
            conn.close()
        return group_id

    def sync(self):
        """Append every ledger event the organization's store does not hold."""
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            store.append_bundle(list(self.sim.ledger.events()))
        _authority.forget()

    def pull(self):
        """The Sim takes every event a route appended to the organization's
        store (a member's ``member.credential``); returns the Sim's ledger,
        which is what production's ``public_ledger(org)`` reads."""
        with LedgerStore(org_ledger_db_path(ORG)) as store:
            self.sim.ledger.ingest(store.events())
        _authority.forget()
        return self.sim.ledger

    def _changed(self, persona, admitted):
        self.sync()
        self.on_membership(self, persona, admitted)

    # -- each member's dashboard ---------------------------------------------------

    def unlock(self, persona, delegate=None):
        """*persona*'s dashboard unlocks: its key cache holds exactly the
        generation keys its own grants open. Returns that cache."""
        cache = VaultKeyCache()
        with KeyControlStore(_scoped_db(ORG_VAULT_AUDITED_SET_ID, ORG)) as kc:
            keys = open_generation_keys(self.principals[persona.public_hex]["kem_private"],
                                        kc.accepted_grants(), kc.states)
        for state_id, generation_key in keys.items():
            cache.add(state_id, generation_key)
        self.dashboards[(persona.public_hex, delegate)] = cache
        return cache

    def act_as(self, persona, delegate=None, *, unlock=True):
        """This process is now *persona*'s dashboard (or, with *delegate*,
        another of the member's machines): its signing context and its sealer
        over its own key cache, unlocked afresh unless *unlock* is False."""
        self.actor = persona
        key = delegate or self.principals[persona.public_hex]["delegate"]
        cache = self.unlock(persona, delegate) if unlock or (persona.public_hex, delegate) \
            not in self.dashboards else self.dashboards[(persona.public_hex, delegate)]
        self.cache = cache
        # Its private view of the organization, rebuilt from the pool at an
        # unlock: the routes and provisioning read it from the process, and
        # sign epochs with this dashboard's storage delegate (B3).
        if unlock or (persona.public_hex, delegate) not in self.views:
            self.views[(persona.public_hex, delegate)] = self.private_view_of(persona)
            self.views[(persona.public_hex, delegate)].recover(cache)
        self.view = view = self.views[(persona.public_hex, delegate)]
        from tools.dashboard import unlock_routes

        self._monkeypatch.setitem(unlock_routes._VAULT_CACHE, "private_views", {ORG: view})
        self._monkeypatch.setattr(unlock_routes, "_agent_delegate", lambda org: self._author)
        _ops.install_signer_provider(lambda org: _ops.SigningContext(
            key=key, terminal_persona=persona.public_hex, genesis_id=self.gen) if org == ORG else None)
        _ops.set_vault_sealer(build_vault_sealer(cache, lambda org: key, _ledger_provider(self),
                                                 lambda org: view))
        self._monkeypatch.setattr(_ops, "_private_writer",
                                  PrivateWriter(cache, lambda org: key, lambda org: view))
        self._machine = self._machine_name(persona, delegate)
        self._author = key
        _authority.forget()

    @staticmethod
    def _machine_name(persona, delegate=None):
        return persona.public_hex[:16] + ("" if delegate is None else "-" + delegate.public_hex[:8])

    def private_view_of(self, persona):
        """*persona*'s sign-in view of the organization's private groups:
        built from the envelope pool with their own organization KEM key."""
        from tools.vault.private_domain import PrivateView

        p = self.principals[persona.public_hex]
        credential = p["credential"]
        kem_key_id = credential["kem_key_id"] if isinstance(credential, dict) \
            else credential.kem_key_id
        view = PrivateView(ORG, {kem_key_id: p["kem_private"]}, ledger_provider=self.pull)
        view.refresh()
        return view

    def provision(self) -> int:
        """The production provisioning call, run as the acting dashboard (the
        same call admission and sign-in repair make)."""
        from tools.dashboard import unlock_routes

        mp = self._monkeypatch
        mp.setitem(unlock_routes._VAULT_CACHE, "cache", self.cache)
        mp.setattr(unlock_routes, "_agent_delegate", lambda org: self._author)
        mp.setattr(unlock_routes, "_fold_for",
                   lambda slug: _ledger_provider(self)(ORG_VAULT_AUDITED_SET_ID, slug))
        return unlock_routes.provision_organization_members(ORG)

    # -- the secured layer: the browser's own module ---------------------------------

    def _serve_routes(self):
        """The dashboard's vault routes on a local port, as the member's
        browser reaches them; every request body is recorded (S10)."""
        import uvicorn
        from starlette.applications import Starlette
        from starlette.middleware import Middleware

        from tools.dashboard import api_auth, vault_routes

        self._monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
        app = Starlette(routes=vault_routes.ROUTES,
                        middleware=[Middleware(_Recorder, sink=self.bodies)])
        with _socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            port = probe.getsockname()[1]
        self._server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port,
                                                     log_level="warning"))
        _threading.Thread(target=self._server.run, daemon=True).start()
        deadline = _time.monotonic() + 15
        while not self._server.started:
            assert _time.monotonic() < deadline, "the vault routes did not start"
            _time.sleep(0.02)
        self.base = f"http://127.0.0.1:{port}"

    def close(self):
        self._server.should_exit = True

    def _browser(self, mode, **extra):
        from tools.dashboard import vault_routes
        from tools.vault.root_anchor import RootAnchorRecord

        p = self.principals[self.actor.public_hex]
        # The personal store's anchor routes check the acting member's root.
        root_pub = KeyPair.from_private_hex(p["seed"].hex()).public_hex
        self._monkeypatch.setattr(vault_routes, "_personal_root_pub", lambda: root_pub)
        # A member without an ORG persona anchor (legacy): the browser reads
        # the personal store's inventory, and creates one there.
        anchors = None if p["anchor"] is None else [p["anchor"].to_dict()]
        payload = {"mode": mode, "base": self.base, "seed": p["seed"].hex(), "org": ORG,
                   "anchors": anchors, **extra}
        proc = _subprocess.run(
            ["node", str(_RECONCILE_VECTOR)], cwd=_REPO, capture_output=True, text=True,
            timeout=120, env={**_os.environ, "AUTONOMY_VECTOR_INPUT": _json.dumps(payload)})
        assert proc.returncode == 0, proc.stderr
        out = _json.loads(proc.stdout.strip().splitlines()[-1])
        self.random_seen.extend(out["random"])
        self.pull()
        if p["anchor"] is None:
            # The anchor the browser created, opened as the member's root would.
            stored = vault_routes.root_anchor_inventory()["org_persona_anchors"]
            mine = [a for a in stored if a["anchor_id"] == org_persona_anchor_id(self.gen, 0)]
            if mine:
                p["anchor"] = RootAnchorRecord.from_dict(mine[0])
                p["anchor_seed"] = open_root_anchor(p["anchor"], p["seed"])
        current = self.fold().members[self.actor.public_hex].kem_credential
        if current is not None:
            p["credential"] = current
        return out["result"]

    def ensure_generation(self, audience):
        """The acting member's browser at a first secured deposit to *audience*."""
        return self._browser("ensure", audienceId=audience)

    def reconcile(self):
        """The acting member's browser at an unlock after a membership change."""
        return self._browser("reconcile")

    def custody_violations(self):
        """S10, dashboard side: request bodies the routes received that carry
        a root seed, an anchor seed, a recipient private key, a KEM private
        key or a class key, or a generation row with a field beyond its
        schema's. Empty when the dashboard was handed none of them."""
        secrets = set(self.random_seen)
        for p in self.principals.values():
            secrets.update({p["seed"].hex(), p["kem_private"]})
            if p["anchor_seed"] is not None:
                secrets.update({p["anchor_seed"].hex(),
                                org_persona_class_recipient(p["anchor_seed"])[0]})
        found = []
        for path, body in self.bodies:
            text = body.decode("utf-8", "replace")
            found += [(path, "secret") for s in secrets if s and s in text]
            record = _json.loads(text).get("record") if text.startswith("{") else None
            if isinstance(record, dict) and (set(record) - _GENERATION_FIELDS or any(
                    set(w) - _WRAP_FIELDS for w in record.get("wraps", []))):
                found.append((path, "field"))
        return found

    def _generations(self):
        """Every audience's valid generations, as the acting dashboard sees
        them: the organization's rows and its private view's."""
        self.view.refresh()
        return _layer._valid_generations(ORG, self.view.seams()[1], self.view)

    def newest_generation(self, audience):
        """The gen_id of the audience's newest valid generation."""
        return self._generations()[audience][-1][0]

    def wraps(self, audience, gen_id=None):
        """The factor ids the audience's newest valid generation wraps, or
        generation *gen_id*'s."""
        valid = self._generations()[audience]
        row = valid[-1][2] if gen_id is None else next(r for g, _m, r in valid if g == gen_id)
        return {w["factor_id"] for w in row["wraps"]}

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

    # -- the member's personal secret (the control) ---------------------------

    def write_personal(self, persona, key, value):
        """*persona*'s own personal audited secret, in the personal store."""
        from tools.graph.schemas.vault_credential import VAULT_AUDITED_SET_ID, VAULT_CREDENTIAL_REVISION
        from tools.vault.personal_object import derive_delegate_audited_recipient
        from tools.vault.store import VaultStore

        private_hex, public_hex = derive_delegate_audited_recipient(
            self.principals[persona.public_hex]["seed"])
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

    def releases(self, cache, set_id, key):
        """What a dashboard whose key cache is *cache* releases for *key*
        through the production read path: ``settings_ops.read_set`` over the
        key holder registered on that cache, which reads it live. Returns
        ``(value, failure_reason)``."""
        self._monkeypatch.setattr(_ops, "_vault_key_holder", _ops._vault_key_holder)
        register_key_holder(cache)
        [member] = [m for m in _ops.read_set(set_id, org=ORG, key_equals=key).members
                    if m.key == key]
        if member.vault_error is not None:
            return None, member.vault_error.reason
        return member.payload["value"], None

    # -- opening as a member --------------------------------------------------

    def _control(self, persona, set_id):
        """*persona*'s holder after a fresh sign-in: the organization's grants
        and its private view's, opened with its own KEM key. Returns
        ``(control, view)``."""
        with KeyControlStore(_scoped_db(set_id, ORG)) as kc:
            gens = open_generation_keys(self.principals[persona.public_hex]["kem_private"],
                                        kc.accepted_grants(), kc.states)
        cache = VaultKeyCache()
        for state_id, generation_key in gens.items():
            cache.add(state_id, generation_key)
        view = self.private_view_of(persona)
        view.recover(cache)
        return build_key_holder(cache, private_view_provider=lambda org: view)(
            set_id=set_id, org=ORG), view

    def reads_group(self, persona, key, *, secured=False, set_id=None):
        """What *persona* reads of the live private row *key* after a fresh
        sign-in, judged by their own dashboard (``PrivateView.get``), or None.
        A secured row is opened with their own root unlock's anchor seed."""
        from tools.vault.storage_object import open_secured_envelope

        set_id = set_id or (ORG_VAULT_SECURED_SET_ID if secured else ORG_VAULT_AUDITED_SET_ID)
        control, view = self._control(persona, set_id)
        cache = VaultKeyCache()
        cache.load(dict(control.holdings.secrets))
        machine, self._machine = self._machine, self._machine_name(persona)
        try:
            row = view.get(cache, set_id, key)
        finally:
            self._machine = machine
        if row is None:
            return None
        if not secured:
            return row.value()["value"]
        sealed, _body = row.value()
        try:
            record = _layer.current_class(ORG, sealed.policy_class_id, view=view)
            cek = open_cek(record, {persona.public_hex: self.principals[persona.public_hex]
                                    ["anchor_seed"]}, sealed.sealed_cek,
                           genesis_id=row.header.genesis_id, setting_name=row.header.object_id,
                           required_policy=ORGANIZATION_POLICY)
            return open_secured_envelope(row.payload["body"], row.header, cek)["value"]
        except Exception:  # noqa: BLE001 — no wrap, no open
            return None

    def org_vault_rows(self) -> int:
        """Rows of the organization's own vault sets in its store."""
        conn = _sqlite3.connect(org_ledger_db_path(ORG))
        try:
            return conn.execute(
                "SELECT count(*) FROM settings WHERE set_id IN (?, ?)",
                (ORG_VAULT_AUDITED_SET_ID, ORG_VAULT_SECURED_SET_ID)).fetchone()[0]
        finally:
            conn.close()

    def opens_audited(self, persona, locator):
        """What *persona* reads at an audited *locator* with their own grants, or None."""
        control, _view = self._control(persona, ORG_VAULT_AUDITED_SET_ID)
        try:
            return open_revision(locator, holdings=control.holdings,
                                 content_store=control.content_store)["value"]
        except Exception:  # noqa: BLE001 — no grant, no read
            return None

    def opens_secured(self, persona, locator, *, storage_of=None, anchor_seed=None, record=None):
        """What *persona* opens at a secured *locator*: storage grants for the
        sealed revision, then the class key from their ORG persona anchor seed
        (their root unlock opens it). None when either is missing.
        *storage_of* lends another member's storage grants, so the class
        layer is judged alone; *anchor_seed* is the seed a given root unlock
        opened (S7); *record* is a class record the member kept from earlier,
        instead of the audience's current one (S6)."""
        control, view = self._control(storage_of or persona, ORG_VAULT_SECURED_SET_ID)
        seed = anchor_seed or self.principals[persona.public_hex]["anchor_seed"]
        try:
            sealed = open_revision_for_member(locator, holdings=control.holdings,
                                              content_store=control.content_store)
            ref = parse_locator(locator)
            record = record or _layer.current_class(ORG, sealed.policy_class_id, view=view)
            cek = open_cek(record, {persona.public_hex: seed}, sealed.sealed_cek,
                           genesis_id=ref["genesis_id"], setting_name=ref["object_id"],
                           required_policy=ORGANIZATION_POLICY)
            return open_revision(locator, holdings=control.holdings,
                                 content_store=control.content_store, content_key=cek)["value"]
        except Exception:  # noqa: BLE001 — no grant or no wrap, no open
            return None


def retired_public_charter(author, name, members):
    """A PUBLIC charter by *author* (admin) of *members*: the form chartered
    before public placement was retired (graph://912cc9da-fb3 §2g), which
    stays on the organization ledger as residue."""
    from tools.dashboard.tests._member_removal_kit import retired_public_charter as charter

    return charter(author, name, [author.public_hex], [m.public_hex for m in members], _HLC0)


def with_domain(locator: str, domain_id: str) -> str:
    """*locator* re-encoded naming *domain_id*."""
    import base64

    from tools.vault.storage_object import LOCATOR_PREFIX

    data = {**parse_locator(locator), "domain_id": domain_id}
    encoded = base64.urlsafe_b64encode(_json.dumps(data).encode()).decode().rstrip("=")
    forged = LOCATOR_PREFIX + encoded
    assert parse_locator(forged)["domain_id"] == domain_id
    return forged


def _refused(call, *args, **kwargs):
    """The refusal's reason: the write API's signer reason, or ``"storage"``
    when the storage layer refuses to seal into a domain the author is not a
    member of (before any row is signed): its dashboard holds no key that
    reaches the domain, or the author does not resolve to a member."""
    from tools.network.storagekit.acceptance import AuthorityError
    from tools.network.storagekit.lifecycle import StateAdvanceRequired

    try:
        call(*args, **kwargs)
    except _ops.SettingsSignerRefused as refused:
        return refused.reason
    except (AuthorityError, StateAdvanceRequired):
        return "storage"
    raise AssertionError(f"{call.__name__} was not refused")


def _root_factor_churn(org, persona, locator, value):
    """S7: *persona*'s root under one password, then a second factor added,
    then the first revoked (the production root-factor envelope). Each
    unlock opens the root, its ORG persona anchor and the organization's
    secured secret; the revoked password no longer opens the root."""
    from tools.network.idkit.root_factor_policy import (
        build_envelope, create_password_factor, emit_armored_envelope, factor_leaf,
        open_armor_with_password,
    )

    p = org.principals[persona.public_hex]
    root = KeyPair.from_private_hex(p["seed"].hex())
    one, _seed1 = create_password_factor(root.public_hex, "password-1", "first password")
    two, _seed2 = create_password_factor(root.public_hex, "password-2", "second password")
    either = {"op": "or", "children": [factor_leaf("password-1"), factor_leaf("password-2")]}
    stages = [
        (1, [one], ["password-1"], factor_leaf("password-1"), ["first password"]),
        (2, [one, two], ["password-1", "password-2"], either, ["first password", "second password"]),
        (3, [two], ["password-2"], factor_leaf("password-2"), ["second password"]),
    ]
    for generation, factors, access, policy, passwords in stages:
        armor = emit_armored_envelope(build_envelope(
            root, generation=generation, factors=factors, access=access, policy=policy))
        for password in passwords:
            opened = open_armor_with_password(armor, password)
            anchor_seed = open_root_anchor(p["anchor"], bytes.fromhex(opened.private_hex))
            assert org.opens_secured(persona, locator, anchor_seed=anchor_seed) == value
    try:
        open_armor_with_password(armor, "first password")
    except Exception:  # noqa: BLE001 — a revoked factor opens nothing
        return
    raise AssertionError("the revoked password still opened the root")


def run_lifecycle(org: LifecycleOrg) -> dict:
    """The one scenario (graph://52d41773-fb9 §8; bead auto-r2lpw.13): O
    founds the organization and is its owner; members A, B, C. Each
    assertion names its Appendix A row. A secret group's rows live inside the
    group (graph://912cc9da-fb3 §2b), so its rows of the table are
    :func:`run_private_group`'s. Returns the cast, for a layer's own checks."""
    o = org.founder
    a, b = org.admit(), org.admit()
    org.act_as(a)

    # S1, S2: A's first secured deposit mints the organization's first
    # generation in A's browser, wrapped exactly to its members: O, the
    # founder, publishes a recipient like every current member (auto-j7zm6).
    org.ensure_generation(org.gen)
    assert org.wraps(org.gen) == {o.public_hex, a.public_hex, b.public_hex}

    # A writes every kind of secret (rows 3, 8): audited and secured for the
    # organization, and a personal one.
    org.write_audited("org.audited", "o-1")
    org.write_secured("org.secured", "s-1")
    org.write_personal(a, "a.personal", "p-1")
    loc = {k: org.locator(s, k) for s, k in (
        (ORG_VAULT_AUDITED_SET_ID, "org.audited"), (ORG_VAULT_SECURED_SET_ID, "org.secured"))}

    def personal_unaffected():                                 # row 9, at every step
        assert org.reads_personal(a, "a.personal") == "p-1"

    # M1, S4: each member opens what its audiences hold, with its own factor.
    for m in (o, a, b):
        assert org.opens_audited(m, loc["org.audited"]) == "o-1"
        assert org.opens_secured(m, loc["org.secured"]) == "s-1"
    personal_unaffected()

    # S7: A's root factors change; A still opens, and the revoked one opens nothing.
    _root_factor_churn(org, a, loc["org.secured"], "s-1")

    # Admit C. A's dashboard provisions and A's browser extends at the unlock
    # (M2, S5: history FULL, row 10).
    c = org.admit()
    org.act_as(a)
    assert org.provision() >= 1
    org.reconcile()
    assert c.public_hex in org.wraps(org.gen)
    assert org.opens_audited(c, loc["org.audited"]) == "o-1"
    assert org.opens_secured(c, loc["org.secured"]) == "s-1"
    personal_unaffected()

    # M3: A seals more; the newcomer reads it.
    org.act_as(a)
    org.write_audited("org.later", "o-2")
    assert org.opens_audited(c, org.locator(ORG_VAULT_AUDITED_SET_ID, "org.later")) == "o-2"

    # M10: A adds a machine. Its dashboard unlocks A's own grants and writes
    # with its own delegate; every member reads.
    machine = org.add_machine(a)
    org.act_as(a, machine)
    org.write_audited("org.from-machine", "m-1")
    at = org.locator(ORG_VAULT_AUDITED_SET_ID, "org.from-machine")
    assert all(org.opens_audited(m, at) == "m-1" for m in (o, a, b, c))
    personal_unaffected()

    # M13: C's dashboard, its vault cold, releases nothing and fails closed;
    # after the unlock loads C's generation keys into the same cache, the
    # same read releases the secret.
    cold = VaultKeyCache()
    value, failure = org.releases(cold, ORG_VAULT_AUDITED_SET_ID, "org.audited")
    assert value is None and failure is not None
    cold.load(org.unlock(c).secrets)
    assert org.releases(cold, ORG_VAULT_AUDITED_SET_ID, "org.audited") == ("o-1", None)

    # Remove B (rows 12, 13). C's dashboard is unlocked now, before anything
    # is written after the removal (M12 below).
    before = {org.gen: org.newest_generation(org.gen)}
    kept = {org.gen: _layer.current_class(ORG, org.gen)}   # what B could keep
    org.remove(b)
    org.unlock(c)
    org.act_as(a)
    org.reconcile()
    assert b.public_hex not in org.wraps(org.gen)
    # Removal is future-only (§5.6): the generations B held are not rewritten,
    # so they still wrap B; only the new ones exclude B.
    for aud, gen_id in before.items():
        assert b.public_hex in org.wraps(aud, gen_id), aud
    # S6: a NEW generation (a new class key) for each audience B was in, so a
    # class key B may have kept seals nothing written from now on.
    assert all(org.newest_generation(aud) != gen_id for aud, gen_id in before.items())
    org.write_audited("org.audited", "o-1b")
    org.write_secured("org.secured", "s-1b")
    # M12: C, on its own dashboard unlocked before A's writes, writes at the
    # same time. Each dashboard mints the organization's next storage
    # generation without seeing the other's; every current member reads both
    # values and the removed member reads neither (no lost grant).
    org.write_audited("org.by-a", "a-1")
    org.act_as(c, unlock=False)
    org.write_audited("org.by-c", "c-1")
    concurrent = {v: org.locator(ORG_VAULT_AUDITED_SET_ID, k)
                  for k, v in (("org.by-a", "a-1"), ("org.by-c", "c-1"))}
    for value, at in concurrent.items():
        assert all(org.opens_audited(m, at) == value for m in (o, a, c)), value
        assert org.opens_audited(b, at) is None, value
    after = {k: org.locator(s, k) for s, k in (
        (ORG_VAULT_AUDITED_SET_ID, "org.audited"), (ORG_VAULT_SECURED_SET_ID, "org.secured"))}
    secured = {"org.secured"}
    # M4, M5, S6, S9: B opens no resealed or new revision; A opens all.
    for name, at in after.items():
        opens = org.opens_secured if name in secured else org.opens_audited
        assert opens(b, at) is None, name
        assert opens(a, at) is not None, name
    # O, the founder, opens the organization's resealed secrets like any member.
    assert org.opens_audited(o, after["org.audited"]) == "o-1b"
    assert org.opens_secured(o, after["org.secured"]) == "s-1b"
    # S6, the class layer alone: even with storage access (A's grants), B's
    # own factor opens no secured revision sealed after the removal.
    for name in secured:
        assert org.opens_secured(b, after[name], storage_of=a) is None, name
    # S6: the class B held before its removal, with every wrap it had, opens no
    # secured revision sealed after it: those are sealed to the new generation.
    assert org.opens_secured(b, after["org.secured"], storage_of=a, record=kept[org.gen]) is None
    # M6, row 14: B's storage keys for what was sealed before the removal are
    # not revoked, so the earlier audited revision still opens for B.
    assert org.opens_audited(b, loc["org.audited"]) == "o-1"
    personal_unaffected()

    # Re-admit B (row 15, M8): after provisioning and the browser's
    # extension, B opens everything, including what was sealed while B was away.
    org.readmit(b)
    org.act_as(a)
    assert org.provision() >= 1
    org.reconcile()
    assert b.public_hex in org.wraps(org.gen)
    for name, at in after.items():
        opens = org.opens_secured if name in secured else org.opens_audited
        assert opens(b, at) is not None, name
    personal_unaffected()

    # Row 16 / M9 (B rotates its member credential and re-wraps) waits for
    # auto-biqme, by the coordinator's ruling of 2026-11-01.

    # S10, dashboard side: across every browser ceremony above, no request
    # the dashboard received carried a root seed, an anchor seed, a recipient
    # private key, a KEM private key or a class key.
    assert any(path.endswith("/generation") for path, _body in org.bodies)
    assert org.custody_violations() == []
    return {"o": o, "a": a, "b": b, "c": c}


def run_private_group(org: LifecycleOrg) -> dict:
    """M14 and S9 for a PRIVATE group (graph://52d41773-fb9 Appendix A; beads
    B3 auto-sngit and B4 auto-no904, graph://912cc9da-fb3 §2b-§2d): O founds
    the organization; A charters private {A, B}; C is a member of the
    organization only. The group's charter, events, storage generations,
    grants, rows and secured-layer generations travel only in the envelope
    pool; every write goes through the write API and each member reads
    through a fresh sign-in view of it. Returns the cast."""
    from tools.vault.key_sealer import VaultSealerNotReady

    o = org.founder
    a, b, c = org.admit(), org.admit(), org.admit()
    before, rows_before = org.replicated_counts(), org.org_vault_rows()
    org.act_as(a)
    charter = org.charter_private(a, "pair", [a, b])
    group = charter.group_id
    assert group not in org.fold().groups, "the replicated ledger never holds it"

    # S1 for the group: A's browser mints its first secured-layer generation,
    # wrapped exactly to its members, and the route seals it into the pool.
    org.ensure_generation(group)
    assert org.wraps(group) == {a.public_hex, b.public_hex}

    # S9: A writes an audited and a secured secret to the group; B reads both
    # (the secured one with B's own factor); C and O read neither.
    first = {"audited": org.write_group("audited", "pair.audited", "ga-1", group),
             "secured": org.write_group("secured", "pair.secured", "gs-1", group)}
    for persona in (a, b):
        assert org.reads_group(persona, "pair.audited") == "ga-1"
        assert org.reads_group(persona, "pair.secured", secured=True) == "gs-1"
    for persona in (c, o):
        assert org.reads_group(persona, "pair.audited") is None
        assert org.reads_group(persona, "pair.secured", secured=True) is None

    # C's dashboard: the group is nowhere in its view, its browser is offered
    # no such audience, and C cannot write to it (decision 7).
    org.act_as(c)
    assert group not in org.view.seams()[0].groups
    assert group not in {x["audience_id"] for x in _layer.audience_state(
        ORG, org.view, viewer=org._author.public_hex)["audiences"]}
    try:
        org.write_audited("pair.by-c", "c-1", group=group)
        raise AssertionError("a non-member wrote into the group")
    except VaultSealerNotReady:
        pass

    # A group event signed by a non-admin has no effect: B adds C.
    org.act_as(b)
    org.group_change(b, charter, "add", c)
    org.act_as(a)
    assert c.public_hex not in org.view.seams()[0].group_members(group)

    # S9, full history: A (the admin) adds C. A's dashboard provisions and
    # A's browser extends at the unlock; C reads everything written before.
    org.group_change(a, charter, "add", c)
    assert org.provision() >= 1
    org.reconcile()
    assert c.public_hex in org.wraps(group)
    assert org.reads_group(c, "pair.audited") == "ga-1"
    assert org.reads_group(c, "pair.secured", secured=True) == "gs-1"

    # M14: A removes B from the group (B stays in the organization). A's
    # browser cycles the secured layer at the unlock; A's next writes mint a
    # new storage generation not granted to B, with no hand re-mint.
    org.group_change(a, charter, "remove", b)
    assert b.public_hex in {m.persona for m in org.fold().members.values()}
    org.reconcile()
    assert b.public_hex not in org.wraps(group)
    later = {"audited": org.write_group("audited", "pair.audited", "ga-1b", group),
             "secured": org.write_group("secured", "pair.secured", "gs-1b", group),
             "new": org.write_group("secured", "pair.new", "gn-1", group)}
    assert later["audited"] != first["audited"]
    # A reseal and a new secret are closed to B and open to A and C. A's
    # update deleted the rows it superseded (graph://bcb3e06d-a57 Q6), so B
    # holds only what it copied before; the pool gives it nothing of either.
    assert org.reads_group(b, "pair.audited") is None
    assert org.reads_group(b, "pair.secured", secured=True) is None
    assert org.reads_group(b, "pair.new", secured=True) is None
    for persona in (a, c):
        assert org.reads_group(persona, "pair.audited") == "ga-1b"
        assert org.reads_group(persona, "pair.secured", secured=True) == "gs-1b"
        assert org.reads_group(persona, "pair.new", secured=True) == "gn-1"

    # Nothing of the group reached the organization's replicated tables or
    # its vault sets, and no request the dashboard received carried key
    # material (S10).
    assert org.replicated_counts() == before
    assert org.org_vault_rows() == rows_before
    assert any(path.endswith("/generation") for path, _body in org.bodies)
    assert org.custody_violations() == []
    return {"o": o, "a": a, "b": b, "c": c, "group": group}


# -- B7: what a machine outside the group holds (auto-zatod) ------------------------


def review_tokens(org: LifecycleOrg, member, group: str, *, workspaces=(), secrets=(),
                  personas=()) -> dict:
    """Every string that would name private *group*, read from *member*'s own
    view (only a member can): its name, description, id, storage domain,
    epochs, private events, storage states and content objects; the ids of
    its *workspaces*; its *secrets* and definitions; and its members'
    *personas* with their organization KEM key ids and class recipients
    (``private_group_review`` token kinds)."""
    from tools.network.storagekit.groups import group_content_domain_id
    from tools.network.storagekit.private_log import event_group_id

    org.act_as(member)
    view = org.view
    view.refresh()
    frontier = view.seams()[0]
    charter = frontier.groups[group].charter
    domain = group_content_domain_id(org.gen, group)
    own = [eid for eid, e in view.events.items()
           if event_group_id(e) == group]
    states = [sid for sid, d in view.key_control.states.items() if d.domain_id == domain]
    objects = {x for pair in view._content_rows.values() for x in pair}
    epochs = {eid for reader in view.readers.values() for eid in reader.statements}
    tokens = {
        "group": sorted({charter.name, group, domain, *own, *states, *objects, *epochs}
                        | ({charter.description} if charter.description else set())),
        "workspace": sorted(workspaces),
        "secret": sorted(secrets),
        "persona": [],
    }
    for persona in personas:
        p = org.principals[persona.public_hex]
        credential = p["credential"]
        kem_key_id = credential["kem_key_id"] if isinstance(credential, dict) \
            else credential.kem_key_id
        tokens["persona"] += [persona.public_hex, kem_key_id,
                              org_persona_class_recipient(p["anchor_seed"])[1]]
    return tokens


def non_member_replica(org: LifecycleOrg, out_dir) -> dict:
    """What a machine outside the group receives and keeps: the sync payload
    the organization's store serves a joining peer (``encode_snapshot``,
    captured to a file), that payload materialized by the REAL fleet ingest
    into a fresh organization store (the non-member's database), and a
    ``sqlite .backup`` of that store, as ``backup-all.sh`` takes one."""
    from tools.graph.db import GraphDB
    from tools.network.fleet_sync.codec import decode_stream
    from tools.network.fleet_sync.materialize import materialize
    from tools.network.fleet_sync.snapshot import encode_snapshot

    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    conn = _sqlite3.connect(org_ledger_db_path(ORG))
    try:
        payload = encode_snapshot(conn)
    finally:
        conn.close()
    (out / "sync-payload.bin").write_bytes(payload)
    root = out / "non-member"
    root.mkdir(exist_ok=True)
    replica = root / f"{ORG}.db"
    GraphDB.create_org_db(ORG, path=replica, org_id=LIFECYCLE_ORG_UUID).close()
    conn = _sqlite3.connect(replica)
    try:
        report = materialize(conn, decode_stream(payload))
        conn.commit()
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        backup = _sqlite3.connect(out / "backup.db")
        try:
            conn.backup(backup)
            backup.execute("PRAGMA journal_mode=DELETE")
        finally:
            backup.close()
    finally:
        conn.close()
    return {"payload": out / "sync-payload.bin", "db": replica, "backup": out / "backup.db",
            "report": report}


def api_captures(org: LifecycleOrg, persona, out_dir) -> dict:
    """Every route that enumerates organization, vault or group data, called
    as *persona*'s own dashboard (the operator): ``{name: JSON}``, each also
    written to *out_dir*."""
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import api_auth, server, unlock_routes, vault_routes, vaulted_reads
    from tools.dashboard.plugins.primers.entrypoints import api as primers
    from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID
    from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID
    from tools.graph.schemas.workspace import WORKSPACE_SET_ID
    from tools.network.storagekit.private_pool import PRIVATE_ENVELOPE_SET_ID as POOL_SET_ID

    from agents import workspace_settings
    from agents.workspace_settings import MOUNT_SET_ID

    org.act_as(persona)
    org._monkeypatch.setitem(unlock_routes._VAULT_CACHE, "cache", org.cache)
    workspace_settings.invalidate_caches()
    principal = api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.OPERATOR_COOKIE, subject="operator")

    class Stamp:
        def __init__(self, app):
            self.app = app

        async def __call__(self, scope, receive, send):
            if scope["type"] == "http":
                scope.setdefault("state", {}).update(api_principal=principal,
                                                     api_organization=ORG)
            await self.app(scope, receive, send)

    app = Starlette(routes=[
        Route("/api/projects", server.api_projects), *primers.routes, *vault_routes.ROUTES,
        Route("/api/graph/settings/{set_id}", vaulted_reads.guard_read(server.api_graph_settings_list)),
        Route("/api/diag/settings/sets", server.api_diag_settings_sets),
        Route("/api/vault/organizations", server.api_vault_organizations),
    ])
    client = TestClient(Stamp(app))
    paths = {
        "secured-layer": f"/api/vault/secured-layer?org={ORG}",
        "audiences": f"/api/orgs/{ORG}/audiences",
        "groups": f"/api/vault/groups?org={ORG}",
        "projects": "/api/projects",
        "primers-workspaces": "/api/primers/workspaces",
        "diag-settings-sets": "/api/diag/settings/sets",
        "vault-organizations": "/api/vault/organizations",
    }
    for set_id in (ORG_VAULT_AUDITED_SET_ID, ORG_VAULT_SECURED_SET_ID, DEFINITION_SET_ID,
                   WORKSPACE_SET_ID, CLASS_GENERATION_SET_ID, POOL_SET_ID,
                   "autonomy.org.ledger-event", MOUNT_SET_ID):
        paths[f"settings-{set_id}"] = f"/api/graph/settings/{set_id}?org={ORG}"
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    captures = {}
    for name, path in paths.items():
        response = client.get(path, headers={"X-Graph-Org": ORG})
        assert response.status_code == 200, (name, response.status_code, response.text[:300])
        captures[name] = response.json()
        (out / f"{name}.json").write_text(_json.dumps(captures[name], indent=1, sort_keys=True))
    return captures


def run_private_group_review(org: LifecycleOrg, out_dir) -> dict:
    """B7 acceptance (graph://912cc9da-fb3 §4 B7): the private-group scenario
    (charter, add, deposits, a group removal), then a group workspace with
    its mount and a definition inside the group, then an ORGANIZATION
    removal of a group member and the remaining member's next write. A
    machine outside the group -- O, a member of the organization only --
    receives the organization's sync payload; the review finds no token of
    the group in that payload, in the store the real ingest builds from it,
    or in a backup of that store, and O's dashboard routes show nothing of
    the group. Returns the tokens, hits and captures."""
    from tools.graph.schemas.vault_definition import SET_ID as DEFINITION_SET_ID
    from tools.graph.schemas.workspace import WORKSPACE_SET_ID
    from tools.vault import private_group_review as review

    from agents.workspace_settings import MOUNT_SET_ID

    cast = run_private_group(org)
    o, a, b, c, group = cast["o"], cast["a"], cast["b"], cast["c"], cast["group"]
    # The organization's own secret and workspace, beside the group's, so
    # the non-member's routes have an organization section to show.
    org.act_as(a)
    org.write_audited("org.shared", "org-value")
    _ops.write_by_key(WORKSPACE_SET_ID, 2, "org-workspace", {
        "name": "Org workspace", "image": "autonomy-session-platform",
        "env": {"T": f"credential:{ORG}:org.shared"}}, org=ORG)
    _ops.write_by_key(WORKSPACE_SET_ID, 2, "pair-workspace", {
        "name": "Pair workspace", "image": "autonomy-session-platform",
        "env": {"T": f"credential:{ORG}:pair.audited"}}, org=ORG, vault_group_id=group)
    _ops.write_by_key(MOUNT_SET_ID, 3, "pair-workspace:data", {
        "container_path": "/data", "kind": "dir"}, org=ORG, vault_group_id=group)
    _ops.write_by_key(DEFINITION_SET_ID, 1, "pair.wanted", {
        "title": "Pair wanted", "description": "d", "kind": "password",
        "scope": "organization", "tier": "audited"}, org=ORG, vault_group_id=group)

    # The organization removes C, a member of the group. A's next write
    # re-epochs the group and mints a storage generation closed to C.
    org.remove(c)
    org.act_as(a)
    org.write_group("audited", "pair.audited", "ga-2", group)
    org.reconcile()

    tokens = review_tokens(
        org, a, group, workspaces=["pair-workspace", "pair-workspace:data"],
        secrets=["pair.audited", "pair.secured", "pair.new", "pair.wanted"],
        personas=[a, b, c])
    out = Path(out_dir)
    (out / "tokens.json").parent.mkdir(parents=True, exist_ok=True)
    (out / "tokens.json").write_text(_json.dumps(tokens, indent=1, sort_keys=True))
    replica = non_member_replica(org, out)
    hits = review.review(tokens, db=replica["db"], backup=replica["backup"],
                         payload=replica["payload"])
    captures = api_captures(org, o, out / "captures")
    scanner = review.Scanner({k: v for k, v in tokens.items() if k != "persona"})
    api_hits = {name: scanner.find(_json.dumps(body)) for name, body in captures.items()}
    # The control: the same routes on A's dashboard (a member) show the group.
    member = api_captures(org, a, out / "member-captures")
    member_hits = {name: scanner.find(_json.dumps(body)) for name, body in member.items()}
    return {**cast, "tokens": tokens, "replica": replica, "hits": hits,
            "api_hits": {k: v for k, v in api_hits.items() if v}, "captures": captures,
            "member_api_hits": {k: v for k, v in member_hits.items() if v}}
