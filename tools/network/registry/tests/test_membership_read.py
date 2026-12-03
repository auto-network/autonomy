"""The member's membership read (auto-qy39h): signed POST first, the old
anonymous GET only when the registry predates the signed route."""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tools.network.idkit import KeyPair
from tools.network.idkit.keys import verify_signature
from tools.network.registry.membership_read import MembershipReadError, read_membership_state
from tools.network.registry.signing import request_signing_input

ORG = "11111111-1111-4111-8111-111111111111"
QUERY = f"/v1/orgs/{ORG}/membership/query"
ANONYMOUS = f"/v1/orgs/{ORG}/membership"


@pytest.fixture
def registry():
    """A stub registry: *mode* "current" answers the signed POST and refuses
    the GET as an unknown org; "old" has no POST route (the framework's bare
    404) and answers the GET; "refusing" refuses the POST as an unknown org."""
    seen = []
    state = {"mode": "current"}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def _reply(self, status, body):
            data = json.dumps(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            seen.append(("POST", self.path, body))
            if state["mode"] == "old":
                return self._reply(404, {"detail": "Not Found"})
            if state["mode"] == "refusing":
                return self._reply(404, {"detail": "unknown org binding"})
            return self._reply(200, {"seq": 3, "via": "query"})

        def do_GET(self):
            seen.append(("GET", self.path, None))
            if state["mode"] == "old":
                return self._reply(200, {"seq": 2, "via": "anonymous"})
            return self._reply(404, {"detail": "unknown org binding"})

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}", state, seen
    finally:
        server.shutdown()


def test_a_signed_read_posts_an_envelope_over_the_query_path(registry):
    url, _state, seen = registry
    key = KeyPair.generate()
    proof = {"v": 1, "checkpoint_seq": 0, "index": 0, "path": []}
    assert read_membership_state(url, ORG, key, proof=proof, ts=1_800_000_000)["via"] == "query"
    [(method, path, envelope)] = seen
    assert (method, path) == ("POST", QUERY)
    assert envelope["signer"] == key.public_hex
    assert envelope["membership_proof"] == proof
    verify_signature(key.public_hex, envelope["sig"], request_signing_input(
        "POST", QUERY, envelope["ts"], key.public_hex, {}))


def test_a_registry_without_the_route_is_read_anonymously(registry):
    url, state, seen = registry
    state["mode"] = "old"
    assert read_membership_state(url, ORG, KeyPair.generate())["via"] == "anonymous"
    assert [(m, p) for m, p, _ in seen] == [("POST", QUERY), ("GET", ANONYMOUS)]


def test_a_refused_read_is_not_retried_anonymously(registry):
    url, state, seen = registry
    state["mode"] = "refusing"
    with pytest.raises(MembershipReadError) as refused:
        read_membership_state(url, ORG, KeyPair.generate())
    assert (refused.value.status, refused.value.detail) == (404, "unknown org binding")
    assert [m for m, _, _ in seen] == ["POST"]


def test_no_key_reads_anonymously(registry):
    url, state, seen = registry
    state["mode"] = "old"
    assert read_membership_state(url, ORG)["via"] == "anonymous"
    assert [m for m, _, _ in seen] == ["GET"]


def test_a_presigned_envelope_is_sent_as_is(registry):
    url, _state, seen = registry
    envelope = {"v": 1, "signer": "ab" * 32, "ts": 1, "payload": {}, "sig": "00"}
    read_membership_state(url, ORG, envelope=envelope)
    assert seen == [("POST", QUERY, envelope)]


def test_an_unreachable_registry_is_status_zero():
    with pytest.raises(MembershipReadError) as unreachable:
        read_membership_state("http://127.0.0.1:9", ORG, KeyPair.generate(), timeout=2)
    assert unreachable.value.status == 0
