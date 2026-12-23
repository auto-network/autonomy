"""A test machine can ask another certificate authority; nobody else does."""

from __future__ import annotations

import ssl

import pytest

from tools.dashboard import service_certificate as certs
from tools.dashboard import service_status

TEST_SERVICE = "https://acme-staging-v02.api.letsencrypt.org/directory"


def _command(**kw):
    return certs._certbot_command("anna.serve.example", "service-x", **{"staging": False, **kw})


def test_without_the_variable_nothing_changes(monkeypatch):
    monkeypatch.delenv(certs.ACME_SERVER_ENV, raising=False)
    assert "--server" not in _command() and "--staging" not in _command()
    assert _command(staging=True)[-1] == "--staging"
    monkeypatch.setenv(certs.ACME_SERVER_ENV, "  ")
    assert "--server" not in _command()


def test_with_it_every_request_goes_there(monkeypatch):
    monkeypatch.setenv(certs.ACME_SERVER_ENV, TEST_SERVICE)
    for command in (_command(), _command(renew=True), _command(staging=True)):
        assert command[-2:] == ["--server", TEST_SERVICE] and "--staging" not in command


@pytest.mark.parametrize("value", ["not an address", "file:///etc/passwd", "https://x.example/ --foo"])
def test_anything_but_an_address_is_refused(monkeypatch, value):
    monkeypatch.setenv(certs.ACME_SERVER_ENV, value)
    with pytest.raises(certs.ServiceCertificateError):
        _command()


@pytest.mark.parametrize("server, verified", [("", True), (TEST_SERVICE, False)])
def test_only_a_test_machine_accepts_its_own_unknown_certificate(monkeypatch, server, verified):
    monkeypatch.setenv(certs.ACME_SERVER_ENV, server)
    seen = []

    class Connection:
        def __init__(self, host, port, *, timeout, context):
            seen.append(context)

        def request(self, *args, **kwargs):
            pass

        def getresponse(self):
            return type("Answer", (), {"status": 200})()

        def close(self):
            pass

    monkeypatch.setattr(service_status.http.client, "HTTPSConnection", Connection)
    assert service_status.head_public_origin("anna.serve.example") == 200
    assert (seen[0].verify_mode == ssl.CERT_REQUIRED) is verified
    assert seen[0].check_hostname is verified
