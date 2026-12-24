"""A just-enrolled passkey becomes a root factor (ceremony/passkey-root-factor.js).

On the macOS onboarding run (2026-12-03) the passkey from Secure your account
only signed in; founding an organization still asked for the password. The
operations the browser builds are run through the server's own projection:
the passkey becomes a factor with its PRF recipient, and the root policy is
"password OR passkey" — either one reaches the root, never both required.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.network.idkit.keys import KeyPair
from tools.network.idkit.root_factor_policy import parse_armored_envelope, project_operations

REPO_ROOT = Path(__file__).resolve().parents[3]
HARNESS = (REPO_ROOT / "tools" / "dashboard" / "static" / "js" / "ceremony"
           / "tests" / "passkey-root-factor-harness.mjs")


@pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")
def test_the_server_accepts_the_passkey_as_an_alternative_root_factor():
    root = KeyPair.generate()
    proc = subprocess.run(
        ["node", str(HARNESS)], cwd=REPO_ROOT, check=True, capture_output=True, text=True,
        input=json.dumps({"rootSeedHex": root.private_hex, "rootPub": root.public_hex,
                          "credentialId": "Y3JlZGVudGlhbC1pZA"}),
    )
    out = json.loads(proc.stdout)
    # Without PRF: the entry Credentials writes, and what opens the key untouched.
    assert out["signsIn"] == [{"op": "enroll_passkey", "access": True, "factor": {
        "factor_id": "pk.def456", "type": "passkey", "credential_id": "Y3JlZGVudGlhbC1pZA", "recipients": []}}]
    env = parse_armored_envelope(out["armor"])
    projected = project_operations({
        "generation": env["generation"], "root_pub": env["root_pub"], "factors": env["factors"],
        "access": env["access"], "policy": env["policy"], "recovery": env.get("recovery"),
    }, out["operations"])
    passkey = next(f for f in projected["factors"] if f["type"] == "passkey")
    assert passkey["credential_id"] == "Y3JlZGVudGlhbC1pZA"
    assert passkey["recipients"][0]["recipient_public_key"] == out["recipient"]
    policy = projected["root_policy"]
    assert policy["op"] == "or"
    leaves = {child["factor_id"] for child in policy["children"]}
    assert "pk.abc123" in leaves and len(leaves) == 2  # password OR passkey
