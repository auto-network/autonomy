"""Operator API acceptance for the fleet invitation rendezvous."""

from __future__ import annotations

import sqlite3
import time
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest
from starlette.applications import Starlette
from starlette.testclient import TestClient

from tools.dashboard import (
    approvals_routes,
    fleet_enrollment_approvals,
    fleet_enrollment_routes,
    fleet_enrollment_service,
    identity_routes,
    link_serving,
    unlock_routes,
)
from tools.dashboard.dao import approval_requests as ar
from tools.graph.db import GraphDB
from tools.network import (
    fleet_enroll,
    fleet_invite,
    fleet_machine_profile,
    fleet_roster,
    fleet_runtime,
    fleet_sync_scheduler,
    machine_boot,
)
from tools.network.fleet_enrollment_client import (
    EnrollmentRecovery,
    EnrollmentResult,
    FleetJoinStateStore,
)
from tools.network.idkit import KeyPair, Subject, issue_cert


NOW_MS = 1_800_000_000_000
TOKEN = "45" * 16
TARGET_UUID = str(uuid.UUID("12345678-1234-5678-9234-567812345678"))
REPO_ROOT = Path(__file__).resolve().parents[3]


@pytest.mark.parametrize("phase,successful,expected", [
    (None, False, "synchronizing"),
    (None, True, "complete"),
    ("sweeping", True, "synchronizing"),
    ("pulling", True, "synchronizing"),
    ("complete", True, "complete"),
])
def test_local_sync_completion_uses_durable_transport_state(
    tmp_path, monkeypatch, phase, successful, expected,
):
    root = KeyPair.from_private_hex("13" * 32)
    local = KeyPair.from_private_hex("14" * 32)
    remote = KeyPair.from_private_hex("15" * 32)
    entries = [
        fleet_roster.enroll(root, machine_id="16" * 32, machine_pub=local.public_hex),
        fleet_roster.enroll(root, machine_id="17" * 32, machine_pub=remote.public_hex),
    ]
    monkeypatch.setattr(machine_boot, "machine_id", lambda **kw: "16" * 32)
    monkeypatch.setattr(fleet_enrollment_routes.fleet_tunnel_server,
                        "_personal_root_pub", lambda: root.public_hex)
    monkeypatch.setattr(fleet_roster, "load_entries", lambda **kw: entries)
    path = tmp_path / "personal.db"
    monkeypatch.setattr(fleet_enrollment_routes, "_org_db_path", lambda org: path)
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE fleet_sync_peer_state (roster_epoch TEXT, "
                     "machine_public_key TEXT, last_success_ns INTEGER)")
        conn.execute("INSERT INTO fleet_sync_peer_state VALUES (?,?,?)", (
            fleet_sync_scheduler.roster_epoch(entries, root.public_hex),
            remote.public_hex, 1 if successful else None,
        ))
        if phase is not None:
            conn.execute("CREATE TABLE fleet_sync_bootstrap "
                         "(singleton INTEGER, phase TEXT, frontier TEXT)")
            conn.execute("INSERT INTO fleet_sync_bootstrap VALUES (1,?, '{}')", (phase,))
    assert fleet_enrollment_routes._local_sync_phase() == expected


@pytest.fixture
def operator_api(tmp_path, monkeypatch):
    monkeypatch.setenv("AUTONOMY_ORGS_DIR", str(tmp_path / "orgs"))
    monkeypatch.delenv("GRAPH_DB", raising=False)
    GraphDB.close_all_pooled()
    GraphDB.create_org_db("personal", type_="personal").close()
    GraphDB.create_org_db(
        "machine", type_="personal", path=tmp_path / "machine.db"
    ).close()
    monkeypatch.setattr(ar, "DB_PATH", tmp_path / "approvals.db")
    root = KeyPair.from_private_hex("34" * 32)
    invite = fleet_invite.mint(
        root,
        rendezvous=f"https://relay.auto.network/l/{TOKEN}",
        invite_id="56" * 32,
        expires_at=NOW_MS + 60_000,
    )
    store = fleet_enrollment_service.FleetEnrollmentStore(
        tmp_path / "machine.db"
    )
    from tools.dashboard.tests.fleet_central_fixtures import configure_central
    configure_central(monkeypatch, store, root, NOW_MS / 1000)
    grant = {
        "token": TOKEN,
        "target_type": "fleet:join",
        "target_uuid": TARGET_UUID,
    }
    monkeypatch.setattr(
        unlock_routes, "session_from_request", lambda _request: object()
    )
    monkeypatch.setattr(
        identity_routes,
        "_personal_member",
        lambda: SimpleNamespace(payload={"root_pub": root.public_hex}),
    )
    monkeypatch.setattr(
        link_serving,
        "check_grant",
        lambda token, org=None, now=None: grant if token == TOKEN else None,
    )
    monkeypatch.setattr(
        fleet_enrollment_service, "FleetEnrollmentStore", lambda: store
    )
    # No relay-sync service to neutralise any more: DashboardFleetRelaySyncService
    # and its module singleton were deleted with the relay pull path (e71332e1),
    # and fleet sync now runs on the direct tier. This fixture used to patch its
    # `configure` so activation would not start real sync during the test; with
    # the service gone there is nothing to patch, and the stale reference is what
    # made this whole file fail COLLECTION — eleven tests silently not running.
    monkeypatch.setattr(
        fleet_enrollment_routes.fleet_relay_sync,
        "publish_connector_runtime",
        lambda _payload, org=None: None,
    )
    monkeypatch.setattr(
        fleet_enrollment_routes,
        "_ensure_fleet_catalog",
        lambda _machine_pub: None,
    )
    client = TestClient(Starlette(routes=[
        *fleet_enrollment_routes.ROUTES,
        *approvals_routes.ROUTES,
        *__import__('tools.dashboard.attention_routes', fromlist=['routes']).routes,
    ]))
    yield client, root, invite, store
    client.close()
    GraphDB.close_all_pooled()


def _register(client: TestClient, invite: fleet_invite.FleetInvite):
    response = client.post(
        "/api/fleet/invitations/register",
        json={
            "org": "autonomy",
            "target_uuid": TARGET_UUID,
            "grant_token": TOKEN,
            "invite": invite.to_dict(),
        },
    )
    assert response.status_code == 200, response.text


def test_operator_can_decline_and_agent_bearer_cannot_act(
    operator_api, monkeypatch
):
    client, _root, invite, store = operator_api
    refused = client.post('/api/approvals', json={
        'kind': 'fleet_machine_admission', 'session': 'forged', 'request': {'request_id': 'aa' * 32},
    })
    assert refused.status_code == 400
    _register(client, invite)
    request = fleet_enroll.build_request(
        invite=invite, machine_id="9a" * 32
    )
    opened = fleet_enrollment_service.handle_request(
        {"target_type": "fleet:join", "target_uuid": TARGET_UUID},
        {"v": 1, "op": "fleet.request", "request": request.to_dict()},
        channel_state={},
        store=store,
        now_ms=NOW_MS,
    )
    pending = store.get_request(opened["request_id"])
    assert pending is not None
    declined = client.post(
        f"/api/attention/items/{pending.source_approval_id}/approval-decision",
        json={"outcome": "declined", "decision": {}},
    )
    assert declined.status_code == 200
    assert declined.json()["resolution"]["outcome"] == "declined"
    # Fleet does not copy the human verdict into its transport table.
    assert store.get_request(pending.request_id).status == "pending"
    resumed = fleet_enrollment_service.handle_request(
        {"target_type": "fleet:join", "target_uuid": TARGET_UUID},
        {
            "v": 1,
            "op": "fleet.resume",
            "request_id": pending.request_id,
            "resume_token": opened["resume_token"],
        },
        channel_state={},
        store=store,
        now_ms=NOW_MS + 1,
    )
    assert resumed["status"] == "declined"

    monkeypatch.setattr(
        unlock_routes, "session_from_request", lambda _request: None
    )
    denied = client.post(
        "/api/fleet/invitations/register",
        headers={"Authorization": "Bearer agent-session-token"},
        json={
            "org": "autonomy",
            "target_uuid": TARGET_UUID,
            "grant_token": TOKEN,
            "invite": invite.to_dict(),
        },
    )
    assert denied.status_code == 401
    assert "human Dashboard session" in denied.json()["error"]

    # There is exactly one human-decision path: the generic approval
    # rendezvous. The former Fleet-local decision routes do not exist.
    assert client.post(
        f"/api/fleet/enrollment/requests/{pending.request_id}/approve",
        json={},
    ).status_code == 404


def test_joining_screen_resumes_approved_delivery_without_node_restart(
    operator_api, monkeypatch
):
    client, root, invite, _store = operator_api
    request = fleet_enroll.build_request(
        invite=invite, machine_id="9b" * 32
    )
    recovery = EnrollmentRecovery(
        invite=invite,
        request=request,
        request_id=fleet_enroll.request_id(request),
        resume_token="ac" * 32,
        verification_code=fleet_enroll.verification_code(request),
    )
    machine_id = fleet_enroll.assigned_machine_id(request)
    machine_key = fleet_enroll.derive_machine_key(
        bytes.fromhex(root.private_hex), machine_id
    )
    roster = fleet_roster.enroll(
        root, machine_id=machine_id, machine_pub=machine_key.public_hex,
    )
    draft = fleet_enroll.approval_draft(
        request,
        invite=invite,
        channel_binding=recovery.channel_binding,
        roster_entry=roster,
    )
    approval = fleet_enroll.EnrollmentApproval(
        **{**draft.__dict__, "signature": root.sign_hex(draft.signing_input())}
    )
    delivery = fleet_enroll.EnrollmentDelivery(approval, roster)

    class State:
        saved = None

        def latest_any(self):
            return recovery

        def load_delivery(self, _request_id):
            return self.saved

        def save_delivery(self, request_id, value):
            assert request_id == recovery.request_id
            self.saved = value

    state = State()

    class Client:
        def __init__(self, *, state_store):
            assert state_store is state

        async def resume(self, value):
            assert value == recovery
            return EnrollmentResult(
                status="approved",
                recovery=recovery,
                delivery=delivery,
                personal_root_armor="encrypted-personal-armor",
                personal_root_created_at="2026-08-20T01:02:03Z",
                personal_root_updated_at="2026-08-24T04:05:06Z",
                delegate_audited_public_key="ab" * 32,
                personal_identity={"display_name": "Alice"},
            )

    from tools.init import first_run
    from tools.network import fleet_enrollment_client

    stored = {}
    monkeypatch.setattr(fleet_enrollment_routes, "FleetJoinStateStore", lambda: state)
    monkeypatch.setattr(fleet_enrollment_client, "FleetEnrollmentClient", Client)
    monkeypatch.setattr(
        first_run,
        "_store_fleet_personal_armor",
        lambda armor, *, expected_root_pub, source_created_at,
               source_updated_at, delegate_audited_public_key, identity: stored.update({
            "identity": identity,
            "armor": armor, "root_pub": expected_root_pub,
            "created_at": source_created_at, "updated_at": source_updated_at,
            "recipient": delegate_audited_public_key,
        }),
    )
    monkeypatch.setattr(
        unlock_routes, "bust_enforce_cache", lambda: stored.update({"busted": True})
    )

    response = client.post("/api/fleet/enrollment/local-resume")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "status": "approved"}
    assert state.saved == delivery
    assert stored == {
        "armor": "encrypted-personal-armor",
        "root_pub": invite.personal_root_pub,
        "created_at": "2026-08-20T01:02:03Z",
        "updated_at": "2026-08-24T04:05:06Z",
        "recipient": "ab" * 32,
        "identity": {"display_name": "Alice"},
        "busted": True,
    }


def test_invalid_remote_evidence_cannot_bootstrap_legacy_origin(
    operator_api, monkeypatch
):
    client, root, invite, store = operator_api
    store.register_invite(
        target_uuid=TARGET_UUID,
        grant_token=TOKEN,
        invite=invite,
        now_ms=NOW_MS,
    )
    opened = fleet_enrollment_service.handle_request(
        {"target_type": "fleet:join", "target_uuid": TARGET_UUID},
        {
            "v": 1,
            "op": "fleet.request",
            "request": fleet_enroll.build_request(
                invite=invite, machine_id="bb" * 32
            ).to_dict(),
        },
        channel_state={},
        store=store,
        now_ms=NOW_MS,
    )
    pending = store.get_request(opened["request_id"])
    assert pending is not None
    row = fleet_enrollment_approvals._runtime().approvals.get_request(pending.source_approval_id).payload
    bootstrap_id = row["staged"]["local_bootstrap_machine_id"]
    machine_id = fleet_enroll.assigned_machine_id(pending.request)
    machine_key = fleet_enroll.derive_machine_key(
        bytes.fromhex(root.private_hex), machine_id
    )
    remote_entry = fleet_roster.enroll(
        root, machine_id=machine_id, machine_pub=machine_key.public_hex,
    )
    draft = fleet_enroll.approval_draft(
        pending.request,
        invite=invite,
        channel_binding=pending.channel_binding,
        roster_entry=remote_entry,
    )
    invalid_approval = fleet_enroll.EnrollmentApproval(
        **{**draft.__dict__, "signature": "00" * 64}
    )
    local_key = fleet_enroll.derive_machine_key(
        bytes.fromhex(root.private_hex), bootstrap_id
    )
    local_entry = fleet_roster.enroll(
        root,
        machine_id=bootstrap_id,
        machine_pub=local_key.public_hex,
    )
    response = client.post(
        f"/api/attention/items/{pending.source_approval_id}/approval-decision",
        json={"outcome": "granted", "decision": {
            "machine_name": "SJC dashboard",
            "approval": invalid_approval.to_dict(),
            "roster_entry": remote_entry.to_dict(),
            "local_roster_entry": local_entry.to_dict(),
        }},
    )
    assert response.status_code == 422
    assert fleet_enrollment_approvals._runtime().approvals.status(pending.source_approval_id).resolution is None
    assert machine_boot.machine_id(org="machine") is None
    assert fleet_roster.load_entries(org=None) == []


def test_preapproval_table_is_forward_migrated(tmp_path):
    path = tmp_path / "machine.db"
    with sqlite3.connect(path) as conn:
        conn.execute(
            "CREATE TABLE fleet_enrollment_pending ("
            "request_id TEXT PRIMARY KEY, target_uuid TEXT NOT NULL, "
            "request_json TEXT NOT NULL, channel_binding TEXT NOT NULL, "
            "verification_code TEXT NOT NULL, status TEXT NOT NULL, "
            "created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL)"
        )
    fleet_enrollment_service.FleetEnrollmentStore(path)
    with sqlite3.connect(path) as conn:
        columns = {
            str(row[1])
            for row in conn.execute(
                "PRAGMA table_info(fleet_enrollment_pending)"
            )
        }
    assert {
        "approval_json", "roster_entry_json", "source_approval_id",
        "last_error_code",
    } <= columns




def _runtime_serves(client, monkeypatch, *, allowed, reason):
    """Read `serves` off /api/fleet/runtime with the election forced."""
    from tools.network import fleet_tunnel_server as fts

    entry = SimpleNamespace(machine_id="local-machine", machine_pub="bb" * 32)
    monkeypatch.setattr(
        fleet_enrollment_routes, "_runtime_context", lambda: ("aa" * 32, entry))
    monkeypatch.setattr(fleet_enrollment_routes, "_reachability_binding", lambda: None)
    monkeypatch.setattr(fts, "state", lambda: SimpleNamespace(
        allowed=allowed, reason=reason, managed=True,
        selected_machine_id="other-machine"))
    body = client.get("/api/fleet/runtime").json()
    return body["serves"]


def test_a_non_designated_machine_is_told_to_mint_its_serving_cert(
    operator_api, monkeypatch
):
    """THE ONE THAT MATTERS for SJC. `serves` is the browser's mint trigger, and
    the key material for that mint exists only in the operator's browser during
    unlock — so a machine told False here never acquires a personal serving
    certificate, and relaxing the supervisor's launch gate alone leaves it with
    nothing to launch. Observed on SJC: personal serving cert missing, no local
    serve artifact, while the machine is rostered and healthy.

    The election itself stays singular: `allowed` is False in this test."""
    assert _runtime_serves(
        operator_api[0], monkeypatch, allowed=False, reason="not-designated") is True


def test_a_mid_join_machine_is_still_not_told_to_serve(operator_api, monkeypatch):
    """NEGATIVE CONTROL. The old expression protected this by way of
    designation; the predicate must protect it directly, or a machine would mint
    a serving delegate before its roster has arrived."""
    assert _runtime_serves(
        operator_api[0], monkeypatch, allowed=False,
        reason="fleet-member-provisioning") is False


def test_deactivate_invitation_stops_new_requests_locally(operator_api):
    client, _root, invite, store = operator_api
    _register(client, invite)
    assert store.current_invitation(now_ms=NOW_MS) is not None

    response = client.post(
        "/api/fleet/invitations/deactivate",
        json={"target_uuid": TARGET_UUID},
    )
    assert response.status_code == 200, response.text
    assert response.json() == {"ok": True, "org": "personal", "token": None}, "no link of it stands"
    assert store.current_invitation(now_ms=NOW_MS) is None

    # Asked again it answers the same, so a revoke that failed can be tried
    # again; one that nobody knows is still named as a miss.
    ask = lambda target: client.post(  # noqa: E731
        "/api/fleet/invitations/deactivate", json={"target_uuid": target})
    assert ask(TARGET_UUID).json() == response.json()
    assert ask("99999999-9999-4999-8999-999999999999").status_code == 404


def _publish(token=TOKEN, target=TARGET_UUID):
    """The rows a published invitation leaves, in the real store."""
    from tools.graph import settings_ops
    from tools.graph.schemas import network_identity as ni

    settings_ops.add_setting(ni.NETWORK_LINK_GRANT_SET_ID, ni.NETWORK_LINK_GRANT_REVISION, token, {
        "token": token, "url": f"https://relay.auto.network/l/{token}", "target_uuid": target,
        "target_type": "fleet:join", "meta": {"ttl": 604800, "label": "Fleet machine invitation"},
        "subject": {"kind": "operator", "id": "op-1"}, "issued_at": "2026-12-29T10:00:00Z"}, org="personal")


def test_a_withdrawn_invitation_is_over_here_and_its_link_is_one_the_revoke_takes(operator_api, monkeypatch):
    """The page's whole way against the server's own code: what the first
    answer names is what the revoke accepts, and once that is done the card
    offers a new invitation, not the old one again."""
    from tools.dashboard import link_approvals, link_operations
    from tools.dashboard.plugins.fleet.entrypoints import projection

    client, _root, invite, store = operator_api
    _register(client, invite)
    _publish()
    view = lambda: projection.project(projection._load_inputs(now_ms=NOW_MS))["invitation"]  # noqa: E731
    monkeypatch.setattr(projection, "FleetEnrollmentStore", lambda: store)
    monkeypatch.setattr(link_operations.Journal, "entries", staticmethod(lambda: [("op-one", {
        "state": "done", "op": "publish", "initiator": "operator", "prepared_at": NOW_MS / 1000 - 5,
        "request": {"org": "personal", "target_uuid": TARGET_UUID, "target_type": "fleet:join", "meta": {"ttl": 604800}},
        "execution": {"ok": True, "url": invite.rendezvous, "token": TOKEN}})]))
    assert view()["status"] == "active"

    said = client.post("/api/fleet/invitations/deactivate", json={"target_uuid": TARGET_UUID}).json()
    assert said == {"ok": True, "org": "personal", "token": TOKEN}
    ask = {"v": 1, "op": "fleet.request", "request": fleet_enroll.build_request(
        invite=invite, machine_id="9a" * 32).to_dict()}
    with pytest.raises(fleet_enrollment_service.FleetInviteUnavailable) as refused:
        fleet_enrollment_service.handle_request(
            {"target_type": "fleet:join", "target_uuid": TARGET_UUID}, ask, channel_state={}, store=store, now_ms=NOW_MS)
    assert refused.value.reason == "invite_inactive"
    left = view()       # its link still stands: that is said, and can be tried again
    assert left["status"] == "inactive" and left["linkStands"] is True

    monkeypatch.setattr(link_operations, "_binding_or_refuse", lambda org: {
        "org_uuid": "u", "root_pub": "r", "registry_url": "https://auto.network"})
    monkeypatch.setattr(link_approvals, "_approval_identities", lambda org: {"acting_identity": {}, "actor_identity": {}})
    planned = link_operations.plan("revoke", {"org": said["org"], "token": said["token"]})
    assert planned["staged"]["path"] == f"/v1/links/{TOKEN}" and planned["review"]["target_type"] == "fleet:join"
    link_approvals._drop_cached_grant(TOKEN, "personal")
    over = view()
    assert over["status"] == "none" and over["withdrawn"] is True, "a new one is made; the old link is gone"
    assert client.post("/api/fleet/invitations/deactivate", json={"target_uuid": TARGET_UUID}).json()["token"] is None


def test_a_computer_that_waited_is_told_that_the_invitation_was_withdrawn(operator_api):
    client, _root, invite, store = operator_api
    _register(client, invite)
    grant, request = {"target_type": "fleet:join", "target_uuid": TARGET_UUID}, fleet_enroll.build_request(invite=invite, machine_id="9a" * 32)
    opened = fleet_enrollment_service.handle_request(
        grant, {"v": 1, "op": "fleet.request", "request": request.to_dict()}, channel_state={}, store=store, now_ms=NOW_MS)
    client.post("/api/fleet/invitations/deactivate", json={"target_uuid": TARGET_UUID})
    assert fleet_enrollment_service.handle_request(
        grant, {"v": 1, "op": "fleet.resume", "request_id": opened["request_id"], "resume_token": opened["resume_token"]},
        channel_state={}, store=store, now_ms=NOW_MS) == {"v": 1, "status": "unavailable", "reason": "invite_inactive"}


def test_deactivate_invitation_requires_exact_body(operator_api):
    client, _root, _invite, _store = operator_api
    response = client.post(
        "/api/fleet/invitations/deactivate",
        json={"target_uuid": TARGET_UUID, "extra": 1},
    )
    assert response.status_code == 400


def test_the_install_code_is_asked_from_the_page_and_a_no_is_not_asked_again(operator_api, monkeypatch):
    from tools.network import fleet_enrollment_client, install_code

    client = operator_api[0]
    asked = []

    async def ask(code, enrollment_client):
        asked.append(code)
        return {"status": "unreachable", "where": ""}

    monkeypatch.setattr(fleet_enrollment_routes, "FleetJoinStateStore", lambda: SimpleNamespace(latest_any=lambda: None))
    monkeypatch.setattr(fleet_enrollment_client, "FleetEnrollmentClient", lambda **kw: object())
    monkeypatch.setattr(fleet_enrollment_routes, "_DECLINED", set())
    monkeypatch.setattr(install_code, "ask", ask)
    monkeypatch.setattr(install_code, "waiting", lambda store=None: "a code")
    post = lambda path: client.post("/api/fleet/enrollment/" + path)  # noqa: E731
    assert post("local-resume").json() == {"ok": True, "status": "unreachable", "where": ""}
    fleet_enrollment_routes._DECLINED.add("a code")
    assert post("local-resume").json() == {"ok": True, "status": "declined"} and asked == ["a code"]
    monkeypatch.setattr(install_code, "waiting", lambda store=None: None)
    assert post("local-resume").json() == {"ok": True, "status": "none"}
    monkeypatch.setattr(install_code, "pass_over", lambda: False)
    assert post("set-aside").status_code == 409
    monkeypatch.setattr(install_code, "pass_over", lambda: True)
    assert post("set-aside").json() == {"ok": True}


def test_the_install_codes_state_and_choice_stand_behind_the_first_set_ups_gate(monkeypatch):
    """What it says and what it can do are only for whoever may set this
    computer up: the gate of the first identity, before every route."""
    from starlette.applications import Starlette
    from starlette.testclient import TestClient

    from tools.dashboard import first_setup
    from tools.network import install_code

    monkeypatch.setattr(first_setup, "applies", lambda: True)
    monkeypatch.setattr(first_setup, "door", lambda scope: None)
    monkeypatch.setattr(install_code, "pass_over", lambda: pytest.fail("reached"))
    monkeypatch.setattr(install_code, "waiting", lambda store=None: pytest.fail("reached"))
    client = TestClient(first_setup.FirstSetupMiddleware(Starlette(routes=fleet_enrollment_routes.ROUTES)))
    for path in ("set-aside", "local-resume"):
        answer = client.post("/api/fleet/enrollment/" + path)
        assert answer.status_code == 401 and set(answer.json()) == {"error", "unlock"}


# ── a second install code on a computer whose first one led nowhere ──


@pytest.fixture
def joining(operator_api, tmp_path, monkeypatch):
    """A computer that is joining, with its real store of requests. Each
    ``store()`` opens the file anew, as after a restart."""
    from tools.network import fleet_enrollment_client, fleet_tunnel_server

    client, root, _invite, _origin = operator_api
    path = tmp_path / "joining-machine.db"
    open_store = lambda: FleetJoinStateStore(path)  # noqa: E731
    monkeypatch.setattr(fleet_enrollment_routes, "FleetJoinStateStore", open_store)
    monkeypatch.setattr(fleet_enrollment_client, "FleetJoinStateStore", open_store)
    monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: root.public_hex)
    monkeypatch.setattr(fleet_enrollment_routes, "_activate_runtime", lambda _runtime: None)

    def ask(n, at):
        """The request a code leaves here: its *n*th invitation, at time *at*."""
        invite = fleet_invite.mint(root, rendezvous=f"https://relay.auto.network/l/{TOKEN}",
                                   invite_id=f"{n:02x}" * 32, expires_at=NOW_MS + 60_000)
        request = fleet_enroll.build_request(invite=invite, machine_id=f"{0x90 + n:02x}" * 32)
        recovery = EnrollmentRecovery(
            invite=invite, request=request, request_id=fleet_enroll.request_id(request),
            resume_token="ac" * 32, verification_code=fleet_enroll.verification_code(request))
        open_store().save(recovery, now_ms=at)
        return recovery

    def deliver(recovery, at):
        """The other computer's yes, signed and stored as it arrives."""
        machine_id = fleet_enroll.assigned_machine_id(recovery.request)
        key = fleet_enroll.derive_machine_key(bytes.fromhex(root.private_hex), machine_id)
        entry = fleet_roster.enroll(root, machine_id=machine_id, machine_pub=key.public_hex)
        other = fleet_enroll.derive_machine_key(bytes.fromhex(root.private_hex), "8f" * 32)
        draft = fleet_enroll.approval_draft(
            recovery.request, invite=recovery.invite, channel_binding=recovery.channel_binding, roster_entry=entry)
        approval = fleet_enroll.EnrollmentApproval(**{**draft.__dict__, "signature": root.sign_hex(draft.signing_input())})
        delivery = fleet_enroll.EnrollmentDelivery(
            approval, entry, fleet_roster.enroll(root, machine_id="8f" * 32, machine_pub=other.public_hex))
        open_store().save_delivery(recovery.request_id, delivery, now_ms=at)
        return {"request_id": recovery.request_id, "machine_id": machine_id, "runtime": {},
                "proof": key.sign_hex(machine_boot.completion_input(
                    request_id=recovery.request_id, roster_entry_id=entry.entry_id))}

    yield SimpleNamespace(client=client, root=root, store=open_store, ask=ask, deliver=deliver)


def test_joining_with_a_second_code_ends_the_request_of_the_first(joining):
    from tools.dashboard import server

    first = joining.ask(1, NOW_MS)
    second = joining.ask(2, NOW_MS + 1)
    assert server._fleet_enrollment_first_render()["request_id_prefix"] == second.request_id[:12]
    done = joining.client.post("/api/fleet/enrollment/local-completion", json=joining.deliver(second, NOW_MS + 2))
    assert done.status_code == 200, done.text
    assert machine_boot.machine_id(org="machine") == fleet_enroll.assigned_machine_id(second.request)
    assert joining.store().load(first.request_id) is None and joining.store().latest_any() is None
    assert server._fleet_enrollment_first_render() is None, "the dashboard opens, now and after a restart"


def test_a_computer_that_has_joined_comes_free_of_an_old_request(joining):
    from tools.dashboard import server

    second = joining.ask(2, NOW_MS)
    assert joining.client.post(
        "/api/fleet/enrollment/local-completion", json=joining.deliver(second, NOW_MS + 1)).status_code == 200
    old = joining.ask(1, NOW_MS)                # as it was left there before
    assert joining.store().latest_any() == old
    assert server._fleet_enrollment_first_render() is None
    assert joining.store().latest_any() is None


def test_a_new_code_is_asked_for_until_it_is_answered(joining, monkeypatch):
    """Started while the network doesn't answer: the page goes on with the new
    code by itself, not with the request of the old one."""
    import httpx

    from tools.dashboard import server
    from tools.network import fleet_enrollment_client, fleet_tunnel_server

    old = joining.ask(1, NOW_MS)
    new = joining.ask(2, NOW_MS + 1)
    joining.store().delete(new.request_id)
    monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: None)
    monkeypatch.setenv("AUTONOMY_FLEET_INVITE", fleet_invite.encode(new.invite))
    away, asked = [True], []

    async def start_or_recover(self, invite):
        asked.append(invite.invite_id)
        if away:
            raise httpx.ConnectError("no route")
        self.state_store.save(new, now_ms=NOW_MS + 2)
        return new

    async def resume(self, recovery):
        asked.append(recovery.request_id)
        return EnrollmentResult(status="pending", recovery=recovery)

    monkeypatch.setattr(fleet_enrollment_client.FleetEnrollmentClient, "start_or_recover", start_or_recover)
    monkeypatch.setattr(fleet_enrollment_client.FleetEnrollmentClient, "resume", resume)
    ask = lambda: joining.client.post("/api/fleet/enrollment/local-resume").json()  # noqa: E731
    assert server._fleet_enrollment_first_render() == {"status": "asking"}
    assert ask()["status"] == ask()["status"] == "unreachable"
    assert joining.store().latest_any() == old, "nothing is lost while nobody answers"
    away.clear()
    said = ask()
    assert said["status"] == "pending" and said["code"] == new.verification_code
    assert server._fleet_enrollment_first_render()["request_id_prefix"] == new.request_id[:12]
    assert ask()["status"] == "pending"
    assert asked == [new.invite.invite_id] * 3 + [new.request_id], "the old request is never asked about"

    monkeypatch.setenv("AUTONOMY_FLEET_INVITE", fleet_invite.encode(new.invite)[:-3])
    assert server._fleet_enrollment_first_render()["status"] == "pending", "a code cut short leaves the request"


def test_an_earlier_code_used_again_goes_on_with_its_own_request(joining, monkeypatch):
    from tools.dashboard import server
    from tools.network import fleet_enrollment_client, fleet_tunnel_server

    first, second = joining.ask(1, 1), joining.ask(2, 2)
    monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: None)
    monkeypatch.setenv("AUTONOMY_FLEET_INVITE", fleet_invite.encode(first.invite))
    client, resumed = fleet_enrollment_client.FleetEnrollmentClient, []

    async def resume(self, recovery):
        resumed.append(recovery.request_id)
        return EnrollmentResult(status="pending", recovery=recovery)

    monkeypatch.setattr(client, "resume", resume)
    monkeypatch.setattr(client, "_verify_live_invite", staticmethod(lambda _invite: None))
    ask = lambda: joining.client.post("/api/fleet/enrollment/local-resume").json()  # noqa: E731
    assert joining.store().latest_any() == second
    assert ask()["code"] == first.verification_code and not resumed
    assert server._fleet_enrollment_first_render()["request_id_prefix"] == first.request_id[:12]
    assert ask()["status"] == "pending" and resumed == [first.request_id]
    assert joining.store().load(second.request_id) == second


def test_a_request_stays_wherever_joining_is_not_certain(joining, monkeypatch):
    from tools.dashboard import server
    from tools.network import fleet_tunnel_server

    old = joining.ask(1, NOW_MS)
    pending = lambda: (server._fleet_enrollment_first_render() or {}).get("status")  # noqa: E731
    assert pending() == "pending", "no machine id here"
    machine_boot._write_row({"machine_id": "77" * 32}, org="machine")
    assert pending() == "pending", "its id is not on the roster"
    key = fleet_enroll.derive_machine_key(bytes.fromhex(joining.root.private_hex), "77" * 32)
    fleet_roster.store_entry(fleet_roster.enroll(joining.root, machine_id="77" * 32, machine_pub=key.public_hex), org=None)
    with monkeypatch.context() as unreadable:
        unreadable.setattr(fleet_roster, "current_roster", lambda *a, **k: 1 / 0)
        assert pending() == "pending", "a roster that can't be read is no sign"
    with monkeypatch.context() as nobody:
        nobody.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: None)
        assert pending() == "pending", "nobody's keys are here"
    assert joining.store().latest_any() == old
    assert pending() is None and joining.store().latest_any() is None


def test_a_removed_computer_keeps_its_request(joining):
    from tools.dashboard import server

    old = joining.ask(1, NOW_MS)
    machine_boot._write_row({"machine_id": "77" * 32}, org="machine")
    key = fleet_enroll.derive_machine_key(bytes.fromhex(joining.root.private_hex), "77" * 32)
    for entry in (fleet_roster.enroll, fleet_roster.kick):
        fleet_roster.store_entry(entry(joining.root, machine_id="77" * 32, machine_pub=key.public_hex), org=None)
    assert server._fleet_enrollment_first_render()["status"] == "pending"
    assert joining.store().latest_any() == old


def test_an_approved_join_that_is_not_finished_is_never_removed(joining):
    from tools.dashboard import server

    approved = joining.ask(1, NOW_MS)
    joining.deliver(approved, NOW_MS + 1)
    newer = joining.ask(2, NOW_MS + 2)
    assert joining.store().clear(undelivered_only=True) == 1
    assert joining.store().load(newer.request_id) is None
    assert server._fleet_enrollment_first_render()["status"] == "approved"
    assert joining.store().load_delivery(approved.request_id) is not None
