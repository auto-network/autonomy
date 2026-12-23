"""The served page in Chromium (tests/browser)."""
import pytest

from tools.dashboard.plugins.summary.tests import browser


@pytest.mark.parametrize("name", ["sections", "rows", "overview", "swipe", "place", "cards", "sent", "asked", "fits", "overview_phone", "card_talk", "own", "leaves", "document", "talk", "flip", "gone", "replies"])
def test_in_chromium(name):
    assert "PASS" in browser.run(name)
