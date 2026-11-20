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

    def request(self, payload: dict) -> dict:
        self.ops.append(payload["op"])
        with _org_root(self.org.root, self.org.slug):
            if payload["op"] == "context":
                reply = claim_service.context(self.org.slug, self.invitation.invite_ref)
                if reply.get("status") == "ok":
                    reply = {**reply, "org": self.org.org_id}
            elif payload["op"] == "submit":
                reply = claim_service.submit(self.org.slug, payload["event"])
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
                        lambda org: None)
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


def test_the_host_presents_unrelated_keys_to_two_organizations(tmp_path, org, host):
    second = Org(tmp_path / "second", slug="second")
    keys = {host.persona(org.genesis_id).public_hex, host.serving_pub(org.genesis_id),
            host.persona(second.genesis_id).public_hex, host.serving_pub(second.genesis_id)}
    assert len(keys) == 4


def test_the_joined_organization_is_recorded_and_listed(org, host, tmp_path):
    invitation = org.invite(invite_pub=host.persona(org.genesis_id).public_hex)
    outcome = host.join(invitation, Channel(org, invitation))
    directory = str(tmp_path / "orgs")
    path = host_join.record(outcome, serving_pub=host.serving_pub(org.genesis_id),
                            directory=directory)
    assert os.stat(os.path.dirname(path)).st_mode & 0o777 == 0o700
    assert host_join.joined(directory) == [{
        "org": org.org_id, "genesis_id": org.genesis_id,
        "persona_pub": outcome.persona_pub, "role": "host",
        "serving_pub": host.serving_pub(org.genesis_id),
        "invite_ref": invitation.invite_ref}]
    assert host_join.joined(str(tmp_path / "none")) == []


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
        "persona_pub": host.persona(org.genesis_id).public_hex,
        "serving_pub": host.serving_pub(org.genesis_id),
        "machine_id": host.identity.machine_id}
    assert [r["org"] for r in host_join.joined(orgs)] == [org.org_id]
    fold, _types = org.fold()
    assert set(fold.members[out["persona_pub"]].roles) == {"host"}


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
