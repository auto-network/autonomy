"""commit_sign as a Central approval (auto-fkhq0.8).

Against the real ApprovalService (in-memory store) and ApprovalHttpBridge,
with the worktree, session org and machine identity stubbed at their seams:

- the shim sends no authority: the org comes from the session record and the
  repository must be the session's worktree;
- the approval id derives from the requester and the exact bytes, so a
  retry converges and a different payload is a new request; a session has at
  most five commits waiting;
- the request's serialized size is the gate (~11.5 KB of commit);
- the signature rides the decision, is shape-checked, reaches only the
  authenticated requester and never an operator projection;
- the review's diff comes from the frozen parent and tree; the key is served
  only for a pending item;
- parity (operator, 2026-08-26 and 2026-10-08): the item is pending and its
  key's organization is served on ANY of the operator's machines; only the
  diff is read on the session's machine, which the desk names so the route
  forwards there.
"""

from __future__ import annotations

import base64
import json
from types import SimpleNamespace

import pytest

from tools.dashboard import api_auth
from tools.dashboard import commit_sign_central as cs
from tools.dashboard.approval_http_bridge import (
    ApprovalHttpBridge,
    ApprovalHttpBridgeError,
    ApprovalHttpRegistry,
    ApprovalWaitHub,
)
from tools.dashboard.approval_kind_registry import build_production_registry
from tools.dashboard.approval_service import (
    ApprovalService,
    ApprovalServiceError,
    HumanApprovalActor,
    InMemoryApprovalStore,
)
from tools.graph.schemas.central_attention import ApprovalRequestV1
from tools.network.idkit.keys import KeyPair

ROOT = KeyPair.generate()
HERE = "h" * 43
TREE = "a" * 40
PARENT = "b" * 40
SIG = "-----BEGIN PGP SIGNATURE-----\n\niQEzBAABCAAdFiEE\n=abcd\n-----END PGP SIGNATURE-----\n"
BAD = "-----BEGIN PGP SIGNATURE-----\n\nBAD"


def _commit(message="fix the thing\n\nbecause it broke\n"):
    return (f"tree {TREE}\nparent {PARENT}\nauthor Dev <d@x> 1 +0000\n"
            f"committer Dev <d@x> 1 +0000\n\n{message}").encode("utf-8")


def _body(payload=None):
    """What the shim sends: the commit bytes, nothing else."""
    return {"payload_b64": base64.b64encode(payload or _commit()).decode()}


@pytest.fixture
def env():
    machine = {"destination": HERE}
    # The trees each session's worktree clones hold.
    trees = {("auto-1", TREE): "repo", ("auto-2", TREE): "repo",
             # held when the request is made; the diff stub reports it gone later
             ("auto-1", "c" * 40): "repo"}
    store = InMemoryApprovalStore()

    def open_count(requester_id):
        return sum(1 for rid, row in store._requests.items()
                   if row.payload["requester_ref"]["id"] == requester_id
                   and not store.get_resolution(rid))

    verified = []

    def verify(payload, signature, org):
        # The real check (sqv against the registered key) is test_commit_verify's.
        if signature.startswith(BAD):
            raise ValueError("bad_signature")
        verified.append((payload, org))

    registry = build_production_registry(runtimes={cs.KIND: cs.build_approval_runtime(
        signature_verifier=verify,
        destination_resolver=lambda: machine["destination"], machine_label=lambda: "Home",
        machine_pub=lambda: "p" * 64,
        worktree_for_tree=lambda session, tree: trees.get((session, tree)),
        session_org=lambda session: "acme", open_count=open_count,
        existing=lambda approval_id: store.get_request(approval_id) is not None)})
    approvals = ApprovalService(registry=registry, store=store,
                                personal_root_resolver=lambda: ROOT.public_hex,
                                session_label_resolver=lambda s: f"{s} · Worktrees")
    calls = []

    def diff(session, repo, parent, tree):
        calls.append((session, repo, parent, tree))
        if tree != TREE:
            raise RuntimeError("tree gone")
        return {"files": [{"status": "M", "path": "f"}], "patch": "diff --git a/f b/f"}

    desk = cs.CommitSignDesk(approvals=approvals,
                             destination_resolver=lambda: machine["destination"], diff=diff)
    bridge = ApprovalHttpBridge(
        approvals=approvals,
        registry=ApprovalHttpRegistry(approvals=registry,
                                      adapters={cs.KIND: cs.build_http_adapter(desk)}),
        wait_hub=ApprovalWaitHub())
    yield SimpleNamespace(approvals=approvals, bridge=bridge, desk=desk,
                          machine=machine, calls=calls, store=store, verified=verified)
    bridge.close()


def _agent(subject="auto-1"):
    return api_auth.ApiPrincipal(api_auth.ApiPrincipalKind.ORG_SESSION, subject=subject, org="acme")


def _decide(env, rid, outcome="granted", decision=None):
    env.approvals.decide(rid, HumanApprovalActor._verified(ROOT.public_hex), outcome=outcome,
                         decision={"signature": SIG} if decision is None and outcome == "granted"
                         else (decision or {}))


# ── creation ─────────────────────────────────────────────────────────


def test_the_org_and_worktree_are_the_sessions_and_the_body_names_neither(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    payload = env.approvals.status(rid).request.payload
    ApprovalRequestV1.validate(payload)
    assert payload["request"]["org"] == "acme"
    assert payload["staged"]["session"] == "auto-1"
    review = payload["safe_review"]
    assert review["subject"] == "fix the thing" and review["tree"] == TREE
    assert review["parent"] == PARENT and review["complete"] is True
    for forged in ({**_body(), "session": "auto-2"}, {**_body(), "org_slug": "other"},
                   {**_body(), "org": "other"}):
        with pytest.raises(ApprovalHttpBridgeError):
            env.bridge.create(cs.KIND, _agent(), forged)
    assert payload["request"]["repo"] == "repo"
    # A commit whose tree no worktree of this session holds is not signed.
    with pytest.raises(ApprovalHttpBridgeError):
        env.bridge.create(cs.KIND, _agent("auto-3"), _body())


@pytest.mark.parametrize("payload", [
    b"not a commit",
    b"tree zz\nauthor a\ncommitter c\n\nmsg\n",
    b"tree " + b"a" * 40 + b"\nauthor a\n\nno committer\n",
])
def test_a_payload_that_is_not_a_commit_is_refused(env, payload):
    with pytest.raises(ApprovalHttpBridgeError):
        env.bridge.create(cs.KIND, _agent(), _body(payload))


def test_a_retry_converges_and_a_different_commit_is_a_new_request(env):
    first = env.bridge.create(cs.KIND, _agent(), _body())
    assert env.bridge.create(cs.KIND, _agent(), _body()) == first
    other = env.bridge.create(cs.KIND, _agent(), _body(_commit("another commit\n")))
    assert other != first
    # the same bytes from another session is that session's own request
    assert env.bridge.create(cs.KIND, _agent("auto-2"), _body()) not in (first, other)


def test_a_session_has_at_most_five_commits_waiting(env):
    for n in range(cs.MAX_OPEN_PER_REQUESTER):
        env.bridge.create(cs.KIND, _agent(), _body(_commit(f"commit {n}\n")))
    with pytest.raises(ApprovalHttpBridgeError):
        env.bridge.create(cs.KIND, _agent(), _body(_commit("one too many\n")))
    # a retry of a waiting one still converges
    env.bridge.create(cs.KIND, _agent(), _body(_commit("commit 0\n")))


def test_the_serialized_request_is_the_size_gate(env):
    head = len(_commit(""))
    fits = _commit("x" * (cs.EFFECTIVE_MAX_PAYLOAD_BYTES - head))
    assert len(fits) == cs.EFFECTIVE_MAX_PAYLOAD_BYTES
    rid = env.bridge.create(cs.KIND, _agent(), _body(fits))
    payload = env.approvals.status(rid).request.payload
    ApprovalRequestV1.validate(payload)
    assert payload["safe_review"]["complete"] is False   # the review holds a prefix
    with pytest.raises(ApprovalHttpBridgeError):
        env.bridge.create(cs.KIND, _agent("auto-2"),
                          _body(_commit("y" * (12 * 1024 - head))))


# ── the decision and who sees the signature ─────────────────────────


@pytest.mark.parametrize("decision", [
    {},
    {"signature": "not armor"},
    {"signature": SIG, "note": "x"},
    {"signature": SIG.replace("\n\n", "\n\x07\n")},
    {"signature": "-----BEGIN PGP SIGNATURE-----\n" + "A" * 9000 + "\n-----END PGP SIGNATURE-----\n"},
])
def test_a_grant_carries_exactly_an_armored_signature(env, decision):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    with pytest.raises(ApprovalServiceError):
        _decide(env, rid, decision=decision)


def test_a_grant_is_verified_over_the_frozen_bytes_for_the_sessions_org(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    _decide(env, rid)
    assert env.verified == [(_commit(), "acme")]


def test_a_grant_whose_signature_does_not_verify_is_refused(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    with pytest.raises(ApprovalServiceError):
        _decide(env, rid, decision={"signature": BAD + "\n=abcd\n-----END PGP SIGNATURE-----\n"})
    assert env.approvals.status(rid).resolution is None


def test_only_the_requester_receives_the_signature(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    assert env.bridge.envelope(rid, _agent())["result"] is None
    _decide(env, rid, decision={"signature": SIG.replace("\n", "\r\n")})
    assert env.bridge.envelope(rid, _agent())["result"] == {"approved": True, "signature": SIG}
    with pytest.raises(ApprovalHttpBridgeError) as exc:
        env.bridge.envelope(rid, _agent("auto-2"))
    assert exc.value.code == "not_found"
    operator = env.desk.operator_result(env.approvals.status(rid))
    assert operator == {"state": cs.SIGNED, "machine_label": "Home"}
    assert "PGP SIGNATURE" not in json.dumps(env.approvals.status(rid).request.payload)


def test_a_decline_fails_the_commit(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    _decide(env, rid, outcome="declined")
    assert env.bridge.envelope(rid, _agent())["result"] == {"approved": False,
                                                            "outcome": "declined"}


# ── the review ───────────────────────────────────────────────────────


def test_the_diff_is_from_the_frozen_parent_and_tree(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    shown = env.desk.diff(rid)
    assert shown["files"] == [{"status": "M", "path": "f"}]
    assert base64.b64decode(shown["payload_b64"]) == _commit()
    assert env.calls == [("auto-1", "repo", PARENT, TREE)]


def test_a_missing_tree_makes_the_review_unavailable(env):
    payload = _commit().replace(TREE.encode(), b"c" * 40)
    rid = env.bridge.create(cs.KIND, _agent(), _body(payload))
    with pytest.raises(cs.CommitSignError) as exc:
        env.desk.diff(rid)
    assert exc.value.code == "unavailable"


# ── parity: any of the operator's machines signs ─────────────────────


def test_on_another_machine_the_commit_is_pending_and_signable(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    env.machine["destination"] = "e" * 43          # now reviewing from another machine
    status = env.approvals.status(rid)
    assert env.desk.operator_result(status) == {"state": cs.PENDING, "machine_label": "Home"}
    # The key's organization is served here; nothing says "sign it there".
    assert env.desk.sign_key_org(rid) == "acme"
    # The signature decided here is the requester's, as it is locally.
    _decide(env, rid)
    assert env.bridge.envelope(rid, _agent())["result"] == {"approved": True, "signature": SIG}


def test_on_another_machine_the_diff_names_the_sessions_machine_to_forward_to(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    assert env.desk.session_machine(rid) == ""
    env.machine["destination"] = "e" * 43
    with pytest.raises(cs.CommitSignError) as exc:
        env.desk.diff(rid)
    assert (exc.value.code, exc.value.machine) == ("elsewhere", "p" * 64)
    assert env.desk.session_machine(rid) == "p" * 64
    assert env.calls == []                          # nothing read from a worktree here


def test_a_forwarded_diff_is_shown_over_this_machines_frozen_payload(env):
    """The session's machine answers the forwarded read; the bytes to sign are
    this machine's replicated copy of the approval, and the peer's diff is
    shown only when it answered for those same bytes."""
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    env.machine["destination"] = "e" * 43
    frozen = base64.b64encode(_commit()).decode()
    shown = env.desk.forwarded_diff(rid, {"files": [{"status": "M", "path": "f"}],
                                          "patch": "diff --git a/f b/f", "payload_b64": frozen})
    assert shown == {"files": [{"status": "M", "path": "f"}], "patch": "diff --git a/f b/f",
                     "payload_b64": frozen}
    assert env.calls == []                          # nothing read from a worktree here


@pytest.mark.parametrize("reply", [
    {"files": [], "patch": "", "payload_b64": base64.b64encode(_commit("benign\n")).decode()},
    {"files": [], "patch": ""},
    "not an object",
    None,
])
def test_a_forwarded_diff_for_other_bytes_is_refused(env, reply):
    """A peer that returns a diff with other bytes to sign gets no signature:
    the read is refused, and the frozen payload is never replaced by its."""
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    env.machine["destination"] = "e" * 43
    with pytest.raises(cs.CommitSignError) as exc:
        env.desk.forwarded_diff(rid, reply)
    assert exc.value.code == "content_mismatch"
    frozen = env.approvals.status(rid).request.payload["request"]["payload_chunks"]
    assert base64.b64decode("".join(frozen)) == _commit()


def test_the_route_signs_only_the_local_payload_on_the_forwarded_path(env, monkeypatch):
    """GET .../commit-sign-diff from another machine than the session's: the
    reply from there is read whole and checked, never relayed verbatim."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import attention_routes, remote_api

    rid = env.bridge.create(cs.KIND, _agent(), _body())
    env.machine["destination"] = "e" * 43
    frozen = base64.b64encode(_commit()).decode()
    peer = {"status": 200, "reply": {"files": [{"status": "A", "path": "g"}], "patch": "diff g",
                                     "payload_b64": frozen}}
    called = []

    async def call_json(target, method, path, body=None, **kw):
        called.append((target, method, path))
        return peer["status"], peer["reply"], {"ok": True}

    monkeypatch.setattr(remote_api, "resolve", lambda named: (remote_api.FLEET, named))
    monkeypatch.setattr(remote_api, "call_json", call_json)
    monkeypatch.setattr(attention_routes, "_operator_guard", lambda request: None)
    previous = attention_routes.configure_runtime(attention_routes.AttentionRouteRuntime(
        approvals=env.approvals, hub=attention_routes.PrivateAttentionHub(),
        inbox_texts={}, commit_sign_desk=env.desk))
    try:
        client = TestClient(Starlette(routes=attention_routes.routes))
        path = f"/api/attention/items/{rid}/commit-sign-diff"
        r = client.get(path)
        assert r.status_code == 200, r.text
        assert r.json() == {"files": [{"status": "A", "path": "g"}], "patch": "diff g",
                            "payload_b64": frozen}
        assert called == [((remote_api.FLEET, "p" * 64), "GET", path)]
        # The peer shows a benign diff but answers for other bytes.
        peer["reply"] = {**peer["reply"], "payload_b64": base64.b64encode(_commit("benign\n")).decode()}
        r = client.get(path)
        assert r.status_code == 409 and r.json() == {"error": "content_mismatch"}, r.text
        # The peer's own refusal still reaches the browser as before.
        peer["status"], peer["reply"] = 410, {"error": "unavailable"}
        r = client.get(path)
        assert r.status_code == 410 and r.json() == {"error": "unavailable"}, r.text
    finally:
        attention_routes.configure_runtime(previous)
    assert env.calls == []                          # nothing read from a worktree here


def test_the_key_is_served_only_while_the_commit_is_pending(env):
    rid = env.bridge.create(cs.KIND, _agent(), _body())
    assert env.desk.sign_key_org(rid) == "acme"
    _decide(env, rid, outcome="declined")
    with pytest.raises(cs.CommitSignError) as exc:
        env.desk.sign_key_org(rid)
    assert exc.value.code == "not_pending"
    with pytest.raises(cs.CommitSignError):
        env.desk.sign_key_org("central-unknown")


def test_production_composition_claims_the_kind_and_mounts_the_diff_route():
    from tools.dashboard import approvals_routes, attention_routes

    runtime = attention_routes.build_production_runtime()
    assert runtime.approval_http.claims_kind(cs.KIND)
    assert runtime.approval_http.migrated_kind(cs.KIND)
    assert isinstance(runtime.commit_sign_desk, cs.CommitSignDesk)
    assert cs.KIND not in approvals_routes.ENRICH
    assert not hasattr(approvals_routes, "_enrich_commit_sign")
    paths = {route.path for route in attention_routes.routes}
    assert "/api/attention/items/{attention_id:path}/commit-sign-diff" in paths


# ── what older shims and shared clone config send ───────────────────


@pytest.mark.parametrize("named", ["repo", "repo-auto-1007-022753", "../etc", ""])
def test_a_repo_an_older_shim_sends_is_ignored(env, named):
    """auto-1007-022422, 2026-10-08: older shims send a repo read from the
    managed clone's shared git config, which can name another session's
    worktree. It is ignored; the worktree is the one holding the commit."""
    rid = env.bridge.create(cs.KIND, _agent(), {**_body(), "repo": named})
    assert env.approvals.status(rid).request.payload["request"]["repo"] == "repo"


def test_the_worktree_is_found_from_the_commits_tree(tmp_path, monkeypatch):
    """Real git: the session's worktree whose clone holds the tree, by its
    repository name; none when no worktree (or more than one) holds it."""
    import subprocess

    from agents import workspace_manager as wm

    def git(cwd, *args):
        return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True,
                              text=True).stdout.strip()

    worktrees = tmp_path / "worktrees"
    trees = {}
    for name in ("alpha", "beta"):
        repo = worktrees / "auto-1" / f"{name}-auto-1"
        repo.mkdir(parents=True)
        git(repo, "init", "-q")
        (repo / "f").write_text(name)
        git(repo, "add", "f")
        trees[name] = git(repo, "write-tree")
    monkeypatch.setattr(wm, "WORKTREES_DIR", worktrees)
    assert cs._worktree_for_tree("auto-1", trees["alpha"]) == "alpha"
    assert cs._worktree_for_tree("auto-1", trees["beta"]) == "beta"
    assert cs._worktree_for_tree("auto-1", "0" * 40) is None
    assert cs._worktree_for_tree("auto-2", trees["alpha"]) is None


@pytest.mark.parametrize("body,accepted", [
    # A shim baked into an image before 5288f6754 still names a session.
    ({"kind": "commit_sign", "session": "auto-dead", "request": {"repo": "r", "payload_b64": "eA=="}}, True),
    ({"kind": "commit_sign", "request": {"payload_b64": "eA=="}}, True),
    # Only commit_sign's old shim is tolerated, and only that one extra field.
    ({"kind": "commit_sign", "session": "s", "org": "x", "request": {"repo": "r"}}, False),
    ({"kind": "email_send", "session": "s", "request": {"to": "x"}}, False),
])
def test_an_old_shims_session_field_is_dropped_never_used(monkeypatch, body, accepted):
    import asyncio

    from tools.dashboard import approvals_routes

    created = []

    class Bridge:
        def claims_kind(self, kind):
            return kind in ("commit_sign", "email_send")

        def create(self, kind, principal, request, **kw):
            created.append((kind, principal, request))
            return "central-" + "a" * 32

    class Req:
        async def json(self):
            return body

    monkeypatch.setattr(approvals_routes, "_approval_http_bridge", lambda: Bridge())
    monkeypatch.setattr(approvals_routes.api_auth, "principal_from_request", lambda r: _agent())
    response = asyncio.run(approvals_routes.create_approval(Req()))
    if accepted:
        assert response.status_code == 200
        assert created == [("commit_sign", _agent(), body["request"])]   # the bearer, not "session"
    else:
        assert response.status_code == 400 and created == []


# ---- grant-time verification refuses only a definite failure ----------------

def test_grant_time_check_passes_when_this_machine_holds_no_key(monkeypatch):
    """No registered key here, or no verifier: the grant proceeds (logged);
    push-signed is the strict gate."""
    from tools.dashboard import commit_verify

    def no_key(org):
        raise commit_verify.NoTrustedKey(f"no commit-signing key is registered for {org!r}")

    monkeypatch.setattr(commit_verify, "trusted_key", no_key)
    assert cs._verify_with_registered_key(b"payload", "sig", "acme") is None

    monkeypatch.setattr(commit_verify, "trusted_key", lambda org: "KEY")

    def no_sqv(payload, signature, key):
        raise FileNotFoundError("sqv")

    monkeypatch.setattr(commit_verify, "verify_signature", no_sqv)
    assert cs._verify_with_registered_key(b"payload", "sig", "acme") is None


def test_grant_time_check_refuses_a_definite_failure(monkeypatch):
    from tools.dashboard import commit_verify
    monkeypatch.setattr(commit_verify, "trusted_key", lambda org: "KEY")
    for reason in (commit_verify.BAD_SIGNATURE, commit_verify.UNKNOWN_KEY):
        monkeypatch.setattr(commit_verify, "verify_signature",
                            lambda payload, signature, key, r=reason: (r, None))
        with pytest.raises(ValueError, match=reason):
            cs._verify_with_registered_key(b"payload", "sig", "acme")
