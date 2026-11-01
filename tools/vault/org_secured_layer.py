"""The secured layer of an organization audience (auto-189ri).

Every audience (the organization, or a chartered secret group) has one
secured layer: an ``organization`` policy class whose generations are rows
of ``autonomy.org.vault.class-generation``, each wrapped to the audience's
members' ORG persona class recipients (graph://52d41773-fb9 §5.2, §7.1).
The class has no membership and no authority of its own: a row is valid
only against the audience at the ledger frontier it cites (§5.7), and the
current generation is the newest valid one. A later row naming the same
``gen_id`` is that generation extended to a newcomer.

Minting, extending and cycling happen in the member's browser; this module
only verifies the rows and resolves the class a secured write seals to.
Refusing an invalid row at the write API and at ingest is auto-r2lpw.11.
"""

from __future__ import annotations

import json

from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID
from tools.vault.policy_class import (
    ORGANIZATION_POLICY,
    ROLE_SINGLE,
    Generation,
    PolicyClassRecord,
)
from tools.vault.recipients import ORGANIZATION_PERSONA_RECIPIENT


def _rows(org: str) -> list:
    """Every live generation row of *org*'s store, oldest first:
    ``(payload, signing_key, created_at)``."""
    from tools.graph import settings_ops

    db = settings_ops._open_read(org, CLASS_GENERATION_SET_ID)
    try:
        found = db.conn.execute(
            "SELECT payload, signing_key, created_at FROM settings "
            "WHERE set_id = ? AND supersedes IS NULL AND excludes IS NULL "
            "ORDER BY created_at, rowid",
            (CLASS_GENERATION_SET_ID,),
        ).fetchall()
    finally:
        db.close()
    return [(json.loads(payload), signing_key, created_at)
            for payload, signing_key, created_at in found]


def _audience_members(fold, audience_id: str):
    """``{current_key: MemberView}`` of the audience *audience_id* in *fold*,
    or None when the fold has no such audience."""
    if audience_id == fold.genesis_id:
        keys = {m.current_key for m in fold.members.values() if m.roles}
    elif audience_id in fold.groups:
        keys = set(fold.group_members(audience_id))
    else:
        return None
    return {m.current_key: m for m in fold.members.values() if m.current_key in keys}


def _recipient(member) -> str | None:
    """The member's published ORG persona class recipient, or None (a
    version-1 credential publishes none until auto-biqme rotates it)."""
    credential = member.kem_credential or {}
    return credential.get("org_persona_class_recipient") or None


def generation_valid(row: dict, author: str | None, fold_at) -> bool:
    """§5.7: the author is a current member of the audience at the cited
    frontier, and the wraps are exactly that audience's members with a
    published recipient, each wrap's public key that member's recipient.
    ``fold_at(heads)`` folds the organization ledger at *heads*."""
    try:
        fold = fold_at(list(row["frontier"]))
    except Exception:  # noqa: BLE001 — a frontier this ledger cannot fold is not valid
        return False
    members = _audience_members(fold, row["class_id"])
    if members is None or author not in members:
        return False
    expected = {(m.persona, _recipient(m)) for m in members.values() if _recipient(m)}
    wraps = row["wraps"]
    actual = {(w.get("factor_id"), w.get("public_key")) for w in wraps}
    return (
        len(actual) == len(wraps)
        and all(w.get("factor_type") == ORGANIZATION_PERSONA_RECIPIENT
                and w.get("role") == ROLE_SINGLE for w in wraps)
        and actual == expected
    )


def _valid_generations(org: str, fold_at) -> dict:
    """``{audience_id: [(gen_id, minted_at, newest valid row), ...]}``, each
    list in minting order."""
    out: dict = {}
    for row, author, created_at in _rows(org):
        if not generation_valid(row, author, fold_at):
            continue
        gens = out.setdefault(row["class_id"], {})
        if row["gen_id"] in gens:
            minted_at, _older = gens[row["gen_id"]]
            gens[row["gen_id"]] = (minted_at, row)       # extended
        else:
            gens[row["gen_id"]] = (created_at, row)
    return {aid: [(gid, minted, row) for gid, (minted, row) in gens.items()]
            for aid, gens in out.items()}


def _ledger_fold_at(org: str):
    from tools.network.ledger import LedgerStore, org_ledger_db_path

    def fold_at(heads):
        with LedgerStore(org_ledger_db_path(org)) as store:
            return store.fold(heads=heads)

    return fold_at


def current_class(org: str, audience_id: str, *, fold_at=None) -> PolicyClassRecord | None:
    """The audience's secured layer as a class whose current generation is
    the newest valid one, or None when it has no valid generation yet."""
    gens = _valid_generations(org, fold_at or _ledger_fold_at(org)).get(audience_id)
    if not gens:
        return None
    return PolicyClassRecord(
        class_id=audience_id,
        policy=ORGANIZATION_POLICY,
        generations=tuple(Generation.from_dict({
            "gen_id": row["gen_id"], "wraps": row["wraps"],
            "sealing_public_key": row["sealing_public_key"],
        }) for _gid, _minted, row in gens),
        created_at=gens[-1][1],
    )


def current_generations(org: str, *, fold_at=None) -> dict:
    """Per audience with a valid generation, its newest one:
    ``{audience_id: {"gen_id", "generation", "minted_at", "recipients"}}``.
    ``generation`` is its 1-based position among the audience's valid
    generations; ``minted_at`` the ISO-8601 UTC time its first row was
    written; ``recipients`` the persona keys it is wrapped to."""
    out = {}
    for audience_id, gens in _valid_generations(org, fold_at or _ledger_fold_at(org)).items():
        gen_id, minted_at, row = gens[-1]
        out[audience_id] = {
            "gen_id": gen_id,
            "generation": len(gens),
            "minted_at": minted_at,
            "recipients": [w["factor_id"] for w in row["wraps"]],
        }
    return out
