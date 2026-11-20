"""auto-189ri commit 2: the browser's secured-layer crypto and its routes.

The browser mints, opens and extends a generation with secured-layer.js,
byte-compatible with policy_class's `organization` policy; it reads what it
needs from GET /api/vault/secured-layer and stores a row it minted through
POST /api/vault/secured-layer/{org}/generation, signed by the member's
persona through the existing prepare/commit write (graph://52d41773-fb9 §7.1,
§7.2 flows 2, 5, 6)."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import api_auth, vault_routes
from tools.graph import settings_ops
from tools.graph.schemas.vault_class_generation import CLASS_GENERATION_SET_ID
from tools.graph.tests.settings_signing_harness import (  # noqa: F401 -- fixture
    ORG,
    _provider_for,
    founded_org,
)
from tools.network.idkit.sealing import derive_encapsulation_keypair
from tools.network.settingskit.envelope import sign_record
from tools.vault.org_secured_layer import audience_state
from tools.vault.policy_class import (
    ORGANIZATION_POLICY,
    Generation,
    PolicyClassRecord,
    _class_seal_key_purpose,
    _mint_generation,
    _open_generation,
)
from tools.vault.recipients import ORGANIZATION_PERSONA_RECIPIENT, PublishedRecipient
from tools.vault.root_anchor import org_persona_class_recipient

REPO_ROOT = Path(__file__).resolve().parents[3]
VECTOR = REPO_ROOT / "tools/dashboard/static/js/ceremony/node/secured-layer-vector.mjs"
CLASS = "c" * 64


class Holder:
    """A member's ORG persona anchor: its seed opens wraps to its recipient."""

    def __init__(self, n):
        self.persona = f"{n:064x}"
        self.seed = os.urandom(32)
        self.private, self.recipient = org_persona_class_recipient(self.seed)

    def public(self):
        return {"persona": self.persona, "recipient": self.recipient}

    def me(self):
        return {"persona": self.persona, "anchorSeedHex": self.seed.hex()}


def _vector(mode, payload):
    env = {**os.environ, "AUTONOMY_VECTOR_MODE": mode,
           "AUTONOMY_VECTOR_INPUT": json.dumps(payload)}
    proc = subprocess.run(["node", str(VECTOR)], cwd=REPO_ROOT, env=env,
                          capture_output=True, text=True, timeout=60)
    assert proc.returncode == 0, proc.stderr
    return json.loads(proc.stdout.strip().splitlines()[-1])


def _python_opens(row, holder) -> bytes:
    generation = Generation.from_dict(row)
    record = PolicyClassRecord(class_id=row["class_id"], policy=ORGANIZATION_POLICY,
                               generations=(generation,), created_at="t")
    key, _ = _open_generation(record, generation, {holder.persona: holder.seed})
    _private, sealing_public = derive_encapsulation_keypair(
        key, _class_seal_key_purpose(row["class_id"], row["gen_id"]))
    assert sealing_public == row["sealing_public_key"]
    return key


def _python_row(holders, class_key):
    g = _mint_generation(ORGANIZATION_POLICY, [PublishedRecipient(
        h.persona, ORGANIZATION_PERSONA_RECIPIENT, h.recipient) for h in holders],
        CLASS, "a" * 24, class_key)
    return {"class_id": CLASS, "frontier": ["h"], "minted_at": "2026-11-01T06:00:00Z",
            **g.to_dict()}


needs_node = pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")


# ── the browser crypto, against Python's ─────────────────────────────────


@needs_node
def test_python_opens_a_generation_the_browser_minted():
    a, b = Holder(1), Holder(2)
    row = _vector("mint", {"classId": CLASS, "frontier": ["h1"],
                           "recipients": [a.public(), b.public()]})
    assert {w["factor_id"] for w in row["wraps"]} == {a.persona, b.persona}
    assert all(w["factor_type"] == ORGANIZATION_PERSONA_RECIPIENT for w in row["wraps"])
    assert row["minted_at"].endswith("Z")
    assert _python_opens(row, a) == _python_opens(row, b)


@needs_node
def test_the_browser_extends_a_python_generation_to_a_newcomer_with_the_same_key():
    a, newcomer = Holder(1), Holder(3)
    class_key = os.urandom(32)
    extended = _vector("extend", {"row": _python_row([a], class_key), "me": a.me(),
                                  "recipients": [a.public(), newcomer.public()],
                                  "frontier": ["h2"]})
    assert extended["gen_id"] == "a" * 24 and extended["frontier"] == ["h2"]
    assert extended["minted_at"] == "2026-11-01T06:00:00Z"     # copied, not re-stamped
    assert _python_opens(extended, newcomer) == class_key


# ── the routes ───────────────────────────────────────────────────────────


@pytest.fixture
def client(monkeypatch, founded_org):  # noqa: F811
    monkeypatch.setattr(api_auth, "require_global_api_authority", lambda request: None)
    settings_ops.install_signer_provider(_provider_for(founded_org))
    return TestClient(Starlette(routes=vault_routes.ROUTES))


def test_the_state_names_each_audiences_members_and_the_heads_to_cite(client, founded_org):  # noqa: F811
    state = client.get(f"/api/vault/secured-layer?org={ORG}").json()
    assert state["genesis_id"] == founded_org.genesis_id and state["heads"]
    [organization] = state["audiences"]
    assert organization["audience_id"] == founded_org.genesis_id
    assert {"persona": founded_org.member.public_hex, "recipient": None} in organization["members"]
    assert organization["generations"] == []


def test_a_generation_wrapping_nobody_is_refused(client, founded_org):  # noqa: F811
    """The member has published no recipient yet, so a generation can wrap
    nobody, and one that does opens for nobody: it is refused at the write,
    and nothing is stored (auto-biqme; it used to be stored and become
    current)."""
    state = client.get(f"/api/vault/secured-layer?org={ORG}").json()
    g = _mint_generation(ORGANIZATION_POLICY, [], state["genesis_id"], "g1", os.urandom(32))
    row = {"class_id": state["genesis_id"], "frontier": state["heads"],
           "minted_at": "2026-11-01T06:00:00Z", **g.to_dict()}
    prepared = client.post(f"/api/vault/secured-layer/{ORG}/generation", json={"record": row})
    assert prepared.status_code == 202, prepared.text
    sign = prepared.json()["sign"]
    assert sign["signing_key"] == founded_org.member.public_hex
    stored = client.post(f"/api/vault/secured-layer/{ORG}/generation", json={
        "setting_id": prepared.json()["setting_id"],
        "signature": sign_record(founded_org.member, sign)})
    assert stored.status_code == 409, stored.text
    assert stored.json()["reason"] == "signer_generation_invalid"
    assert settings_ops.read_owned_set(CLASS_GENERATION_SET_ID, org=ORG).members == []
    [organization] = audience_state(ORG)["audiences"]
    assert organization["generations"] == []


def test_a_signature_by_another_key_stores_nothing(client):
    from tools.network.idkit import KeyPair

    state = client.get(f"/api/vault/secured-layer?org={ORG}").json()
    g = _mint_generation(ORGANIZATION_POLICY, [], state["genesis_id"], "g1", os.urandom(32))
    row = {"class_id": state["genesis_id"], "frontier": state["heads"],
           "minted_at": "2026-11-01T06:00:00Z", **g.to_dict()}
    prepared = client.post(f"/api/vault/secured-layer/{ORG}/generation", json={"record": row})
    forged = client.post(f"/api/vault/secured-layer/{ORG}/generation", json={
        "setting_id": prepared.json()["setting_id"],
        "signature": KeyPair.generate().sign_hex(b"anything")})
    assert forged.status_code == 409
    assert settings_ops.read_owned_set(CLASS_GENERATION_SET_ID, org=ORG).members == []


@needs_node
def test_a_newcomer_opens_a_secret_sealed_under_a_generation_that_wrapped_a_departed_member():
    """§5.5 full history after a removal: the browser extends the older
    generation to the newcomer and keeps the departed member's wrap (§5.6:
    removal is future-only), which is a valid row, and the newcomer opens
    what it sealed."""
    from types import SimpleNamespace

    from tools.vault import org_secured_layer
    from tools.vault.policy_class import open_cek, seal_cek

    stayer, departed, newcomer = Holder(1), Holder(2), Holder(3)
    old = _python_row([stayer, departed], os.urandom(32))
    cek = os.urandom(32)
    sealed = seal_cek(_record(old), cek, genesis_id="g" * 64, setting_name="scale.ssh",
                      required_policy=ORGANIZATION_POLICY)
    rewrapped = _vector("extend", {"row": old, "me": stayer.me(),
                                   "recipients": [stayer.public(), newcomer.public()],
                                   "frontier": ["h9"]})
    assert {w["factor_id"] for w in rewrapped["wraps"]} == {
        stayer.persona, departed.persona, newcomer.persona}
    assert [w for w in rewrapped["wraps"] if w["factor_id"] == departed.persona] == [
        w for w in old["wraps"] if w["factor_id"] == departed.persona]       # kept as it was
    assert open_cek(_record(rewrapped), {newcomer.persona: newcomer.seed}, sealed,
                    genesis_id="g" * 64, setting_name="scale.ssh",
                    required_policy=ORGANIZATION_POLICY) == cek

    def view(holder):
        return SimpleNamespace(persona=holder.persona, current_key=holder.persona, roles=("m",),
                               kem_credential={"org_persona_class_recipient": holder.recipient})
    now = SimpleNamespace(genesis_id=CLASS, loss_heads=(), groups={},
                          members={h.persona: view(h) for h in (stayer, newcomer)},
                          role_defs={},
                          claimed_personas=frozenset(h.persona for h in (stayer, departed, newcomer)))
    assert org_secured_layer.generation_valid(rewrapped, stayer.persona, lambda heads: now)


def _record(*rows):
    return PolicyClassRecord(class_id=CLASS, policy=ORGANIZATION_POLICY,
                             generations=tuple(Generation.from_dict(r) for r in rows),
                             created_at="t")
