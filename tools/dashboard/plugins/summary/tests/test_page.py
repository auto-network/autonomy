"""The served page in Chromium (tests/browser)."""
import re
from pathlib import Path

import pytest

from tools.dashboard.plugins.summary.tests import browser

PAGE = Path(__file__).parents[1] / "page" / "summary-view.html"


@pytest.mark.parametrize("name", ["sections", "rows", "overview", "swipe", "place", "cards", "sent", "asked", "fits", "overview_phone", "card_talk", "own", "leaves", "document", "talk", "flip", "gone", "replies", "seen", "recheck", "empty", "silent", "lines", "again"])
def test_in_chromium(name):
    assert "PASS" in browser.run(name)


def test_no_function_of_the_page_is_declared_twice():
    """The later one silently takes the place of the first: a second back_()
    once took the left arrow key from the pile."""
    names = re.findall(r"^ function (\w+)\(", PAGE.read_text(), re.M)
    assert len(names) > 100 and [n for n in set(names) if names.count(n) > 1] == []
