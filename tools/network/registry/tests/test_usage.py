"""An organization's use by day: a restart keeps it, a day that is over never
changes, and nobody but its present members reads it."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tools.network.idkit import KeyPair, Subject, issue_cert
from tools.network.registry.membership_read import MembershipReadError
from tools.network.registry.metrics import RegistryMetrics
from tools.network.registry.store import RegistryStore
from tools.network.registry.tests.conftest import (
    NOW, ORG, ORG_NONE, mint_link, open_tunnel, register, sign_request,
)
from tools.network.registry.tests.test_membership_riders import _advance, _rider, _seed
from tools.network.registry.usage import DAY_S, KEEP_DAYS, OrgUsage
from tools.network.registry.usage_read import read_usage
from tools.network.relaykit.frames import FRAME_DATA, decode_frame, encode_frame

TODAY = NOW // DAY_S * DAY_S
UNKNOWN = {"detail": "unknown org binding"}


def _ask(client, clock, key, *, cert=None, rider=None, org=ORG, payload=None):
    path = f"/v1/orgs/{org}/usage/query"
    envelope = sign_request(key, "POST", path, payload or {}, ts=clock.now, cert=cert)
    if rider is not None:
        envelope["membership_proof"] = rider
    return client.post(path, json=envelope)


def _member(persona):
    """A key the persona delegated, as a member's machine holds one."""
    key = KeyPair.generate()
    return key, issue_cert(persona, key.public_hex, scope=("node:lookup",), org=ORG,
                           subject=Subject("persona", persona.public_hex),
                           not_before=NOW - 100, not_after=NOW + DAY_S)


def test_what_a_link_carried_is_the_organizations_and_names_nobody(client, app, clock, root):
    register(client, clock, root)
    token = mint_link(client, clock, root)["token"]
    with open_tunnel(client, clock, root) as tunnel:
        with client.websocket_connect(f"/v1/links/{token}/channel") as viewer:
            opened = decode_frame(tunnel.receive_bytes())
            viewer.send_bytes(b"q" * 100)
            tunnel.receive_bytes()
            tunnel.send_bytes(encode_frame(FRAME_DATA, opened.channel_id, b"x" * 5000))
            assert viewer.receive_bytes() == b"x" * 5000
            app.state.usage.sample()
            app.state.usage.sample()    # nothing happened since: nothing added
    answer = _ask(client, clock, root).json()
    assert answer == {
        "today": TODAY, "counted_since": TODAY, "granted": False,
        "rate_bytes": 8 * 1024 * 1024,
        "days": [{"day": TODAY, "page": 0, "link": 5100, "machine": 0}]}
    assert token not in json.dumps(answer)


def test_a_grant_is_the_speed_it_answers(client, app, clock, root):
    register(client, clock, root)
    app.state.store.set_relay_grant(ORG, window_bytes=1 << 20, window_slots=256,
                                    shaping_exempt=False, note="", now=NOW,
                                    rate_bytes=40 << 20)
    answer = _ask(client, clock, root).json()
    assert (answer["granted"], answer["rate_bytes"]) == (True, 40 << 20)


def test_a_restart_keeps_the_day_and_another_relay_adds_to_it(tmp_path):
    path, now = str(tmp_path / "registry.db"), [TODAY + 3600]

    def relay(name):
        metrics = RegistryMetrics()
        return metrics, OrgUsage(RegistryStore(path), metrics, lambda: now[0], relay=name)

    metrics, usage = relay("one")
    metrics.moved(ORG, "machine", "through", 700)
    metrics.moved(ORG_NONE, "page", "out", 9)
    metrics.moved("no uuid at all", "page", "out", 9)
    usage.sample()
    metrics.moved(ORG, "machine", "through", 50)
    usage.sample()
    metrics, usage = relay("one")           # the process starts again
    metrics.moved(ORG, "link", "in", 5)
    usage.sample()
    metrics, usage = relay("two")
    metrics.moved(ORG, "machine", "through", 1000)
    usage.sample()
    now[0] += DAY_S                         # and the next day begins
    metrics.moved(ORG, "page", "out", 3)
    usage.sample()
    assert usage.answer(ORG, days=31) == {
        "today": TODAY + DAY_S, "counted_since": TODAY, "days": [
            {"day": TODAY, "page": 0, "link": 5, "machine": 1750},
            {"day": TODAY + DAY_S, "page": 3, "link": 0, "machine": 0}]}
    assert [d["day"] for d in usage.answer(ORG, days=1)["days"]] == [TODAY + DAY_S]
    assert usage.answer(ORG_NONE, days=31)["days"] == [
        {"day": TODAY, "page": 9, "link": 0, "machine": 0}]
    assert RegistryStore(path).org_usage("other", since=0) == []

    now[0] += KEEP_DAYS * DAY_S             # what is older than kept goes
    usage.sample()
    assert RegistryStore(path).org_usage(ORG, since=0) == [
        {"day": TODAY + DAY_S, "page": 3, "link": 0, "machine": 0}]


def test_what_could_not_be_stored_goes_into_the_next_minute(tmp_path, monkeypatch):
    store, metrics = RegistryStore(str(tmp_path / "registry.db")), RegistryMetrics()
    usage = OrgUsage(store, metrics, lambda: NOW)
    metrics.moved(ORG, "machine", "through", 10)
    with monkeypatch.context() as broken:
        broken.setattr(store, "add_org_usage", lambda *_a: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            usage.sample()
    metrics.moved(ORG, "machine", "through", 1)
    usage.sample()
    assert store.org_usage(ORG, since=0)[0]["machine"] == 11


def test_a_member_reads_it_and_a_removed_one_no_longer(client, clock, root):
    founder, other = KeyPair.generate(), KeyPair.generate()
    both = [founder.public_hex, other.public_hex]
    register(client, clock, root)
    seed = _seed(client, root, both)
    key, cert = _member(other)
    rider = _rider(both, other.public_hex, 0)
    assert _ask(client, clock, key, cert=cert, rider=rider).status_code == 200

    _advance(client, founder, seed, [founder.public_hex], both)
    refused = _ask(client, clock, key, cert=cert, rider=rider)
    assert (refused.status_code, refused.json()) == (404, UNKNOWN)
    # The same old proof still reads the member list; only that.
    path = f"/v1/orgs/{ORG}/membership/query"
    envelope = sign_request(key, "POST", path, {}, ts=clock.now, cert=cert)
    assert client.post(path, json={**envelope, "membership_proof": rider}).status_code == 200


def test_everybody_else_reads_an_unknown_organization(client, clock, root):
    register(client, clock, root)
    stranger = KeyPair.generate()
    key, cert = _member(stranger)
    for answer in (_ask(client, clock, stranger), _ask(client, clock, key, cert=cert),
                   _ask(client, clock, root, org=ORG_NONE),
                   client.post(f"/v1/orgs/{ORG}/usage/query", json={"payload": {}})):
        assert (answer.status_code, answer.json()) == (404, UNKNOWN)


@pytest.mark.parametrize("payload", [{"days": 0}, {"days": KEEP_DAYS + 1}, {"days": True},
                                     {"days": "7"}, {"member": "x"}])
def test_a_question_that_makes_no_sense_is_refused(client, clock, root, payload):
    register(client, clock, root)
    assert _ask(client, clock, root, payload=payload).status_code == 400


@pytest.mark.parametrize("status, detail, outcome", [
    (200, None, {"days": []}), (404, "Not Found", None), (404, "unknown org binding", 404)])
def test_the_asking_side_tells_an_older_relay_from_a_refusal(status, detail, outcome):
    seen = []

    class Relay(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_POST(self):
            seen.append((self.path, json.loads(self.rfile.read(int(self.headers["Content-Length"])))))
            body = json.dumps({"days": []} if detail is None else {"detail": detail}).encode()
            self.send_response(status)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Relay)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        ask = lambda: read_usage(f"http://127.0.0.1:{server.server_address[1]}/", ORG,
                                 KeyPair.generate(), proof={"v": 1}, days=7, ts=NOW)
        if isinstance(outcome, int):
            with pytest.raises(MembershipReadError) as refused:
                ask()
            assert refused.value.status == outcome
        else:
            assert ask() == outcome
    finally:
        server.shutdown()
        server.server_close()
    ((path, envelope),) = seen
    assert path == f"/v1/orgs/{ORG}/usage/query"
    assert envelope["payload"] == {"days": 7} and envelope["membership_proof"] == {"v": 1}
