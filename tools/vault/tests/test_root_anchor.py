"""Root-reachable policy classes: one stable anchor behind personal root."""

from __future__ import annotations

import dataclasses
import json
import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from tools.network.idkit.keys import KeyPair
from tools.vault import service
from tools.vault.errors import ClassOpenError, VaultError
from tools.vault.policy_class import (
    Generation,
    PolicyClassError,
    PolicyClassRecord,
    create_root_reachable_class,
    governance_policy,
    is_root_reachable,
    open_cek,
    seal_cek,
)
from tools.vault.recipients import (
    ORGANIZATION_PERSONA_RECIPIENT,
    PERSONAL_ROOT_RECIPIENT,
    recipient_public_from_seed,
)
from tools.vault.root_anchor import (
    RootAnchorRecord,
    anchor_recipient_kind,
    create_org_persona_anchor,
    create_root_anchor,
    open_root_anchor,
    org_persona_anchor_id,
    org_persona_class_recipient,
    parse_org_persona_anchor_id,
)
from tools.vault.factors import create_password_factor
from tools.vault.store import VaultStore


def _world():
    root = KeyPair.generate()
    anchor, seed = create_root_anchor(
        root,
        anchor_id="personal-root-default",
        display_name="Personal root vault access",
        created_at="2026-08-24T00:00:00Z",
        anchor_seed=bytes(range(32)),
    )
    store = VaultStore()
    service.enroll_root_anchor(store, anchor.to_dict())
    class_id = service.enroll_root_policy_class(
        store, anchor.anchor_id, _root_class(root, anchor).to_dict(),
        root_pub=root.public_hex,
    )
    return root, anchor, seed, store, store.get_class(class_id)


def _root_class(root, anchor):
    return create_root_reachable_class(
        anchor.published_recipient(),
        display_name="Personal root vault",
        created_at="2026-08-24T00:00:01Z",
        root=root,
    )


def test_root_gesture_opens_anchor_then_class_and_cek():
    root, anchor, anchor_seed, store, record = _world()
    try:
        assert is_root_reachable(record)
        assert record.policy == governance_policy(record.governance)
        assert record.factor_ids() == (anchor.anchor_id,)
        opened_anchor = open_root_anchor(
            anchor, bytes.fromhex(root.private_hex),
        )
        assert opened_anchor == anchor_seed

        cek = bytes(reversed(range(32)))
        sealed = seal_cek(
            record,
            cek,
            genesis_id="genesis-personal",
            setting_name="mac.ssh.private-key",
            required_policy=record.policy,
            root_pub=root.public_hex,
        )
        assert open_cek(
            record,
            {anchor.anchor_id: opened_anchor},
            sealed,
            genesis_id="genesis-personal",
            setting_name="mac.ssh.private-key",
            required_policy=record.policy,
        ) == cek
    finally:
        store.close()


def test_root_class_neither_enumerates_nor_accepts_root_armor_factors():
    _root, anchor, anchor_seed, store, record = _world()
    try:
        assert record.governance == {
            "v": 1,
            "form": "root-reachable",
            "anchor_id": anchor.anchor_id,
            "display_name": "Personal root vault",
        }
        with pytest.raises(ClassOpenError, match="anchor was not opened"):
            from tools.vault.policy_class import open_class
            open_class(record, {"some-password": anchor_seed})
    finally:
        store.close()


def test_wrong_root_cannot_open_anchor_and_record_tampering_is_detected():
    _root, anchor, _seed, store, _record = _world()
    try:
        with pytest.raises(VaultError, match="does not open this vault anchor"):
            open_root_anchor(anchor, bytes.fromhex(KeyPair.generate().private_hex))
        tampered = {**anchor.to_dict(), "display_name": "Attacker anchor"}
        with pytest.raises(VaultError, match="not signed"):
            RootAnchorRecord.from_dict(tampered)
    finally:
        store.close()


def test_anchor_enrollment_is_idempotent_but_not_replaceable():
    _root, anchor, _seed, store, _record = _world()
    try:
        store.put_root_anchor(anchor)
        replacement = dataclasses.replace(anchor, display_name="Replacement")
        with pytest.raises(VaultError, match="cannot be replaced"):
            store.put_root_anchor(replacement)
    finally:
        store.close()


def test_concurrent_login_bootstrap_mints_only_one_root_class(tmp_path):
    path = tmp_path / "personal-vault.db"
    root = KeyPair.generate()
    anchor, _seed = create_root_anchor(
        root,
        anchor_id="personal-root-default",
        display_name="Personal root vault access",
        created_at="2026-08-24T00:00:00Z",
    )
    with VaultStore(path) as store:
        store.put_root_anchor(anchor)

    def ensure(_index):
        with VaultStore(path) as store:
            return service.enroll_root_policy_class(
                store, anchor.anchor_id, _root_class(root, anchor).to_dict(),
                root_pub=root.public_hex,
            )

    with ThreadPoolExecutor(max_workers=2) as pool:
        class_ids = list(pool.map(ensure, range(2)))

    assert class_ids[0] == class_ids[1]
    with VaultStore(path) as store:
        assert store.class_ids() == [class_ids[0]]


def test_root_class_wire_round_trip_keeps_governance_commitment():
    _root, _anchor, _seed, store, record = _world()
    try:
        decoded = PolicyClassRecord.from_dict(record.to_dict())
        assert decoded == record
        forged = {**record.to_dict(), "policy": "password"}
        with pytest.raises(VaultError, match="governance commitment"):
            PolicyClassRecord.from_dict(forged)
    finally:
        store.close()


def _node(value: dict) -> dict:
    runner = (
        Path(__file__).resolve().parents[2]
        / "dashboard/static/js/ceremony/tests/root-anchor-runner.mjs"
    )
    result = subprocess.run(
        ["node", str(runner)],
        input=json.dumps(value),
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    return json.loads(result.stdout)


def test_python_anchor_opens_byte_identically_in_browser_crypto():
    root, anchor, seed, store, _record = _world()
    try:
        result = _node({
            "action": "open",
            "root_seed": root.private_hex,
            "anchor": anchor.to_dict(),
        })
        assert result["anchor_seed"] == seed.hex()
    finally:
        store.close()


def test_browser_anchor_is_accepted_and_opened_by_python():
    root = KeyPair.generate()
    seed = bytes(reversed(range(32)))
    result = _node({
        "action": "create",
        "root_seed": root.private_hex,
        "root_pub": root.public_hex,
        "anchor_id": "browser-root-default",
        "display_name": "Browser-created personal anchor",
        "created_at": "2026-08-24T00:00:00Z",
        "anchor_seed": seed.hex(),
    })
    anchor = RootAnchorRecord.from_dict(result["anchor"])
    assert open_root_anchor(anchor, bytes.fromhex(root.private_hex)) == seed


def test_browser_refuses_a_store_substituted_anchor_before_decrypting():
    root, anchor, _seed, store, _record = _world()
    try:
        forged = {**anchor.to_dict(), "display_name": "Substituted anchor"}
        runner = (
            Path(__file__).resolve().parents[2]
            / "dashboard/static/js/ceremony/tests/root-anchor-runner.mjs"
        )
        result = subprocess.run(
            ["node", str(runner)],
            input=json.dumps({
                "action": "open",
                "root_seed": root.private_hex,
                "anchor": forged,
            }),
            capture_output=True,
            text=True,
            check=False,
        )
        assert result.returncode != 0
        assert "not signed by this personal root" in result.stderr
    finally:
        store.close()


# ── root-signed generations (auto-hz14e / auto-9k41b) ───────────────────

def _seal(record, root_pub):
    return seal_cek(record, b"\x01" * 32, genesis_id="g", setting_name="s",
                    required_policy=record.policy, root_pub=root_pub)


def _appended(root, anchor, record, *, signer=None):
    """*record* plus a fresh generation minted in the browser by *signer*."""
    generation = _node({
        "action": "mint_generation", "root_seed": (signer or root).private_hex,
        "record": record.to_dict(), "anchor": anchor.to_dict(),
    })["generation"]
    return generation, dataclasses.replace(
        record, generations=record.generations + (Generation.from_dict(generation),))


def test_seal_refuses_a_generation_the_personal_root_did_not_sign():
    root, anchor, _seed, store, record = _world()
    try:
        assert _seal(record, root.public_hex)["gen_id"] == record.current().gen_id
        unsigned = dataclasses.replace(record, generations=(
            dataclasses.replace(record.current(), root_signature=None),))
        foreign = _appended(root, anchor, record, signer=KeyPair.generate())[1]
        tampered = dataclasses.replace(record, generations=(dataclasses.replace(
            record.current(), sealing_public_key="00" * 32),))
        for bad, root_pub in ((unsigned, root.public_hex), (foreign, root.public_hex),
                              (tampered, root.public_hex), (record, None),
                              (record, KeyPair.generate().public_hex)):
            with pytest.raises(PolicyClassError):
                _seal(bad, root_pub)
    finally:
        store.close()


def test_browser_minted_class_is_accepted_sealed_to_and_opened_by_python():
    root, anchor, seed, store, _record = _world()
    try:
        value = _node({
            "action": "mint_class", "root_seed": root.private_hex,
            "anchor": anchor.to_dict(), "display_name": "Personal root vault",
            "created_at": "2026-11-01T00:00:00Z",
        })["policy_class"]
        fresh = VaultStore()
        fresh.put_root_anchor(anchor)
        class_id = service.enroll_root_policy_class(
            fresh, anchor.anchor_id, value, root_pub=root.public_hex)
        minted = fresh.get_class(class_id)
        assert _node({"action": "verify", "record": value, "root_pub": root.public_hex,
                      "root_seed": root.private_hex})["signed"] is True
        sealed = _seal(minted, root.public_hex)
        assert open_cek(minted, {anchor.anchor_id: seed}, sealed, genesis_id="g",
                        setting_name="s", required_policy=minted.policy) == b"\x01" * 32
        with pytest.raises(VaultError, match="different personal root"):
            service.enroll_root_policy_class(
                fresh, anchor.anchor_id, value,
                root_pub=KeyPair.generate().public_hex)
    finally:
        store.close()


def test_legacy_unsigned_class_gains_a_signed_generation_and_keeps_old_secrets():
    root, anchor, seed, store, record = _world()
    try:
        legacy = dataclasses.replace(record, generations=(
            dataclasses.replace(record.current(), root_signature=None),))
        legacy_store = VaultStore()
        legacy_store.put_root_anchor(anchor)
        legacy_store.put_class(legacy)
        # A secret sealed to generation 1 before the fix (same key; the
        # signed twin stands in for the pre-fix sealer).
        old = _seal(record, root.public_hex)
        assert _node({"action": "verify", "record": legacy.to_dict(),
                      "root_pub": root.public_hex,
                      "root_seed": root.private_hex})["signed"] is False
        with pytest.raises(PolicyClassError, match="unlock to re-sign"):
            _seal(legacy, root.public_hex)

        with pytest.raises(VaultError):  # a foreign signer cannot append
            service.append_root_generation(
                legacy_store, legacy.class_id,
                _appended(root, anchor, legacy, signer=KeyPair.generate())[0],
                root_pub=root.public_hex)
        generation, _ = _appended(root, anchor, legacy)
        migrated = service.append_root_generation(
            legacy_store, legacy.class_id, generation, root_pub=root.public_hex)
        assert migrated.generations[0] == legacy.generations[0]
        assert _seal(migrated, root.public_hex)["gen_id"] == generation["gen_id"]
        assert open_cek(migrated, {anchor.anchor_id: seed}, old, genesis_id="g",
                        setting_name="s", required_policy=migrated.policy) == b"\x01" * 32
    finally:
        store.close()


# ── ORG persona class anchor (auto-r2lpw.8, graph://52d41773-fb9 §5.3) ──────

GENESIS = "ab" * 32


def test_org_persona_anchor_id_names_genesis_counter_and_kind():
    assert org_persona_anchor_id(GENESIS) == f"{GENESIS}:0"
    assert org_persona_anchor_id(GENESIS, 3) == f"{GENESIS}:3"
    assert parse_org_persona_anchor_id(f"{GENESIS}:3") == (GENESIS, 3)
    for not_org in ("personal-root-default", f"{GENESIS}:", f"{GENESIS}:01",
                    f"{GENESIS[:-2]}:0", f"{GENESIS.upper()}:0", None):
        assert parse_org_persona_anchor_id(not_org) is None
    for bad in (-1, True, "0"):
        with pytest.raises(VaultError):
            org_persona_anchor_id(GENESIS, bad)
    assert anchor_recipient_kind(f"{GENESIS}:0") == ORGANIZATION_PERSONA_RECIPIENT
    assert anchor_recipient_kind("personal-root-default") == PERSONAL_ROOT_RECIPIENT


def test_org_persona_anchor_seals_a_random_seed_to_the_root_and_derives_the_recipient():
    root = KeyPair.generate()
    record, seed = create_org_persona_anchor(
        root, genesis_id=GENESIS, created_at="2026-10-31T00:00:00Z",
    )
    again, other_seed = create_org_persona_anchor(
        root, genesis_id=GENESIS, created_at="2026-10-31T00:00:00Z",
    )
    assert seed != other_seed and len(seed) == 32  # random per anchor
    assert record.anchor_id == f"{GENESIS}:0"
    assert set(record.to_dict()) == {
        "v", "anchor_id", "display_name", "root_pub", "public_key",
        "sealed_seed", "created_at", "signature",
    }
    assert seed.hex() not in json.dumps(record.to_dict())
    assert RootAnchorRecord.from_dict(record.to_dict()) == record
    assert open_root_anchor(record, bytes.fromhex(root.private_hex)) == seed

    private_hex, public_hex = org_persona_class_recipient(seed)
    assert record.public_key == public_hex
    assert record.published_recipient().recipient_kind == ORGANIZATION_PERSONA_RECIPIENT
    assert public_hex != recipient_public_from_seed(seed, PERSONAL_ROOT_RECIPIENT)
    assert private_hex not in json.dumps(record.to_dict())

    with pytest.raises(VaultError):
        open_root_anchor(record, bytes.fromhex(KeyPair.generate().private_hex))


def test_relabeling_an_anchor_kind_breaks_its_signature():
    root = KeyPair.generate()
    record, _ = create_org_persona_anchor(root, genesis_id=GENESIS, created_at="t")
    with pytest.raises(VaultError):
        RootAnchorRecord.from_dict({**record.to_dict(), "anchor_id": "personal-root-default"})


def test_store_keeps_org_persona_anchors_out_of_the_personal_anchor_set():
    root = KeyPair.generate()
    personal, _ = create_root_anchor(
        root, anchor_id="personal-root-default",
        display_name="Personal root vault access", created_at="t",
    )
    first, _ = create_org_persona_anchor(root, genesis_id=GENESIS, created_at="t")
    other_org, _ = create_org_persona_anchor(root, genesis_id="cd" * 32, created_at="t")
    rotated, _ = create_org_persona_anchor(root, genesis_id=GENESIS, n=1, created_at="t")
    store = VaultStore()
    for record in (first, personal, other_org, rotated):
        service.enroll_root_anchor(store, record.to_dict())

    assert store.root_anchor_ids() == ["personal-root-default"]
    assert store.org_persona_anchor_ids() == sorted(
        [first.anchor_id, rotated.anchor_id, other_org.anchor_id]
    )
    assert store.org_persona_anchor_ids(GENESIS) == [first.anchor_id, rotated.anchor_id]
    assert store.get_root_anchor(first.anchor_id) == first
    # Insert-only, one per id.
    replacement, _ = create_org_persona_anchor(root, genesis_id=GENESIS, created_at="t")
    with pytest.raises(VaultError):
        store.put_root_anchor(replacement)

    # The sole personal anchor is still found for personal classes.
    factor = create_password_factor("pw", factor_id="pw")
    store.put_password_factor("pw", factor.published.public_key, factor.armor)
    class_id = service.create_policy_class(store, "password", ["pw"], created_at="t")
    wraps = store.get_class(class_id).generations[0].wraps
    assert {w.factor_type for w in wraps} == {"password", PERSONAL_ROOT_RECIPIENT}
