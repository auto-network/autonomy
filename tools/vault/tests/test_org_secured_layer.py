"""auto-189ri commit 1: the secured layer of an organization audience.

Generations are wrapped only to the audience's members' ORG persona class
recipients (graph://52d41773-fb9 §5.2); a generation row is valid only if
its author is a current audience member, every current member with a
published recipient is wrapped at it, and any other wrap is of someone who
was a member at or before the cited frontier (§5.6, §5.7: removal is
future-only); the current generation is the newest valid one (§7.1)."""

from __future__ import annotations

import os
from types import SimpleNamespace

import pytest

from tools.vault import org_secured_layer as layer
from tools.vault.errors import PolicyClassError
from tools.vault.policy_class import (
    ORGANIZATION_POLICY,
    _mint_generation,
    open_cek,
    seal_cek,
)
from tools.vault.recipients import ORGANIZATION_PERSONA_RECIPIENT, PublishedRecipient
from tools.vault.root_anchor import org_persona_class_recipient

GENESIS = "0" * 64
GROUP = "9" * 64


class Member:
    """A member as the fold shows it, with an ORG persona anchor seed."""

    def __init__(self, n, *, published=True):
        self.persona = f"{n:064x}"
        self.current_key = self.persona
        self.roles = ("member",)
        self.anchor_seed = os.urandom(32)
        _priv, self.recipient = org_persona_class_recipient(self.anchor_seed)
        self.kem_credential = ({"org_persona_class_recipient": self.recipient}
                               if published else {"version": 1})

    def factor(self):
        return PublishedRecipient(self.persona, ORGANIZATION_PERSONA_RECIPIENT, self.recipient)


def _fold(members, groups=None, past=()):
    """*members* now; *past* were members once and have left. A group lists
    every member its charter or an add ever named; its current members are
    those still in the organization."""
    groups = groups or {}
    now = {m.persona: m for m in members}
    return SimpleNamespace(
        genesis_id=GENESIS,
        members=now,
        role_defs={},      # a fold always has role definitions; none here withholds
        claimed_personas=frozenset(m.persona for m in (*members, *past)),
        persona_for_key=lambda key: key,
        loss_heads=(),
        groups={gid: SimpleNamespace(
            domain_id="d-" + gid, loss_heads=(), events=(),
            charter=SimpleNamespace(initial_members=tuple(m.current_key for m in ms)))
            for gid, ms in groups.items()},
        group_members=lambda gid: frozenset(m.current_key for m in groups[gid]
                                            if m.persona in now),
    )


def _row(class_id, gen, wrapped_to, *, frontier=("h1",), minted_at="2026-11-01T06:00:00Z"):
    """The row a browser writes for generation *gen* wrapped to *wrapped_to*."""
    g = _mint_generation(ORGANIZATION_POLICY, [m.factor() for m in wrapped_to],
                         class_id, gen, os.urandom(32))
    return {"class_id": class_id, "gen_id": gen, "frontier": list(frontier),
            "minted_at": minted_at, "sealing_public_key": g.sealing_public_key,
            "wraps": [w.to_dict() for w in g.wraps]}


def _use(monkeypatch, rows):
    """*rows* as ``(payload, author, created_at)``, as the store returns them."""
    monkeypatch.setattr(layer, "_rows", lambda org: list(rows))


def test_an_organization_class_wraps_only_org_persona_recipients():
    a = Member(1)
    generation = _mint_generation(ORGANIZATION_POLICY, [a.factor()], GENESIS, "g1",
                                  os.urandom(32))
    assert [(w.factor_id, w.factor_type) for w in generation.wraps] == [
        (a.persona, ORGANIZATION_PERSONA_RECIPIENT)]      # no personal-root wrap
    with pytest.raises(PolicyClassError):
        _mint_generation(ORGANIZATION_POLICY, [PublishedRecipient(
            a.persona, "personal-root-anchor", a.recipient)], GENESIS, "g1", os.urandom(32))


def test_a_generation_wraps_every_current_published_member_and_no_outsider():
    a, b, legacy = Member(1), Member(2), Member(3, published=False)
    fold = _fold([a, b, legacy])
    fold_at = lambda heads: fold  # noqa: E731
    assert layer.generation_valid(_row(GENESIS, "g1", [a, b]), a.persona, fold_at)
    # S1: a generation that omits a current member, or wraps someone who was
    # never a member, is never valid.
    assert not layer.generation_valid(_row(GENESIS, "g1", [a]), a.persona, fold_at)
    outsider = Member(4)
    assert not layer.generation_valid(_row(GENESIS, "g1", [a, b, outsider]), a.persona, fold_at)
    # A wrap whose public key is not the member's published recipient.
    forged = _row(GENESIS, "g1", [a, b])
    forged["wraps"][0]["public_key"] = Member(5).recipient
    assert not layer.generation_valid(forged, a.persona, fold_at)
    # Row 8: an author who is not a current audience member.
    assert not layer.generation_valid(_row(GENESIS, "g1", [a, b]), outsider.persona, fold_at)
    # A frontier the ledger cannot fold.
    def unfoldable(heads):
        raise KeyError(heads)
    assert not layer.generation_valid(_row(GENESIS, "g1", [a, b]), a.persona, unfoldable)


def test_a_generation_keeps_the_wraps_of_members_who_left():
    """§5.6: removal is future-only. An extension of an older generation
    keeps a departed member's wrap, and it stays valid; only someone who was
    never in the audience is refused."""
    a, b, departed, outsider = Member(1), Member(2), Member(3), Member(4)
    fold_at = lambda heads: _fold([a, b, outsider], past=[departed])  # noqa: E731
    assert layer.generation_valid(_row(GENESIS, "g1", [a, b, outsider, departed]),
                                  a.persona, fold_at)
    assert not layer.generation_valid(_row(GENESIS, "g1", [a, b, departed]), a.persona, fold_at)
    assert not layer.generation_valid(_row(GENESIS, "g1", [a, b, outsider, Member(5)]),
                                      a.persona, fold_at)


def test_a_group_generation_keeps_only_its_own_past_members():
    """A group's past members are its own, not the organization's: C, an
    organization member never in the group, is refused; D, who was in the
    group and left, is kept."""
    a, b, c, d = Member(1), Member(2), Member(3), Member(4)
    fold_at = lambda heads: _fold([a, b, c], groups={GROUP: [a, b, d]}, past=[d])  # noqa: E731
    assert layer.generation_valid(_row(GROUP, "g1", [a, b, d]), a.persona, fold_at)
    assert not layer.generation_valid(_row(GROUP, "g1", [a, b, c]), a.persona, fold_at)


def test_ever_members_on_the_real_ledger(tmp_path, monkeypatch):
    """The fold's own answer: a revoked organization member and a member
    removed from a group were members; a persona admitted after the frontier
    and an organization member never in the group were not."""
    from tools.network.storagekit.groups import create_charter, ledger_payload, make_group_event
    from tools.vault.tests.org_vault_harness import World

    hlc = (1_800_000_000_000, 0)
    world = World(member_count=4)
    a, b, c, d = (world.member(i) for i in range(4))
    charter = create_charter(a, "pair", [a.public_hex], [a.public_hex, b.public_hex], hlc)
    world.sim.emit(a, ledger_payload(charter))
    for op, subject, n in (("add", c, 1), ("remove", c, 2)):
        world.sim.emit(a, ledger_payload(
            make_group_event(a, charter, op, subject.public_hex, (hlc[0] + n, 0))))
    world.remove(b)
    frontier = list(world.sim.ledger.heads())
    late = world.admit()
    fold = world.fold(frontier)
    group = charter.group_id
    assert b.public_hex not in fold.members                       # B was removed
    assert {a.public_hex, b.public_hex, c.public_hex, d.public_hex} <= layer.ever_members(
        fold, fold.genesis_id)
    assert {a.public_hex, b.public_hex, c.public_hex} <= layer.ever_members(fold, group)
    assert d.public_hex not in layer.ever_members(fold, group)
    assert late.public_hex not in layer.ever_members(fold, fold.genesis_id)
    assert late.public_hex in layer.ever_members(world.fold(), fold.genesis_id)
    assert layer.ever_members(fold, "f" * 64) is None


def test_the_current_generation_is_the_newest_valid_one(monkeypatch):
    a, b = Member(1), Member(2)
    fold = _fold([a, b])
    _use(monkeypatch, [
        (_row(GENESIS, "g2", [a, b], minted_at="2026-11-01T06:05:00Z"), a.persona, "x"),
        (_row(GENESIS, "g1", [a, b], minted_at="2026-11-01T06:00:00Z"), a.persona, "x"),
        (_row(GENESIS, "g3", [a], minted_at="2026-11-01T06:10:00Z"), a.persona, "x"),  # omits b
    ])
    record = layer.current_class("acme", GENESIS, fold_at=lambda heads: fold)
    assert [g.gen_id for g in record.generations] == ["g1", "g2"]
    assert record.current().gen_id == "g2"
    assert layer.current_generations("acme", fold_at=lambda heads: fold) == {
        GENESIS: {"gen_id": "g2", "generation": 2, "minted_at": "2026-11-01T06:05:00Z",
                  "cycle_pending": False}}
    assert layer.current_class("acme", GROUP, fold_at=lambda heads: fold) is None


def test_a_group_of_two_in_an_organization_of_three(monkeypatch):
    """S9 (operator, t751): A seals to the class of a group of A and B;
    B opens it with B's own recipient; C, never in the group, cannot."""
    a, b, c = Member(1), Member(2), Member(3)
    fold = _fold([a, b, c], groups={GROUP: [a, b]})
    _use(monkeypatch, [(_row(GROUP, "g1", [a, b]), a.persona, "2026-11-01T06:00:00Z")])
    record = layer.current_class("acme", GROUP, fold_at=lambda heads: fold)
    cek = os.urandom(32)
    sealed = seal_cek(record, cek, genesis_id=GENESIS, setting_name="scale.ssh",
                      required_policy=ORGANIZATION_POLICY)
    opened = open_cek(record, {b.persona: b.anchor_seed}, sealed, genesis_id=GENESIS,
                      setting_name="scale.ssh", required_policy=ORGANIZATION_POLICY)
    assert opened == cek
    with pytest.raises(Exception):
        open_cek(record, {c.persona: c.anchor_seed}, sealed, genesis_id=GENESIS,
                 setting_name="scale.ssh", required_policy=ORGANIZATION_POLICY)


def test_an_extended_generation_keeps_its_mint_time(monkeypatch):
    """Rows are keyed <audience>:<gen_id>, so the reader sees an extended
    generation's newest row; its minted_at (copied by the browser) is when the
    key was last cycled, not when it was extended (§7.2 flow 7a)."""
    a, b = Member(1), Member(2)
    extended = _row(GENESIS, "g1", [a, b], frontier=("after",), minted_at="2026-11-01T06:00:00Z")
    _use(monkeypatch, [(extended, a.persona, "2026-11-01T06:07:00Z")])
    generations = layer.current_generations("acme", fold_at=lambda heads: _fold([a, b]))[GENESIS]
    assert generations["generation"] == 1
    assert generations["minted_at"] == "2026-11-01T06:00:00Z"


def test_generation_rows_are_read_from_the_organization_store(tmp_path, monkeypatch):
    import json

    from tools.graph.db import GraphDB
    from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID

    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir()
    db = GraphDB.create_org_db("acme", type_="shared", path=tmp_path / "orgs" / "acme.db")
    row = _row(GENESIS, "g1", [Member(1)])
    stored = {k: v for k, v in row.items() if k not in ("class_id", "gen_id")}
    for rid, key, created_at in (("r2", f"{GENESIS}:g2", "2026-11-01T06:05:00Z"),
                                 ("r1", f"{GENESIS}:g1", "2026-11-01T06:00:00Z")):
        db.conn.execute(
            "INSERT INTO settings(id, set_id, schema_revision, key, payload, "
            "publication_state, created_at, updated_at, signed_at, signing_key, "
            "signature, terminal_persona) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (rid, CLASS_GENERATION_SET_ID, 1, key, json.dumps(stored), "raw", created_at,
             created_at, 1, "a" * 64, "0" * 128, "a" * 64))
    db.conn.commit()
    db.close()
    try:
        rows = layer._rows("acme")
    finally:
        GraphDB.close_all_pooled()
    # The key names the generation: the reader puts class_id and gen_id back.
    by_gen = {r["gen_id"]: (r, author, created) for r, author, created in rows}
    assert set(by_gen) == {"g1", "g2"}
    assert by_gen["g1"] == ({**stored, "class_id": GENESIS, "gen_id": "g1"}, "a" * 64,
                            "2026-11-01T06:00:00Z")


def test_an_organization_secured_write_seals_to_its_audiences_current_class(tmp_path, monkeypatch):
    import importlib.util
    import sys
    from pathlib import Path

    from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
    from tools.network.storagekit.keycontrol import KeyControlStore
    from tools.vault import key_sealer, storage_object
    from tools.vault.key_holder import VaultKeyCache, _scoped_db

    sk = Path(__file__).resolve().parents[2] / "network" / "storagekit" / "tests"
    if "sk_org_conftest" not in sys.modules:
        sys.path.insert(0, str(sk))
        spec = importlib.util.spec_from_file_location("sk_org_conftest", sk / "conftest.py")
        module = importlib.util.module_from_spec(spec)
        sys.modules["sk_org_conftest"] = module
        spec.loader.exec_module(module)
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    (tmp_path / "orgs").mkdir()
    world = sys.modules["sk_org_conftest"].World(member_count=1)
    alice = world.member(0)
    with KeyControlStore(_scoped_db(ORG_VAULT_AUDITED_SET_ID, "acme")) as kc:
        kc.accept_credential(world.principals[alice.public_hex]["credential"])
    a = Member(1)
    gen = _row(world.fold().genesis_id, "g1", [a])
    record = layer.PolicyClassRecord(
        class_id=world.fold().genesis_id, policy=ORGANIZATION_POLICY,
        generations=(layer.Generation.from_dict(gen),), created_at="t")
    asked = []
    monkeypatch.setattr(layer, "current_class",
                        lambda org, audience, fold_at=None, view=None: asked.append(audience) or record)
    seal = key_sealer.build_vault_sealer(VaultKeyCache(), lambda org: alice, lambda _s, _o: (
        world.fold(), lambda heads: world.fold(heads=list(heads)), world.ancestry))
    # A secured write to an organization-homed set; the org audited set stands
    # in for the secured one auto-r2lpw.10 adds (only the home is consulted).
    monkeypatch.setattr(key_sealer, "declared_home", lambda set_id: "organization")
    locator = seal(set_id=ORG_VAULT_AUDITED_SET_ID, schema_revision=1, key="scale.ssh",
                   setting_id="s-1", payload={"value": "v"}, tier="secured", org="acme")
    parsed = storage_object.parse_locator(locator)
    assert asked == [world.fold().genesis_id]
    assert (parsed["policy_class_id"], parsed["required_policy"]) == (
        world.fold().genesis_id, ORGANIZATION_POLICY)
    monkeypatch.setattr(layer, "current_class", lambda org, audience, fold_at=None, view=None: None)
    with pytest.raises(key_sealer.VaultSealerNotReady, match="no secured layer yet"):
        seal(set_id=ORG_VAULT_AUDITED_SET_ID, schema_revision=1, key="scale.ssh",
             setting_id="s-2", payload={"value": "v"}, tier="secured", org="acme")


def test_the_generation_set_is_registered_strict_append_only_and_persona_signed():
    import subprocess
    import sys

    # A fresh process that imports only the schema package: the set must be
    # registered by the package itself, not by this test importing its module.
    probe = ("from tools.graph import schemas; from tools.graph.schemas import registry; "
             "s = 'autonomy.org.vault.class-generation'; c = registry.SCHEMAS[s + '#1']; "
             "print(registry.declared_home(s), registry.signer_declaration(s, 1)['tier'], "
             "c._access_pattern, c._strict_append_only, registry.declared_vault_tier(s))")
    out = subprocess.run([sys.executable, "-c", probe], capture_output=True, text=True,
                         timeout=60, cwd=os.path.dirname(os.path.dirname(
                             os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
    assert out.returncode == 0, out.stderr
    assert out.stdout.split() == ["organization", "persona", "append_only_log", "True", "None"]


def test_a_duplicated_wrap_makes_the_generation_invalid():
    """Row 9: the wraps are EXACTLY the audience's members with a recipient."""
    a, b = Member(1), Member(2)
    fold = _fold([a, b])
    row = _row(GENESIS, "g1", [a, b])
    row["wraps"].append(dict(row["wraps"][0]))
    assert not layer.generation_valid(row, a.persona, lambda heads: fold)


def test_a_generation_that_still_wraps_a_departed_member_is_cycle_pending(monkeypatch):
    """§7.2 flow 7a: derived from the newest generation's wraps against the
    audience now; a member with no recipient yet does not make it pending."""
    a, b, legacy = Member(1), Member(2), Member(3, published=False)
    minted, after_removal = _fold([a, b, legacy]), _fold([a, legacy])
    _use(monkeypatch, [(_row(GENESIS, "g1", [a, b], frontier=("minted",)), a.persona,
                        "2026-11-01T06:00:00Z")])
    fold_at = lambda heads: minted if heads == ["minted"] else after_removal  # noqa: E731
    assert layer.current_generations("acme", fold_at=fold_at)[GENESIS]["cycle_pending"] is True
    still = lambda heads: minted  # noqa: E731
    assert layer.current_generations("acme", fold_at=still)[GENESIS]["cycle_pending"] is False


def test_a_rows_signer_is_on_no_serialized_member():
    """signing_key is an in-process reader's view: neither the key-indexed
    to_dict nor the list payload the settings routes return carries it."""
    import json

    from tools.graph.settings_ops import ResolvedSetting, SetMembers

    member = ResolvedSetting(
        id="r", set_id="s", stored_revision=1, key="k", payload={"v": 1}, state="raw",
        supersedes=None, excludes=None, deprecated=False, successor_id=None,
        created_at="t", updated_at="t", signing_key="a" * 64)
    assert member.signing_key == "a" * 64
    assert "signing_key" not in member.to_dict()
    listed = SetMembers(members=[member]).as_payload()
    assert "signing_key" not in listed["members"][0]
    assert "a" * 64 not in json.dumps(listed)
