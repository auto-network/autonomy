"""ORG persona class anchor and recipient (auto-r2lpw.8, graph://52d41773-fb9 §5.3, §5.4).

Shared Python/JavaScript vectors, then one test organization whose two
members publish their first PersonaKemCredential through the real founding
and join ceremonies: each credential is version 2 and carries the recipient
derived from that member's own anchor, and no request either ceremony sent
to the dashboard holds an anchor seed or a recipient private key (matrix S10).
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from tools.network.idkit import KeyPair, derive_persona
from tools.network.ledger.events import Event, make_event
from tools.network.ledger.hlc import HLC
from tools.network.ledger.store import LedgerStore
from tools.network.storagekit.credentials import validate, verify_against_fold
from tools.vault.recipients import ORGANIZATION_PERSONA_RECIPIENT
from tools.vault.root_anchor import (
    RootAnchorRecord,
    open_root_anchor,
    org_persona_class_recipient,
)

REPO_ROOT = Path(__file__).resolve().parents[4]
CEREMONY_TESTS = REPO_ROOT / "tools/dashboard/static/js/ceremony/tests"
GENERATOR = CEREMONY_TESTS / "generate_org_persona_recipient_vectors.py"
VECTOR_PATH = CEREMONY_TESTS / "org-persona-recipient-vector.json"
NODE_VECTOR_TEST = CEREMONY_TESTS / "org-persona-recipient.test.mjs"
NODE_CEREMONIES = CEREMONY_TESTS / "org-persona-ceremonies.mjs"

# The envelope's HPKE seal is randomized; everything else is deterministic.
_RANDOMIZED = {("anchor", "sealed_seed"), ("anchor", "signature")}

needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is required")

FOUNDER_SEED = bytes.fromhex(
    "9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60"
)
JOINER_SEED = bytes(range(32, 64))


def _node(script: Path, *args: str, stdin: dict | None = None) -> dict:
    completed = subprocess.run(
        ["node", str(script), *args],
        cwd=REPO_ROOT,
        input=None if stdin is None else json.dumps(stdin),
        check=True,
        capture_output=True,
        text=True,
    )
    return json.loads(completed.stdout)


def _deterministic(vector: dict) -> dict:
    out = json.loads(json.dumps(vector))
    for outer, inner in _RANDOMIZED:
        out[outer].pop(inner)
    return out


def test_committed_vectors_are_what_python_derives_today(tmp_path):
    fresh_path = tmp_path / "vector.json"
    subprocess.run([sys.executable, str(GENERATOR), str(fresh_path)], cwd=REPO_ROOT, check=True)
    committed = json.loads(VECTOR_PATH.read_text())
    assert _deterministic(json.loads(fresh_path.read_text())) == _deterministic(committed)

    record = RootAnchorRecord.from_dict(committed["anchor"])
    assert record.recipient_kind == ORGANIZATION_PERSONA_RECIPIENT
    seed = open_root_anchor(record, bytes.fromhex(committed["root_seed_hex"]))
    assert seed.hex() == committed["recipients"][0]["anchor_seed_hex"]
    assert validate(committed["credential"]).org_persona_class_recipient == record.public_key


@needs_node
def test_javascript_derives_byte_identical_recipients_and_credentials():
    vector = json.loads(VECTOR_PATH.read_text())
    result = _node(NODE_VECTOR_TEST, str(VECTOR_PATH))
    root_seed = bytes.fromhex(vector["root_seed_hex"])

    js_anchor = RootAnchorRecord.from_dict(result["js_anchor"])
    assert js_anchor.anchor_id == vector["genesis_id"] + ":1"
    assert open_root_anchor(js_anchor, root_seed).hex() == vector["recipients"][2]["anchor_seed_hex"]
    assert js_anchor.published_recipient().recipient_kind == ORGANIZATION_PERSONA_RECIPIENT

    fresh = RootAnchorRecord.from_dict(result["fresh_anchor"])
    seed = open_root_anchor(fresh, root_seed)
    assert org_persona_class_recipient(seed)[1] == fresh.public_key


def _requests_hold(requests: list, secrets: list[str]) -> list[str]:
    return [
        f"{r['method']} {r['url']}"
        for r in requests
        for secret in secrets
        if secret in (r["url"] + (r["body"] or ""))
    ]


@needs_node
def test_every_member_of_a_test_organization_publishes_the_recipient(tmp_path):
    now = int(time.time() * 1000)
    founder_root = KeyPair.from_private_hex(FOUNDER_SEED.hex())
    joiner_root = KeyPair.from_private_hex(JOINER_SEED.hex())

    founded = _node(NODE_CEREMONIES, stdin={
        "action": "found", "org": "acme", "org_id": "00000000-0000-4000-8000-0000000000a1",
        "root_seed_hex": FOUNDER_SEED.hex(), "root_pub": founder_root.public_hex, "now": now,
    })
    urls = [f"{r['method']} {r['url']}" for r in founded["requests"]]
    # The anchor is stored before the founding batch publishes its recipient.
    assert urls.index("POST /api/identity/vault-anchors") < urls.index("POST /api/network/ledger/found")
    posted = [json.loads(r["body"])["anchor"] for r in founded["requests"]
              if r["url"] == "/api/identity/vault-anchors"]
    assert founded["org_persona_anchor"] in posted

    with LedgerStore(tmp_path / "ledger.db") as store:
        for wire in founded["wires"]:
            store.append_wire(wire.encode())
        genesis_id = store.genesis_id
        founder_persona = derive_persona(FOUNDER_SEED, genesis_id)
        joiner_persona = derive_persona(JOINER_SEED, genesis_id)
        invite_id = store.append(make_event(founder_persona, {
            "type": "invite", "granted_role": "owner", "expiry": now + 10**9,
            "sponsor": founder_persona.public_hex, "invite_pub": joiner_persona.public_hex,
        }, list(store.heads()), HLC(now + 10, 0)))

        joined = _node(NODE_CEREMONIES, stdin={
            "action": "join", "org": "acme", "genesis_id": genesis_id,
            "heads": sorted(store.heads()), "max_hlc": [now + 10, 0],
            "invite_ref": invite_id, "root_seed_hex": JOINER_SEED.hex(),
            "root_pub": joiner_root.public_hex,
        })
        joiner_anchor = json.loads(joined["requests"][-1]["body"])["anchor"]
        assert [f"{r['method']} {r['url']}" for r in joined["requests"]] == [
            "GET /api/identity/vault-anchors", "POST /api/identity/vault-anchors",
        ]
        store.append(Event.from_dict(joined["event"]))
        frontier = store.fold(now=now + 20)

    members = {founder_persona.public_hex: (founded["org_persona_anchor"], FOUNDER_SEED,
                                            founded["requests"]),
               joiner_persona.public_hex: (joiner_anchor, JOINER_SEED, joined["requests"])}
    assert set(frontier.members) == set(members)
    for persona_pub, (anchor, root_seed, requests) in members.items():
        member = frontier.members[persona_pub]
        assert member.kem_credential is not None
        credential = verify_against_fold(member.kem_credential, frontier)
        assert credential.version == 2

        record = RootAnchorRecord.from_dict(anchor)
        assert record.anchor_id == f"{genesis_id}:0"
        anchor_seed = open_root_anchor(record, root_seed)
        recipient_private, recipient_public = org_persona_class_recipient(anchor_seed)
        assert credential.org_persona_class_recipient == recipient_public
        assert credential.kem_public_key != recipient_public

        # S10: neither the anchor seed nor the recipient private key was sent.
        assert _requests_hold(requests, [anchor_seed.hex(), recipient_private]) == []
