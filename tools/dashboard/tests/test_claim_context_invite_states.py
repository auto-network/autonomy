"""claim_service.context names why an invitation is gone (auto-y92qf).

The join page resumes an admitted member whose install never finished only
on the reasons in join/accept-controller.js RESUMABLE_REASONS:
'invite-already-claimed' and 'invite-exhausted'. A multi-use invitation at
its bound folds to INVITE_EXHAUSTED, which context used to report as
'invite-not-found', so such a member could never finish joining.
"""

from __future__ import annotations

from contextlib import contextmanager
from types import SimpleNamespace

import pytest

from tools.dashboard import claim_service
from tools.network.ledger import (
    INVITE_CLAIMED,
    INVITE_EXHAUSTED,
    INVITE_EXPIRED,
    INVITE_REVOKED,
)

INVITE_REF = "a" * 64
GENESIS = "b" * 64


class _Store:
    def __init__(self, state):
        self.state = state
        self.ledger = SimpleNamespace(genesis_id=GENESIS)

    def get(self, event_id):
        assert event_id == INVITE_REF
        return SimpleNamespace(type="invite", hlc=SimpleNamespace(), payload={"granted_role": "member"})

    def heads(self):
        return []

    def fold(self, now):
        return SimpleNamespace(invites={INVITE_REF: self.state})


def _context(monkeypatch, state):
    @contextmanager
    def fake_open(org):
        yield _Store(state)

    monkeypatch.setattr(claim_service, "_open", fake_open)
    return claim_service.context("acme", INVITE_REF)


@pytest.mark.parametrize(("state", "reason"), [
    (INVITE_EXHAUSTED, "invite-exhausted"),
    (INVITE_CLAIMED, "invite-already-claimed"),
    (INVITE_EXPIRED, "invite-expired"),
    (INVITE_REVOKED, "invite-not-found"),
])
def test_a_gone_invitation_names_its_reason_and_ledger(monkeypatch, state, reason):
    assert _context(monkeypatch, state) == {
        "status": "gone", "reason": reason, "genesis_id": GENESIS,
    }
