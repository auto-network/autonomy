"""A test machine can ask another certificate authority; nobody else does."""

from __future__ import annotations

import pytest

from tools.dashboard import service_certificate as certs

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
