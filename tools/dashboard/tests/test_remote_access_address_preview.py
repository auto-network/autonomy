"""The address step shows the full address as a fill-in-the-blank
(auto-ft7nt; Mac run 2026-12-03, U9): ``dashboard.<slug>-<suffix>.serve.auto.network``.
The status before anything is published carries the parts: the slug the
display name gives, and the persona's fixed twenty-hex suffix."""

from __future__ import annotations

import asyncio
import hashlib

from tools.dashboard import remote_access, service_publication

PUB = "ab" * 32


def test_the_preview_splits_the_persona_label(monkeypatch):
    monkeypatch.setattr(service_publication, "_persona_for_org",
                        lambda org: (PUB, "Maya Okafor"))
    preview = remote_access.address_preview()
    assert preview == {
        "app": "dashboard",
        "default_slug": "maya-okafor",
        "suffix": hashlib.sha256(bytes.fromhex(PUB)).hexdigest()[:20],
        "zone": "serve.auto.network",
    }


def test_no_persona_means_no_preview(monkeypatch):
    def _missing(org):
        raise service_publication.ServicePublicationError("persona_not_configured")

    monkeypatch.setattr(service_publication, "_persona_for_org", _missing)
    assert remote_access.address_preview() is None


def test_the_unrecorded_status_carries_the_preview(monkeypatch):
    monkeypatch.setattr(remote_access, "current", lambda: None)
    monkeypatch.setattr(remote_access, "bound_slug", lambda org: None)
    monkeypatch.setattr(remote_access, "suggested_tailnet_origin", lambda: None)
    monkeypatch.setattr(service_publication, "_persona_for_org",
                        lambda org: (PUB, "Maya Okafor"))
    status = asyncio.run(remote_access._status_uncached())
    assert status["recorded"] is False
    assert status["address"]["default_slug"] == "maya-okafor"
