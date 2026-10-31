"""Generate the ORG persona class recipient vectors consumed by the Node test.

Writes ``org-persona-recipient-vector.json`` (or the path given): recipient
keypairs derived from fixed anchor seeds, a Python-created ORG persona class
anchor envelope, and a version-2 PersonaKemCredential built from fixed seeds.
The envelope's seal is randomized, so it is regenerated on every run; every
other value is deterministic and must be byte-identical in JavaScript.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[6]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.network.idkit import KeyPair, derive_persona  # noqa: E402
from tools.network.storagekit import credentials  # noqa: E402
from tools.vault.recipients import (  # noqa: E402
    ORGANIZATION_PERSONA_RECIPIENT,
    POLICY_RECIPIENT_PURPOSE,
    recipient_keypair_from_seed,
)
from tools.vault.root_anchor import create_org_persona_anchor  # noqa: E402

DEFAULT_PATH = Path(__file__).with_name("org-persona-recipient-vector.json")
# RFC 8032 test vector 1, the personal root used across the ceremony tests.
ROOT_SEED = bytes.fromhex(
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
)
GENESIS_ID = "ab" * 32
ANCHOR_SEEDS = [bytes(range(32)), bytes([0xA5]) * 32, bytes(reversed(range(32)))]
KEM_SEED = bytes(range(100, 132))
AUTHORITY_HEADS = [GENESIS_ID, "cd" * 32]
CREATED_HLC = [1_761_900_000_000, 3]
CREATED_AT = "2026-10-31T08:00:00Z"


def build_vectors() -> dict:
    recipients = []
    for seed in ANCHOR_SEEDS:
        private_hex, public_hex = recipient_keypair_from_seed(
            seed, ORGANIZATION_PERSONA_RECIPIENT,
        )
        recipients.append({
            "anchor_seed_hex": seed.hex(),
            "private_key_hex": private_hex,
            "public_key_hex": public_hex,
        })

    root = KeyPair.from_private_hex(ROOT_SEED.hex())
    anchor, _seed = create_org_persona_anchor(
        root, genesis_id=GENESIS_ID, created_at=CREATED_AT,
        anchor_seed=ANCHOR_SEEDS[0],
    )
    persona = derive_persona(ROOT_SEED, GENESIS_ID)
    credential, kem_private = credentials.build(
        persona, GENESIS_ID, KEM_SEED, AUTHORITY_HEADS, CREATED_HLC,
        org_persona_class_recipient=recipients[0]["public_key_hex"],
    )
    return {
        "purpose": f"{POLICY_RECIPIENT_PURPOSE}|{ORGANIZATION_PERSONA_RECIPIENT}",
        "recipients": recipients,
        "root_seed_hex": ROOT_SEED.hex(),
        "root_pub": root.public_hex,
        "genesis_id": GENESIS_ID,
        "anchor": anchor.to_dict(),
        "credential_inputs": {
            "kem_seed_hex": KEM_SEED.hex(),
            "authority_heads": AUTHORITY_HEADS,
            "created_hlc": CREATED_HLC,
        },
        "credential": credential.to_dict(),
        "kem_private_key_hex": kem_private,
    }


def main(argv: list[str]) -> None:
    path = Path(argv[1]) if len(argv) > 1 else DEFAULT_PATH
    path.write_text(json.dumps(build_vectors(), indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv)
