"""D19: share-link publish/revoke over the org tunnel (auto-zudu9 §4).

Share links no longer travel to the registry over HTTP. The dashboard
authenticates the acting persona LOCALLY — the envelope's signature proves
possession of the session key, its certificate chains to THE ACTING PERSONA
with the required scope, and the ledger fold grants that scope — and then
sends the mint/revoke as a control op on the already-authenticated serving
tunnel. The registry never sees the persona.

The chain anchors at the persona, never at the org root: §7 rules that the
org root is not a domain principal and that a chain terminating outside the
roster is void. Authentication and authorization are separate — the chain
proves WHO signed, the authority ledger decides WHAT they may do.

These tests found a real authority ledger, mock the tunnel control seam
at ``link_serving_supervisor.control``, and drive the operator's own link
operation (``link_operation_routes``, auto-fkhq0.10a: prepare, then carry out
with the signed envelope) so the executor runs exactly as production calls
it. A refusal of authority happens before any effect and is answered 409
``authority_refused`` with the verifier's words; a failure during the
effect is a recorded execution with ``ok`` False; a request refused at
prepare is 422 with its reason.
"""

from __future__ import annotations

import json
import re
import time

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import (
    attention_routes,
    link_channel_key,
    link_approvals,
    link_operation_routes,
    link_serving_supervisor,
)
from tools.graph import settings_ops
from tools.graph.schemas.link_operation import LINK_OPERATION_SET_ID
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_REVISION,
    NETWORK_BINDING_SET_ID,
    NETWORK_LINK_GRANT_SET_ID,
)
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger
from tools.network.registry.signing import sign_request

ORG = "netorg"
ORG_UUID = "11111111-1111-4111-8111-111111111111"
TARGET = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"
REGISTRY_URL = "http://registry.test"
PUBLIC_LINK_URL = "https://relay.auto.network"
SESSION_SCOPE = ("delegate:agent", "link:publish", "link:revoke",
                 "tunnel:serve", "viewer:identify")
OPERATIONS = "/api/links/operations"


@pytest.fixture
def root():
    return KeyPair.generate()


@pytest.fixture
def session_key():
    return KeyPair.generate()


@pytest.fixture
def founded_org(tmp_path, monkeypatch, root):
    from tools.graph.db import GraphDB

    # The machine-homed link-operation journal roots beside this per-test
    # orgs dir, so every test gets its own journal.
    orgs_dir = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.create_org_db(ORG, root=orgs_dir).close()
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        return found_org_ledger(
            store, org_id=ORG_UUID, org_root=root,
            personal_root_seed=b"\x91" * 32, now=int(time.time() * 1000),
        )


PERSONAL_ROOT_SEED = b"\x91" * 32


@pytest.fixture
def founder_persona(founded_org):
    """The founder's persona KEYPAIR, derived exactly as the browser derives
    it — one personal unlock, HKDF over this org's genesis id."""
    from tools.network.idkit.persona import derive_persona

    return derive_persona(PERSONAL_ROOT_SEED, founded_org.genesis_id)


def _persona_cert(signer, session_key, persona_pub, *, kind="operator",
                  scope=SESSION_SCOPE, not_before=None, not_after=None,
                  org_uuid=ORG_UUID):
    """Mint a session certificate the way sign-on does: signed by the ACTING
    PERSONA (not the org root), naming that persona as the subject.

    The org root does not appear. A session certificate has never chained to
    it since sign-on became a personal act, and §7 is explicit that the org
    root is not a domain principal — authorization is the ledger's job.
    """
    now = int(time.time())
    return issue_cert(
        signer, session_key.public_hex, scope=scope, org=org_uuid,
        subject=Subject(kind, persona_pub),
        not_before=now - 3600 if not_before is None else not_before,
        not_after=now + 30 * 86400 if not_after is None else not_after,
    )


@pytest.fixture
def session_cert(session_key, founder_persona):
    return _persona_cert(
        founder_persona, session_key, founder_persona.public_hex)


@pytest.fixture
def env(tmp_path, monkeypatch, root, founded_org):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    # The operator guard (operator principal + same-origin) is the route's
    # concern, covered with the routes; these tests are about what the
    # operator's signed operation may do.
    monkeypatch.setattr(attention_routes, "operator_mutation_guard", lambda request: None)
    channel_key = KeyPair.from_private_hex("47" * 32)
    monkeypatch.setattr(
        link_channel_key, "mint_channel_key",
        lambda token, org: channel_key.public_hex,
    )
    async def live_probe(binding, token, org, **_kwargs):
        return {"live": True, "status": 200, "content_length": 42}
    monkeypatch.setattr(link_approvals, "_probe_serving", live_probe)
    # prepare resolves the target and fails closed if it does not exist
    # (485efded); the present-deck fixture target must resolve in Design
    # Studio for the publish to be prepared.
    import agents.design_db as _design_db
    monkeypatch.setattr(
        _design_db, "get_design",
        lambda uuid: {"title": "test present deck"} if uuid == TARGET else None,
    )
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
        {
            "org_uuid": ORG_UUID, "root_pub": root.public_hex,
            "registry_url": REGISTRY_URL,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2030-01-01T00:00:00Z",
        },
        org=ORG,
    )
    with TestClient(Starlette(routes=link_operation_routes.ROUTES)) as client:
        yield client
    GraphDB.close_all_pooled()


SERVING_MACHINE = "ef" * 32


class _ControlRecorder:
    """Stands in for the serving tunnel: records control ops and replies.

    ``connector-status`` (the machine-pinning lookup a machine-local publish
    makes first, auto-nh1po) is answered with this connector's serving slot
    and recorded under ``status_calls`` so ``calls`` stays the list of
    link operations the registry saw."""

    def __init__(self, reply=None, raise_unavailable=False, machine=SERVING_MACHINE):
        self.calls = []
        self.status_calls = []
        self._reply = reply
        self._raise = raise_unavailable
        self._machine = machine

    def __call__(self, org, op, args, **kwargs):
        if self._raise:
            # kind=None -> non-retryable, so the publish fails immediately
            # rather than retrying create-link for the full startup window.
            raise link_serving_supervisor.TunnelUnavailable("no tunnel")
        if op == "connector-status":
            self.status_calls.append((org, op, args))
            slot = {"persona_pub": "ab" * 32, "machine": self._machine}
            return {"ok": True, "serving": True, "serving_slot": slot}
        self.calls.append((org, op, args))
        if self._reply is not None:
            return self._reply
        token = "c0ffee00" * 4  # 32 hex
        return {"ok": True, "token": token, "url": f"{PUBLIC_LINK_URL}/l/{token}"}


def _install_control(monkeypatch, recorder):
    """Patch the tunnel control seam and the supervisor. Returns the list of
    orgs the publish asked to start (the first-publish tunnel launch)."""
    monkeypatch.setattr(link_serving_supervisor, "control", recorder)
    started = []

    class _S:
        def start(self, org):
            started.append(org)
            return {"running": True, "reason": "launched"}

    monkeypatch.setattr(link_serving_supervisor, "get_supervisor", lambda: _S())
    return started


class _SignStaged:
    """A publish envelope still to be signed: over the payload the operation
    froze at prepare (what the review dialog signs), with the TTL the
    operator chose applied — the only payload a publish accepts (auto-uw39h)."""

    def __init__(self, session_key, cert, pop_path):
        self.session_key, self.cert, self.pop_path = session_key, cert, pop_path

    def sign(self, client, op, decision=None):
        staged = {"payload": op["signing"]["registry_request"]["payload"]}
        payload, error = link_approvals._publish_payload_for_decision(
            staged, decision or {})
        if error is not None:  # an edit the server refuses: sign as staged
            payload = staged["payload"]
        return sign_request(
            self.session_key, "TUNNEL", self.pop_path, payload,
            ts=int(time.time()), cert=self.cert,
        )


def _tunnel_envelope(session_key, cert, pop_path, payload=None):
    """What the browser signs on the tunnel path. A publish with no explicit
    payload signs the operation's frozen payload when it is carried out."""
    if payload is None and pop_path == "/control/create-link":
        return _SignStaged(session_key, cert, pop_path)
    return sign_request(
        session_key, "TUNNEL", pop_path,
        payload if payload is not None else {"target_uuid": TARGET, "target_type": "present"},
        ts=int(time.time()), cert=cert,
    )


def _prepare(client, op, request):
    return client.post(OPERATIONS, json={"op": op, "request": request})


def _create_publish(client, meta=None, target_type="present"):
    r = _prepare(client, "publish", {"org": ORG, "target_uuid": TARGET,
                                     "target_type": target_type, "meta": meta or {}})
    assert r.status_code == 200, r.text
    return r.json()


def _carry_out(client, op, envelope, **fields):
    """POST the signed operation: exactly what the review dialog posts."""
    if isinstance(envelope, _SignStaged):
        envelope = envelope.sign(client, op, fields)
    return client.post(f"{OPERATIONS}/{op['operation_id']}",
                       json={"envelope": envelope, **fields})


def _decide_and_wait(client, op, envelope, **fields):
    """Carry the operation out; the verified operation runs to its recorded
    execution (``{"execution": ...}``)."""
    r = _carry_out(client, op, envelope, **fields)
    assert r.status_code == 200, r.text
    return r.json()


def _refused(client, op, envelope, **fields):
    """Carry out an operation whose authority is refused BEFORE any effect:
    409 authority_refused with the verifier's words. Returns the words."""
    r = _carry_out(client, op, envelope, **fields)
    assert r.status_code == 409, r.text
    body = r.json()
    assert body["error"] == "authority_refused", body
    return body["detail"]


def _journal_keys():
    return {m.key for m in settings_ops.read_owned_set(
        LINK_OPERATION_SET_ID, org="machine").members}


def _cached_grants():
    """Grants by their token. A grant minted since O-C is keyed by its grant
    id and carries the token in its payload; an older one is keyed by it."""
    return {(m.payload or {}).get("token") or m.key: m.payload
            for m in settings_ops.read_set(NETWORK_LINK_GRANT_SET_ID, org=ORG)}


def _append_role(root, persona_pub, role, scopes):
    from tools.network.ledger import HLC, make_event
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        head = store.heads()[0]
        last = store.get(head).hlc
        defined = store.append(make_event(
            root,
            {"type": "role.define", "name": role, "scope_set": list(scopes),
             "claim_requires": "self", "version": 1},
            [head], HLC(last.ts, last.count + 1)))
        store.append(make_event(
            root, {"type": "role.grant", "persona": persona_pub, "role": role},
            [defined], HLC(last.ts, last.count + 2)))


# ── publish ───────────────────────────────────────────────────


def test_authorized_publish_emits_frame_and_caches_grant(
    env, root, session_key, session_cert, monkeypatch,
):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    rid = _create_publish(env, meta={"ttl": 3600, "label": "binder"})
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    result = _decide_and_wait(env, rid, envelope)

    execution = result["execution"]
    assert execution["ok"] is True, execution
    assert execution["serving"] == {
        "live": True, "status": 200, "content_length": 42,
    }
    # The registry saw one create-link, as the org, carrying only the target,
    # meta and (present is machine-local) this machine's serving identity —
    # never a persona.
    assert len(recorder.calls) == 1
    call_org, call_op, call_args = recorder.calls[0]
    # The publisher-minted grant id rides with it (O-C, 2026-09-20).
    grant_id = call_args.pop("grant_id")
    assert re.fullmatch(r"[0-9a-f]{32}", grant_id)
    assert (call_org, call_op, call_args) == (
        ORG, "create-link",
        {"target_uuid": TARGET, "target_type": "present",
         "meta": {"ttl": 3600, "label": "binder"},
         "serving_machine": SERVING_MACHINE},
    )
    token = execution["token"]
    assert _cached_grants()[token]["grant_id"] == grant_id
    grants = _cached_grants()
    assert token in grants
    assert grants[token]["subject"] == {
        "kind": "operator", "id": session_cert.subject.id}
    assert grants[token]["meta"] == {"ttl": 3600, "label": "binder"}


def test_fleet_rendezvous_publication_uses_tunnel_acknowledgment(
    env, session_key, session_cert, monkeypatch,
):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    def unexpected_channel_key(*args, **kwargs):
        raise AssertionError("Fleet does not use a content channel key")

    async def unexpected_content_probe(*args, **kwargs):
        raise AssertionError("Fleet does not use the content recipient protocol")

    monkeypatch.setattr(link_channel_key, "mint_channel_key", unexpected_channel_key)
    monkeypatch.setattr(link_approvals, "_probe_serving", unexpected_content_probe)
    rid = _create_publish(env, target_type="fleet:join")
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, rid, envelope)["execution"]

    assert execution["ok"] is True, execution
    assert execution["serving"] == {"live": True, "via": "tunnel-control"}
    assert execution["channel_pub"] is None
    assert _cached_grants()[execution["token"]]["target_type"] == "fleet:join"
    assert [call[1] for call in recorder.calls] == ["create-link"]


def test_recipient_probe_failure_compensates_grant_and_channel_key(
    env, root, session_key, session_cert, monkeypatch,
):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    async def failed_probe(binding, token, org, **_kwargs):
        return {"live": False, "status": None, "content_length": None,
                "detail": "serving probe could not run: link has no channel key"}
    monkeypatch.setattr(link_approvals, "_probe_serving", failed_probe)
    dropped = []
    monkeypatch.setattr(
        link_channel_key, "drop_channel_key",
        lambda token, org: dropped.append((token, org)) or True,
    )

    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, rid, envelope)["execution"]

    assert execution["ok"] is False
    assert execution["failed_stage"] == "recipient-probe"
    # The reason the probe gave is recorded and is what the sheet shows
    # (approval-experiment.js renders execution.error), not "did not finish".
    assert execution["detail"] == "serving probe could not run: link has no channel key"
    assert execution["error"] == "recipient-probe: serving probe could not run: link has no channel key"
    assert execution["probe"] == {"live": False, "status": None,
                                  "detail": "serving probe could not run: link has no channel key"}
    assert execution["remote_revoked"] is True
    assert execution["grant_cleanup"] is True
    assert execution["key_cleanup"] is True
    assert _cached_grants() == {}
    # The key row is keyed by the grant id, not the token (O-C).
    assert len(dropped) == 1 and dropped[0][1] == ORG
    assert re.fullmatch(r"[0-9a-f]{32}", dropped[0][0]) and dropped[0][0] != "c0ffee00" * 4
    assert recorder.calls[-1] == (ORG, "revoke-link", {"token": "c0ffee00" * 4})


def test_publish_refused_without_scope_emits_no_frame(
    env, root, session_key, monkeypatch,
):
    outsider = KeyPair.generate()  # a persona holding no role in the fold
    cert = _persona_cert(outsider, session_key, outsider.public_hex)
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, cert, "/control/create-link")
    detail = _refused(env, rid, envelope)

    assert "not authorized to publish" in detail
    assert recorder.calls == []          # refused before any frame
    assert _cached_grants() == {}


def test_publish_refused_when_signature_forged(
    env, root, session_key, session_cert, monkeypatch,
):
    """A stolen certificate without the session key cannot publish: the
    proof-of-possession signature is checked locally."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    rid = _create_publish(env)
    envelope = _SignStaged(session_key, session_cert, "/control/create-link").sign(env, rid)
    envelope["sig"] = ("0" if envelope["sig"][0] != "0" else "1") + envelope["sig"][1:]
    detail = _refused(env, rid, envelope)

    assert "signature does not verify" in detail
    assert recorder.calls == []
    assert _cached_grants() == {}


def test_publish_starts_tunnel_and_fails_if_it_never_comes_up(
    env, root, session_key, session_cert, monkeypatch,
):
    recorder = _ControlRecorder(raise_unavailable=True)
    started = _install_control(monkeypatch, recorder)

    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    result = _decide_and_wait(env, rid, envelope)

    assert result["execution"]["ok"] is False
    # What the person can do; the tunnel's own words name files and go to the log.
    assert result["execution"]["error"] == (
        "This computer isn't connected to auto.network right now. Try again in a minute.")
    assert _cached_grants() == {}        # no grant for an unminted link
    assert started == [ORG]              # the publish DID start the tunnel first


def test_an_envelope_signed_for_another_pending_request_is_refused(
    env, root, session_key, session_cert, monkeypatch,
):
    """auto-uw39h: a fresh, correctly chained link:publish envelope proves
    the persona, not what it consented to. Signed over another prepared
    operation's frozen payload, it must not publish this one (the check lost
    with the registry HTTP path in 1355b191)."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    shown = _create_publish(env, meta={"label": "the one shown"})
    other = _create_publish(env, meta={"label": "another request"})
    envelope = _SignStaged(session_key, session_cert, "/control/create-link").sign(env, shown)

    detail = _refused(env, other, envelope)

    assert "signed payload does not match" in detail
    assert recorder.calls == []
    assert _cached_grants() == {}


def test_an_envelope_signed_before_the_ttl_edit_is_refused(
    env, root, session_key, session_cert, monkeypatch,
):
    """The decision's TTL is part of what is signed: an envelope over the
    staged payload cannot carry a different duration in its decision."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env, meta={"ttl": 3600, "label": "binder"})
    envelope = _SignStaged(session_key, session_cert, "/control/create-link").sign(env, rid)

    detail = _refused(env, rid, envelope, ttl=86400)

    assert "signed payload does not match" in detail
    assert recorder.calls == []


def test_a_binding_changed_since_the_render_is_refused(
    env, root, session_key, session_cert, founder_persona, monkeypatch,
):
    """auto-0vfjc: the frozen payload names the organization as bound at
    prepare. If the org re-registered before the operator signed, and they
    signed on again under the new binding, the session proves authority
    there — so only the frozen snapshot shows the operator reviewed a
    different organization, and the operation is refused before any frame."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env)  # frozen under ORG_UUID
    new_uuid = "22222222-2222-4222-8222-222222222222"
    settings_ops.upsert_by_key(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
        {
            "org_uuid": new_uuid,
            "root_pub": root.public_hex,
            "registry_url": REGISTRY_URL,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2030-01-01T00:00:00Z",
        },
        org=ORG,
    )
    cert = _persona_cert(founder_persona, session_key, founder_persona.public_hex,
                         org_uuid=new_uuid)
    envelope = _SignStaged(session_key, cert, "/control/create-link").sign(env, rid)

    detail = _refused(env, rid, envelope)

    assert "binding changed between review and approval" in detail
    assert f"org_uuid: approved {ORG_UUID!r}, now {new_uuid!r}" in detail
    assert recorder.calls == []
    assert _cached_grants() == {}


def test_create_link_over_tunnel_retries_until_the_tunnel_dials(monkeypatch):
    """A first publish tolerates the connector/tunnel still coming up: it retries
    the pre-write 'no-tunnel' failures, then sends create-link once it dials."""
    calls = {"n": 0}
    token = "d0d0d0d0" * 4

    def flaky(org, op, args, **kwargs):
        calls["n"] += 1
        if calls["n"] < 3:
            raise link_serving_supervisor.TunnelUnavailable("no tunnel", kind="no-tunnel")
        return {"ok": True, "token": token, "url": "x"}

    monkeypatch.setattr(link_serving_supervisor, "control", flaky)
    reply = link_approvals._create_link_over_tunnel(ORG, {}, timeout=2.0, poll=0.01)
    assert reply["ok"] and reply["token"] == token
    assert calls["n"] == 3               # two no-tunnel retries, then success


def test_create_link_over_tunnel_gives_up_after_timeout(monkeypatch):
    def always_no_tunnel(org, op, args, **kwargs):
        raise link_serving_supervisor.TunnelUnavailable("no tunnel", kind="no-tunnel")

    monkeypatch.setattr(link_serving_supervisor, "control", always_no_tunnel)
    with pytest.raises(link_serving_supervisor.TunnelUnavailable):
        link_approvals._create_link_over_tunnel(ORG, {}, timeout=0.2, poll=0.02)


def test_create_link_over_tunnel_never_retries_an_ambiguous_failure(monkeypatch):
    """A 'closed' failure may have sent the frame already, so retrying could
    double-create — it must raise on the first attempt."""
    calls = {"n": 0}

    def closed(org, op, args, **kwargs):
        calls["n"] += 1
        raise link_serving_supervisor.TunnelUnavailable("closed", kind="closed")

    monkeypatch.setattr(link_serving_supervisor, "control", closed)
    with pytest.raises(link_serving_supervisor.TunnelUnavailable):
        link_approvals._create_link_over_tunnel(ORG, {}, timeout=2.0, poll=0.01)
    assert calls["n"] == 1               # no retry on a possibly-post-send failure


# ── revoke ────────────────────────────────────────────────────


def _seed_share_grant(root, session_key, session_cert, env, monkeypatch):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    token = _decide_and_wait(env, rid, envelope)["execution"]["token"]
    return token


def test_revoke_over_tunnel_drops_local_grant(
    env, root, session_key, session_cert, monkeypatch,
):
    token = _seed_share_grant(root, session_key, session_cert, env, monkeypatch)
    assert token in _cached_grants()

    recorder = _ControlRecorder(reply={"ok": True, "token": token,
                                       "revoked_at": 1})
    _install_control(monkeypatch, recorder)
    created = client_post_revoke(env, token)
    assert created.status_code == 200, created.text
    rid = created.json()
    # A revoke signs the empty payload its frozen registry request names.
    assert rid["signing"]["registry_request"]["payload"] == {}
    assert rid["review"]["target_type"] == "present"
    envelope = _tunnel_envelope(session_key, session_cert,
                               "/control/revoke-link", payload={})
    result = _decide_and_wait(env, rid, envelope)

    assert result["execution"]["ok"] is True
    assert result["execution"]["via"] == "tunnel-control"
    assert recorder.calls == [(ORG, "revoke-link", {"token": token})]
    assert token not in _cached_grants()


def _with_a_stored_key(token, org) -> None:
    """The link's sealed key as it stands in *org*'s store, under its grant."""
    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import NETWORK_LINK_CHANNEL_KEY_SET_ID

    db = settings_ops._open(org)
    try:
        db.conn.execute(
            "INSERT INTO settings(id,set_id,schema_revision,key,payload,publication_state) VALUES(?,?,1,?,?,'raw')",
            (f"key-{token[:6]}", NETWORK_LINK_CHANNEL_KEY_SET_ID, token, json.dumps("sealed")))
        db.conn.commit()
    finally:
        db.close()


@pytest.mark.parametrize("left", [None, "the key", "the grant"])
def test_a_link_that_has_ended_is_said_to_have_ended(
    env, root, session_key, session_cert, monkeypatch, capsys, left,
):
    """By the dashboard's own answer, as the command and the page read it."""
    from tools.graph import link_cmd

    token = _seed_share_grant(root, session_key, session_cert, env, monkeypatch)
    _install_control(monkeypatch, _ControlRecorder(reply={"ok": True, "token": token}))
    if left == "the key":
        # A key that can't be opened or removed here.
        [grant] = link_approvals.settings_ops.read_owned_set(link_approvals.NETWORK_LINK_GRANT_SET_ID, org=ORG).members
        _with_a_stored_key(grant.key, ORG)
    elif left == "the grant":
        def busy(*_a, **_k):
            raise RuntimeError("the store is busy")
        monkeypatch.setattr(link_approvals.settings_ops, "remove_setting", busy)
    rid = client_post_revoke(env, token).json()
    result = _decide_and_wait(env, rid, _tunnel_envelope(
        session_key, session_cert, "/control/revoke-link", payload={}))
    monkeypatch.setattr(link_cmd, "_api_request", lambda *_a, **_k: {"result": {"approved": True, **result}})
    if left == "the grant":
        with pytest.raises(SystemExit):
            link_cmd._await_decision("id", "share-link revoke")
        said = capsys.readouterr().err
        assert result["execution"]["error"] in said and "The link has ended" in said and "failed" not in said
    else:
        assert link_cmd._await_decision("id", "share-link revoke")["key_cleanup"] is (left is None)
        assert token not in _cached_grants()


def test_the_key_of_a_link_in_the_personal_space_is_deleted_with_it(env, monkeypatch):
    """It is written there without a signature, so it is deleted without one;
    in a founded organization a deletion without one is refused."""
    from tools.graph import settings_ops

    for org in ("personal", ORG):
        _with_a_stored_key("ab" * 16, org)
    assert link_channel_key.drop_channel_key("ab" * 16, "personal") is True
    # Asked directly: drop_channel_key can fail for other reasons as well.
    with pytest.raises(settings_ops.SettingsSignerRefused, match="signer_unsigned_organization_secret"):
        settings_ops.remove_setting("key-ababab", org=ORG)


def test_a_key_stays_while_the_store_cannot_say_whether_it_has_a_ledger(env, monkeypatch):
    import sqlite3
    from types import SimpleNamespace

    from tools.graph import settings_ops

    _with_a_stored_key("ab" * 16, ORG)
    asked, unreadable = settings_ops._refuse_organization_delete, sqlite3.connect(":memory:")
    monkeypatch.setattr(settings_ops, "_refuse_organization_delete",
                        lambda _db, org, row: asked(SimpleNamespace(conn=unreadable), org, row))
    with pytest.raises(sqlite3.OperationalError):
        settings_ops.remove_setting("key-ababab", org=ORG)
    db = settings_ops._open(ORG)
    try:
        assert db.conn.execute("SELECT COUNT(*) FROM settings WHERE id='key-ababab'").fetchone()[0] == 1
    finally:
        db.close()


def test_revoke_refused_without_scope(
    env, root, session_key, session_cert, monkeypatch,
):
    token = _seed_share_grant(root, session_key, session_cert, env, monkeypatch)
    outsider = KeyPair.generate()
    cert = _persona_cert(outsider, session_key, outsider.public_hex)
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    created = client_post_revoke(env, token)
    assert created.status_code == 200, created.text
    rid = created.json()
    envelope = _tunnel_envelope(session_key, cert, "/control/revoke-link",
                               payload={})
    detail = _refused(env, rid, envelope)

    assert "not authorized to revoke" in detail
    assert recorder.calls == []
    assert token in _cached_grants()     # nothing revoked


# ── Codex D19 review findings (2026-07-30) — regression guards ──


def test_expired_cert_is_refused(env, root, session_key, founded_org, founder_persona, monkeypatch):
    """Finding #1: a cert whose validity window has passed must not mint.
    (The chain check must verify at request time, not the cert midpoint.)"""
    now = int(time.time())
    cert = _persona_cert(founder_persona, session_key, founder_persona.public_hex,
                        not_before=now - 7200, not_after=now - 3600)
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, cert, "/control/create-link")
    detail = _refused(env, rid, envelope)
    assert "does not chain to its acting persona" in detail
    assert recorder.calls == []
    assert _cached_grants() == {}


def test_not_yet_valid_cert_is_refused(env, root, session_key, founded_org,
                                       founder_persona, monkeypatch):
    """Finding #1: a cert whose validity window is in the future must not mint."""
    now = int(time.time())
    cert = _persona_cert(founder_persona, session_key, founder_persona.public_hex,
                        not_before=now + 3600, not_after=now + 7200)
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, cert, "/control/create-link")
    detail = _refused(env, rid, envelope)
    assert "does not chain to its acting persona" in detail
    assert recorder.calls == []
    assert _cached_grants() == {}


def test_non_operator_subject_kind_is_refused(env, root, session_key,
                                              founded_org, founder_persona, monkeypatch):
    """Finding #4: an agent- or persona-kind cert whose subject.id names an
    authorized persona must not reach mint — the rung-1 transport pins the
    subject kind to 'operator'."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    for kind in ("agent", "persona"):
        cert = _persona_cert(founder_persona, session_key, founder_persona.public_hex,
                            kind=kind)
        rid = _create_publish(env)
        envelope = _tunnel_envelope(session_key, cert, "/control/create-link")
        detail = _refused(env, rid, envelope)
        assert "operator subjects only" in detail, kind
    assert recorder.calls == []
    assert _cached_grants() == {}


def test_uncached_token_revoke_is_refused_naming_the_fault(
    env, root, session_key, session_cert, monkeypatch,
):
    """A token whose grant is not in this dashboard's cache cannot be
    classified or attributed, so the revoke is REFUSED with the fault named
    (auto-qol1v: the HTTP fallback is retired) — at prepare, before the
    operator is asked to sign — and the tunnel control seam is never called
    for it."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    created = client_post_revoke(env, "deadbeef" * 4)  # not in cache
    assert created.status_code == 422, created.text
    assert created.json()["error"] == "invalid_request"
    assert "not in this dashboard's cache" in created.json()["detail"]
    assert _journal_keys() == set()      # nothing prepared to sign
    # The tunnel control seam was never used for an unclassifiable token.
    assert recorder.calls == []


# ── TTL override from the approval sheet (re-expressed on the tunnel) ──


def test_ttl_override_from_decision_is_applied(env, root, session_key,
                                               session_cert, monkeypatch):
    """The operator's duration choice rides the decision as ttl and must
    reach the grant meta (the tunnel path honors it, as the HTTP path did)."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env, meta={"ttl": 3600, "label": "binder"})
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    d = _decide_and_wait(env, rid, envelope, ttl=86400)
    assert d["execution"]["ok"] is True, d
    token = d["execution"]["token"]
    assert recorder.calls[0][2]["meta"] == {"ttl": 86400, "label": "binder"}
    assert _cached_grants()[token]["meta"] == {"ttl": 86400, "label": "binder"}


def test_ttl_override_none_removes_expiry(env, root, session_key, session_cert,
                                          monkeypatch):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env, meta={"ttl": 3600, "label": "binder"})
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    d = _decide_and_wait(env, rid, envelope, ttl=None)
    assert d["execution"]["ok"] is True, d
    assert recorder.calls[0][2]["meta"] == {"label": "binder"}


def test_invalid_ttl_override_is_refused(env, root, session_key, session_cert,
                                         monkeypatch):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    rid = _create_publish(env, meta={"ttl": 3600})
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    detail = _refused(env, rid, envelope, ttl=-1)
    assert "between 1 and 365 days" in detail
    assert recorder.calls == []
    assert _cached_grants() == {}


# ── the anchor: persona, never the org root ──


def test_persona_signed_session_certificate_publishes(
    env, session_key, founder_persona, founded_org, monkeypatch,
):
    """REGRESSION. Sign-on is a personal act, so the session certificate is
    signed by the org's persona and does not chain to the org root at all.

    Anchoring the check at the org root rejected every one of them at the
    first hop -- "hop 1: signature does not verify against its parent key" --
    which reads as a forged certificate and is actually a wrong anchor. It
    blocked every share-link publish, so no mission could be shared with a
    real person.
    """
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    cert = _persona_cert(
        founder_persona, session_key, founder_persona.public_hex)
    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, cert, "/control/create-link")
    result = _decide_and_wait(env, rid, envelope)

    assert result["execution"]["ok"] is True, result["execution"].get("error")
    assert len(recorder.calls) == 1


def test_root_signed_certificate_is_refused(
    env, root, session_key, founder_persona, founded_org, monkeypatch,
):
    """The org root is NOT a domain principal (§7). A certificate signed by
    it, naming an authorized persona as subject, must not publish -- otherwise
    holding the root would silently confer every persona's authority."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    cert = _persona_cert(root, session_key, founder_persona.public_hex)
    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, cert, "/control/create-link")
    detail = _refused(env, rid, envelope)

    assert "does not chain to its acting persona" in detail
    assert recorder.calls == []
    assert _cached_grants() == {}


# ── org:join over the tunnel (auto-qol1v) ──────────────────────


def _mint_bearer_invite(persona, expiry_ms, granted_role="owner"):
    """Append a live bearer invite signed by the founder persona (owner scope
    covers invite:<role>); returns (invite_ref, token)."""
    import hashlib
    from tools.network.ledger import HLC, make_event

    token = "5a" * 32
    token_hash = hashlib.sha256(token.encode("utf-8")).hexdigest()
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        head = store.heads()[0]
        last = store.get(head).hlc
        invite_ref = store.append(make_event(
            persona,
            {"type": "invite", "granted_role": granted_role,
             "expiry": expiry_ms, "sponsor": persona.public_hex,
             "token_hash": token_hash},
            [head], HLC(last.ts, last.count + 1)))
    return invite_ref, token


def _create_org_join(client, invite_ref, expiry_ms, meta=None):
    return _prepare(client, "publish", {
        "org": ORG, "target_uuid": ORG_UUID, "target_type": "org:join",
        "invite_ref": invite_ref, "expires_at": expiry_ms,
        "meta": meta or {},
    })


def _serving_ok(monkeypatch, status="ok"):
    monkeypatch.setattr(
        link_serving_supervisor, "serve_cert_state",
        lambda org, **k: {"status": status})


def _channel_key_ok(monkeypatch):
    from tools.dashboard import link_channel_key
    monkeypatch.setattr(
        link_channel_key, "mint_channel_key", lambda token, org: "ce" * 32)


def test_org_join_publish_over_tunnel_caches_invite_grant(
    env, founder_persona, session_key, session_cert, monkeypatch,
):
    """org:join now rides the tunnel: the frame carries invite_ref + the
    invitation-aligned expiry, target_uuid reconciled to the binding, and the
    cached grant keeps invite_ref."""
    _serving_ok(monkeypatch)
    _channel_key_ok(monkeypatch)
    expiry = int(time.time() * 1000) + 30 * 86400 * 1000
    invite_ref, _token = _mint_bearer_invite(founder_persona, expiry)
    token = "d0d0face" * 4
    recorder = _ControlRecorder(reply={
        "ok": True, "token": token,
        "url": f"{PUBLIC_LINK_URL}/l/{token}", "expires_at": expiry,
    })
    _install_control(monkeypatch, recorder)

    r = _create_org_join(env, invite_ref, expiry, meta={"label": "Join us"})
    assert r.status_code == 200, r.text
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, r.json(), envelope)["execution"]

    assert execution["ok"] is True, execution
    org, op, args = recorder.calls[0]
    assert (org, op) == (ORG, "create-link")
    assert args["target_type"] == "org:join"
    # target_uuid reconciled to the binding (== ORG_UUID here; for a legacy
    # genesis!=binding org this is the REGISTERED uuid the relay keys on).
    assert args["target_uuid"] == ORG_UUID
    assert args["invite_ref"] == invite_ref
    assert args["expires_at"] == expiry
    assert args.get("meta") == {"label": "Join us"}
    grants = _cached_grants()
    assert grants[token]["invite_ref"] == invite_ref
    assert grants[token]["target_type"] == "org:join"
    assert grants[token]["channel_pub"] == "ce" * 32


def test_org_follow_publish_names_the_org_slug_and_keeps_its_uuid_local(
    env, session_key, session_cert, monkeypatch,
):
    """An org:follow publish sends the relay the target, an optional label and
    the org slug, which the envelope names so a follower can name its mirror
    (auto-iyxik). The org uuid stays in the LOCAL grant: the relay has it as
    target_uuid, and on 2026-09-25 it refused the first real follow publish
    ("meta carries unsupported fields") when meta carried both identity keys."""
    _serving_ok(monkeypatch)
    _channel_key_ok(monkeypatch)
    token = "f0110000" * 4
    recorder = _ControlRecorder(reply={
        "ok": True, "token": token,
        "url": f"{PUBLIC_LINK_URL}/l/{token}", "expires_at": None,
    })
    _install_control(monkeypatch, recorder)

    r = _prepare(env, "publish", {"org": ORG, "target_type": "org:follow",
                                  "meta": {"label": "Follow us"}})
    assert r.status_code == 200, r.text
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, r.json(), envelope)["execution"]

    assert execution["ok"] is True, execution
    org, op, args = recorder.calls[0]
    assert (org, op) == (ORG, "create-link")
    assert args["target_type"] == "org:follow"
    assert args["target_uuid"] == ORG_UUID
    # The label and the slug cross; never ttl (indefinite), never the uuid.
    assert args.get("meta") == {"label": "Follow us", "org": ORG}
    assert "expires_at" not in args
    grants = _cached_grants()
    assert grants[token]["target_type"] == "org:follow"
    assert grants[token]["meta"] == {
        "org": ORG, "org_uuid": ORG_UUID, "label": "Follow us"}
    assert grants[token]["channel_pub"] == "ce" * 32



def test_org_join_publish_refused_on_expiry_mismatch(
    env, founder_persona, session_key, session_cert, monkeypatch,
):
    _serving_ok(monkeypatch)
    expiry = int(time.time() * 1000) + 30 * 86400 * 1000
    invite_ref, _token = _mint_bearer_invite(founder_persona, expiry)
    token = "beadfeed" * 4
    # Relay echoes a DIFFERENT expiry — the dashboard must refuse to cache.
    recorder = _ControlRecorder(reply={
        "ok": True, "token": token,
        "url": f"{PUBLIC_LINK_URL}/l/{token}", "expires_at": expiry + 1,
    })
    _install_control(monkeypatch, recorder)

    r = _create_org_join(env, invite_ref, expiry)
    assert r.status_code == 200, r.text
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, r.json(), envelope)["execution"]

    assert execution["ok"] is False
    assert execution["failed_stage"] == "invitation-expiry"
    assert execution["remote_revoked"] is True
    assert _cached_grants() == {}


def test_org_join_publish_refused_without_serving_credential(
    env, founder_persona, monkeypatch,
):
    """Pre-sign guard: with no serving credential, the publish is refused at
    CREATE (before the operator signs), naming the fault."""
    _serving_ok(monkeypatch, status="missing")
    expiry = int(time.time() * 1000) + 30 * 86400 * 1000
    invite_ref, _token = _mint_bearer_invite(founder_persona, expiry)

    r = _create_org_join(env, invite_ref, expiry)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "invalid_request"
    assert "no serving credential" in r.json()["detail"]
    assert _journal_keys() == set()


def test_org_join_publish_refused_meta_ttl(
    env, founder_persona, monkeypatch,
):
    """org:join's lifetime is the invitation's; a duration/ttl is refused at
    create (_org_join_request forbids meta.ttl)."""
    _serving_ok(monkeypatch)
    _channel_key_ok(monkeypatch)
    expiry = int(time.time() * 1000) + 30 * 86400 * 1000
    invite_ref, _token = _mint_bearer_invite(founder_persona, expiry)

    r = _create_org_join(env, invite_ref, expiry, meta={"ttl": 3600})
    assert r.status_code == 422, r.text
    assert "ttl" in r.json()["detail"].lower()
    assert _journal_keys() == set()


def test_org_join_revoke_over_tunnel(
    env, founder_persona, session_key, session_cert, monkeypatch,
):
    _serving_ok(monkeypatch)
    _channel_key_ok(monkeypatch)
    expiry = int(time.time() * 1000) + 30 * 86400 * 1000
    invite_ref, _token = _mint_bearer_invite(founder_persona, expiry)
    token = "0ddba11c" * 4
    recorder = _ControlRecorder(reply={
        "ok": True, "token": token,
        "url": f"{PUBLIC_LINK_URL}/l/{token}", "expires_at": expiry,
    })
    _install_control(monkeypatch, recorder)
    r = _create_org_join(env, invite_ref, expiry)
    assert r.status_code == 200, r.text
    pub = _decide_and_wait(env, r.json(), _tunnel_envelope(session_key, session_cert, "/control/create-link"))["execution"]
    assert pub["ok"] is True

    # Revoke rides the tunnel too; the cached org:join grant classifies it.
    rev_req = client_post_revoke(env, token)
    assert rev_req.status_code == 200, rev_req.text
    assert rev_req.json()["review"]["target_type"] == "org:join"
    # A revoke signs the empty payload its frozen registry request names.
    envelope = _tunnel_envelope(
        session_key, session_cert, "/control/revoke-link", payload={})
    execution = _decide_and_wait(env, rev_req.json(), envelope)["execution"]
    assert execution["ok"] is True
    assert ("netorg", "revoke-link", {"token": token}) in recorder.calls


def client_post_revoke(client, token):
    return _prepare(client, "revoke", {"org": ORG, "token": token})


# ── auto-nh1po: machine-local targets are pinned to this machine ──────


def test_present_publish_declares_this_machine_and_caches_the_pin(
    env, root, session_key, session_cert, monkeypatch,
):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    rid = _create_publish(env)  # target_type present: experiments.db, local
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, rid, envelope)["execution"]
    assert execution["ok"] is True, execution

    assert [c[1] for c in recorder.status_calls] == ["connector-status"]
    assert recorder.calls[0][2]["serving_machine"] == SERVING_MACHINE
    assert _cached_grants()[execution["token"]]["serving_machine"] == SERVING_MACHINE


def test_note_publish_stays_org_wide(env, root, session_key, session_cert, monkeypatch):
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)
    # prepare_create fails closed on a target that does not resolve (485efded):
    # the note fixture target must resolve in the graph, as the deck does.
    from tools.graph import ops as graph_ops
    monkeypatch.setattr(
        graph_ops, "read_source_full",
        lambda source_id, **_kw: (
            {"source": {"id": TARGET, "type": "note", "title": "test note"}, "entries": []}
            if source_id == TARGET else None
        ),
    )

    r = _prepare(env, "publish", {"org": ORG, "target_uuid": TARGET,
                                  "target_type": "note", "meta": {}})
    assert r.status_code == 200, r.text
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, r.json(), envelope)["execution"]
    assert execution["ok"] is True, execution

    assert recorder.status_calls == []  # the org graph syncs: no pin needed
    assert "serving_machine" not in recorder.calls[0][2]
    assert "serving_machine" not in _cached_grants()[execution["token"]]


def test_present_publish_fails_closed_when_the_machine_is_unknown(
    env, root, session_key, session_cert, monkeypatch,
):
    """Publishing a machine-local target org-wide would recreate the
    2026-09-10 split; without a serving identity the publish refuses."""
    recorder = _ControlRecorder(machine=None)
    _install_control(monkeypatch, recorder)

    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, rid, envelope)["execution"]

    assert execution["ok"] is False
    assert "serving identity is unknown" in execution["error"]
    assert recorder.calls == []  # no create-link was ever sent
    assert _cached_grants() == {}


def test_an_unexpected_failure_before_create_link_leaves_no_grant(
    env, root, session_key, session_cert, monkeypatch,
):
    """The grant row is written before create-link. A ValueError from building
    the link's requirement (2026-09-23) escaped the only handler there
    (LinkRequirementError) and left a URL-less row that later 500'd Published
    Links. Any failure in that window must drop the row and its channel key."""
    recorder = _ControlRecorder()
    _install_control(monkeypatch, recorder)

    def boom(*_args, **_kwargs):
        raise ValueError("dictionary update sequence element #0 has length 36; 2 is required")
    monkeypatch.setattr(link_approvals, "_create_link_over_tunnel", boom)
    dropped = []
    monkeypatch.setattr(
        link_channel_key, "drop_channel_key",
        lambda token, org: dropped.append((token, org)) or True,
    )

    rid = _create_publish(env)
    envelope = _tunnel_envelope(session_key, session_cert, "/control/create-link")
    execution = _decide_and_wait(env, rid, envelope)["execution"]

    assert execution["ok"] is False
    assert "before the registry created the link" in execution["error"]
    assert _cached_grants() == {}
    assert len(dropped) == 1


@pytest.mark.parametrize("extra, reason", [
    ({"ttl": 604800}, "it takes no duration"),
    ({"expires_at": 1900000000000}, "it takes no duration"),
    ({"meta": {"label": "Follow us", "ttl": 604800}}, "meta.ttl is forbidden"),
    ({"target_uuid": "11111111-1111-4111-8111-111111111111"}, "accepts only org, target_type and meta"),
])
def test_org_follow_publish_with_a_duration_is_refused_at_creation(
    env, monkeypatch, extra, reason,
):
    """auto-eky23: a doomed follow publish is refused when it is PREPARED,
    with its reason, so the operator is never asked to sign it."""
    _serving_ok(monkeypatch)
    _channel_key_ok(monkeypatch)
    request = {"org": ORG, "target_type": "org:follow", "meta": {"label": "Follow us"}}
    request.update(extra)
    r = _prepare(env, "publish", request)
    assert r.status_code == 422, r.text
    assert r.json()["error"] == "invalid_request"
    assert reason in r.json()["detail"]
    assert "operation_id" not in r.json()
    assert _journal_keys() == set()      # nothing prepared to sign
