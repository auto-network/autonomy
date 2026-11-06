"""The launch grant (auto-is2mz; graph://11b8d0f1-4b0 §3.4, §10.4): a
member's dashboard signs one, and the host service accepts it only when it
names that host, its certificate chain ends at the signing serving key, its
signature covers every field, and (for start and resume) it is in date."""

from __future__ import annotations

import copy
import time

import pytest

from tools.network import session_grant as sg
from tools.network.idkit import KeyPair, Subject, issue_cert

ORG = "genesis-" + "ab" * 28
OTHER_ORG = "genesis-" + "cd" * 28
HOST = "a3" * 32
SIZE = {"vcpu": 16, "mem_mib": 16384}
DISK = {"session_gib": 16, "session_disk_id": "d-1", "scratch_gib": 64}


def _cert(persona, serving, org=ORG, scope=("fleet:sync",), now=None):
    at = int(time.time() if now is None else now)
    return issue_cert(persona, serving.public_hex, scope=scope, org=org,
                      subject=Subject("persona", persona.public_hex),
                      not_before=at - 300, not_after=at + 7 * 86_400)


@pytest.fixture
def keys():
    return KeyPair.generate(), KeyPair.generate()   # persona, serving key


def _grant(keys, **kw):
    persona, serving = keys
    cert = kw.pop("cert", None) or _cert(persona, serving)
    fields = {"session": "auto-1106-200000", "host_machine_pub": HOST,
              "workspace": "autonomy-developer", "image_digest": "sha256:" + "0" * 64,
              "size": SIZE, "disk": DISK, **kw}
    return sg.build(serving, cert, **fields)


def _refusal(grant, **kw):
    with pytest.raises(sg.GrantRefused) as exc:
        sg.verify(grant, **{"host_machine_pub": HOST, "check_expiry": True, **kw})
    return exc.value.code


def test_a_grant_the_dashboard_signed_verifies_on_the_host_it_names(keys):
    persona, serving = keys
    grant = _grant(keys)
    assert sg.verify(grant, host_machine_pub=HOST, check_expiry=True) is grant
    assert (grant["persona_pub"], grant["org"], grant["dashboard_machine_pub"]) == (
        persona.public_hex, ORG, serving.public_hex)
    assert grant["not_after"] - grant["not_before"] == sg.LIFETIME_S
    assert (grant["network_profile"], grant["repos"], grant["resume_of"]) == ("internet", [], None)
    # Two grants for the same launch are distinct records.
    assert _grant(keys)["grant_id"] != grant["grant_id"]


def test_a_wrong_host_is_refused(keys):
    assert _refusal(_grant(keys), host_machine_pub="a4" * 32) == sg.GRANT_INVALID


@pytest.mark.parametrize("field,value", [
    ("session", "auto-victim"), ("host_machine_pub", "a4" * 32), ("size", {"vcpu": 32, "mem_mib": 32768}),
    ("workspace", "anchore-enterprise"), ("not_after", 2 ** 40), ("persona_pub", "ee" * 32),
])
def test_a_tampered_field_is_refused(keys, field, value):
    grant = copy.deepcopy(_grant(keys))
    grant[field] = value
    kw = {"host_machine_pub": value} if field == "host_machine_pub" else {}
    assert _refusal(grant, **kw) == sg.GRANT_INVALID


def test_a_grant_signed_by_a_key_the_certificate_does_not_name_is_refused(keys):
    persona, serving = keys
    forger = KeyPair.generate()
    # The persona's certificate, but signed by another key claiming to be the
    # dashboard: the chain ends at the serving key, not the forger.
    grant = sg.build(forger, _cert(persona, serving), session="s", host_machine_pub=HOST,
                     workspace="w", image_digest="sha256:x", size=SIZE, disk=DISK)
    assert _refusal(grant) == sg.GRANT_INVALID
    # A certificate the forger made for itself, from a key that is not a
    # persona of the organization's ledger, fails membership.
    self_signed = sg.build(forger, _cert(forger, forger), session="s", host_machine_pub=HOST,
                           workspace="w", image_digest="sha256:x", size=SIZE, disk=DISK)
    assert _refusal(self_signed, is_member=lambda org, p: p == persona.public_hex) == sg.GRANT_INVALID
    assert sg.verify(_grant(keys), host_machine_pub=HOST, check_expiry=True,
                     is_member=lambda org, p: p == persona.public_hex)


def test_a_certificate_for_another_org_or_scope_is_refused(keys):
    persona, serving = keys
    # The grant names the certificate's organization; claiming another one
    # breaks the chain check (and the signature).
    other = copy.deepcopy(_grant(keys, cert=_cert(persona, serving, org=OTHER_ORG)))
    assert other["org"] == OTHER_ORG
    other["org"] = ORG
    assert _refusal(other) == sg.GRANT_INVALID
    wrong_scope = _grant(keys, cert=_cert(persona, serving, scope=("session:control",)))
    assert _refusal(wrong_scope) == sg.GRANT_INVALID


def test_expiry_refuses_start_but_not_a_running_session(keys):
    then = int(time.time()) - sg.LIFETIME_S - 60
    persona, serving = keys
    grant = sg.build(serving, _cert(persona, serving, now=then), session="s",
                     host_machine_pub=HOST, workspace="w", image_digest="sha256:x",
                     size=SIZE, disk=DISK, now=then)
    assert _refusal(grant) == sg.GRANT_EXPIRED
    # Every later request to a running VM: expiry does not stop it (§3.4).
    assert sg.verify(grant, host_machine_pub=HOST, check_expiry=False) is grant


@pytest.mark.parametrize("change", [
    lambda g: g.update(size={"vcpu": 8, "mem_mib": 8192}),
    lambda g: g.update(network_profile="open"),
    lambda g: g.update(repos=[{"slug": "github.com/x/y"}]),
    lambda g: g.update(v=2),
    lambda g: g.pop("nonce"),
    lambda g: g.update(extra=1),
    lambda g: g.update(cert_chain=[]),
    lambda g: g.update(disk={"session_gib": 0, "session_disk_id": "d", "scratch_gib": 1}),
])
def test_a_shape_outside_contract_g_is_refused(keys, change):
    grant = copy.deepcopy(_grant(keys))
    change(grant)
    assert _refusal(grant) == sg.GRANT_INVALID


def test_the_dashboard_refuses_to_build_a_grant_outside_the_contract(keys):
    with pytest.raises(sg.GrantRefused):
        _grant(keys, size={"vcpu": 4, "mem_mib": 4096})


@pytest.mark.parametrize("junk", [None, "grant", [], {"v": 1}])
def test_junk_is_refused(junk):
    assert _refusal(junk) == sg.GRANT_INVALID
