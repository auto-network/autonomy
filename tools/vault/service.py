"""Store-backed orchestration of the policy-class lifecycle.

One layer both the headless CLI and the acceptance tests drive. Writes seal to
the class's public key and therefore need no factor; reads and factor enrollment
open the class and remain factor-gated. Write authorization belongs to the
Settings/application layer, while this layer enforces confidentiality.
"""

from __future__ import annotations

import secrets
from dataclasses import replace

from tools.network.idkit.enrollment import verified_provisioning_key

from .errors import VaultError
from .factors import (
    PASSKEY,
    PASSWORD,
    PublishedFactor,
    create_password_factor,
    open_password_seed,
)
from .password_wrap import PasswordWrapError, canonicalize_password_wrap
from .policy_class import (
    Generation,
    PolicyClassRecord,
    create_class,
    extend_class,
    is_root_reachable,
    open_cek,
    revoke_factor,
    seal_cek,
    verify_root_generation,
)
from .recipients import PERSONAL_ROOT_RECIPIENT
from .store import VaultSecretRecord, VaultStore
from .root_anchor import RootAnchorRecord

_CEK_LEN = 32


# ── enrollment (INTENT acts — gated on the human at the ceremony) ──────────


def enroll_password_factor(store: VaultStore, factor_id: str, password: str) -> PublishedFactor:
    """Mint a password factor and persist its armor + published pub."""
    factor = create_password_factor(password, factor_id=factor_id)
    store.put_password_factor(factor_id, factor.published.public_key, factor.armor)
    return factor.published


def enroll_password_factor_material(
    store: VaultStore, factor_id: str, public_key: str, armor: str
) -> PublishedFactor:
    """Persist browser-produced password material without receiving a password.

    The browser derives the factor public key and creates the PBKDF2/AES armor;
    the server only validates and canonicalizes the armor envelope.
    """
    try:
        canonical = canonicalize_password_wrap(armor)
    except PasswordWrapError as exc:
        raise VaultError(f"armor is malformed: {exc}") from exc
    if not isinstance(public_key, str) or len(public_key) != 64:
        raise VaultError("factor public_key must be 64 hex characters")
    try:
        int(public_key, 16)
    except ValueError as exc:
        raise VaultError("factor public_key must be lowercase hexadecimal") from exc
    store.put_password_factor(factor_id, public_key, canonical)
    return PublishedFactor(factor_id, PASSWORD, public_key)


def enroll_passkey_factor(
    store: VaultStore,
    factor_id: str,
    *,
    statement,
    root_pub: str,
    row_key: str | None = None,
) -> PublishedFactor:
    """Persist a passkey factor, taking its address FROM THE ROOT'S SIGNATURE.

    This deliberately does not accept a :class:`PublishedFactor`. A public key
    handed in by a caller is a public key nobody attested, and every downstream
    seal would be addressed to it — the settings store is agent-writable by
    design (crib B1), so "the caller supplied it" is not evidence of anything.

    Taking the statement instead makes the unsafe call unrepresentable rather
    than merely discouraged: there is no argument shape that lets an unsigned
    key reach ``put_passkey_factor``. The PRF seed is still never stored, and
    still never reaches this process.
    """
    public_key = verified_provisioning_key(
        statement, root_pub=root_pub, row_key=row_key
    )
    store.put_passkey_factor(factor_id, public_key)
    return PublishedFactor(factor_id, PASSKEY, public_key)


# ── openers ────────────────────────────────────────────────────────────────


def password_seed(store: VaultStore, factor_id: str, password: str) -> bytes:
    """Open a stored password factor's armor → its 32-byte seed."""
    return open_password_seed(store.get_password_armor(factor_id), password)


# ── class lifecycle ────────────────────────────────────────────────────────


def unique_passkey_choices(store: VaultStore, credential_rows: list[dict]) -> list[dict]:
    """The policy-class chooser's passkey list: ONE entry per credential.

    An iCloud (synced) passkey is one logical key however many machines hold
    PRF slots for it, so the chooser groups the vault's per-device passkey
    factors by their WebAuthn credential and offers each credential once.

    *credential_rows* comes from the identity layer: each row carries
    ``credential_id``, ``label``, and either ``provisioning_public_keys``
    (every known device slot) or the current single ``provisioning_public_key``
    shape. Passwords never appear; a vault passkey factor with no known
    credential linkage is listed honestly on its own (label = its factor id)
    rather than hidden; credentials with no enrolled vault factor are omitted.
    """
    key_to_row: dict[str, dict] = {}
    for row in credential_rows or []:
        keys = row.get("provisioning_public_keys")
        if keys is None:
            single = row.get("provisioning_public_key")
            keys = [single] if single else []
        for key in keys:
            if isinstance(key, str) and key:
                key_to_row[key] = row

    grouped: dict[str, dict] = {}
    orphans: list[dict] = []
    for factor in store.factors():
        if factor.factor_type != "passkey":
            continue
        row = key_to_row.get(factor.public_key)
        if row is None:
            orphans.append({
                "credential_id": None,
                "label": factor.factor_id,
                "factor_ids": [factor.factor_id],
                "public_keys": [factor.public_key],
            })
            continue
        entry = grouped.setdefault(row["credential_id"], {
            "credential_id": row["credential_id"],
            "label": row.get("label") or "Passkey",
            "factor_ids": [],
            "public_keys": [],
        })
        entry["factor_ids"].append(factor.factor_id)
        entry["public_keys"].append(factor.public_key)

    choices = list(grouped.values()) + orphans
    for entry in choices:
        paired = sorted(zip(entry["factor_ids"], entry["public_keys"]))
        entry["factor_ids"] = [fid for fid, _ in paired]
        entry["public_keys"] = [key for _, key in paired]
    choices.sort(key=lambda e: (e["credential_id"] is None, (e["label"] or "").casefold(), e["credential_id"] or ""))
    return choices


def create_policy_class(
    store: VaultStore,
    policy: str,
    factor_ids: list[str],
    *,
    created_at: str,
    recovery: "PublishedRecipient | None" = None,
) -> str:
    """Create a class over already-enrolled factors (uses their pubs only).

    The personal root is ALWAYS sealed in alongside the members (widen-only
    invariant): *recovery* names the anchor recipient explicitly, or the
    store's sole enrolled root anchor is used. With no anchor enrolled the
    class cannot be created — vault bring-up comes first.
    """
    factors = [store.get_published_factor(fid) for fid in factor_ids]
    if recovery is None:
        anchor_ids = store.root_anchor_ids()
        if len(anchor_ids) != 1:
            raise VaultError(
                "a policy class needs the personal root sealed in: pass "
                f"recovery= explicitly ({len(anchor_ids)} anchors enrolled)"
            )
        recovery = store.get_root_anchor(anchor_ids[0]).published_recipient()
    record = create_class(policy, factors, created_at=created_at, recovery=recovery)
    store.put_class(record)
    return record.class_id


def _check_root_generation(record, gen, anchor: RootAnchorRecord, root_pub: str) -> None:
    """*gen* is the canonical anchor-only generation of *record*, root-signed."""
    if (
        not is_root_reachable(record)
        or record.governance["anchor_id"] != anchor.anchor_id
        or anchor.recipient_kind != PERSONAL_ROOT_RECIPIENT
    ):
        raise VaultError("the class is not root-reachable through this personal anchor")
    if anchor.root_pub != root_pub:
        raise VaultError("root anchor belongs to a different personal root")
    if (
        len(gen.wraps) != 1
        or gen.wraps[0].factor_id != anchor.anchor_id
        or gen.wraps[0].factor_type != PERSONAL_ROOT_RECIPIENT
        or gen.wraps[0].public_key != anchor.public_key
    ):
        raise VaultError("root-reachable generation must wrap only to its anchor")
    verify_root_generation(record, gen, root_pub)


def enroll_root_policy_class(
    store: VaultStore, anchor_id: str, value: dict, *, root_pub: str,
) -> str:
    """Store or reuse the one class a browser minted and root-signed for an anchor."""
    record = PolicyClassRecord.from_dict(value)
    if len(record.generations) != 1:
        raise VaultError("a new root-reachable class has exactly one generation")
    _check_root_generation(record, record.current(), store.get_root_anchor(anchor_id), root_pub)
    return store.put_root_class_once(record, anchor_id).class_id


def append_root_generation(
    store: VaultStore, class_id: str, value: dict, *, root_pub: str,
) -> PolicyClassRecord:
    """Append a browser-minted, root-signed generation to a root-reachable class."""
    record = store.get_class(class_id)
    gen = Generation.from_dict(value)
    if any(g.gen_id == gen.gen_id for g in record.generations):
        raise VaultError("generation id already exists in this class")
    if not record.governance:
        raise VaultError("the class is not root-reachable")
    successor = replace(record, generations=record.generations + (gen,))
    anchor = store.get_root_anchor(record.governance["anchor_id"])
    _check_root_generation(successor, gen, anchor, root_pub)
    store.put_class(successor)
    return successor


def enroll_root_anchor(store: VaultStore, value: dict) -> RootAnchorRecord:
    """Validate and insert a browser-created, root-signed anchor envelope."""
    record = RootAnchorRecord.from_dict(value)
    store.put_root_anchor(record)
    return record


def ensure_org_persona_anchor(store: VaultStore, root, genesis_id: str, *, created_at: str) -> str:
    """The member's ORG persona class anchor in organization *genesis_id*
    (graph://52d41773-fb9 §5.3), sealed under the personal *root*: the one
    already in *store*, or a new one put there. Returns its recipient's public
    key for the member's version-2 credential.

    The headless founding and joining create a new credential exactly as the
    dashboard ceremonies do (auto-j7zm6), so the anchor lands in the personal
    store where the browser finds it."""
    from .root_anchor import (
        create_org_persona_anchor, open_root_anchor, org_persona_anchor_id,
        org_persona_class_recipient,
    )

    anchor_id = org_persona_anchor_id(genesis_id, 0)
    if anchor_id in store.org_persona_anchor_ids(genesis_id):
        anchor = store.get_root_anchor(anchor_id)
        if anchor.root_pub != root.public_hex:
            raise VaultError(f"{anchor_id!r} is sealed under another personal root")
        seed = open_root_anchor(anchor, bytes.fromhex(root.private_hex))
    else:
        anchor, seed = create_org_persona_anchor(root, genesis_id=genesis_id, created_at=created_at)
        store.put_root_anchor(anchor)
    return org_persona_class_recipient(seed)[1]


def personal_org_persona_recipient(root, genesis_id: str) -> str:
    """:func:`ensure_org_persona_anchor` in the personal store."""
    from datetime import datetime, timezone

    from .key_holder import _scoped_db

    with VaultStore(_scoped_db("autonomy.identity.personal", None)) as store:
        return ensure_org_persona_anchor(
            store, root, genesis_id, created_at=datetime.now(timezone.utc).isoformat())


def enroll_into_class(
    store: VaultStore,
    class_id: str,
    opener_seeds: dict[str, bytes],
    new_factor_id: str,
    *,
    new_password: str | None = None,
    new_passkey_statement=None,
    root_pub: str | None = None,
    row_key: str | None = None,
) -> None:
    """Extend a class with a new factor — requires opening the class first.

    Exactly one of *new_password* / *new_passkey_statement* names the factor
    being added. A passkey is named by its ROOT-SIGNED ENROLLMENT STATEMENT and
    never by a bare public key, for the reason given on
    :func:`enroll_passkey_factor`: this call seals every existing generation to
    that address, so an unattested one is the whole attack.
    """
    record = store.get_class(class_id)
    if new_password is not None:
        factor = create_password_factor(new_password, factor_id=new_factor_id)
        store.put_password_factor(new_factor_id, factor.published.public_key, factor.armor)
        published = factor.published
    elif new_passkey_statement is not None:
        if not root_pub:
            raise VaultError(
                "enrolling a passkey needs root_pub to verify its statement against"
            )
        published = enroll_passkey_factor(
            store, new_factor_id,
            statement=new_passkey_statement, root_pub=root_pub, row_key=row_key,
        )
    else:
        raise VaultError("enroll_into_class needs a new password or passkey factor")
    store.put_class(extend_class(record, opener_seeds, published))


def revoke_and_rekey(store: VaultStore, class_id: str, factor_id: str, *, created_at: str) -> None:
    """Revoke a factor: append a new generation sealed to survivors, persist it.

    Ceremony-free (the crib's REMEDY SHAPE). Existing generations — and every
    sealed_cek under them — are left untouched; new writes use the new
    generation. Re-sealing a setting to follow the rotation is a subsequent
    write (:func:`reseal_setting`), not part of revocation.
    """
    record = store.get_class(class_id)
    store.put_class(revoke_factor(record, factor_id, created_at=created_at))


# ── secured settings ───────────────────────────────────────────────────────


def seal_setting(
    store: VaultStore,
    setting_name: str,
    class_id: str,
    genesis_id: str,
    required_policy: str,
    *,
    cek: bytes | None = None,
) -> bytes:
    """Seal a setting's data key (CEK) to its class's public key.

    Generates a fresh CEK if none is given. Returns the CEK so a caller can
    round-trip it in tests. No factor or private class material is consumed.
    """
    record = store.get_class(class_id)
    cek = cek or secrets.token_bytes(_CEK_LEN)
    sealed = seal_cek(
        record,
        cek,
        genesis_id=genesis_id,
        setting_name=setting_name,
        required_policy=required_policy,
    )
    store.put_secret(
        VaultSecretRecord(setting_name, genesis_id, class_id, required_policy, sealed)
    )
    return cek


def open_setting(
    store: VaultStore, setting_name: str, opener_seeds: dict[str, bytes]
) -> bytes:
    """Recover a setting's data key by opening its class. Requires an opener."""
    secret = store.get_secret(setting_name)
    record = store.get_class(secret.policy_class_id)
    return open_cek(
        record,
        opener_seeds,
        secret.sealed_cek,
        genesis_id=secret.genesis_id,
        setting_name=secret.setting_name,
        required_policy=secret.required_policy,
    )


def reseal_setting(
    store: VaultStore, setting_name: str, opener_seeds: dict[str, bytes]
) -> None:
    """The "next write" after a rotation: re-seal a setting's SAME data key
    to its class's current public key, so the setting follows the rotation.

    Opens the setting with *opener_seeds* to recover the CEK, then re-seals it
    to the current generation. This is what "applied lazily at the next write"
    means — a real write, not a bulk re-wrap.
    """
    secret = store.get_secret(setting_name)
    cek = open_setting(store, setting_name, opener_seeds)
    seal_setting(
        store,
        setting_name,
        secret.policy_class_id,
        secret.genesis_id,
        secret.required_policy,
        cek=cek,
    )
