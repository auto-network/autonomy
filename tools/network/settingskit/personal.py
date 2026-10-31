"""The personal store's authority: one member, no ledger (auto-r2lpw.16).

Personal stays its own store and has no ledger (operator ruling, session
75efa8ca-b61). Writes that require a persona signature are nonetheless
signed there too (graph://52d41773-fb9 §12 item 3, amending
graph://21a0da9e-1c2), by ``persona_personal`` — the persona derived from
the root over the fixed personal genesis id
(:func:`tools.network.idkit.personal_genesis_id`). This module is the
authority :func:`tools.network.settingskit.boundary.check_signer` judges
those rows against: exactly the fold methods the boundary calls, answering
for one member.

A verifier holds only ``root_pub``, and the persona's public key is a
function of the root SEED, so the root names it: the personal identity row
carries ``persona_pub`` and the root's signature binding it
(:func:`tools.network.idkit.verify_personal_persona_binding`). The view is
built only from a binding that verifies against the current ``root_pub``.
A root rotation changes ``root_pub``, hence the genesis id, hence the
persona, and the old binding stops verifying: there is no revocation record.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional

from tools.network.idkit import personal_genesis_id, verify_personal_persona_binding
from tools.network.idkit.errors import IdkitError


@dataclass(frozen=True)
class PersonalMember:
    """The one member: its persona is its only key, and it names no role."""

    persona: str
    current_key: str
    roles: tuple = ()


class PersonalAuthorityView:
    """A synthesized one-member authority for the personal store.

    The only member is ``persona_personal``, which holds every scope within
    the personal store; no key is revoked and nothing delegates."""

    def __init__(self, *, root_pub: str, persona_pub: str):
        self.root = root_pub
        self.genesis_id = personal_genesis_id(root_pub)
        self.persona = persona_pub
        self.members: dict[str, PersonalMember] = {
            persona_pub: PersonalMember(persona=persona_pub, current_key=persona_pub),
        }
        self.role_defs: dict = {}
        self.delegation_parents: dict[str, tuple] = {}

    def persona_for_key(self, key: str) -> Optional[str]:
        return self.persona if key == self.persona else None

    def key_revoked(self, key: str) -> bool:
        return False

    def holds(self, key: str, scope: str) -> bool:
        return key == self.persona


def personal_view_from_identity(payload: object) -> Optional[PersonalAuthorityView]:
    """The view for a personal identity row's *payload*, or None.

    ``root_pub`` is the payload's, else the armor's enclosed public key (as
    the unlock route reads it). None when the row carries no persona binding
    yet, or one that does not verify against that ``root_pub`` — a store
    with no verifiable persona judges every signed row as an unknown signer.
    """
    if not isinstance(payload, Mapping):
        return None
    persona_pub = payload.get("persona_pub")
    signature = payload.get("persona_binding_sig")
    if not isinstance(persona_pub, str) or not isinstance(signature, str):
        return None
    root_pub = payload.get("root_pub")
    if not root_pub:
        armor = payload.get("armored_private_key")
        if not isinstance(armor, str):
            return None
        from tools.network.idkit.armor import ArmorError, armor_root_pub

        try:
            root_pub = armor_root_pub(armor)
        except ArmorError:
            return None
    try:
        verify_personal_persona_binding(root_pub, persona_pub, signature)
    except IdkitError:
        return None
    return PersonalAuthorityView(root_pub=root_pub, persona_pub=persona_pub)
