"""The install code of a node is a wish: nothing about the node depends on it."""
from __future__ import annotations

import asyncio
from types import SimpleNamespace

import httpx
import pytest

from tools.network import fleet_enrollment_client as fec
from tools.network import fleet_invite, fleet_tunnel_server, install_code, machine_boot
from tools.network.idkit import KeyPair
from tools.network.tests.test_machine_boot import machine  # noqa: F401 - fixture


def _code(**kw):
    return fleet_invite.encode(fleet_invite.mint(
        KeyPair.generate(), rendezvous="https://relay.auto.network/l/" + "ab" * 16, invite_id="cd" * 32, **kw))


class Store:
    def __init__(self, asked=None, delivered=False):
        self.asked, self.delivered = asked, delivered

    def latest_any(self):
        return self.asked

    def load_delivery(self, rid):
        return object() if self.delivered else None

    def delete(self, rid):
        self.asked = None


ASKED = SimpleNamespace(request_id="ef" * 32, verification_code="A1B2")


@pytest.fixture
def node(machine, monkeypatch):  # noqa: F811
    """node(code, person=..., store=...) as a computer that was just started."""
    def start(code, *, person=None, store=None):
        store = store or Store()
        monkeypatch.setenv("AUTONOMY_FLEET_INVITE", code)
        monkeypatch.setattr(fleet_tunnel_server, "_personal_root_pub", lambda: person)
        monkeypatch.setattr(fec, "FleetJoinStateStore", lambda *a, **kw: store)
        machine_boot.mark_joining_from_env()
        return store
    return start


@pytest.mark.parametrize("code", [_code(), "AUTONOMY_FLEET_INVITE=" + _code(), "cut off"])
def test_a_new_computer_waits_with_its_code_also_after_a_restart(node, code):
    for _ in range(2):
        node(code)
        assert install_code.waiting() == install_code.clean(code) and machine_boot.is_joining()


def test_a_computer_with_a_person_is_theirs(node):
    code = _code()
    node(code)                                                          # it had waited; then somebody began there
    node(code, person="ab" * 32)
    assert install_code.waiting() is None and not machine_boot.is_joining()
    assert install_code.pass_over() is False


def test_one_whose_keys_were_delivered_is_still_joining(node):
    node(_code(), person="ab" * 32, store=Store(ASKED, delivered=True))
    assert machine_boot.is_joining() and install_code.waiting() is None and install_code.pass_over() is False


def test_going_on_as_a_new_person_is_kept_for_this_code_only(node):
    code = _code()
    store = node(code, store=Store(ASKED))
    assert install_code.pass_over() is True and store.asked is None
    for _ in range(2):
        assert install_code.waiting() is None and not machine_boot.is_joining()
        node(code)                                                      # a restart in between changes nothing
    node(_code())
    assert install_code.waiting() and machine_boot.is_joining()         # a new code is a new wish


class Client:
    def __init__(self, answer):
        self.answer = answer

    async def start_or_recover(self, invite):
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


@pytest.mark.parametrize("answer,said", [
    (ASKED, {"status": "pending", "code": "A1B2", "request_id_prefix": "ef" * 6}),
    (fec.FleetInvitationExpired("x"), {"status": "expired"}),
    (fec.FleetInvitationUnknown("404"), {"status": "unknown"}),
    (fec.FleetInvitationMismatch(), {"status": "mismatch"}),
    (httpx.ConnectError("no route"), {"status": "unreachable", "where": "auto.network"}),
    (httpx.ReadTimeout("slow"), {"status": "unreachable", "where": "auto.network"}),
    (fec.FleetEnrollmentClientError("offline"), {"status": "unreachable", "where": ""}),
    (OSError("closed"), {"status": "unreachable", "where": ""}),
])
def test_what_came_of_asking(answer, said):
    assert asyncio.run(install_code.ask(_code(), Client(answer))) == said


def test_nobody_waits_longer_than_a_try(monkeypatch):
    class Never:
        async def start_or_recover(self, invite):
            await asyncio.sleep(60)
    monkeypatch.setattr(install_code, "TRY_S", 0.05)
    assert asyncio.run(install_code.ask(_code(), Never()))["status"] == "unreachable"


@pytest.mark.parametrize("code", ["cut off", _code()[:-3], "", "a.b"])
def test_an_unreadable_code_asks_nobody(code):
    assert asyncio.run(install_code.ask(code, None)) == {"status": "unreadable"}


@pytest.mark.parametrize("status,error", [(404, fec.FleetInvitationUnknown), (410, fec.FleetInvitationUnknown), (502, fec.FleetEnrollmentClientError)])
def test_an_invitation_the_relay_does_not_know_is_never_called_expired(monkeypatch, status, error):
    """The relay says 404 of a good one too: after many requests, or while the first computer has been away for long."""
    real = httpx.AsyncClient
    monkeypatch.setattr(fec.httpx, "AsyncClient", lambda **kw: real(
        transport=httpx.MockTransport(lambda request: httpx.Response(status)), **{k: v for k, v in kw.items() if k != "timeout"}))
    with pytest.raises(error) as raised:
        asyncio.run(fec._fetch_envelope("https://relay.auto.network", "ab" * 16))
    assert type(raised.value) is error


@pytest.mark.parametrize("reason,said", [("invite_expired", "expired"), ("invite_inactive", "unknown"), ("invite_unknown", "unknown")])
def test_the_other_computers_word_decides(monkeypatch, reason, said):
    async def exchange(self, invite, message):
        return {"v": 1, "status": "unavailable", "reason": reason}

    monkeypatch.setattr(fec.FleetEnrollmentClient, "_exchange", exchange)
    client = fec.FleetEnrollmentClient(state_store=SimpleNamespace(latest=lambda invite_id: None))
    assert asyncio.run(install_code.ask(_code(), client)) == {"status": said}
