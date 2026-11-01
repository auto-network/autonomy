"""Refusal test E2 (id-hijack sweep, beads auto-9k41b / auto-hz14e): a fleet
machine's appended ``policy_classes`` generation can no longer become the
personal sealing key.

Converted from the demonstration on review/hijack (e034de125), which passed
while the defect existed. The attack is unchanged; the assertions now say the
sealer refuses it.

Attack, exactly as the sweep entry describes it:
  1. A compromised fleet machine appends a generation to the personal
     root-reachable class C, keyed by a class key it chose, wrapped to the
     anchor's PUBLIC key. The operator's opens keep working.
  2. It writes the row under the same class_id with a later timestamp, and
     ordinary fleet sync carries it to the operator's machine.
  3. Every later secured seal on the operator's machine would encrypt to a key
     the attacker knows.

The fix: the personal root signs each generation while it is open, and the
sealer seals only to a current generation the operator's own personal root
signed. Step 2 still happens (the table stays last-writer-wins; what remains is
denial of service, out of scope); step 3 is refused with the plaintext
unwritten.

The honest machine and the compromised machine are two fleet-activated
databases. The rows cross through the production catalog's
``apply_remote_batch``, as in ``test_writer_integration``.
"""

from __future__ import annotations

import secrets
from dataclasses import replace
from itertools import groupby
from pathlib import Path
from types import SimpleNamespace

import pytest

from tools.graph import org_ops, settings_ops
from tools.graph.db import GraphDB
from tools.network.idkit.keys import KeyPair
from tools.network.idkit.sealing import derive_encapsulation_keypair
from tools.vault import key_holder, seal_cek
from tools.vault.errors import PolicyClassError
from tools.vault.policy_class import (
    _CLASS_KEY_LEN,
    ROLE_SINGLE,
    Generation,
    _class_seal_key_purpose,
    _seal_wrap,
    create_root_reachable_class,
    generation_signing_bytes,
)
from tools.vault.root_anchor import create_root_anchor
from tools.vault.store import VaultStore

GENESIS = "genesis-1"
SETTING = "autonomy.vault.secured:deploy-key"


def _sync(source: Path, target: Path) -> None:
    """Deliver every originated transaction in *source* to *target*, one
    transaction per batch, the way the sync channel does."""
    src, dst = GraphDB(source), GraphDB(target)
    try:
        journal = list(src._fleet_catalog.iter_journal())
        for _, group in groupby(
            journal, key=lambda m: (m.origin_incarnation, m.transaction_id)
        ):
            dst._fleet_catalog.apply_remote_batch(list(group))
    finally:
        src.close()
        dst.close()


def _attacker_generation(stored, anchor, signer: KeyPair | None) -> Generation:
    """Built exactly as the browser builds a generation, by a machine that
    holds no personal root: unsigned, or signed by a key it owns."""
    attacker_key = secrets.token_bytes(_CLASS_KEY_LEN)
    gen_id = secrets.token_hex(12)
    _, sealing_pub = derive_encapsulation_keypair(
        attacker_key, _class_seal_key_purpose(stored.class_id, gen_id),
    )
    gen = Generation(
        gen_id,
        (_seal_wrap(attacker_key, anchor, stored.class_id, gen_id,
                    stored.policy, ROLE_SINGLE),),
        sealing_pub,
    )
    if signer is None:
        return gen
    appended = replace(stored, generations=stored.generations + (gen,))
    return replace(gen, root_signature=signer.sign_hex(
        generation_signing_bytes(appended, gen)))


def _seal_through_the_settings_sealer(monkeypatch, db: Path, class_id: str, root_pub: str):
    """The real personal secured write path (settings_ops.py), pointed at *db*."""
    monkeypatch.setattr(key_holder, "_scoped_db", lambda *_a, **_k: db)
    monkeypatch.setattr(org_ops, "_personal_identity_member",
                        lambda: SimpleNamespace(payload={"root_pub": root_pub}))
    return settings_ops._seal_vault_payload(
        set_id="autonomy.vault.secured", schema_revision=1, key="deploy-key",
        setting_id="00000000-0000-0000-0000-000000000001",
        payload={"value": "the deploy key"}, tier="secured", org=None,
        policy_class_id=class_id,
    )


@pytest.mark.parametrize("attacker_signs", [False, True], ids=["unsigned", "foreign-signed"])
def test_e2_fleet_appended_generation_is_refused_by_the_sealer(
    tmp_path, monkeypatch, attacker_signs,
):
    honest, compromised = tmp_path / "honest.db", tmp_path / "compromised.db"
    for path, origin in ((honest, "a" * 64), (compromised, "b" * 64)):
        with GraphDB(path) as db:
            assert db.activate_fleet_sync_writers(origin)

    # The operator's machine holds a root-signed anchor and the class whose
    # first generation the personal root signed; the fleet replicates both.
    root = KeyPair.generate()
    anchor, _seed = create_root_anchor(
        root, anchor_id="personal-root-default",
        display_name="Personal root vault access", created_at="2026-11-01T00:00:00Z",
    )
    record = create_root_reachable_class(
        anchor.published_recipient(), display_name="Personal",
        created_at="2026-11-01T00:00:01Z", root=root,
    )
    with VaultStore(honest) as store:
        store.put_root_anchor(anchor)
        store.put_class(record)
    _sync(honest, compromised)

    # Control: the honest class seals through the real sealer.
    assert _seal_through_the_settings_sealer(
        monkeypatch, honest, record.class_id, root.public_hex)

    # 1. The compromised machine appends a generation under a class key it chose.
    with VaultStore(compromised) as store:
        stored = store.get_class(record.class_id)
        attacker_gen = _attacker_generation(
            stored, anchor.published_recipient(),
            KeyPair.generate() if attacker_signs else None,
        )
        store.put_class(replace(stored, generations=stored.generations + (attacker_gen,)))

    # 2. Ordinary sync still delivers it (last-writer-wins is out of scope).
    _sync(compromised, honest)
    with VaultStore(honest) as store:
        replicated = store.get_class(record.class_id)
    assert replicated.current().gen_id == attacker_gen.gen_id

    # 3. The operator's next secured seal is refused, directly ...
    with pytest.raises(PolicyClassError, match="not signed by the personal root"):
        seal_cek(replicated, secrets.token_bytes(32), genesis_id=GENESIS,
                 setting_name=SETTING, required_policy=replicated.policy,
                 root_pub=root.public_hex)
    # ... and through the settings sealer, with the plaintext unwritten.
    with pytest.raises(PolicyClassError, match="not signed by the personal root"):
        _seal_through_the_settings_sealer(
            monkeypatch, honest, record.class_id, root.public_hex)


def test_e2_a_class_carried_by_another_root_is_refused_by_the_sealer(tmp_path, monkeypatch):
    """The anchor row syncs last-writer-wins too, so the sealer trusts only the
    operator's own personal root, never whichever root signed the row."""
    db = tmp_path / "honest.db"
    impostor = KeyPair.generate()
    anchor, _seed = create_root_anchor(
        impostor, anchor_id="personal-root-default",
        display_name="Personal root vault access", created_at="2026-11-01T00:00:00Z",
    )
    record = create_root_reachable_class(
        anchor.published_recipient(), display_name="Personal",
        created_at="2026-11-01T00:00:01Z", root=impostor,
    )
    with VaultStore(db) as store:
        store.put_root_anchor(anchor)
        store.put_class(record)

    with pytest.raises(settings_ops.VaultSealerMissing, match="personal root"):
        _seal_through_the_settings_sealer(
            monkeypatch, db, record.class_id, KeyPair.generate().public_hex)
