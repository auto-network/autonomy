"""The host service's own identity (auto-yhsbs A4, child 1; decision note
draft §10 "Keys", scenarios Q3 and Q4, register T1 and T2): its own seed,
made once at first use and never replaced, and for each organization the
persona an administrator invites and the serving key, by the standard
derivations."""

from __future__ import annotations

import json
import os
import stat
import threading

import pytest

from tools.fleet.hostsvc import __main__ as hostsvc_main
from tools.fleet.hostsvc import identity
from tools.network.idkit.persona import derive_persona, derive_serving_machine_key

ORG_A = "a1" * 32
ORG_B = "b2" * 32


def test_the_seed_is_made_once_root_only_and_never_replaced(tmp_path):
    where = tmp_path / "identity"
    first = identity.ensure(str(where))
    seed = (where / identity.SEED_FILE).read_bytes()
    assert len(seed) == 32
    assert stat.S_IMODE(os.stat(where / identity.SEED_FILE).st_mode) == 0o600
    assert stat.S_IMODE(os.stat(where).st_mode) == 0o700
    again = identity.ensure(str(where))
    assert (where / identity.SEED_FILE).read_bytes() == seed
    assert again.for_org(ORG_A) == first.for_org(ORG_A)
    assert again.machine_id == first.machine_id and len(first.machine_id) == 64


def test_the_keys_are_the_standard_derivations_of_the_hosts_own_seed(tmp_path):
    host = identity.ensure(str(tmp_path))
    seed = (tmp_path / identity.SEED_FILE).read_bytes()
    got = host.for_org(ORG_A)
    assert got.persona_pub == derive_persona(seed, ORG_A).public_hex
    assert got.serving_pub == derive_serving_machine_key(seed, ORG_A, host.machine_id).public_hex
    assert host.persona(ORG_A).public_hex == got.persona_pub


def test_two_organizations_see_unlinkable_keys(tmp_path):
    """Q4: one seed, no key shared between two organizations."""
    host = identity.ensure(str(tmp_path))
    a, b = host.for_org(ORG_A), host.for_org(ORG_B)
    assert {a.persona_pub, a.serving_pub}.isdisjoint({b.persona_pub, b.serving_pub})
    assert a.persona_pub != a.serving_pub


def test_the_host_holds_only_its_seed_and_machine_id(tmp_path):
    """Q3: no personal root, no member credential: the identity directory
    holds the host's own seed and machine id, and nothing derived."""
    host = identity.ensure(str(tmp_path / "identity"))
    host.for_org(ORG_A)
    assert sorted(os.listdir(tmp_path / "identity")) == [identity.MACHINE_ID_FILE,
                                                         identity.SEED_FILE]


def test_a_seed_that_does_not_read_is_refused_and_left_as_it_is(tmp_path):
    (tmp_path / identity.SEED_FILE).write_bytes(b"short")
    with pytest.raises(identity.IdentityError) as exc:
        identity.ensure(str(tmp_path))
    assert exc.value.code == "identity-unreadable"
    assert (tmp_path / identity.SEED_FILE).read_bytes() == b"short"


def test_an_organization_is_named_by_its_genesis_id(tmp_path):
    with pytest.raises(identity.IdentityError) as exc:
        identity.ensure(str(tmp_path)).for_org("autonomy")
    assert exc.value.code == "bad-org"


def test_concurrent_first_starts_agree_on_one_seed(tmp_path):
    where = str(tmp_path / "identity")
    got, start = [], threading.Barrier(8)

    def first_start():
        start.wait()
        got.append(identity.ensure(where).for_org(ORG_A))

    threads = [threading.Thread(target=first_start) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(got) == 8 and len(set(got)) == 1
    assert sorted(os.listdir(where)) == [identity.MACHINE_ID_FILE, identity.SEED_FILE]


def test_the_identity_command_prints_the_identity_for_an_organization(
        tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(identity, "IDENTITY_DIR", str(tmp_path / "identity"))
    assert hostsvc_main.main(["identity", "--org", ORG_A]) == 0
    printed = json.loads(capsys.readouterr().out)
    assert printed == {"ok": True,
                       **identity.ensure(str(tmp_path / "identity")).for_org(ORG_A).as_dict()}
    assert hostsvc_main.main(["identity", "--org", "nope"]) == 1
    assert json.loads(capsys.readouterr().out)["refusal"] == "bad-org"


@pytest.mark.skipif(os.geteuid() != 0, reason="the host service runs as root")
def test_as_the_host_service_runs_the_seed_is_roots(tmp_path):
    identity.ensure(str(tmp_path / "identity"))
    st = os.stat(tmp_path / "identity" / identity.SEED_FILE)
    assert (st.st_uid, stat.S_IMODE(st.st_mode)) == (0, 0o600)


def test_the_seed_is_never_printed(tmp_path, monkeypatch, capsys):
    """Neither the identity command nor serve's start prints it, in any
    encoding."""
    monkeypatch.setattr(identity, "IDENTITY_DIR", str(tmp_path / "identity"))
    hostsvc_main.main(["identity", "--org", ORG_A])

    class Ran:
        returncode, stdout, stderr = 1, "", "no fc-net-up here"

    monkeypatch.setattr(hostsvc_main.subprocess, "run", lambda *a, **k: Ran())
    assert hostsvc_main.serve(object()) == 1          # stops at fc-net-up
    out = capsys.readouterr()
    seed = (tmp_path / "identity" / identity.SEED_FILE).read_bytes()
    import base64
    for form in (seed.hex(), base64.b64encode(seed).decode(), repr(seed)):
        assert form not in out.out and form not in out.err
