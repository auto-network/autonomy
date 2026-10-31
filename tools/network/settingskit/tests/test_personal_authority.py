"""persona_personal and the personal store's one-member authority
(auto-r2lpw.16; graph://52d41773-fb9 §12 item 3, option A of the bead's
2026-10-31 deviation: the root signs the persona binding)."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import uuid

import pytest

from tools.graph import settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.personal_identity import PERSONAL_IDENTITY_SET_ID
from tools.graph.schemas.registry import SchemaValidationError, validate_payload
from tools.network.idkit import (
    KeyPair,
    derive_persona,
    derive_personal_persona,
    personal_genesis_id,
    sign_personal_persona_binding,
    verify_personal_persona_binding,
)
from tools.network.idkit.errors import MalformedError, SignatureError
from tools.network.idkit.root_factor_policy import mint_password_armor
from tools.network.settingskit import authority, build_record, sign_record, verify_record
from tools.network.settingskit.boundary import check_signer
from tools.network.settingskit.personal import (
    PersonalAuthorityView,
    personal_view_from_identity,
)

SEED = bytes(range(32))
ROOT = KeyPair.from_private_hex(SEED.hex())
ROTATED_SEED = bytes(range(100, 132))
ROTATED = KeyPair.from_private_hex(ROTATED_SEED.hex())
SET_ID = "autonomy.vault.secured"


def _persona(seed: bytes = SEED) -> KeyPair:
    return derive_personal_persona(seed)


def _view(seed: bytes = SEED) -> PersonalAuthorityView:
    root = KeyPair.from_private_hex(seed.hex())
    return PersonalAuthorityView(root_pub=root.public_hex, persona_pub=_persona(seed).public_hex)


def _identity(root: KeyPair = ROOT, seed: bytes = SEED, *, bind: bool = True, **extra) -> dict:
    payload = {
        "armored_private_key": mint_password_armor(root, "week-glacier-thirty-nine", iterations=10_000),
        "root_pub": root.public_hex,
        "display_name": "Alex",
        "created_at": "2026-10-31T00:00:00Z",
    }
    if bind:
        persona = derive_personal_persona(seed).public_hex
        payload["persona_pub"] = persona
        payload["persona_binding_sig"] = sign_personal_persona_binding(root, persona)
    payload.update(extra)
    return payload


# ── the genesis id and the persona ─────────────────────────────────────────


def test_the_personal_genesis_id_is_the_frozen_formula():
    expected = hashlib.sha256(b"autonomy/personal-scope/v1" + bytes.fromhex(ROOT.public_hex)).hexdigest()
    assert personal_genesis_id(ROOT.public_hex) == expected
    assert personal_genesis_id(ROTATED.public_hex) != expected


@pytest.mark.parametrize("bad", [ROOT.public_hex.upper(), ROOT.public_hex[:-2], " " + ROOT.public_hex[1:], 7])
def test_the_genesis_id_refuses_a_root_pub_that_is_not_64_lowercase_hex(bad):
    with pytest.raises(MalformedError):
        personal_genesis_id(bad)


def test_persona_personal_is_derive_persona_over_the_personal_genesis_id():
    persona = _persona()
    assert persona.public_hex == derive_persona(SEED, personal_genesis_id(ROOT.public_hex)).public_hex
    assert persona.public_hex != ROOT.public_hex
    # Unlinkable from the same root's organization personas.
    assert persona.public_hex != derive_persona(SEED, "11" * 32).public_hex


def test_a_root_rotation_changes_the_persona():
    assert _persona(ROTATED_SEED).public_hex != _persona().public_hex


# ── the root-signed binding ────────────────────────────────────────────────


def test_the_binding_verifies_only_for_its_root_and_persona():
    persona = _persona().public_hex
    signature = sign_personal_persona_binding(ROOT, persona)
    verify_personal_persona_binding(ROOT.public_hex, persona, signature)
    with pytest.raises(SignatureError):
        verify_personal_persona_binding(ROOT.public_hex, _persona(ROTATED_SEED).public_hex, signature)
    with pytest.raises(SignatureError):
        verify_personal_persona_binding(ROTATED.public_hex, persona, signature)
    # A persona cannot bind itself: only the root's signature counts.
    self_signed = sign_personal_persona_binding(_persona(), persona)
    with pytest.raises(SignatureError):
        verify_personal_persona_binding(ROOT.public_hex, persona, self_signed)


# ── check_signer against the synthesized view ──────────────────────────────


def _signed_row(signer: KeyPair, *, key: str = "github", set_id: str = SET_ID) -> dict:
    record = build_record(
        org=personal_genesis_id(ROOT.public_hex), set_id=set_id, key=key,
        schema_revision=1, publication_state="raw", deprecated=False,
        successor_id=None, payload={"value": "sealed"}, signed_at=1_761_900_000_000,
        signing_key=signer.public_hex, witness=None,
    )
    signature = sign_record(signer, record)
    verify_record(record, signature)
    return {"set_id": set_id, "schema_revision": 1, "key": key,
            "signing_key": signer.public_hex, "signature": signature}


@pytest.mark.parametrize("strategy", ["delegate", "persona", "persona_prefix"])
def test_check_signer_verifies_a_row_signed_by_persona_personal(strategy):
    persona = _persona()
    row_key = {"delegate": "github", "persona": persona.public_hex,
               "persona_prefix": persona.public_hex + ":github"}[strategy]
    row = _signed_row(persona, key=row_key)
    verdict = authority.judge_row(_view(), row, key_strategy=strategy)
    assert (verdict.ok, verdict.persona, verdict.reason) == (True, persona.public_hex, "")


@pytest.mark.parametrize("signer", [
    pytest.param(ROOT, id="the-root-itself"),
    pytest.param(derive_personal_persona(ROTATED_SEED), id="another-root's-persona"),
    pytest.param(derive_persona(SEED, "11" * 32), id="an-org-persona-of-the-same-root"),
    pytest.param(KeyPair.from_private_hex(("ab" * 32)), id="a-stranger"),
])
def test_check_signer_refuses_a_row_signed_by_any_other_key(signer):
    row = _signed_row(signer)
    verdict = authority.judge_row(_view(), row, key_strategy="delegate")
    assert (verdict.ok, verdict.reason) == (False, "signer_unknown")


def test_the_persona_strategy_still_requires_the_row_key_to_be_the_persona():
    persona = _persona()
    verdict = check_signer(_view(), signing_key=persona.public_hex, set_id=SET_ID,
                           key_strategy="persona", row_key=ROOT.public_hex)
    assert (verdict.ok, verdict.reason) == (False, "signer_is_not_row_persona")


# ── the view from the identity row ─────────────────────────────────────────


def test_the_view_is_built_from_a_verifying_binding():
    view = personal_view_from_identity(_identity())
    assert isinstance(view, PersonalAuthorityView)
    assert view.persona == _persona().public_hex
    assert view.root == ROOT.public_hex
    assert view.genesis_id == personal_genesis_id(ROOT.public_hex)


def test_root_pub_falls_back_to_the_armor():
    payload = _identity()
    del payload["root_pub"]
    view = personal_view_from_identity(payload)
    assert view is not None and view.root == ROOT.public_hex


@pytest.mark.parametrize("payload", [
    pytest.param(None, id="no-identity"),
    pytest.param(_identity(bind=False), id="no-binding-yet"),
    pytest.param(_identity(persona_binding_sig="00" * 64), id="forged-signature"),
    # The binding of the old root after a rotation: the row's root_pub is the
    # new root, the binding still names the old persona under the old root.
    pytest.param(
        _identity(ROTATED, ROTATED_SEED, persona_pub=derive_personal_persona(SEED).public_hex,
                  persona_binding_sig=sign_personal_persona_binding(ROOT, derive_personal_persona(SEED).public_hex)),
        id="binding-of-a-rotated-away-root",
    ),
])
def test_no_view_without_a_binding_that_verifies_against_the_current_root(payload):
    assert personal_view_from_identity(payload) is None


# ── the schema carries the binding ─────────────────────────────────────────


def test_the_identity_schema_accepts_a_verifying_binding():
    validate_payload(PERSONAL_IDENTITY_SET_ID, 1, _identity())
    validate_payload(PERSONAL_IDENTITY_SET_ID, 1, _identity(bind=False))


@pytest.mark.parametrize("drop", ["persona_pub", "persona_binding_sig"])
def test_the_identity_schema_refuses_half_a_binding(drop):
    payload = _identity()
    del payload[drop]
    with pytest.raises(SchemaValidationError, match="together"):
        validate_payload(PERSONAL_IDENTITY_SET_ID, 1, payload)


def test_the_identity_schema_refuses_a_binding_the_root_did_not_sign():
    persona = _persona().public_hex
    payload = _identity(persona_binding_sig=sign_personal_persona_binding(ROTATED, persona))
    with pytest.raises(SchemaValidationError, match="binding"):
        validate_payload(PERSONAL_IDENTITY_SET_ID, 1, payload)


# ── store_fold on a real personal store ────────────────────────────────────


@pytest.fixture
def stores(tmp_path, monkeypatch):
    orgs_dir = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal", path=orgs_dir / "personal.db").close()
    GraphDB.create_org_db("machine", type_="personal", path=orgs_dir / "machine.db").close()
    authority.forget()
    yield orgs_dir
    authority.forget()
    GraphDB.close_all_pooled()


def _write_identity(payload: dict) -> None:
    # The identity set is protected: written as the identity routes write it.
    with settings_ops.identity_write_context():
        settings_ops.upsert_by_key(PERSONAL_IDENTITY_SET_ID, 1, "default", payload, org="personal")


def _ledger_rows(path) -> tuple[int, int]:
    conn = sqlite3.connect(path)
    try:
        tables = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        events = conn.execute("SELECT COUNT(*) FROM ledger_events").fetchone()[0] if "ledger_events" in tables else 0
        settings_events = conn.execute(
            "SELECT COUNT(*) FROM settings WHERE set_id=?", (authority.LEDGER_EVENT_SET_ID,),
        ).fetchone()[0]
        return events, settings_events
    finally:
        conn.close()


def test_store_fold_returns_the_view_for_the_personal_store(stores):
    _write_identity(_identity())
    conn = sqlite3.connect(stores / "personal.db")
    try:
        view = authority.store_fold(conn)
        assert isinstance(view, PersonalAuthorityView)
        assert view.persona == _persona().public_hex
        verdict = authority.judge_row(view, _signed_row(_persona()), key_strategy="delegate")
        assert verdict.ok
        assert not authority.judge_row(view, _signed_row(ROOT), key_strategy="delegate").ok
    finally:
        conn.close()
    # Nothing about the personal scope went into a ledger.
    assert _ledger_rows(stores / "personal.db") == (0, 0)


def test_store_fold_follows_a_root_rotation_at_once(stores):
    _write_identity(_identity())
    conn = sqlite3.connect(stores / "personal.db")
    try:
        assert authority.store_fold(conn).persona == _persona().public_hex
        _write_identity(_identity(ROTATED, ROTATED_SEED))
        assert authority.store_fold(conn).persona == _persona(ROTATED_SEED).public_hex
    finally:
        conn.close()


def test_store_fold_is_none_for_a_personal_store_with_no_binding(stores):
    _write_identity(_identity(bind=False))
    conn = sqlite3.connect(stores / "personal.db")
    try:
        assert authority.store_fold(conn) is None
    finally:
        conn.close()


def test_the_personal_view_wins_over_leftover_ledger_rows(stores):
    """The personal store still holds rows of the August personal ledger;
    store_fold must not fold them into an authority for personal rows."""
    from tools.network.ledger.tests.conftest import Sim

    sim = Sim()
    conn = sqlite3.connect(stores / "personal.db")
    try:
        for event in sim.ledger.events():
            conn.execute(
                "INSERT INTO settings (id,set_id,schema_revision,key,payload,publication_state)"
                " VALUES (?,?,1,?,?,'raw')",
                (str(uuid.uuid4()), authority.LEDGER_EVENT_SET_ID, event.event_id,
                 json.dumps({"wire": event.to_json().decode("utf-8")})),
            )
        conn.commit()
        assert authority.ledger_depth(conn)[0] > 0
        _write_identity(_identity())
        assert isinstance(authority.store_fold(conn), PersonalAuthorityView)
    finally:
        conn.close()


def test_the_machine_store_is_not_given_the_personal_view(stores):
    _write_identity(_identity())
    conn = sqlite3.connect(stores / "machine.db")
    try:
        assert authority.store_fold(conn) is None
    finally:
        conn.close()
