"""Any member renews the organization's registry binding at sign-on (auto-bs93h).

The registry's renew (§4.2) accepts any key that verifiably belongs to the
organization, a member persona's chain with a membership rider included.
Sign-on used to renew only when this node held the sealed organization root,
so an organization whose founder stopped signing in lapsed although its
members signed in regularly (two peer orgs on one node).

These tests run the REAL browser maintenance (prepareRootMaintenance, under
node) and send what it prepares through the dashboard's renew proxy to the
REAL registry app:

* a member-only node (no sealed root) inside the renew window prepares a
  persona-signed renewal, and the registry accepts it;
* a founder node is unchanged: it still signs root-direct.
"""

from __future__ import annotations

import dataclasses
import json
import shutil
import subprocess
import time
from pathlib import Path

import pytest
from starlette.testclient import TestClient

from tools.dashboard import membership_plane, network_routes
from tools.dashboard.tests.test_network_identity_routes import (  # noqa: F401 (fixtures)
    ORG,
    ORG_UUID,
    OWNER_SEED,
    _registration_envelope,
    _sealed,
    _store_key,
    env,
    registry_app,
    root,
)
from tools.network.ledger import membership_commitment as mc

pytestmark = pytest.mark.skipif(shutil.which("node") is None,
                                reason="node is not on PATH")

# A program this test drives with a JSON argument, not a node suite: it lives
# outside the directory's *.mjs suites so `node --test tests/*.mjs` does not
# run it bare (it parses the missing argument "undefined" as JSON).
DRIVER = Path(__file__).parent / "node_programs" / "member_binding_renewal_driver.mjs"
GENESIS = "c3" * 32
MEMBER_SEED = bytes(range(100, 132))


@pytest.fixture(autouse=True)
def _reads_as_a_member(root, monkeypatch):
    """The registry answers membership reads only from the organization's
    own keys (auto-qy39h). A member node reads with its serving delegate;
    here the organization root stands in for that credential."""
    monkeypatch.setattr(network_routes, "_membership_read_signer",
                        lambda _org: (root, None, None))


def _iso(ts: int) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _prepare(seed: bytes, root_pub: str, org_key, days_left: float) -> dict:
    payload = {
        "personal_seed_hex": seed.hex(), "genesis_id": GENESIS,
        "org_uuid": ORG_UUID, "root_pub": root_pub,
        "binding_expires_at": _iso(int(time.time() + days_left * 86400)),
        "org_key": org_key,
    }
    out = subprocess.run(["node", str(DRIVER), json.dumps(payload)],
                         capture_output=True, text=True, timeout=60)
    assert out.returncode == 0, out.stderr
    return json.loads(out.stdout)


def _binding_posts(prepared: dict) -> list[dict]:
    return [p for p in prepared["posts"] if p.get("step") == "binding"]


def _register_and_seed(env, root, registry_app, member_pubs):
    """The founder registered the org and seeded membership: the registry
    holds a seq-0 checkpoint whose member set is *member_pubs*."""
    _store_key(env, root)
    reg = env.post("/api/network/register",
                   json={"org": ORG, "envelope": _registration_envelope(root)})
    assert reg.status_code == 200, reg.text
    record = mc.build_root_checkpoint(
        org=ORG_UUID, seq=0, genesis_id=GENESIS, ledger_head=GENESIS,
        members_root_hex=mc.compute_root(member_pubs),
        checkpointers_root_hex=mc.compute_root(member_pubs),
        ts=int(time.time()), root=root)
    with TestClient(registry_app) as registry:
        r = registry.post(f"/v1/orgs/{ORG_UUID}/membership-checkpoints", json=record)
    assert r.status_code == 201, r.text


def _rider_from(member_pubs, calls):
    def rider_for_org(org, persona_pub, registry_state):
        calls.append((org, persona_pub, registry_state["seq"]))
        index, path = mc.inclusion_proof(member_pubs, persona_pub)
        return {"v": 1, "checkpoint_seq": registry_state["seq"],
                "index": index, "path": path}
    return rider_for_org


def test_member_node_inside_window_renews_with_its_persona(
        env, root, registry_app, monkeypatch):
    prepared = _prepare(MEMBER_SEED, root.public_hex, None, days_left=10)
    persona = prepared["persona_pub"]
    founder_persona = "ab" * 32
    members = sorted([persona, founder_persona])

    posts = _binding_posts(prepared)
    assert len(posts) == 1, prepared["posts"]
    post = posts[0]
    assert "error" not in post, post
    assert post["url"] == "/api/network/renew"
    envelope = post["body"]["envelope"]
    # Signed by a short-lived key the persona certified; never the root.
    assert envelope["signer"] != root.public_hex
    cert = json.loads(envelope["cert"])
    assert cert["subject"] == {"kind": "persona", "id": persona}
    assert cert["child_pub"] == envelope["signer"]
    assert cert["org"] == ORG_UUID
    assert cert["not_after"] - cert["not_before"] <= 600

    _register_and_seed(env, root, registry_app, members)
    before = registry_app.state.store.get_org(ORG_UUID).expires_at
    calls = []
    monkeypatch.setattr(membership_plane, "rider_for_org", _rider_from(members, calls))
    time.sleep(1)  # the renewed expiry must be measurably later
    r = env.post(post["url"], json=post["body"])
    assert r.status_code == 200, r.text
    assert calls == [(ORG, persona, 0)]
    assert registry_app.state.store.get_org(ORG_UUID).expires_at > before
    served = env.get(f"/api/network/binding?org={ORG}").json()
    assert served["binding_expires_at"] == r.json()["binding"]["binding_expires_at"]


def test_member_node_outside_window_prepares_nothing(root):
    prepared = _prepare(MEMBER_SEED, root.public_hex, None, days_left=25)
    assert _binding_posts(prepared) == []


def test_member_node_with_lapsed_binding_prepares_nothing(root):
    """Recovering an already-lapsed binding is a separate decision (auto-yhojm):
    the registry refuses a renewal of a dead binding, and re-registration is
    root-signed, so a member node does not try."""
    prepared = _prepare(MEMBER_SEED, root.public_hex, None, days_left=-1)
    assert _binding_posts(prepared) == []


def test_member_renewal_without_membership_proof_is_refused_plainly(
        env, root, registry_app, monkeypatch):
    """A member the dashboard cannot prove (not in the registry's checkpoint)
    gets a plain refusal; nothing is renewed."""
    prepared = _prepare(MEMBER_SEED, root.public_hex, None, days_left=10)
    post = _binding_posts(prepared)[0]
    _register_and_seed(env, root, registry_app, ["ab" * 32])
    before = registry_app.state.store.get_org(ORG_UUID).expires_at

    def not_a_member(org, persona_pub, registry_state):
        raise membership_plane.MembershipPlaneError("persona is not a member")
    monkeypatch.setattr(membership_plane, "rider_for_org", not_a_member)
    r = env.post(post["url"], json=post["body"])
    assert r.status_code == 409, r.text
    assert "membership" in r.json()["error"]
    assert registry_app.state.store.get_org(ORG_UUID).expires_at == before


def test_founder_node_is_unchanged_root_direct(env, root, registry_app, monkeypatch):
    prepared = _prepare(OWNER_SEED, root.public_hex, _sealed(root), days_left=10)
    posts = _binding_posts(prepared)
    assert len(posts) == 1, prepared["posts"]
    envelope = posts[0]["body"]["envelope"]
    assert envelope["signer"] == root.public_hex
    assert "cert" not in envelope

    _store_key(env, root)
    reg = env.post("/api/network/register",
                   json={"org": ORG, "envelope": _registration_envelope(root)})
    assert reg.status_code == 200, reg.text

    def must_not_be_called(*_a, **_k):
        raise AssertionError("a root-direct renewal needs no membership rider")
    monkeypatch.setattr(membership_plane, "rider_for_org", must_not_be_called)
    r = env.post(posts[0]["url"], json=posts[0]["body"])
    assert r.status_code == 200, r.text



def test_member_renewal_before_any_seed_names_the_missing_seed(
        env, root, registry_app, monkeypatch):
    """No seed adopted at the registry: the refusal says so, typed."""
    prepared = _prepare(MEMBER_SEED, root.public_hex, None, days_left=10)
    post = _binding_posts(prepared)[0]
    _store_key(env, root)
    reg = env.post("/api/network/register",
                   json={"org": ORG, "envelope": _registration_envelope(root)})
    assert reg.status_code == 200, reg.text
    r = env.post(post["url"], json=post["body"])
    assert r.status_code == 409, r.text
    assert r.json()["refusal"] == network_routes.MEMBERSHIP_SEED_MISSING


def test_member_renewal_of_a_binding_the_registry_expired_says_expired(
        env, root, registry_app, monkeypatch):
    """The local row still looks live but the registry already let it lapse:
    reported as expired, never as a missing seed."""
    prepared = _prepare(MEMBER_SEED, root.public_hex, None, days_left=10)
    post = _binding_posts(prepared)[0]
    _register_and_seed(env, root, registry_app, [prepared["persona_pub"]])
    store = registry_app.state.store
    real_get_org = store.get_org

    def lapsed(org_uuid):
        binding = real_get_org(org_uuid)
        return binding and dataclasses.replace(binding, expires_at=0)
    monkeypatch.setattr(store, "get_org", lapsed)
    r = env.post(post["url"], json=post["body"])
    assert r.status_code == 502, r.text
    assert r.json()["expired"] is True
    assert "refusal" not in r.json()
