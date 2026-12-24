"""Session handoff to the published address (tools/dashboard/session_handoff.py).

The macOS onboarding run (2026-12-03) lost the session at the redirect to the
published address: the gate asked for a passkey and the dashboard for the
password. A handoff carries the session once: single use, ten minutes, only
for the host it was minted for, never extending the sign-in.
"""

from __future__ import annotations

import pytest

from tools.dashboard import session_handoff as h

ORIGIN = "https://dashboard.alex-0123.serve.auto.network"
HOST = "dashboard.alex-0123.serve.auto.network"


@pytest.fixture(autouse=True)
def _clean():
    h.reset_for_tests()
    yield
    h.reset_for_tests()


def test_the_url_carries_the_token_in_the_fragment_only():
    minted = h.mint(ORIGIN, method="password", session_expires_at=10_000, now=1_000)
    assert minted["url"] == f"{ORIGIN}/oauth2/handoff#t={minted['token']}"
    assert "?" not in minted["url"]
    assert minted["expires_at"] == 1_000 + 600


def test_a_token_redeems_once():
    minted = h.mint(ORIGIN, method="password", session_expires_at=10_000, now=1_000)
    assert h.redeem(minted["token"], HOST, now=1_001) == {
        "method": "password", "session_expires_at": 10_000, "sign_in": True}
    assert h.redeem(minted["token"], HOST, now=1_002) is None


def test_ten_minutes_then_refused():
    minted = h.mint(ORIGIN, method="password", session_expires_at=10_000, now=1_000)
    assert h.redeem(minted["token"], HOST, now=1_000 + 601) is None


def test_another_host_is_refused_and_the_token_is_burned():
    minted = h.mint(ORIGIN, method="password", session_expires_at=10_000, now=1_000)
    assert h.redeem(minted["token"], "evil.example", now=1_001) is None
    assert h.redeem(minted["token"], HOST, now=1_002) is None


def test_a_handoff_never_outlives_the_session_that_minted_it():
    minted = h.mint(ORIGIN, method="password", session_expires_at=1_100, now=1_000)
    assert h.redeem(minted["token"], HOST, now=1_200) is None


def test_only_https_origins_and_nothing_but_the_digest_is_kept():
    with pytest.raises(ValueError):
        h.mint("http://localhost", method="password", session_expires_at=10_000)
    minted = h.mint(ORIGIN, method="password", session_expires_at=10_000, now=1_000)
    assert minted["token"] not in repr(h._open)


def test_one_that_only_opens_the_address_says_so_and_is_as_bound_as_the_other():
    minted = h.mint(ORIGIN, method="password", session_expires_at=10_000, sign_in=False, now=1_000)
    assert h.redeem(minted["token"], HOST, now=1_001)["sign_in"] is False
    assert h.redeem(minted["token"], HOST, now=1_002) is None                      # used
    late = h.mint(ORIGIN, method="password", session_expires_at=10_000, sign_in=False, now=1_000)
    assert h.redeem(late["token"], HOST, now=1_601) is None                        # too late
    strays = h.mint(ORIGIN, method="password", session_expires_at=10_000, sign_in=False, now=1_000)
    assert h.redeem(strays["token"], "evil.example", now=1_001) is None            # another address
    assert h.redeem("never made", HOST, now=1_001) is None
