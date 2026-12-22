"""The first card of an organization doesn't repeat what its overview already says."""
from tools.dashboard.plugins.summary.tests import browser


def test_the_opening_card_in_chromium():
    assert "ok" in browser.run("opening_card")
