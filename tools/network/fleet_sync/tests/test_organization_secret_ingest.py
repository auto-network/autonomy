"""auto-r2lpw.11 at sync ingest: the write API's organization-secret rule,
judged against the receiving store's own fold (graph://52d41773-fb9 §5.7).

A row written directly into one replica, past its write API, does not enter
another: a new secret only from a member of the audience its locator names,
a replacement only from a member of the held row's audience, a secured-layer
generation only when valid at the frontier it cites."""

from __future__ import annotations

import json
import os

import pytest

from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID
from tools.graph.schemas.vault_credential import ORG_VAULT_AUDITED_SET_ID
from tools.network.fleet_sync.tests.test_signed_settings_boundary import (
    _delegate, _exchange, _member, _open, _quarantine, _signed_row, _write_ledger,
)
from tools.network.idkit import KeyPair
from tools.network.ledger.projections import organization_content_domain_id
from tools.network.ledger.tests.conftest import Sim
from tools.network.settingskit import authority
from tools.network.storagekit import credentials, groups
from tools.vault import storage_object

HLC0 = (1_800_000_000_000, 0)


@pytest.fixture(autouse=True)
def _fresh_fold_cache():
    authority.forget()
    yield
    authority.forget()


@pytest.fixture
def world(tmp_path):
    a_db, a = _open(tmp_path / "a.db", "a" * 64)
    b_db, b = _open(tmp_path / "b.db", "b" * 64)
    sim = Sim()
    w = type("W", (), {})()
    w.sim, w.a_db, w.a, w.b_db, w.b = sim, a_db, a, b_db, b
    w.carol = _member(sim, "member")       # defines the role; no credential
    w.recipients = {}
    w.alice = _member_with_recipient(sim, w.recipients)
    w.bob = _member_with_recipient(sim, w.recipients)
    w.alice_del, w.carol_del = _delegate(sim, w.alice), _delegate(sim, w.carol)
    charter = groups.create_charter(w.alice, "pair", [w.alice.public_hex],
                                    [w.alice.public_hex, w.bob.public_hex], HLC0)
    sim.emit(w.alice, groups.ledger_payload(charter))
    w.group = charter.group_id
    _write_ledger(a_db, a, 10, sim)
    _write_ledger(b_db, b, 11, sim)
    try:
        yield w
    finally:
        a_db.close()
        b_db.close()


def _member_with_recipient(sim, recipients):
    """A member whose claim carries a version-2 credential: an ORG persona
    class recipient a generation must wrap."""
    persona = KeyPair.generate()
    recipient = KeyPair.generate().public_hex      # any 32-byte public key
    credential, _ = credentials.build(persona, sim.genesis_id, os.urandom(32),
                                      [sim.genesis_id], (1, 0),
                                      org_persona_class_recipient=recipient)
    invite = sim.invite(sim.root, "member", invite_key=persona)
    sim.emit(persona, {"type": "member.claim", "invite_ref": invite,
                       "persona_pub": persona.public_hex, "profile": {}, "approvals": [],
                       "kem_credential": credential.to_dict()})
    recipients[persona.public_hex] = recipient
    return persona


def _locator(w, group_id=None):
    domain = organization_content_domain_id(w.sim.genesis_id) if group_id is None \
        else groups.group_content_domain_id(w.sim.genesis_id, group_id)
    return storage_object.build_locator(
        genesis_id=w.sim.genesis_id, domain_id=domain, object_id="o" * 8, revision_id="r" * 8,
        storage_state_id="s" * 8, tier="audited")


def _put(w, ts, row, *, replaces=None):
    with w.a.transaction(ts, f"put-{ts}"):
        if replaces is not None:
            w.a_db.conn.execute("DELETE FROM settings WHERE id=?", (replaces,))
        w.a_db.conn.execute(
            "INSERT INTO settings (id,set_id,schema_revision,key,payload,"
            "publication_state,deprecated,successor_id,signed_at,signing_key,"
            "signature,witness,terminal_persona) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)", row)
    _exchange(w.a, "a" * 64, w.b)
    return row[0]


def _audited(w, signer, persona, key, group_id, signed_at):
    return _signed_row(w.sim.genesis_id, signer, persona.public_hex, _locator(w, group_id),
                       signed_at, set_id=ORG_VAULT_AUDITED_SET_ID, key=key)


def _held(w, set_id, key):
    return [(r[0], json.loads(r[1])) for r in w.b_db.conn.execute(
        "SELECT terminal_persona, payload FROM settings WHERE set_id=? AND key=?", (set_id, key))]


def test_a_new_secret_lands_only_from_a_member_of_the_audience_it_names(world):
    """Only a group's members for a group secret; any member for an
    organization one."""
    w = world
    _put(w, 100, _audited(w, w.alice_del, w.alice, "pair.key", w.group, 1_000))
    _put(w, 101, _audited(w, w.carol_del, w.carol, "carol.key", w.group, 1_001))
    _put(w, 102, _audited(w, w.carol_del, w.carol, "org.key", None, 1_002))
    assert _held(w, ORG_VAULT_AUDITED_SET_ID, "pair.key") == [(w.alice.public_hex, _locator(w, w.group))]
    assert _held(w, ORG_VAULT_AUDITED_SET_ID, "carol.key") == []
    assert _held(w, ORG_VAULT_AUDITED_SET_ID, "org.key") == [(w.carol.public_hex, _locator(w))]
    assert _quarantine(w.b_db) == [("settings_signer_not_audience_member", 0)]


def test_a_replacement_is_judged_by_the_held_rows_audience(world):
    """S9 and row 6: Carol's row naming the organization's domain does not
    replace Alice's group secret on the receiving replica."""
    w = world
    held = _put(w, 100, _audited(w, w.alice_del, w.alice, "pair.key", w.group, 1_000))
    _put(w, 200, _audited(w, w.carol_del, w.carol, "pair.key", None, 2_000), replaces=held)
    assert (w.carol.public_hex, _locator(w)) not in _held(w, ORG_VAULT_AUDITED_SET_ID, "pair.key")
    assert ("settings_signer_not_audience_member", 0) in _quarantine(w.b_db)


def _generation(w, author, key_suffix="gen-1", wraps=()):
    payload = {"frontier": sorted(w.sim.ledger.heads()), "minted_at": "2026-11-01T09:00:00Z",
               "sealing_public_key": "a" * 64, "wraps": list(wraps)}
    return _signed_row(w.sim.genesis_id, author, author.public_hex, payload, 3_000,
                       set_id=CLASS_GENERATION_SET_ID, key=f"{w.group}:{key_suffix}")


def _wraps(w, *members):
    return [{"factor_id": m.public_hex, "factor_type": "organization-persona", "role": "single",
             "public_key": w.recipients[m.public_hex], "wrapped": "00" * 80} for m in members]


def test_a_generation_lands_only_when_valid_at_its_frontier(world):
    """S11: a member's generation with the exact wrap set (each member's
    published recipient) lands; a non-member's is refused, and so is one that
    wraps nobody, which opens for nobody (auto-biqme)."""
    w = world
    _put(w, 100, _generation(w, w.alice, "gen-1", _wraps(w, w.alice, w.bob)))
    _put(w, 101, _generation(w, w.carol, "gen-2", _wraps(w, w.alice, w.bob)))
    _put(w, 102, _generation(w, w.alice, "gen-3"))
    assert len(_held(w, CLASS_GENERATION_SET_ID, f"{w.group}:gen-1")) == 1
    assert _held(w, CLASS_GENERATION_SET_ID, f"{w.group}:gen-2") == []
    assert _held(w, CLASS_GENERATION_SET_ID, f"{w.group}:gen-3") == []
    assert _quarantine(w.b_db) == [("settings_signer_generation_invalid", 0)] * 2
