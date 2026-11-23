"""The host claims a key-bound invite to the ``host`` role (auto-yhsbs.2).

The organization is a real founded ledger and the far end of the join channel
is the real ``claim_service``; only the transport is in-process, as in
``tools/init/tests/test_join_persistence.py``.
"""

from __future__ import annotations

import hashlib
import os
import time
from contextlib import contextmanager
from pathlib import Path
from uuid import uuid4

import pytest

from tools.dashboard import claim_service
from tools.data_paths import REFUSE_REAL_DATA_FALLBACK_ENV
from tools.fleet.hostsvc import identity
from tools.fleet.hostsvc import join as host_join
from tools.init import join as node_join
from tools.network.idkit import KeyPair, generate_token
from tools.network.invitation import (
    Invitation, InvitationError, decode_invitation, encode_invitation)
from tools.network.ledger import HLC, LedgerStore, make_event, org_ledger_db_path
from tools.network.ledger.found import found_org_ledger

HOST_SCOPES = ["host:serve", "settings:sign:autonomy.org.host-usage"]


@contextmanager
def _org_root(root: Path, slug: str):
    from tools.graph.db import GraphDB

    GraphDB.close_all_pooled()
    saved = {k: os.environ.get(k) for k in ("AUTONOMY_ORGS_DIR", "GRAPH_ORG",
                                            REFUSE_REAL_DATA_FALLBACK_ENV)}
    os.environ.update({"AUTONOMY_ORGS_DIR": str(root), "GRAPH_ORG": slug,
                       REFUSE_REAL_DATA_FALLBACK_ENV: "1"})
    try:
        yield
    finally:
        GraphDB.close_all_pooled()
        for key, value in saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class Org:
    """A founded organization whose root has defined the ``host`` role."""

    def __init__(self, root: Path, slug: str = "hosted"):
        from tools.graph.db import GraphDB

        self.root, self.slug, self.org_id = root, slug, str(uuid4())
        self.root_key = KeyPair.generate()
        now = int(time.time() * 1000)
        self._ts = now - 100_000
        with _org_root(root, slug):
            GraphDB.create_org_db(slug, org_id=self.org_id, root=root).close()
            with LedgerStore(org_ledger_db_path(slug)) as store:
                self.genesis_id = found_org_ledger(
                    store, org_id=self.org_id, org_root=self.root_key,
                    personal_root_seed=os.urandom(32), now=now - 120_000).genesis_id
                self._emit(store, {"type": "role.define", "name": "host",
                                   "scope_set": HOST_SCOPES, "claim_requires": "self",
                                   "version": 1})
                self._emit(store, {"type": "role.define", "name": "member",
                                   "scope_set": ["graph:read"], "claim_requires": "self",
                                   "version": 1})

    def _emit(self, store, payload: dict) -> str:
        self._ts += 1_000
        return store.append(make_event(self.root_key, payload, sorted(store.heads()),
                                       HLC(self._ts)))

    def invite(self, *, invite_pub: str | None = None, role: str = "host") -> Invitation:
        """A key-bound invite for *invite_pub*, or a bearer invite without one."""
        body = {"type": "invite", "granted_role": role,
                "expiry": int(time.time() * 1000) + 3_600_000,
                "sponsor": self.root_key.public_hex}
        token = None
        if invite_pub is None:
            token = generate_token()
            body["token_hash"] = hashlib.sha256(token.encode()).hexdigest()
        else:
            body["invite_pub"] = invite_pub
        with _org_root(self.root, self.slug), LedgerStore(org_ledger_db_path(self.slug)) as s:
            ref = self._emit(s, body)
        return Invitation(org=self.org_id, invite_ref=ref, channel_token="12" * 16,
                          channel_pub=KeyPair.generate().public_hex, claim_token=token)

    def fold(self):
        with _org_root(self.root, self.slug), LedgerStore(org_ledger_db_path(self.slug)) as s:
            return s.fold(now=int(time.time() * 1000)), [e.type for e in s.events()]


class Channel:
    """The join channel's two requests, answered by the real claim service."""

    def __init__(self, org: Org, invitation: Invitation):
        self.org, self.invitation, self.ops = org, invitation, []
        self.binding = {"org_uuid": org.org_id, "root_pub": org.root_key.public_hex,
                        "registry_url": "https://registry.example"}

    def request(self, payload: dict) -> dict:
        self.ops.append(payload["op"])
        with _org_root(self.org.root, self.org.slug):
            if payload["op"] == "context":
                reply = claim_service.context(self.org.slug, self.invitation.invite_ref)
                if reply.get("status") == "ok":
                    reply = {**reply, "org": self.org.org_id}
            elif payload["op"] == "submit":
                reply = claim_service.submit(self.org.slug, payload["event"])
            elif payload["op"] == "status":
                reply = claim_service.status(self.org.slug, self.invitation.invite_ref,
                                             payload["persona_pub"])
            elif payload["op"] == "bootstrap":
                reply = claim_service.bootstrap(
                    self.org.slug, self.invitation.invite_ref, payload["persona_pub"],
                    after=payload["after"], proof=payload.get("proof"))
                if reply.get("status") == "ok" and reply.get("binding") is None:
                    # A test organization has no registry binding row; the
                    # channel serves the one a registered organization would.
                    reply = {**reply, "binding": dict(self.binding)}
            else:
                raise AssertionError(payload)
        return {"v": 1, **reply}


class Host:
    """A host with bead .1's identity, in a temporary directory."""

    def __init__(self, directory):
        self.directory = str(directory)
        self.identity = identity.ensure(self.directory)

    def persona(self, genesis_id: str) -> KeyPair:
        return self.identity.persona(genesis_id)

    def serving_pub(self, genesis_id: str) -> str:
        return self.identity.serving(genesis_id).public_hex

    def join(self, invitation, channel):
        return host_join.join(invitation, channel, persona_for=self.persona,
                              serving_pub_for=self.serving_pub,
                              machine_id=self.identity.machine_id)


@pytest.fixture
def host(tmp_path):
    return Host(tmp_path / "identity")


@pytest.fixture
def org(tmp_path, monkeypatch):
    # Admission publishes a membership checkpoint signed by this node's hot
    # delegate; a test organization has none, and the claim's own admission
    # is what is under test.
    from tools.dashboard import membership_checkpoint

    monkeypatch.setattr(membership_checkpoint, "publish_after_membership_change",
                        lambda org, **_: None)
    return Org(tmp_path)


def test_a_key_bound_host_invite_admits_the_host_with_no_second_approval(org, host):
    persona = host.persona(org.genesis_id)
    invitation = org.invite(invite_pub=persona.public_hex)
    outcome = host.join(invitation, Channel(org, invitation))

    assert outcome.state == node_join.ADMITTED
    assert outcome.persona_pub == persona.public_hex and outcome.genesis_id == org.genesis_id
    fold, types = org.fold()
    member = fold.members[persona.public_hex]
    assert set(member.roles) == {"host"}
    assert "member.admission" not in types
    assert types.count("member.claim") == 2          # the founder's and the host's


def test_the_claim_carries_the_call_target_and_no_kem_credential(org, host):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    host.join(invitation, Channel(org, invitation))
    with _org_root(org.root, org.slug), LedgerStore(org_ledger_db_path(org.slug)) as s:
        claims = [e for e in s.events() if e.type == "member.claim"
                  and e.payload["persona_pub"] == host.persona(org.genesis_id).public_hex]
    assert len(claims) == 1
    claim = claims[0]
    assert claim.payload["profile"] == {
        "kind": "host", "machine_id": host.identity.machine_id,
        "serving_pub": host.serving_pub(org.genesis_id)}
    assert "kem_credential" not in claim.payload and "token" not in claim.payload


def test_a_bearer_invitation_is_refused_before_anything_is_sent(org, host):
    invitation = org.invite()                         # bearer
    channel = Channel(org, invitation)
    with pytest.raises(host_join.HostJoinRefused) as refused:
        host.join(invitation, channel)
    assert refused.value.code == host_join.NOT_KEY_BOUND and channel.ops == []


def test_a_keyless_code_for_a_bearer_invite_is_refused_without_a_claim(org, host):
    bearer = org.invite()
    keyless = Invitation(org=bearer.org, invite_ref=bearer.invite_ref,
                         channel_token=bearer.channel_token,
                         channel_pub=bearer.channel_pub, claim_token=None)
    channel = Channel(org, keyless)
    with pytest.raises(host_join.HostJoinRefused) as refused:
        host.join(keyless, channel)
    assert refused.value.code == host_join.NOT_KEY_BOUND and channel.ops == ["context"]


def test_an_invite_to_any_other_role_is_refused_without_a_claim(org, host):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex, role="member")
    channel = Channel(org, invitation)
    with pytest.raises(host_join.HostJoinRefused) as refused:
        host.join(invitation, channel)
    assert refused.value.code == host_join.NOT_HOST_ROLE and channel.ops == ["context"]
    fold, _types = org.fold()
    assert host.persona(org.genesis_id).public_hex not in fold.members


def test_an_invite_naming_another_key_does_not_admit_this_host(org, host, tmp_path):
    other = Host(tmp_path / "other")
    invitation = org.invite(invite_pub=other.persona(org.genesis_id).public_hex)
    with pytest.raises(host_join.HostJoinRefused) as refused:
        host.join(invitation, Channel(org, invitation))
    assert refused.value.code == host_join.WRONG_KEY
    fold, _types = org.fold()
    assert host.persona(org.genesis_id).public_hex not in fold.members


def _joined(org, host, tmp_path, channel=None):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    channel = channel or Channel(org, invitation)
    channel.invitation = invitation
    outcome = host.join(invitation, channel)
    verified, reply = host_join.bootstrap(invitation, channel,
                                          persona=host.persona(org.genesis_id),
                                          genesis_id=org.genesis_id)
    return invitation, outcome, verified, reply


def test_the_host_keeps_the_verified_ledger_and_the_organizations_record(org, host, tmp_path):
    invitation, outcome, verified, reply = _joined(org, host, tmp_path)
    directory = str(tmp_path / "orgs")
    row = host_join.record(outcome, verified, reply, machine_id=host.identity.machine_id,
                           serving_pub=host.serving_pub(org.genesis_id), directory=directory)
    assert row == host_join.joined(directory)[0] and len(host_join.joined(directory)) == 1
    assert {k: row[k] for k in ("org", "stable_id", "genesis_id", "root_pub", "registry_url",
                                "persona_pub", "serving_pub", "machine_id", "role")} == {
        "org": org.org_id, "stable_id": org.org_id, "genesis_id": org.genesis_id,
        "root_pub": org.root_key.public_hex, "registry_url": "https://registry.example",
        "persona_pub": outcome.persona_pub, "serving_pub": host.serving_pub(org.genesis_id),
        "machine_id": host.identity.machine_id, "role": "host"}
    assert "reachability" not in row
    assert os.stat(directory).st_mode & 0o777 == 0o700
    # The stored ledger folds, by itself, to this host holding only the host role.
    with LedgerStore(host_join.ledger_path(org.genesis_id, directory)) as stored:
        fold = stored.fold(now=int(time.time() * 1000))
        assert stored.ledger.genesis_id == org.genesis_id
    assert set(fold.members[outcome.persona_pub].roles) == {"host"}
    _theirs, types = org.fold()
    with LedgerStore(host_join.ledger_path(org.genesis_id, directory)) as stored:
        assert sorted(e.type for e in stored.events()) == sorted(types)
    assert host_join.joined(str(tmp_path / "none")) == []


def test_bootstrap_is_refused_to_a_key_the_ledger_does_not_admit(org, host, tmp_path):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    with pytest.raises(host_join.HostJoinRefused) as refused:    # never claimed
        host_join.bootstrap(invitation, Channel(org, invitation),
                            persona=host.persona(org.genesis_id), genesis_id=org.genesis_id)
    assert refused.value.code == host_join.BOOTSTRAP_REFUSED


@pytest.mark.parametrize("field, value, says", [
    ("org_uuid", "018f6b2a-7c4d-7e11-8a3b-000000000000", "different organization"),
    ("root_pub", "ab" * 32, "the registry binding's root key is not the ledger's current root key"),
    ("registry_url", "ftp://registry.example", "no registry url"),
])
def test_bootstrap_material_that_does_not_match_the_invitation_is_rejected(
        org, host, tmp_path, field, value, says):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    channel = Channel(org, invitation)
    channel.binding[field] = value
    host.join(invitation, channel)
    with pytest.raises(host_join.HostJoinRefused) as refused:
        host_join.bootstrap(invitation, channel, persona=host.persona(org.genesis_id),
                            genesis_id=org.genesis_id)
    assert refused.value.code == host_join.BOOTSTRAP_REJECTED and says in refused.value.detail


class WithoutTheHostsClaim(Channel):
    """An organization that admits the host and then serves a ledger from
    which the host's claim is missing."""

    def request(self, payload: dict) -> dict:
        reply = super().request(payload)
        if payload["op"] == "bootstrap" and reply.get("status") == "ok":
            from tools.network.ledger.events import Event

            reply["events"] = [
                wire for wire in reply["events"]
                if not ((e := Event.from_json(wire.encode())).type == "member.claim"
                        and e.payload["persona_pub"] == payload["persona_pub"])]
        return reply


def test_a_ledger_that_does_not_admit_the_host_is_refused_and_nothing_is_stored(
        org, host, tmp_path):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    orgs = str(tmp_path / "orgs")
    rc, out = host_join.run(encode_invitation(invitation),
                            transport_for=lambda inv: WithoutTheHostsClaim(org, inv),
                            identity_dir=host.directory, orgs_dir=orgs)
    assert rc == 1 and out["refusal"] == host_join.BOOTSTRAP_REJECTED
    assert out["detail"] == "the ledger does not admit this persona"
    assert host_join.joined(orgs) == [] and not os.path.exists(orgs)


def test_two_organizations_claiming_one_registry_uuid_are_stored_apart(org, host, tmp_path):
    _inv, outcome, verified, reply = _joined(org, host, tmp_path)
    directory = str(tmp_path / "orgs")
    keys = dict(machine_id=host.identity.machine_id, directory=directory)
    host_join.record(outcome, verified, reply,
                     serving_pub=host.serving_pub(org.genesis_id), **keys)
    host_join.record(outcome, verified, reply,                     # a repeat is harmless
                     serving_pub=host.serving_pub(org.genesis_id), **keys)
    other = Org(tmp_path / "other", slug="other")
    other.org_id = org.org_id                                     # names the same uuid
    _inv2, outcome2, verified2, reply2 = _joined(other, host, tmp_path)
    host_join.record(outcome2, verified2, reply2,
                     serving_pub=host.serving_pub(other.genesis_id), **keys)
    rows = host_join.joined(directory)
    assert sorted(r["genesis_id"] for r in rows) == sorted([org.genesis_id, other.genesis_id])
    for genesis_id in (org.genesis_id, other.genesis_id):
        with LedgerStore(host_join.ledger_path(genesis_id, directory)) as stored:
            assert stored.ledger.genesis_id == genesis_id


def test_a_key_bound_invitation_code_round_trips_and_has_no_bearer(org):
    invitation = org.invite(invite_pub=KeyPair.generate().public_hex)
    decoded = decode_invitation(encode_invitation(invitation))
    assert decoded == invitation and decoded.key_bound and decoded.claim_token is None
    with pytest.raises(InvitationError):
        decoded.token_hash
    bearer = org.invite()
    assert decode_invitation(encode_invitation(bearer)) == bearer and not bearer.key_bound


def test_the_join_command_claims_records_and_prints_the_identity(org, host, tmp_path, capsys):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    orgs = str(tmp_path / "orgs")
    rc, out = host_join.run(encode_invitation(invitation),
                            transport_for=lambda inv: Channel(org, inv),
                            identity_dir=host.directory, orgs_dir=orgs)
    assert rc == 0 and out == {
        "ok": True, "org": org.org_id, "genesis_id": org.genesis_id, "role": "host",
        "registry_url": "https://registry.example",
        "persona_pub": host.persona(org.genesis_id).public_hex,
        "serving_pub": host.serving_pub(org.genesis_id),
        "machine_id": host.identity.machine_id, "submit_checkpoint": None}
    assert [r["org"] for r in host_join.joined(orgs)] == [org.org_id]
    fold, _types = org.fold()
    assert set(fold.members[out["persona_pub"]].roles) == {"host"}


def test_the_code_an_org_invite_returns_admits_the_host_with_no_second_approval(
        org, host, tmp_path):
    """auto-yhsbs.11 with A4.10: the agent asks org_invite {org_slug, label,
    invitee_pub} for the persona ``hostsvc identity`` printed; once the
    operator's one approval has minted the invitation and published its join
    link, the session's wait answers with OrgInviteDesk.requester_result, and
    the agent hands execution.invitation to ``hostsvc join`` over SSH."""
    from types import SimpleNamespace

    from tools.dashboard import org_invite_central as central
    from tools.graph import settings_ops
    from tools.graph.schemas.network_identity import (
        NETWORK_BINDING_REVISION, NETWORK_BINDING_SET_ID,
        NETWORK_LINK_GRANT_REVISION, NETWORK_LINK_GRANT_SET_ID)

    persona_pub = host.identity.for_org(org.genesis_id).persona_pub
    # The organization is registered on auto.network: org_invite refuses one
    # that is not, and its code names the organization by the binding's
    # org_uuid -- distinct from the genesis uuid, as on a real node (A4.10).
    # claim_service.bootstrap serves this row, so the join checks the code
    # against it.
    registry_uuid = str(uuid4())
    with _org_root(org.root, org.slug):
        settings_ops.add_setting(NETWORK_BINDING_SET_ID, NETWORK_BINDING_REVISION, "auto.network", {
            "org_uuid": registry_uuid, "root_pub": org.root_key.public_hex,
            "registry_url": "https://registry.example", "recovery_policy": {"mode": "none"},
            "binding_expires_at": time.strftime("%Y-%m-%dT%H:%M:%SZ",
                                                time.gmtime(time.time() + 86_400)),
        }, org=org.slug)
        plan = central.build_request_planner()(
            SimpleNamespace(requester_ref={"label": "installer"},
                            requester_principal_kind="org_session", requester_org=org.slug),
            {"org_slug": org.slug, "label": "SJC-3", "invitee_pub": persona_pub})
    asked_at = org._ts / 1000                       # the request precedes the mint
    minted = org.invite(invite_pub=persona_pub)     # the dialog's key-bound invite
    with _org_root(org.root, org.slug):             # ... and its published join link
        settings_ops.add_setting(
            NETWORK_LINK_GRANT_SET_ID, NETWORK_LINK_GRANT_REVISION, minted.channel_token, {
                "token": minted.channel_token,
                "url": f"https://registry.example/l/{minted.channel_token}",
                "target_uuid": org.org_id, "target_type": "org:join",
                "invite_ref": minted.invite_ref, "channel_pub": minted.channel_pub,
                "meta": {"label": "SJC-3"}, "subject": {"kind": "operator", "id": "op-1"},
                "issued_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            }, org=org.slug)
        status = SimpleNamespace(
            request=SimpleNamespace(payload={"request": plan.request, "created_at": asked_at}),
            resolution=SimpleNamespace(payload={"outcome": "granted"}))
        result = central.OrgInviteDesk().requester_result(status)
    assert result is not None and result["execution"]["invite_id"] == minted.invite_ref
    assert decode_invitation(result["execution"]["invitation"]).org == registry_uuid != org.org_id

    class RegisteredChannel(Channel):
        """The relay names a registered organization by its binding's
        org_uuid, as link_serving_supervisor signs the handshake with."""

        def request(self, payload: dict) -> dict:
            reply = super().request(payload)
            if payload["op"] == "context" and reply.get("status") == "ok":
                reply = {**reply, "org": registry_uuid}
            return reply

    orgs = str(tmp_path / "orgs")
    rc, out = host_join.run(result["execution"]["invitation"],
                            transport_for=lambda inv: RegisteredChannel(org, inv),
                            identity_dir=host.directory, orgs_dir=orgs)
    assert rc == 0 and out["persona_pub"] == persona_pub and out["role"] == "host", out
    fold, types = org.fold()
    assert set(fold.members[persona_pub].roles) == {"host"}
    assert "member.admission" not in types           # no second approval
    assert [r["invite_ref"] for r in host_join.joined(orgs)] == [minted.invite_ref]


def test_the_join_command_types_every_refusal_and_never_echoes_the_code(org, host, tmp_path):
    run = lambda code, inv_org=org: host_join.run(  # noqa: E731
        code, transport_for=lambda inv: Channel(inv_org, inv),
        identity_dir=host.directory, orgs_dir=str(tmp_path / "orgs"))
    rc, out = run("not-a-code")
    assert rc == 1 and out["refusal"] == "invitation-invalid" and "not-a-code" not in str(out)
    bearer = encode_invitation(org.invite())
    rc, out = run(bearer)
    assert rc == 1 and out["refusal"] == host_join.NOT_KEY_BOUND and bearer not in str(out)
    member = encode_invitation(org.invite(
        invite_pub=host.persona(org.genesis_id).public_hex, role="member"))
    rc, out = run(member)
    assert rc == 1 and out["refusal"] == host_join.NOT_HOST_ROLE
    assert host_join.joined(str(tmp_path / "orgs")) == []


def test_the_join_code_imports_from_exactly_what_the_host_image_copies(tmp_path):
    """The host image holds only the paths its Dockerfile copies under /app/tools.
    The join command, the ledger store and the identity module must import there."""
    import re
    import shutil
    import subprocess
    import sys

    repo = Path(__file__).resolve().parents[4]
    dockerfile = (repo / "tools/fleet/hostsvc/Dockerfile").read_text()
    copied = re.findall(r"^COPY (tools/\S+) /app/(tools/\S+)$", dockerfile, re.M)
    assert copied
    for source, target in copied:
        destination = tmp_path / "app" / target
        destination.parent.mkdir(parents=True, exist_ok=True)
        if (repo / source).is_dir():
            shutil.copytree(repo / source, destination,
                            ignore=shutil.ignore_patterns("__pycache__", "tests"))
        else:
            shutil.copy(repo / source, destination)
    probe = ("import sys; sys.path[:] = [p for p in sys.path if 'site-packages' in p or "
             "'lib/python' in p or p.endswith('.zip')] + [sys.argv[1]]; "
             "import tools.fleet.hostsvc.join as j, tools.fleet.hostsvc.identity, "
             "tools.network.ledger, tools.network.ledger.install, tools.init.join as n; "
             "assert j.__file__.startswith(sys.argv[1]) and n.__file__.startswith(sys.argv[1]); "
             "from tools.network.invitation import Invitation; "
             "t = n.production_transport(Invitation(org='018f6b2a-7c4d-7e11-8a3b-9d5c1e2f4a6b', "
             "invite_ref='cd'*32, channel_token='12'*16, channel_pub='9a'*32, "
             "claim_token=None)); "
             "assert type(t).__name__ == 'ViewerJoinTransport'; print('imported')")
    done = subprocess.run([sys.executable, "-c", probe, str(tmp_path / "app")],
                          capture_output=True, text=True, cwd=str(tmp_path),
                          env={"PATH": os.environ.get("PATH", "")})
    assert done.returncode == 0 and "imported" in done.stdout, done.stderr[-2000:]


def test_a_join_channel_that_cannot_load_is_refused_as_such_not_as_unavailable(
        org, host, tmp_path, monkeypatch):
    """The first join on SJC-3: the image lacked websockets, and the bare
    except in ViewerJoinTransport.request reported it as 'the encrypted join
    channel is unavailable', a network failure. A missing module is its own
    refusal, naming the module."""
    import sys

    monkeypatch.setitem(sys.modules, "tools.network.relaykit.viewer", None)
    code = encode_invitation(org.invite(invite_pub=host.persona(org.genesis_id).public_hex))
    rc, out = host_join.run(code, transport_for=node_join.production_transport,
                            identity_dir=host.directory, orgs_dir=str(tmp_path / "orgs"))
    assert rc == 1 and out["refusal"] == host_join.TRANSPORT_MISSING, out
    assert "tools.network.relaykit.viewer" in out["detail"] and code not in str(out)


class _Unreachable(OSError):
    pass


@pytest.mark.parametrize("fail_at, cause", [
    ("connect", "_Unreachable"), ("send", "_Unreachable"), ("recv", "_Unreachable"),
    ("recv", "TimeoutError")])
def test_each_step_of_the_join_channel_is_refused_by_name_and_never_echoes_the_url(
        org, host, tmp_path, monkeypatch, fail_at, cause):
    """The second join on SJC-3 still read 'the encrypted join channel is
    unavailable' (sjc3-join-autonomy-2.txt): the step that failed, and how,
    is the diagnosis. The exception's own text (here the token-bearing URL)
    never reaches the refusal."""
    import asyncio

    from tools.network.relaykit import viewer

    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    url = f"wss://relay.example/l/{invitation.channel_token}"

    def boom():
        raise _Unreachable(f"cannot reach {url}")

    class FakeChannel:
        @classmethod
        async def connect(cls, *args, **kwargs):
            if fail_at == "connect":
                boom()
            return cls()

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def send_message(self, _raw):
            if fail_at == "send":
                boom()

        async def recv_message(self):
            if cause == "TimeoutError":
                await asyncio.Event().wait()      # never answers: the bound fires
            boom()

    monkeypatch.setattr(viewer, "ViewerChannel", FakeChannel)
    transport = node_join.ViewerJoinTransport(invitation, relay_url="wss://relay.example",
                                              timeout=0.2)
    rc, out = host_join.run(encode_invitation(invitation), transport_for=lambda inv: transport,
                            identity_dir=host.directory, orgs_dir=str(tmp_path / "orgs"))
    assert rc == 1 and out["refusal"] == host_join.CHANNEL_FAILED, out
    assert (out["step"], out["cause"]) == (fail_at, cause)
    assert invitation.channel_token not in str(out) and "relay.example" not in str(out)


def test_a_join_admitted_but_not_recorded_finishes_when_run_again_with_the_same_code(
        org, host, tmp_path, monkeypatch):
    """The third join on SJC-3: the claim was admitted, then the install died
    (the image had no tools/graph, which every ledger append writes through).
    That failure is a refusal naming the module, not a traceback, and running
    the same code again on a fixed image finishes: status says this persona
    is admitted, so bootstrap and record, with no second claim."""
    from tools.network.ledger import settings_bridge

    code = encode_invitation(org.invite(invite_pub=host.persona(org.genesis_id).public_hex))
    orgs = str(tmp_path / "orgs")
    run = lambda: host_join.run(code, transport_for=lambda inv: Channel(org, inv),  # noqa: E731
                                identity_dir=host.directory, orgs_dir=orgs)
    written = settings_bridge.write_event

    def host_image_without_graph(path, event_id, wire):
        if os.environ.get("GRAPH_ORG") != org.slug:      # the host's own writes only
            raise ModuleNotFoundError("No module named 'tools.graph'", name="tools.graph")
        return written(path, event_id, wire)

    monkeypatch.setattr(settings_bridge, "write_event", host_image_without_graph)
    rc, out = run()
    assert rc == 1 and out["refusal"] == host_join.MODULE_MISSING, out
    assert "tools.graph" in out["detail"] and host_join.joined(orgs) == []
    fold, _types = org.fold()
    assert set(fold.members[host.persona(org.genesis_id).public_hex].roles) == {"host"}

    monkeypatch.setattr(settings_bridge, "write_event", written)   # the rebuilt image
    rc, out = run()
    assert rc == 0 and out["persona_pub"] == host.persona(org.genesis_id).public_hex, out
    assert [r["org"] for r in host_join.joined(orgs)] == [org.org_id]
    _fold, types = org.fold()
    assert types.count("member.claim") == 2          # the founder's and the host's, once


def test_an_invitation_another_host_claimed_is_refused_and_nothing_is_stored(
        org, host, tmp_path):
    other = Host(tmp_path / "other")
    invitation = org.invite(invite_pub=other.persona(org.genesis_id).public_hex)
    other.join(invitation, Channel(org, invitation))
    rc, out = host_join.run(encode_invitation(invitation),
                            transport_for=lambda inv: Channel(org, inv),
                            identity_dir=host.directory, orgs_dir=str(tmp_path / "orgs"))
    assert rc == 1 and out["refusal"] == host_join.CLAIMED_BY_ANOTHER, out
    assert host_join.joined(str(tmp_path / "orgs")) == []


def test_the_organizations_report_of_its_admission_checkpoint_is_kept_and_printed(
        org, host, tmp_path, monkeypatch):
    """2026-11-20: the submit reply's checkpoint {action, reason} was dropped
    (node_join kept only the outcome), and with it the root cause of a lagging
    checkpoint. It is printed in the join's output and kept in org.json."""
    from tools.dashboard import membership_checkpoint

    said = {"action": "skipped", "reason": "no-organization-delegate"}
    monkeypatch.setattr(membership_checkpoint, "publish_after_membership_change",
                        lambda slug, **_: dict(said))
    orgs = str(tmp_path / "orgs")
    rc, out = host_join.run(
        encode_invitation(org.invite(invite_pub=host.persona(org.genesis_id).public_hex)),
        transport_for=lambda inv: Channel(org, inv), identity_dir=host.directory,
        orgs_dir=orgs)
    assert rc == 0 and out["submit_checkpoint"] == said
    assert host_join.joined(orgs)[0]["submit_checkpoint"] == said
