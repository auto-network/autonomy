"""CLI integration for ``graph link publish|revoke|list`` (C3 acceptance).

The CLI's single HTTP seam (``link_cmd._api_request``) stands in for the
Central approval round trip (auto-fkhq0.10a): when the CLI posts
``{kind, request}`` (the org as ``org_slug``, no ``session``), the fixture
plays the operator on the SAME code path a Central Grant takes. It plans and
freezes the request (link_operations.plan), signs the frozen registry payload
with a session key (what the browser signer does), and verifies and executes
it once (link_operations.verify / execute). The CLI's held GET then reads the
recorded execution, so the URL the CLI prints comes from an issued grant. Execution rides the org tunnel (D19/auto-qol1v): the supervisor
control seam is stubbed to mint a well-formed grant. Covers: publish → URL
printed; decline → clean message + exit 1; revoke → grant gone from
``graph link list``.
"""

from __future__ import annotations

import argparse
import contextvars
import io
import time
import urllib.error

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import approvals_routes
from tools.dashboard.dao import approval_requests as ar
from tools.graph import link_cmd, settings_ops
from tools.graph.schemas.network_identity import (
    NETWORK_BINDING_SET_ID,
    NETWORK_BINDING_REVISION,
)
from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.idkit.persona import derive_persona
from tools.network.ledger import LedgerStore, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger
from tools.network.registry.signing import sign_request

ORG = "netorg"
ORG_UUID = "22222222-2222-4222-8222-222222222222"
TARGET = "cccccccc-cccc-4ccc-8ccc-cccccccccccc"
REGISTRY_URL = "http://registry.test"
PUBLIC_LINK_URL = "https://relay.auto.network"
NOTE_TARGET = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa"


class OperatorFixture:
    """Plays the operator on the shared link-operation code path."""

    def __init__(
        self, client, session_key, session_cert, persona_pub, approve=True,
    ):
        self.client = client
        self.session_key = session_key
        self.session_cert = session_cert
        self.persona_pub = persona_pub
        self.approve = approve
        self.results: dict = {}
        self.bodies: list = []

    def decide(self, kind: str, body: dict) -> str:
        import asyncio
        import secrets as _secrets

        from tools.dashboard import link_operations as ops

        self.bodies.append(body)
        rid = "central-cli-" + _secrets.token_hex(6)
        if not self.approve:
            self.results[rid] = {"approved": False, "outcome": "declined"}
            return rid
        request = {("org" if k == "org_slug" else k): v for k, v in body.items()}
        op = ops.op_for_kind(kind)
        planned = ops.plan(op, request)
        rr = planned["staged"]
        # D19/auto-qol1v: EVERY link publish/revoke rides the org tunnel, so
        # the executor verifies the signature over the fixed tunnel-control
        # PoP bytes, not the registry method/path.
        path = "/control/revoke-link" if op == ops.REVOKE else "/control/create-link"
        granted_at = int(time.time())
        envelope = sign_request(
            self.session_key, "TUNNEL", path, rr["payload"],
            ts=granted_at, cert=self.session_cert,
        )
        entry = ops.prepare_entry(rid, op=op, initiator=f"approval:{rid}", planned=planned,
                                  now=granted_at)
        decision, persona = ops.verify(op, entry["request"], entry["staged"],
                                       {"envelope": envelope}, not_before=granted_at)
        execution = asyncio.run(ops.execute(rid, entry, decision, persona))
        self.results[rid] = {"approved": True, "execution": execution}
        return rid


@pytest.fixture
def operator_env(tmp_path, monkeypatch):
    """Approvals app + registry + settings + CLI transport, fully wired."""
    from tools.graph.db import GraphDB

    # D19: publish/revoke ride the org tunnel, not the registry HTTP mock.
    # Stub the supervisor seam at the executor's expectations: start() says
    # running, create-link mints a well-formed grant (32-hex token, HTTPS
    # /l/ url per NetworkLinkGrantV3), revoke-link acks. The executor's
    # imports are function-local, so module-attribute patches take effect.
    import tools.dashboard.link_serving_supervisor as _sup_mod

    # The publish path vaults the link's channel key (9a51c3aa/bf675747) and
    # fails closed when the vault is cold, which it always is in a test: no
    # operator has signed in and no warm client is running. Supply the vault
    # rather than remove the step, so the key is still generated, stored and
    # read back — only the sealing is in memory. Every other settings write
    # this fixture makes (the org binding) goes to the real store.
    from tools.graph import settings_ops as _settings_ops
    from tools.graph.schemas.network_identity import (
        NETWORK_LINK_CHANNEL_KEY_SET_ID as _CHANNEL_SET,
    )

    _vault: dict = {}
    _real_add = _settings_ops.add_setting
    _real_read = _settings_ops.read_set_key

    def _add_setting(set_id, rev, key, payload, *, org=None, **kw):
        if set_id != _CHANNEL_SET:
            return _real_add(set_id, rev, key, payload, org=org, **kw)
        _vault[(org, key)] = dict(payload)
        return f"channel-key-{key}"

    def _read_set_key(set_id, key, *, org=None, **kw):
        if set_id != _CHANNEL_SET:
            return _real_read(set_id, key, org=org, **kw)
        payload = _vault.get((org, key))
        return None if payload is None else {"payload": payload}

    _real_owned = _settings_ops.read_owned_set
    _real_remove = _settings_ops.remove_setting

    def _read_owned_set(set_id, *, org=None, target_revision=None, **kw):
        if set_id != _CHANNEL_SET:
            return _real_owned(set_id, org=org, target_revision=target_revision, **kw)

        class _Member:
            def __init__(self, key):
                self.key, self.id = key, f"channel-key-{key}"

        class _Resolved:
            members = [_Member(k) for (o, k) in _vault if o == org]

        return _Resolved()

    def _remove_setting(member_id, *, org=None, **kw):
        if not str(member_id).startswith("channel-key-"):
            return _real_remove(member_id, org=org, **kw)
        _vault.pop((org, str(member_id)[len("channel-key-"):]), None)
        return True

    monkeypatch.setattr(_settings_ops, "add_setting", _add_setting)
    monkeypatch.setattr(_settings_ops, "read_set_key", _read_set_key)
    monkeypatch.setattr(_settings_ops, "read_owned_set", _read_owned_set)
    monkeypatch.setattr(_settings_ops, "remove_setting", _remove_setting)

    # Publish also proves the link actually serves before reporting success
    # (1bd9e619), which dials the relay named in the binding — unreachable
    # from a test. Stub the socket, not the judgment: link_approvals still
    # decides live/not-live and still rolls back on a dead link; only the
    # dial is replaced. Same seam the fleet doctor's live test patches.
    async def _probe_link(*, relay_url, token, link_pub, org_uuid, operation,
                          **_kw):
        return {"live": True, "status": 200, "content_length": 0,
                "detail": "the link serves"}

    monkeypatch.setattr("tools.dashboard.link_probe.probe_link", _probe_link)

    fixture_token = "cafe" * 8  # 32 lowercase hex, matches _TOKEN_RE

    class _TunnelStub:
        def start(self, org):
            return {"running": True}

    def _control_stub(org, op, args, *, timeout=12.0):
        if op == "create-link":
            return {"ok": True, "token": fixture_token,
                    "url": f"https://relay.auto.network/l/{fixture_token}"}
        if op == "revoke-link":
            return {"ok": True}
        return {"ok": False, "error": f"unexpected control op {op}"}

    monkeypatch.setattr(_sup_mod, "get_supervisor", lambda: _TunnelStub())
    monkeypatch.setattr(_sup_mod, "control", _control_stub)

    root = KeyPair.generate()
    personal_root = KeyPair.generate()
    orgs_dir = tmp_path / "orgs"
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    GraphDB.create_org_db(
        ORG, root=orgs_dir, org_id=ORG_UUID,
    ).close()
    with LedgerStore(org_ledger_db_path(ORG)) as store:
        founded = found_org_ledger(
            store,
            org_id=ORG_UUID,
            org_root=root,
            personal_root_seed=bytes.fromhex(personal_root.private_hex),
            now=int(time.time() * 1000),
        )

    session_key = KeyPair.generate()
    now = int(time.time())
    # The session certificate is signed by the ACTING PERSONA, not the org root.
    # Sign-on is a personal act, so the persona is what the publish gate anchors
    # at (PIN 6b: a chain terminating outside the roster is void). Signing this
    # with `root` reproduces the pre-rework shape and is refused at hop 1.
    founder_persona = derive_persona(
        bytes.fromhex(personal_root.private_hex), founded.genesis_id)
    session_cert = issue_cert(
        founder_persona, session_key.public_hex,
        scope=("link:publish", "link:revoke", "viewer:identify"),
        org=ORG_UUID,
        subject=Subject("operator", founded.founder_persona_pub),
        not_before=now - 3600, not_after=now + 30 * 86400,
    )

    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approvals.db")
    GraphDB.close_all_pooled()
    # No GRAPH_DB pin: explicit-org settings resolution must route to the
    # per-org tree — a pin silently swallows those writes (73bad14e) and,
    # under the fail-loud resolver, conflicts. delenv guards ambient leaks.
    monkeypatch.delenv("GRAPH_DB", raising=False)
    settings_ops.add_setting(
        NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "registry.test",
        {
            "org_uuid": ORG_UUID,
            "root_pub": root.public_hex,
            "registry_url": REGISTRY_URL,
            "recovery_policy": {"mode": "none"},
            "binding_expires_at": "2030-01-01T00:00:00Z",
        },
        org=ORG,
    )
    # `graph link list` reads Settings host-direct against the tmp GRAPH_DB.
    from tools.graph import client as graph_client
    monkeypatch.setattr(graph_client, "_FORCE_HOST_DIRECT", True)

    with TestClient(Starlette(routes=approvals_routes.ROUTES)) as client:
        operator = OperatorFixture(
            client,
            session_key,
            session_cert,
            founded.founder_persona_pub,
        )

        def fake_api(method, path, *, body=None, timeout=None):
            if method == "POST" and path == "/api/approvals":
                # The Central requester bridge takes exactly {kind, request}.
                assert set(body) == {"kind", "request"}, body
                assert "org" not in body["request"] and "session" not in body
                # The dashboard decides in a process of its own, without what
                # the command has set in this one (client.get_client).
                return {"id": contextvars.Context().run(operator.decide, body["kind"], body["request"])}
            if method == "GET" and path.startswith("/api/approvals/"):
                rid = path.split("/api/approvals/", 1)[1].split("?", 1)[0]
                return {"id": rid, "result": operator.results.get(rid)}
            resp = client.request(method, path, json=body)
            if resp.status_code >= 400:
                raise urllib.error.HTTPError(
                    path, resp.status_code, "error", {}, io.BytesIO(resp.content))
            return resp.json() if resp.content else {}

        monkeypatch.setattr(link_cmd, "_api_request", fake_api)
        yield operator
    GraphDB.close_all_pooled()


def _publish_args(**over):
    base = dict(target=TARGET, target_type="file", ttl="1h",
                label="binder", org=ORG)
    base.update(over)
    return argparse.Namespace(**base)


def test_uuid_prefix_expands_note(monkeypatch):
    calls = []

    def fake_api(method, path, **kwargs):
        calls.append((method, path))
        return {"id": NOTE_TARGET, "type": "note"}

    monkeypatch.setattr(link_cmd, "_api_request", fake_api)
    assert link_cmd._resolve_uuid_target(NOTE_TARGET[:12], "note") == NOTE_TARGET
    assert calls == [("GET", "/api/graph/source/" + NOTE_TARGET[:12])]


def test_uuid_prefix_expands_file(monkeypatch):
    calls = []

    def fake_api(method, path, **kwargs):
        calls.append((method, path))
        return {"id": NOTE_TARGET, "type": "attachment"}

    monkeypatch.setattr(link_cmd, "_api_request", fake_api)
    assert link_cmd._resolve_uuid_target(NOTE_TARGET[:12], "file") == NOTE_TARGET
    assert calls == [("GET", "/api/graph/" + NOTE_TARGET[:12])]


def test_full_uuid_does_not_require_graph_lookup(monkeypatch):
    monkeypatch.setattr(link_cmd, "_api_request", lambda *a, **k: pytest.fail("unexpected lookup"))
    assert link_cmd._resolve_uuid_target(NOTE_TARGET, "note") == NOTE_TARGET


MISSION_TARGET = "dddddddd-dddd-4ddd-8ddd-dddddddddddd"


def test_resolve_mission_target_confirms_existence(monkeypatch, capsys):
    calls = []

    def fake_api(method, path, **kwargs):
        calls.append((method, path))
        return {"mission": {"mission_id": MISSION_TARGET, "name": "Widget Metrics"}}

    monkeypatch.setattr(link_cmd, "_api_request", fake_api)
    assert link_cmd._resolve_mission_target(MISSION_TARGET) == MISSION_TARGET
    assert calls == [("GET", "/api/missions/" + MISSION_TARGET)]
    assert "Widget Metrics" in capsys.readouterr().out


def test_resolve_mission_target_rejects_non_uuid(monkeypatch):
    monkeypatch.setattr(link_cmd, "_api_request", lambda *a, **k: pytest.fail("unexpected lookup"))
    with pytest.raises(SystemExit):
        link_cmd._resolve_mission_target("not-a-uuid-at-all")


def test_resolve_mission_target_fails_clean_on_404(monkeypatch):
    def fake_api(method, path, **kwargs):
        raise urllib.error.HTTPError(path, 404, "not found", {}, io.BytesIO(b""))

    monkeypatch.setattr(link_cmd, "_api_request", fake_api)
    with pytest.raises(SystemExit):
        link_cmd._resolve_mission_target(MISSION_TARGET)


PARTICIPANT_ID = "guest:eeeeeeee-eeee-4eee-8eee-eeeeeeeeeeee"


def test_resolve_mission_participant_confirms_existence(monkeypatch, capsys):
    calls = []

    def fake_api(method, path, **kwargs):
        calls.append((method, path))
        return {"visitor": {"participant_id": PARTICIPANT_ID, "display_name": "Priya (data partner)"}}

    monkeypatch.setattr(link_cmd, "_api_request", fake_api)
    assert link_cmd._resolve_mission_participant(PARTICIPANT_ID) == PARTICIPANT_ID
    assert calls == [("GET", "/api/visitor-tokens/" + PARTICIPANT_ID)]
    assert "Priya" in capsys.readouterr().out


def test_resolve_mission_participant_fails_clean_on_404(monkeypatch):
    def fake_api(method, path, **kwargs):
        raise urllib.error.HTTPError(path, 404, "not found", {}, io.BytesIO(b""))

    monkeypatch.setattr(link_cmd, "_api_request", fake_api)
    with pytest.raises(SystemExit):
        link_cmd._resolve_mission_participant(PARTICIPANT_ID)


def test_publish_mission_requires_participant_flag(monkeypatch):
    monkeypatch.setattr(link_cmd, "_resolve_mission_target", lambda t: MISSION_TARGET)
    monkeypatch.setattr(
        link_cmd, "_resolve_mission_participant",
        lambda p: pytest.fail("should never reach participant resolution -- no --participant given"),
    )
    with pytest.raises(SystemExit):
        link_cmd.cmd_link_publish(_publish_args(target=MISSION_TARGET, target_type="mission"))


def test_publish_non_mission_rejects_participant_flag(monkeypatch):
    monkeypatch.setattr(link_cmd, "_resolve_uuid_target", lambda t, ty: t)
    with pytest.raises(SystemExit):
        link_cmd.cmd_link_publish(_publish_args(
            target=NOTE_TARGET, target_type="note", participant=PARTICIPANT_ID,
        ))


def test_publish_mission_binds_resolved_participant_into_meta(monkeypatch):
    monkeypatch.setattr(link_cmd, "_resolve_mission_target", lambda t: MISSION_TARGET)
    monkeypatch.setattr(link_cmd, "_resolve_mission_participant", lambda p: p)
    captured = {}

    def fake_post_approval(kind, request):
        captured.update(request)
        return "approval-id"

    monkeypatch.setattr(link_cmd, "_post_approval", fake_post_approval)
    monkeypatch.setattr(
        link_cmd, "_await_decision",
        lambda approval_id, verb: {"url": "https://relay.auto.network/l/deadbeef"},
    )
    link_cmd.cmd_link_publish(_publish_args(
        target=MISSION_TARGET, target_type="mission", participant=PARTICIPANT_ID,
    ))
    assert captured["meta"]["participant_id"] == PARTICIPANT_ID


def test_mission_target_type_does_not_fall_through_to_uuid_resolver(monkeypatch):
    """Regression: mission must not silently hit _resolve_uuid_target's
    note/file-shaped type check, which knows nothing about mission_id."""
    monkeypatch.setattr(
        link_cmd, "_resolve_mission_target",
        lambda target_id: MISSION_TARGET,
    )
    monkeypatch.setattr(
        link_cmd, "_resolve_uuid_target",
        lambda *a, **k: pytest.fail("mission target hit the uuid resolver, not its own"),
    )
    monkeypatch.setattr(
        link_cmd, "_post_approval", lambda kind, request: "approval-id",
    )
    # cmd_link_publish always calls _await_decision right after
    # _post_approval -- a real, network-polling function (up to 55s per
    # attempt). This test only cares about the target-resolution dispatch
    # above it, so mock this too rather than let it hang against nothing.
    monkeypatch.setattr(
        link_cmd, "_await_decision",
        lambda approval_id, verb: {"url": "https://relay.auto.network/l/deadbeef"},
    )
    # A mission grant now requires a resolved participant (auto-tp1v9) --
    # mocked here since this test is about the target-resolution dispatch
    # above it, not participant resolution (covered separately below).
    monkeypatch.setattr(
        link_cmd, "_resolve_mission_participant",
        lambda participant_id: participant_id,
    )
    link_cmd.cmd_link_publish(_publish_args(
        target=MISSION_TARGET, target_type="mission", participant="guest:test-1",
    ))


def test_publish_prints_url(operator_env, capsys):
    link_cmd.cmd_link_publish(_publish_args())
    out = capsys.readouterr().out
    assert "✓ share-link published: " + PUBLIC_LINK_URL + "/l/" in out
    # The token is deliberately NOT printed on its own line — it is the
    # URL's last path segment (link_cmd.py's own comment), and the CLI
    # prints the URL bare so it stays selectable.
    url = out.split("✓ share-link published: ")[1].split()[0]
    # The printed URL now carries the channel key in its fragment, so the
    # token is the last path segment BEFORE the '#'.
    token = url.rsplit("/", 1)[1].split("#")[0]
    assert len(token) == 32 and all(c in "0123456789abcdef" for c in token)


def test_publish_then_list_then_revoke(operator_env, capsys):
    link_cmd.cmd_link_publish(_publish_args())
    out = capsys.readouterr().out
    url = out.split("✓ share-link published: ")[1].split()[0]
    # The printed URL now carries the channel key in its fragment, so the
    # token is the last path segment BEFORE the '#'.
    token = url.rsplit("/", 1)[1].split("#")[0]

    link_cmd.cmd_link_list(argparse.Namespace(org=ORG))
    listed = capsys.readouterr().out
    assert token in listed and "binder" in listed and "ttl=3600s" in listed
    assert f"operator:{operator_env.persona_pub}" in listed  # I6 visible

    link_cmd.cmd_link_revoke(argparse.Namespace(target=token, org=ORG))
    assert "✓ share-link revoked" in capsys.readouterr().out

    link_cmd.cmd_link_list(argparse.Namespace(org=ORG))
    assert "no share-link grants cached" in capsys.readouterr().out


def test_decline_is_a_clean_message(operator_env, capsys):
    operator_env.approve = False
    with pytest.raises(SystemExit) as exc:
        link_cmd.cmd_link_publish(_publish_args())
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "operator declined" in err
    assert "Traceback" not in err


def test_unshown_present_deck_errors_with_guidance(operator_env, capsys):
    """Q5 trivial path: a deck that isn't in Design Studio can't be
    published; the CLI says so and points at graph ui-design."""
    with pytest.raises(SystemExit) as exc:
        link_cmd.cmd_link_publish(
            _publish_args(target="feedbeef", target_type="present"))
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "not in Design Studio" in err
    assert "graph ui-design" in err


def test_bad_ttl_rejected_before_posting(operator_env, capsys):
    with pytest.raises(SystemExit):
        link_cmd.cmd_link_publish(_publish_args(ttl="soon"))
    assert "not a duration" in capsys.readouterr().err


def test_revoke_wants_a_real_token(operator_env, capsys):
    with pytest.raises(SystemExit):
        link_cmd.cmd_link_revoke(argparse.Namespace(target="oops", org=ORG))
    assert "not a grant token" in capsys.readouterr().err


def test_join_url_builds_complete_two_value_fragment():
    # The CLI's org:join URL carries BOTH the channel key and the bearer
    # (graph://4f9e881c-a9 §3), built by the shared serializer.
    from tools.network.invitation import encode_channel_pub

    channel_pub = "9a" * 32
    bearer = "ef" * 32
    url = link_cmd._join_url(
        "https://relay.example/l/" + "cd" * 16, channel_pub, bearer,
    )
    assert url == (
        "https://relay.example/l/" + "cd" * 16
        + "#k=" + encode_channel_pub(channel_pub) + "&t=" + bearer
    )


def test_join_url_refuses_bearer_only_when_channel_key_absent(capsys):
    # A keyless (legacy) publish result must NOT be handed out as a bearer-only
    # URL; the CLI fails loudly and says to re-mint.
    with pytest.raises(SystemExit) as exc:
        link_cmd._join_url("https://relay.example/l/" + "cd" * 16, None, "ef" * 32)
    assert exc.value.code == 1
    err = capsys.readouterr().err
    assert "channel" in err and "Re-mint" in err


@pytest.mark.usefixtures("no_orgs_dir_env")
def test_link_list_hides_peer_published_grant(tmp_path, monkeypatch, capsys):
    """`graph link list` shows only THIS org's own grants — another org's
    grant row must never appear (owning-scope read, P2). The grant set's
    publication band is raw-only, so a peer-visible (canonical) grant is
    structurally unwritable — pinned below — and the strongest representable
    contaminant is the peer org's raw row, which owning scope must still
    exclude."""
    from tools.graph.db import GraphDB
    from tools.graph import client as graph_client
    from tools.graph.schemas.network_identity import NETWORK_LINK_GRANT_SET_ID

    GraphDB.close_all_pooled()
    orgs_dir = tmp_path / "orgs"
    GraphDB.create_org_db(ORG, root=orgs_dir).close()
    GraphDB.create_org_db("peerorg", root=orgs_dir).close()
    monkeypatch.delenv("GRAPH_DB", raising=False)
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(orgs_dir))
    monkeypatch.delenv("GRAPH_ORG", raising=False)
    monkeypatch.setattr(graph_client, "_FORCE_HOST_DIRECT", True)

    peer_token = "d" * 32
    grant = {"token": peer_token, "target_uuid": TARGET, "target_type": "note",
             "meta": {}, "subject": {"kind": "operator", "id": "peer"},
             "issued_at": "2026-01-01T00:00:00Z"}
    with pytest.raises(ValueError, match="publication band"):
        settings_ops.add_setting(
            NETWORK_LINK_GRANT_SET_ID, 1, peer_token,
            grant, org="peerorg", state="canonical",
        )
    settings_ops.add_setting(
        NETWORK_LINK_GRANT_SET_ID, 1, peer_token, grant, org="peerorg",
    )

    # ORG owns no grants; peerorg's raw row must not appear in ORG's list.
    link_cmd.cmd_link_list(argparse.Namespace(org=ORG))
    out = capsys.readouterr().out
    assert peer_token not in out
    assert "no share-link grants cached" in out
    GraphDB.close_all_pooled()


# ── graph follow publish (bead auto-akcr7, §10.1) ─────────────


def test_follow_publish_posts_org_follow_request(monkeypatch, capsys):
    """`graph follow publish` posts a link_publish approval with target
    org:follow and no target_uuid (the server resolves it from the binding),
    then prints the returned URL bare."""
    captured = {}

    def fake_post_approval(kind, request):
        captured["kind"] = kind
        captured["request"] = request
        return "approval-id"

    monkeypatch.setattr(link_cmd, "_post_approval", fake_post_approval)
    monkeypatch.setattr(
        link_cmd, "_await_decision",
        lambda approval_id, verb: {
            "url": PUBLIC_LINK_URL + "/l/deadbeefdeadbeefdeadbeefdeadbeef#k=abc",
        },
    )
    link_cmd.cmd_follow_publish(argparse.Namespace(org=ORG, label="Follow us"))

    assert captured["kind"] == "link_publish"
    assert captured["request"]["target_type"] == "org:follow"
    assert captured["request"]["org"] == ORG
    assert "target_uuid" not in captured["request"]  # resolved server-side
    assert captured["request"]["meta"] == {"label": "Follow us"}
    out = capsys.readouterr().out
    assert "org:follow link published: " + PUBLIC_LINK_URL + "/l/" in out
    assert "#k=abc" in out


def test_follow_publish_requires_org(monkeypatch):
    monkeypatch.setattr(
        link_cmd, "_post_approval",
        lambda *a, **k: pytest.fail("should fail before posting"),
    )
    with pytest.raises(SystemExit):
        link_cmd.cmd_follow_publish(argparse.Namespace(org=None, label=None))
