"""Generate the personal-persona vectors consumed by the Node test.

tools/network/idkit/persona.py is the authority for the personal store's
genesis id, ``persona_personal`` and the root-signed persona binding
(auto-r2lpw.16); ceremony/ledger-event.js must reproduce each byte for byte.
personal-persona.test.mjs consumes personal-persona-vector.json, which this
script writes; tools/dashboard/tests/test_ceremony_personal_persona.py
regenerates it and asserts the committed file is current.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

# parents[6] is the repo root: tests(0) ceremony(1) js(2) static(3)
# dashboard(4) tools(5) <repo>(6) — see generate_settings_envelope_vectors.py
# for why the repo root, not tools/, goes on sys.path.
REPO_ROOT = Path(__file__).resolve().parents[6]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from tools.network.idkit import (
    PERSONAL_PERSONA_BINDING_DOMAIN,
    PERSONAL_SCOPE_DOMAIN,
    KeyPair,
    derive_persona,
    derive_personal_persona,
    personal_genesis_id,
    personal_persona_binding_input,
    sign_personal_persona_binding,
)

ROOT_SEEDS = [bytes(range(32)), bytes([0xFF] * 32), bytes(range(200, 232))]


def build_vectors() -> dict:
    roots = []
    for seed in ROOT_SEEDS:
        root = KeyPair.from_private_hex(seed.hex())
        genesis_id = personal_genesis_id(root.public_hex)
        persona = derive_personal_persona(seed)
        assert persona.public_hex == derive_persona(seed, genesis_id).public_hex
        roots.append({
            "root_seed_hex": seed.hex(),
            "root_pub": root.public_hex,
            "personal_genesis_id": genesis_id,
            "persona_pub": persona.public_hex,
            "binding_input_hex": personal_persona_binding_input(
                root.public_hex, persona.public_hex,
            ).hex(),
            "binding_sig_hex": sign_personal_persona_binding(root, persona.public_hex),
        })

    # One root_pub bit flipped: a different genesis id, so the derivation is
    # anchored on the exact root bytes, not a prefix or a normalization.
    first = roots[0]["root_pub"]
    flipped = format(int(first[-1], 16) ^ 1, "x")
    flipped_root_pub = first[:-1] + flipped
    return {
        "personal_scope_domain_hex": PERSONAL_SCOPE_DOMAIN.hex(),
        "binding_domain_hex": PERSONAL_PERSONA_BINDING_DOMAIN.hex(),
        "roots": roots,
        "flipped_root_pub": {
            "root_pub": flipped_root_pub,
            "personal_genesis_id": personal_genesis_id(flipped_root_pub),
        },
        # Inputs both sides refuse: not 64 LOWERCASE hex.
        "refused_root_pubs": [first.upper(), first[:-2], first + "00", " " + first[1:]],
    }


def main() -> None:
    if len(sys.argv) != 2:
        raise SystemExit("usage: generate_personal_persona_vectors.py OUTPUT.json")
    Path(sys.argv[1]).write_text(
        json.dumps(build_vectors(), ensure_ascii=True, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


if __name__ == "__main__":
    main()
