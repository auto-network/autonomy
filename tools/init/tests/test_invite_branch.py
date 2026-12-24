"""First-run's JOIN branch: AUTONOMY_INVITE as a peer of AUTONOMY_FIRST_ORG."""

from __future__ import annotations

import pytest

from tools.data_paths import REFUSE_REAL_DATA_FALLBACK_ENV, STORE_MANIFEST
from tools.init.first_run import CREATED, FAILED, PENDING, InitConflict, initialize
from tools.network.invitation import Invitation, encode_invitation
from tools.network import fleet_invite
from tools.network.idkit import KeyPair

ORG = "018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b"
ROOT_PUB = "ab" * 32
INVITE_REF = "cd" * 32
GRANT_TOKEN = "12" * 16
CLAIM_TOKEN = "ef" * 32
CHANNEL_PUB = "9a" * 32


def code() -> str:
    return encode_invitation(
        Invitation(
            org=ORG,
            invite_ref=INVITE_REF,
            channel_token=GRANT_TOKEN,
            channel_pub=CHANNEL_PUB,
            claim_token=CLAIM_TOKEN,
        )
    )


def fleet_code() -> str:
    root = KeyPair.from_private_hex("34" * 32)
    return fleet_invite.encode(fleet_invite.mint(
        root,
        rendezvous=f"https://relay.auto.network/l/{GRANT_TOKEN}",
        invite_id="78" * 32,
        expires_at=4_102_444_800_000,
    ))


@pytest.fixture
def volume(tmp_path, monkeypatch):
    """A fresh volume, rooted per the B1 contract with the guard armed so a
    store we forgot to root raises rather than touching real data/."""
    monkeypatch.setenv(REFUSE_REAL_DATA_FALLBACK_ENV, "1")
    for store in STORE_MANIFEST:
        if store.key == "graph":
            # Never pinned: a GRAPH_DB pin conflicts with the join flow's
            # explicit org='personal' writes; the ambient base below roots
            # graph.db at the same path without collapsing org routing.
            monkeypatch.delenv(store.env, raising=False)
            continue
        if store.env:
            monkeypatch.setenv(store.env, str(tmp_path / "data" / store.relative))
    from tools.data_paths import DATA_ROOT_ENV

    monkeypatch.setenv(DATA_ROOT_ENV, str(tmp_path / "data"))
    monkeypatch.delenv("AUTONOMY_FIRST_ORG", raising=False)
    monkeypatch.delenv("AUTONOMY_INVITE", raising=False)
    monkeypatch.delenv("AUTONOMY_FLEET_INVITE", raising=False)
    return tmp_path


def _step(report, name):
    return next((s for s in report.steps if s.name == name), None)


def test_invite_branch_founds_no_shared_org(volume):
    """Joining means membership arrives from the INVITING org's ledger —
    a node that also founded its own would have two identities."""
    report = initialize(volume, invite=code(), tls=False)
    orgs = {p.stem for p in (volume / "data" / "orgs").glob("*.db")}
    assert orgs == set(), f"join path created a shared org: {orgs}"
    # The personal store is not an organization; it lands beside orgs/
    # (auto-35kmy).
    assert (volume / "data" / "personal.db").exists()
    assert _step(report, "org:personal").action == CREATED
    join = _step(report, "join")
    assert join.action == PENDING


def test_fleet_identity_delivery_installs_existing_public_recipient(volume):
    from tools.init.first_run import _store_fleet_personal_armor
    from tools.network.idkit.root_factor_policy import mint_password_armor
    from tools.vault.personal_object import derive_delegate_audited_recipient
    from tools.vault.store import VaultStore
    from tools.vault.key_holder import _scoped_db
    from tools.graph.schemas.vault_policy_class import VAULT_POLICY_CLASS_SET_ID
    from tools.dashboard import identity_routes

    initialize(volume, invite=code(), tls=False)
    root = KeyPair.from_private_hex("34" * 32)
    _, public = derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))
    armor = mint_password_armor(root, "fleet-test-password", iterations=10000)
    _store_fleet_personal_armor(
        armor, expected_root_pub=root.public_hex,
        source_created_at="2026-08-20T01:02:03Z",
        source_updated_at="2026-08-24T04:05:06Z",
        delegate_audited_public_key=public,
    )
    with VaultStore(_scoped_db(VAULT_POLICY_CLASS_SET_ID, None)) as store:
        assert store.get_delegate_audited_recipient() == public
    assert identity_routes._personal_member().payload["armored_private_key"] == armor


def test_a_joining_computer_holds_the_persons_own_row(volume):
    """Under a stand-in name it became the newest once the first sign-in signed
    it, and the person was "Fleet member" on all their computers."""
    from starlette.applications import Starlette
    from starlette.routing import Route
    from starlette.testclient import TestClient

    from tools.dashboard import identity_routes
    from tools.init.first_run import _store_fleet_personal_armor
    from tools.network.idkit.root_factor_policy import mint_password_armor
    from tools.vault.personal_object import derive_delegate_audited_recipient

    initialize(volume, invite=code(), tls=False)
    root = KeyPair.from_private_hex("34" * 32)
    _, public = derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))
    armor = mint_password_armor(root, "fleet-test-password", iterations=10000)
    signed = {"persona_pub": "ab" * 32, "persona_binding_sig": "cd" * 64}
    row = {"armored_private_key": armor, "root_pub": root.public_hex, "display_name": "Alice",
           "created_at": "2026-08-20T01:02:03Z", "require_pair": False}
    _store_fleet_personal_armor(
        armor, expected_root_pub=root.public_hex, source_created_at="2026-08-20T01:02:03Z",
        source_updated_at="2026-08-24T04:05:06Z", delegate_audited_public_key=public, identity=row)
    held = identity_routes._personal_member()
    assert held.payload == row and held.updated_at == "2026-08-24T04:05:06Z"
    # What the first sign-in sends is there already, so nothing is written.
    held.payload.update(signed)
    original, identity_routes._personal_member = identity_routes._personal_member, lambda: held
    try:
        app = Starlette(routes=[Route("/p", identity_routes.post_personal_persona, methods=["POST"])])
        assert TestClient(app).post("/p", json=signed).json() == {"ok": True, "changed": False}
    finally:
        identity_routes._personal_member = original


def test_a_row_this_version_cannot_store_does_not_stop_the_join(volume, caplog):
    from tools.dashboard import identity_routes
    from tools.init.first_run import _store_fleet_personal_armor
    from tools.network.idkit.root_factor_policy import mint_password_armor
    from tools.vault.personal_object import derive_delegate_audited_recipient

    initialize(volume, invite=code(), tls=False)
    root = KeyPair.from_private_hex("34" * 32)
    _, public = derive_delegate_audited_recipient(bytes.fromhex(root.private_hex))
    armor = mint_password_armor(root, "fleet-test-password", iterations=10000)
    _store_fleet_personal_armor(
        armor, expected_root_pub=root.public_hex, source_created_at="2026-08-20T01:02:03Z",
        source_updated_at="2026-08-24T04:05:06Z", delegate_audited_public_key=public,
        identity={"armored_private_key": armor, "root_pub": root.public_hex, "display_name": ["from", "the future"],
                  "created_at": "2026-08-20T01:02:03Z"})
    held = identity_routes._personal_member().payload
    assert (held["display_name"], held["armored_private_key"]) == ("Fleet member", armor)
    assert "not one this version can store" in caplog.text


def test_create_branch_still_founds(volume):
    report = initialize(volume, first_org="acme", tls=False)
    orgs = {p.stem for p in (volume / "data" / "orgs").glob("*.db")}
    assert orgs == {"acme"}
    assert (volume / "data" / "personal.db").exists()
    assert _step(report, "join") is None


def test_found_and_join_together_is_a_hard_error(volume):
    """Silently preferring one would strand state under the other."""
    with pytest.raises(InitConflict):
        initialize(volume, first_org="acme", invite=code(), tls=False)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"first_org": "acme", "fleet_invite": "fleet"},
        {"invite": "org", "fleet_invite": "fleet"},
    ],
)
def test_fleet_invite_is_an_exclusive_bootstrap_mode(volume, kwargs):
    with pytest.raises(InitConflict, match="exactly one first-run bootstrap"):
        initialize(volume, tls=False, **kwargs)


def test_a_bad_code_is_reported_before_any_network_call_and_the_node_starts(volume):
    report = initialize(volume, invite="not-an-invitation", tls=False)
    assert _step(report, "join").action == "failed" and _step(report, "join:pending") is None
    assert (volume / "data" / "personal.db").exists()               # and the node starts


def test_the_report_never_carries_the_bearer(volume):
    """The report is printed to container logs and emitted as JSON."""
    report = initialize(volume, invite=code(), tls=False)
    rendered = repr(report) + str(_step(report, "join").detail)
    assert GRANT_TOKEN not in rendered
    assert CLAIM_TOKEN not in rendered
    assert ORG in rendered  # the org IS identified: redaction, not obscurity


def test_join_branch_writes_only_inside_the_volume(volume):
    """The B1 contract holds on the join path too."""
    initialize(volume, invite=code(), tls=False)
    assert (volume / "data" / "personal.db").exists()
    assert not (volume / "data" / "graph.db").exists()


def test_first_run_runs_the_join_ceremony_when_a_transport_is_given(volume, tmp_path):
    """End of the B4a path: AUTONOMY_INVITE on a fresh volume boots into
    the ceremony and reports its outcome, with no password source so it
    stages (ruling (c)) rather than minting."""
    from tools.init.first_run import initialize

    class FakeOrg:
        def request(self, payload):
            assert payload["op"] == "context"
            return {
                "status": "ok", "genesis_id": "9f" * 32, "heads": ["7e" * 32],
                "max_hlc": [1_800_000_000_000, 0], "granted_role": "member",
                "binding": "token",
            }

    report = initialize(volume, invite=code(), tls=False, join_transport=FakeOrg())
    staged = _step(report, "join:staged")
    assert staged is not None, [s.name for s in report.steps]
    assert GRANT_TOKEN not in repr(report)
    assert CLAIM_TOKEN not in repr(report)


class _FakeJoinStateStore:
    """Only what _run_fleet_join's bootstrap-once guards consult."""

    def __init__(self, saved=None, delivery=None):
        self._saved = saved
        self._delivery = delivery
        self.deleted = []

    def latest_any(self):
        return self._saved

    def load_delivery(self, request_id):
        return self._delivery

    def delete(self, request_id):
        self.deleted.append(request_id)


def test_fleet_invite_submits_one_public_machine_request(volume):
    class Recovery:
        verification_code = "A1B2 C3D4 E5F6 0718 192A 3B4C"

    class FakeFleetClient:
        def __init__(self):
            self.invites = []
            self.state_store = _FakeJoinStateStore()

        async def start_or_recover(self, invitation):
            self.invites.append(invitation)
            return Recovery()

        async def resume(self, recovery):
            assert recovery.verification_code == Recovery.verification_code
            return type("Result", (), {"status": "pending"})()

    client = FakeFleetClient()
    encoded = fleet_code()
    report = initialize(
        volume,
        fleet_invite="AUTONOMY_FLEET_INVITE=" + encoded,
        fleet_client=client,
        tls=False,
    )

    assert len(client.invites) == 1
    assert client.invites[0] == fleet_invite.decode(encoded)
    assert not list((volume / "data" / "orgs").glob("*.db"))
    assert (volume / "data" / "personal.db").exists()
    pending = _step(report, "fleet-enrollment:pending")
    assert pending.action == PENDING
    assert Recovery.verification_code in pending.detail
    rendered = repr(report)
    assert GRANT_TOKEN not in rendered
    assert "machine_id" not in rendered
    assert "machine_pub" not in rendered


# ── the start never depends on the install code (auto-x7zvh) ──────────────


class _Unanswered:
    def __init__(self, error, saved=None):
        self.error, self.state_store = error, _FakeJoinStateStore(saved)

    async def start_or_recover(self, invitation):
        if self.state_store.latest_any() is not None:
            return self.state_store.latest_any()
        raise self.error

    async def resume(self, recovery):
        raise self.error


@pytest.mark.parametrize("asked", [False, True])
@pytest.mark.parametrize("error", [OSError("no network"), RuntimeError("offline"), TimeoutError()])
def test_a_node_starts_when_nobody_answers_its_install_code(volume, error, asked):
    """Also with the request sent already and the network away at a restart."""
    saved = type("Saved", (), {"request_id": "ab" * 32, "verification_code": "A1B2"})() if asked else None
    report = initialize(volume, fleet_invite=fleet_code(), fleet_client=_Unanswered(error, saved), tls=False)
    assert _step(report, "fleet-enrollment").action == "failed"
    assert (volume / "data" / "personal.db").exists()


@pytest.mark.parametrize("bad", ["cut off", "a.b", "AUTONOMY_FLEET_INVITE="])
def test_a_node_starts_with_an_unreadable_install_code(volume, bad):
    report = initialize(volume, fleet_invite=bad, fleet_client=_Unanswered(OSError()), tls=False)
    assert _step(report, "fleet-invitation").action == "failed" and _step(report, "tls") is not None


def test_a_node_with_a_person_asks_nobody(volume, monkeypatch):
    from tools.network import install_code

    monkeypatch.setattr(install_code, "somebody_here", lambda store=None: True)
    client = _Unanswered(AssertionError("asked"))
    report = initialize(volume, fleet_invite=fleet_code(), fleet_client=client, tls=False)
    assert _step(report, "fleet-enrollment").action == "skipped"
