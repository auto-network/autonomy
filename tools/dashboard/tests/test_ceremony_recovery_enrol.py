"""Onboarding's recovery code (ceremony/recovery-enrol.js).

The macOS onboarding run (2026-12-03) dead-ended at "Create a recovery code
before founding an organization": onboarding never made one. The browser now
adds the slot to the identity's first armor. Asserted with real crypto across
the JS -> Python boundary: the code opens the root, the password still opens
the armor, and the server's canonical-armor check accepts it.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.network.idkit import recovery
from tools.network.idkit.armor import armor_root_pub, canonicalize_armor
from tools.network.idkit.keys import KeyPair
from tools.network.idkit.root_factor_policy import open_root_with_recovery, parse_armored_envelope

REPO_ROOT = Path(__file__).resolve().parents[3]
HARNESS = (REPO_ROOT / "tools" / "dashboard" / "static" / "js" / "ceremony"
           / "tests" / "recovery-enrol-harness.mjs")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_a_code_added_at_identity_creation_opens_the_root_and_the_server_accepts_the_armor():
    root = KeyPair.generate()
    code = recovery.generate_recovery_code()
    proc = subprocess.run(
        ["node", str(HARNESS)], cwd=REPO_ROOT, check=True, capture_output=True, text=True,
        input=json.dumps({"rootSeedHex": root.private_hex, "rootPub": root.public_hex,
                          "codeHex": code.hex(), "password": "onboarding-pass"}),
    )
    out = json.loads(proc.stdout)
    assert out["passwordOpens"] is True

    envelope = parse_armored_envelope(out["armor"])
    assert envelope["recovery"]["recovery_pub"] == recovery.derive_recovery_factors(code)["recovery_pub"]
    recovered = open_root_with_recovery(envelope, code)
    assert recovered.private_hex == root.private_hex

    # The exact check POST /api/identity/personal runs before storing.
    assert armor_root_pub(canonicalize_armor(out["armor"])) == root.public_hex
