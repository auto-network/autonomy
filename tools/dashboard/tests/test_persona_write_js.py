"""The browser half of persona-signed writes (auto-r2lpw.15).

A record the dashboard builds with ``settingskit.envelope.build_record`` is
signed by ``ceremony/persona-write.js`` with the persona the browser derives
from the opened root, and Python's ``verify_record`` accepts that signature:
for an organization persona and for persona_personal. The node suite checks
the deposit flow: one unlock, only the signature sent, no private key
material in any request."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

from tools.network.idkit import KeyPair, derive_personal_persona, derive_persona, personal_genesis_id
from tools.network.idkit.errors import SignatureError
from tools.network.settingskit.envelope import build_record, verify_record

REPO_ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).parent
needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node not on PATH")


def _sign_in_browser(seed: bytes, record: dict) -> str:
    result = subprocess.run(
        # A program driven with an argument, kept out of the *.mjs suites
        # beside this file so `node --test tests/*.mjs` does not run it bare.
        ["node", str(HERE / "node_programs" / "persona_sign_runner.mjs"),
         json.dumps({"seed_hex": seed.hex(), "record": record})],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return result.stdout.strip()


def _record(genesis: str, signing_key: str) -> dict:
    return build_record(
        org=genesis, set_id="autonomy.vault.secured", key="s", schema_revision=1,
        publication_state="raw", deprecated=False, successor_id=None,
        payload="sealed-locator", signed_at=1_700_000_000_000,
        signing_key=signing_key, witness={"t": 1_700_000_000, "sig": "ab"},
    )


@needs_node
def test_an_organization_persona_signature_from_the_browser_verifies():
    seed = os.urandom(32)
    genesis = "cd" * 32
    record = _record(genesis, derive_persona(seed, genesis).public_hex)
    verify_record(record, _sign_in_browser(seed, record))


@needs_node
def test_a_personal_persona_signature_from_the_browser_verifies():
    seed = os.urandom(32)
    root_pub = KeyPair.from_private_hex(seed.hex()).public_hex
    record = _record(personal_genesis_id(root_pub), derive_personal_persona(seed).public_hex)
    signature = _sign_in_browser(seed, record)
    verify_record(record, signature)
    # The signature covers the record: any other field fails.
    with pytest.raises(SignatureError):
        verify_record({**record, "key": "other"}, signature)


@needs_node
def test_browser_deposit_flow():
    result = subprocess.run(
        ["node", "--test", str(HERE / "persona_write.test.mjs")],
        cwd=REPO_ROOT, capture_output=True, text=True, timeout=60,
    )
    assert result.returncode == 0, result.stdout[-4000:] + result.stderr[-4000:]
