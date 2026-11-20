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
DISK = {"session_gib": 16, "session_disk_id": "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a01", "scratch_gib": 64}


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
              "workspace": "autonomy-developer", "image": "autonomy/autonomy-developer",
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
    # The grant names the dashboard by its serving key in the organization,
    # the key that signed it and where relays go (auto-yhsbs.6): no
    # personal-fleet machine key appears in a grant.
    assert (grant["persona_pub"], grant["org"], grant["dashboard_machine_pub"]) == (
        persona.public_hex, ORG, serving.public_hex)
    assert grant["not_after"] - grant["not_before"] == sg.LIFETIME_S
    assert (grant["network_profile"], grant["repos"], grant["resume_of"]) == ("internet", [], None)
    # Two grants for the same launch are distinct records.
    assert _grant(keys)["grant_id"] != grant["grant_id"]


def test_a_wrong_host_is_refused(keys):
    assert _refusal(_grant(keys), host_machine_pub="a4" * 32) == sg.GRANT_INVALID


def _resigned(keys, change):
    """A grant the serving key really signed, with *change* applied first: so
    verify's refusal comes from the format check, not from the signature."""
    grant = copy.deepcopy(_grant(keys))
    change(grant)
    grant["sig"] = keys[1].sign_hex(sg._signing_input(grant))
    return grant


def _refused_for(grant, what):
    with pytest.raises(sg.GrantRefused) as exc:
        sg.verify(grant, host_machine_pub=HOST, check_expiry=True)
    assert exc.value.code == sg.GRANT_INVALID and what in exc.value.detail


@pytest.mark.parametrize("field,value", [
    ("session", "../auto-1106-200000"), ("session", "auto x init=/bin/sh"), ("session", ".hidden"),
    ("session", "a/b"), ("session", "s" * 129),
    ("image", "autonomy/../golden"), ("image", "autonomy/Autonomy-Developer"), ("image", "img name"),
    ("image", "autonomy/autonomy-developer:"), ("image", "/autonomy-developer"), ("image", "a/" * 128 + "b"),
])
def test_a_malformed_session_or_image_is_refused(keys, field, value):
    _refused_for(_resigned(keys, lambda g: g.update({field: value})), f"{field} {value!r}")
    with pytest.raises(sg.GrantRefused) as e:          # and the dashboard will not sign one
        _grant(keys, **{field: value})
    assert e.value.code == sg.GRANT_INVALID


@pytest.mark.parametrize("disk_id", ["d-1", "0B0C6A52-6A0E-4F43-9C4F-2F0C1E9B0A01",
                                     "0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a01/x", "../0b0c6a52-6a0e-4f43-9c4f-2f0c1e9b0a01"])
def test_a_session_disk_id_that_is_not_a_lowercase_uuid_is_refused(keys, disk_id):
    _refused_for(_resigned(keys, lambda g: g["disk"].update(session_disk_id=disk_id)), "not a lowercase uuid")
    with pytest.raises(sg.GrantRefused):
        _grant(keys, disk={**DISK, "session_disk_id": disk_id})


@pytest.mark.parametrize("image", ["autonomy/autonomy-developer", "autonomy-developer",
                                   "ghcr.io/auto-network/autonomy-developer:2026.11.06",
                                   "localhost:5000/autonomy/autonomy-developer@sha256:" + "a" * 64])
def test_image_references_verify(keys, image):
    grant = sg.verify(_grant(keys, image=image), host_machine_pub=HOST, check_expiry=True)
    assert grant["image"] == image


def test_the_session_rule_is_the_dashboards_tmux_name_rule(monkeypatch, tmp_path):
    # Importing the dashboard's server configures its log channels
    # (log_channels.configure at import): without this, the file handlers
    # write data/logs/*.log in the data root, which on a host terminal is
    # production (validator, 2026-11-20).
    monkeypatch.setenv("DASHBOARD_LOG_DIR", str(tmp_path))
    from tools.dashboard import server
    assert sg.SESSION_RE.pattern == server._TMUX_NAME_RE.pattern


@pytest.mark.parametrize("junk", [None, "grant", [], {"v": 1}])
def test_junk_is_refused(junk):
    assert _refusal(junk) == sg.GRANT_INVALID


def test_a_lapsed_certificate_stops_a_start_but_not_a_running_session(keys):
    """§3.4 (S4): with check_expiry False the grant's and its certificate's
    dates are not checked; its signatures, organization and scope still
    are."""
    persona, serving = keys
    grant = _grant(keys)
    later = int(time.time()) + 30 * 86_400            # past the 7-day certificate
    assert sg.verify(grant, host_machine_pub=HOST, check_expiry=False, now=later) is grant
    assert _refusal(grant, now=later) == sg.GRANT_INVALID
    tampered = copy.deepcopy(grant)
    tampered["workspace"] = "other"
    assert _refusal(tampered, check_expiry=False, now=later) == sg.GRANT_INVALID
    other_org = _grant(keys, cert=_cert(persona, serving, org=OTHER_ORG))
    other_org["org"] = ORG
    assert _refusal(other_org, check_expiry=False) == sg.GRANT_INVALID
    narrow = _grant(keys, cert=_cert(persona, serving, scope=("fleet:other",)))
    assert _refusal(narrow, check_expiry=False) == sg.GRANT_INVALID


# -- the dashboard named by its serving key, the caller's own grant (auto-yhsbs.6) --


def test_a_grant_naming_the_dashboard_by_another_key_is_refused(keys):
    _refused_for(_resigned(keys, lambda g: g.update(dashboard_machine_pub="b0" * 32)),
                 "names the dashboard by another key")


def test_build_refuses_a_certificate_for_another_serving_key(keys):
    persona, serving = keys
    with pytest.raises(sg.GrantRefused):
        sg.build(serving, _cert(persona, KeyPair.generate()), session="auto-1106-200000",
                 host_machine_pub=HOST, workspace="w", image="autonomy/autonomy-developer",
                 size=SIZE, disk=DISK)


def _members(*personas):
    return lambda org, persona: (org, persona) in {(ORG, p) for p in personas}


def test_the_callers_own_grant_from_a_current_member_is_accepted(keys):
    persona, _serving = keys
    grant = sg.verify(_grant(keys), host_machine_pub=HOST, check_expiry=True)
    sg.check_caller(grant, persona=persona.public_hex, is_member=_members(persona.public_hex))


def test_a_grant_whose_persona_is_not_the_callers_is_refused(keys):
    grant = sg.verify(_grant(keys), host_machine_pub=HOST, check_expiry=True)
    with pytest.raises(sg.GrantRefused) as exc:
        sg.check_caller(grant, persona="c9" * 32)
    assert exc.value.code == sg.GRANT_INVALID and "not the caller" in exc.value.detail


def test_a_grant_whose_persona_is_not_a_current_member_is_refused(keys):
    persona, _serving = keys
    grant = sg.verify(_grant(keys), host_machine_pub=HOST, check_expiry=True)
    with pytest.raises(sg.GrantRefused) as exc:
        sg.check_caller(grant, persona=persona.public_hex, is_member=_members())
    assert exc.value.code == sg.GRANT_INVALID and "current member" in exc.value.detail
