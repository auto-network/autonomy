"""Personal owner-at-rest secured Settings: no organization outer layer."""

from __future__ import annotations

import base64
import hashlib
import json
import os
import sqlite3

import pytest
from cryptography.hazmat.primitives.ciphers.aead import ChaCha20Poly1305

from tools.graph import schemas, settings_ops
from tools.graph.db import GraphDB
from tools.graph.schemas.registry import (
    SCHEMAS,
    UPCONVERTERS,
    SettingSchema,
    home,
    vaulted,
)
from tools.network.idkit import KeyPair, derive_personal_persona
from tools.network.idkit.canonical import canonical_json
from tools.network.settingskit import authority
from tools.network.settingskit.envelope import sign_record
from tools.network.settingskit.personal import PersonalAuthorityView
from tools.network.storagekit import object_header
from tools.vault import ClassOpenError, PASSWORD_POLICY, create_class
from tools.vault.errors import VaultError
from tools.vault.factors import create_password_factor, open_password_seed
from tools.vault import key_holder
from tools.vault.personal_object import LOCATOR_PREFIX, is_personal_locator
from tools.vault.store import VaultStore
from tools.vault.testkit import enroll_test_anchor


SET_ID = "autonomy.test.personal-secured"
SECRET = "-----BEGIN OPENSSH PRIVATE KEY-----\nfake-only\n-----END OPENSSH PRIVATE KEY-----"


@pytest.fixture(autouse=True)
def isolated_registry_and_seams():
    schemas_snapshot = dict(SCHEMAS)
    upconverters_snapshot = dict(UPCONVERTERS)
    settings_ops.set_vault_sealer(None)
    settings_ops.set_vault_key_holder(None)
    settings_ops.set_personal_delegate_audited_key(None)
    try:
        yield
    finally:
        SCHEMAS.clear()
        SCHEMAS.update(schemas_snapshot)
        UPCONVERTERS.clear()
        UPCONVERTERS.update(upconverters_snapshot)
        settings_ops.set_vault_sealer(None)
        settings_ops.set_vault_key_holder(None)
        settings_ops.set_personal_delegate_audited_key(None)


@pytest.fixture
def personal_world(tmp_path, monkeypatch):
    db_path = tmp_path / "personal.db"
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    # personal.db roots beside the orgs tree (AUTONOMY_ORGS_DIR), not under
    # AUTONOMY_DATA_ROOT. Pin it per-test so a sibling suite's per-worker
    # AUTONOMY_ORGS_DIR (dashboard hermetic stores) can't share one settings db
    # across the xdist worker (github.token collisions / stale reads).
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.setattr(key_holder, "_scoped_db", lambda _set_id, _org: db_path)

    @home("personal")
    @vaulted("secured")
    class PersonalSecuredV1(SettingSchema):
        set_id = SET_ID
        schema_revision = 1

    schemas.register_schema(SET_ID, 1, PersonalSecuredV1)
    GraphDB(db_path).close()

    password = "operator-held-test-password"
    factor = create_password_factor(password, factor_id="operator-password")
    seed = open_password_seed(factor.armor, password)
    with VaultStore(db_path) as store:
        _, anchor = enroll_test_anchor(store)
        policy_class = create_class(
            PASSWORD_POLICY, [factor.published],
            created_at="2026-08-24T00:00:00Z", recovery=anchor,
        )
        store.put_class(policy_class)
    return db_path, policy_class, seed


def test_personal_secured_setting_seals_cold_and_opens_only_with_factor(
    personal_world,
):
    db_path, policy_class, seed = personal_world

    setting_id = settings_ops.add_setting(
        SET_ID,
        1,
        "autonomy:mac.ssh.disposable-proof",
        {"value": SECRET},
        org=None,
        vault_policy_class_id=policy_class.class_id,
    )

    with sqlite3.connect(db_path) as connection:
        stored = connection.execute(
            "SELECT payload FROM settings WHERE id = ?", (setting_id,)
        ).fetchone()[0]
        outer_objects = connection.execute(
            "SELECT COUNT(*) FROM vault_content_objects"
        ).fetchone()[0]
    locator = json.loads(stored)
    assert is_personal_locator(locator)
    _wire = locator[len(LOCATOR_PREFIX):]
    _envelope = json.loads(base64.urlsafe_b64decode(_wire + "=" * (-len(_wire) % 4)))
    assert _envelope["body_suite_id"] == "chacha20-poly1305", (
        "a secured body seals the browser-openable ChaCha20-Poly1305 suite (A-2)"
    )
    assert SECRET not in stored
    assert outer_objects == 0, "personal secured writes must bypass the org outer layer"

    member = settings_ops.read_set(SET_ID, org=None, peers=[], key_equals="autonomy:mac.ssh.disposable-proof").members[0]
    assert member.payload is None
    assert member.vault_error is None
    assert member.sealed_content_key["policy_class_id"] == policy_class.class_id

    digest = hashlib.sha256(canonical_json(member.sealed_content_key)).hexdigest()
    # B-1: the browser opens the policy class locally and hands the server only
    # this one revision's CEK. Reproduce that here with the Python open_cek — the
    # same computation the JS openContentKey mirrors (crossimpl parity in
    # tools/dashboard/tests/test_policy_class_open_crossimpl.py).
    from tools.vault.policy_class import open_cek
    from tools.vault import personal_object as pobj
    content_key = open_cek(
        policy_class,
        {"operator-password": seed},
        _envelope["sealed_cek"],
        genesis_id=pobj._GENESIS_ID,
        setting_name=_envelope["object_id"],
        required_policy=_envelope["required_policy"],
    )
    # A wrong content key fails closed at the body AEAD, never yields plaintext.
    with pytest.raises(VaultError):
        settings_ops.open_secured_setting(
            SET_ID,
            member.key,
            setting_id=setting_id,
            sealed_content_key_digest=digest,
            content_key=b"\x00" * len(content_key),
            org=None,
        )
    opened = settings_ops.open_secured_setting(
        SET_ID,
        member.key,
        setting_id=setting_id,
        sealed_content_key_digest=digest,
        content_key=content_key,
        org=None,
    )
    assert opened == {"value": SECRET}


def test_personal_secured_replacement_opens_under_its_own_revision(personal_world, monkeypatch):
    db_path, policy_class, seed = personal_world
    key = "autonomy:mac.ssh.disposable-proof"
    base_id = settings_ops.write_by_key(
        SET_ID,
        1,
        key,
        {"value": "first"},
        org=None,
        vault_policy_class_id=policy_class.class_id,
    )
    # Replacing a live secured secret needs persona_personal's signature (D8,
    # auto-r2lpw.15/.16): the member's persona, bound to the root, signs the
    # record the write path prepared, as after a root unlock.
    seed_root = os.urandom(32)
    persona = derive_personal_persona(seed_root)
    monkeypatch.setattr(authority, "personal_store_view", lambda: PersonalAuthorityView(
        root_pub=KeyPair.from_private_hex(seed_root.hex()).public_hex,
        persona_pub=persona.public_hex))
    pending = settings_ops.prepare_persona_write(
        SET_ID,
        1,
        key,
        {"value": "replacement"},
        org=None,
        vault_policy_class_id=policy_class.class_id,
    )
    replacement_id = settings_ops.commit_persona_write(
        pending, sign_record(persona, pending.record))
    assert replacement_id != base_id

    member = settings_ops.read_set(SET_ID, org=None, peers=[], key_equals=key).members[0]
    assert member.id == replacement_id, "the replacement IS the row now (auto-z4582)"
    digest = hashlib.sha256(canonical_json(member.sealed_content_key)).hexdigest()
    # B-1: server hands the browser the open bundle, the browser runs open_cek,
    # only the resulting single-revision CEK returns to open_secured_setting.
    from tools.vault.policy_class import open_cek
    bundle = settings_ops.secured_open_bundle(
        SET_ID, key, setting_id=member.id,
        sealed_content_key_digest=digest, org=None,
    )
    content_key = open_cek(
        policy_class,
        {"operator-password": seed},
        bundle["sealed_cek"],
        genesis_id=bundle["genesis_id"],
        setting_name=bundle["setting_name"],
        required_policy=bundle["policy"],
    )
    # The bundle also carries the sealed body with exactly the AAD context the
    # sealer bound, so a browser holding this CEK can open it locally.
    body = bundle["body"]
    assert body["body_suite_id"] == "chacha20-poly1305"
    assert body["genesis_id"] == bundle["genesis_id"]
    assert body["object_id"] == bundle["setting_name"]
    aad = object_header._body_aad(
        body["body_suite_id"], body["genesis_id"], body["domain_id"],
        body["object_id"], body["revision_id"], body["storage_state_id"],
    )
    assert body["version"] == object_header.OBJECT_HEADER_VERSION
    assert json.loads(ChaCha20Poly1305(content_key).decrypt(
        bytes.fromhex(body["nonce"]), bytes.fromhex(body["ciphertext"]), aad,
    )) == {"value": "replacement"}
    opened = settings_ops.open_secured_setting(
        SET_ID,
        key,
        setting_id=member.id,
        sealed_content_key_digest=digest,
        content_key=content_key,
        org=None,
    )
    assert opened == {"value": "replacement"}


def test_personal_locator_cannot_be_moved_to_another_setting(personal_world):
    db_path, policy_class, _seed = personal_world
    settings_ops.add_setting(
        SET_ID,
        1,
        "one",
        {"value": SECRET},
        org=None,
        vault_policy_class_id=policy_class.class_id,
    )
    member = settings_ops.read_set(SET_ID, org=None, peers=[], key_equals="one").members[0]
    assert member.sealed_content_key is not None

    with sqlite3.connect(db_path) as db:
        db.execute("UPDATE settings SET key = 'two' WHERE id = ?", (member.id,))

    moved = settings_ops.read_set(SET_ID, org=None, peers=[], key_equals="two").members[0]
    assert moved.payload is None
    assert moved.sealed_content_key is None
    assert moved.vault_error.reason == settings_ops.VAULT_DECRYPTION_FAILED


def test_personal_gcm_siv_secured_body_is_refused(personal_world, monkeypatch):
    """A personal secured body sealed under AES-256-GCM-SIV is refused at
    inspection and at open."""
    from tools.network.storagekit import suites
    from tools.network.storagekit.errors import SuiteError
    from tools.vault import personal_object as pobj

    _db_path, policy_class, _seed = personal_world
    monkeypatch.setattr(pobj, "SECURED_BODY_SUITE", suites.BODY_SUITE_DEFAULT)
    locator = pobj.seal_revision(
        set_id=SET_ID,
        key="one",
        setting_id="row-1",
        payload={"value": SECRET},
        policy_class=policy_class,
    )
    monkeypatch.undo()
    with pytest.raises(SuiteError):
        pobj.inspect_revision(locator, set_id=SET_ID, key="one")
    with pytest.raises(SuiteError):
        pobj.open_revision(
            locator, set_id=SET_ID, key="one", setting_id="row-1",
            content_key=bytes(32),
        )


def test_personal_audited_seals_cold_to_delegate_and_opens_with_delegate_private():
    """A-1: a personal audited revision seals COLD to the delegate's public key
    (no key holder, no factor) and opens only with the delegate private half."""
    from tools.vault import personal_object as pobj
    from tools.vault.errors import VaultError

    root_seed = bytes(range(32))
    priv_hex, pub_hex = pobj.derive_delegate_audited_recipient(root_seed)
    assert len(priv_hex) == 64 and len(pub_hex) == 64 and priv_hex != pub_hex

    # COLD write: only the published public key is needed — no VaultKeyCache, no factor.
    locator = pobj.seal_audited_revision(
        set_id="autonomy.vault.audited",
        key="anchore:bench-harness.ssh",
        setting_id="setting-abc",
        payload={"value": SECRET},
        delegate_public_hex=pub_hex,
    )
    assert pobj.is_personal_locator(locator)
    wire = locator[len(pobj.LOCATOR_PREFIX):]
    env = json.loads(base64.urlsafe_b64decode(wire + "=" * (-len(wire) % 4)))
    assert env["tier"] == "audited"
    assert env["body_suite_id"] == "aes-256-gcm-siv", "audited keeps the nonce-misuse-resistant body"
    assert "delegate_sealed_cek" in env and "sealed_cek" not in env
    assert SECRET not in locator

    # WARM read: the delegate private half opens it.
    opened = pobj.open_audited_revision(
        locator,
        set_id="autonomy.vault.audited",
        key="anchore:bench-harness.ssh",
        setting_id="setting-abc",
        delegate_private_hex=priv_hex,
    )
    assert opened == {"value": SECRET}

    # A different delegate key fails closed — never plaintext.
    other_priv, _ = pobj.derive_delegate_audited_recipient(bytes(range(1, 33)))
    with pytest.raises(VaultError):
        pobj.open_audited_revision(
            locator,
            set_id="autonomy.vault.audited",
            key="anchore:bench-harness.ssh",
            setting_id="setting-abc",
            delegate_private_hex=other_priv,
        )


def test_personal_audited_setting_seals_cold_with_published_delegate(
    tmp_path, monkeypatch
):
    """A-1 Stage 2 (write): with the delegate public key published, a personal
    audited Setting seals through the normal write path with NO vault key holder
    registered (cold write) and no policy class named."""
    from tools.vault import personal_object as pobj
    from tools.vault.store import VaultStore

    db_path = tmp_path / "personal.db"
    monkeypatch.setenv("AUTONOMY_DATA_ROOT", str(tmp_path))
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_API", raising=False)
    monkeypatch.setattr(key_holder, "_scoped_db", lambda _set_id, _org: db_path)

    AUD_SET = "autonomy.test.personal-audited"

    @home("personal")
    @vaulted("audited")
    class PersonalAuditedV1(SettingSchema):
        set_id = AUD_SET
        schema_revision = 1

    schemas.register_schema(AUD_SET, 1, PersonalAuditedV1)
    GraphDB(db_path).close()

    # The operator publishes the delegate recipient (done at unlock in production).
    root_seed = bytes(range(32))
    priv_hex, pub_hex = pobj.derive_delegate_audited_recipient(root_seed)
    with VaultStore(db_path) as store:
        store.put_delegate_audited_recipient(pub_hex)

    # COLD: the autouse fixture cleared the sealer AND the key holder.
    assert settings_ops._vault_sealer is None
    assert settings_ops._vault_key_holder is None

    setting_id = settings_ops.add_setting(
        AUD_SET, 1, "anchore:bench-harness.ssh", {"value": SECRET}, org=None,
    )

    with sqlite3.connect(db_path) as connection:
        stored = connection.execute(
            "SELECT payload FROM settings WHERE id = ?", (setting_id,)
        ).fetchone()[0]
    locator = json.loads(stored)
    assert pobj.is_personal_locator(locator)
    assert SECRET not in stored
    wire = locator[len(pobj.LOCATOR_PREFIX):]
    env = json.loads(base64.urlsafe_b64decode(wire + "=" * (-len(wire) % 4)))
    assert env["tier"] == "audited"
    assert "delegate_sealed_cek" in env and "sealed_cek" not in env

    # READ cold: no warm delegate private key -> fails closed, never plaintext.
    member = settings_ops.read_set(AUD_SET, org=None, peers=[], key_equals="anchore:bench-harness.ssh").members[0]
    assert member.payload is None
    assert member.sealed_content_key is None
    assert member.vault_error is not None
    assert member.vault_error.reason == settings_ops.VAULT_NO_KEY_HOLDER

    # READ warm: the delegate private half opens it unattended, inline.
    settings_ops.set_personal_delegate_audited_key(priv_hex)
    try:
        member = settings_ops.read_set(AUD_SET, org=None, peers=[], key_equals="anchore:bench-harness.ssh").members[0]
        assert member.vault_error is None
        assert member.sealed_content_key is None
        assert member.payload == {"value": SECRET}
    finally:
        settings_ops.set_personal_delegate_audited_key(None)
