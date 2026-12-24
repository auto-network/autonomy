"""A page never puts the session card inside a <button> or a link.

The card has buttons of its own. A browser ends an outer button at an inner
one, so the row stayed an empty strip and the card stood outside of it."""

import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

DASHBOARD = Path(__file__).resolve().parents[1]
CARD = re.compile(r"""\{%-?\s*include\s+['"]partials/session-card\.html['"]""")
PAGES = sorted(p for p in [*DASHBOARD.glob("templates/**/*.html"), *DASHBOARD.glob("plugins/**/*.html")]
               if CARD.search(p.read_text()))


class _Around(HTMLParser):
    """The elements that are open where the card is included."""

    def __init__(self):
        super().__init__()
        self.open, self.around = [], []

    def handle_starttag(self, tag, attrs):
        if tag == "session-card-here":
            self.around.append(list(self.open))
        elif tag in ("button", "a"):
            self.open.append(tag)

    def handle_endtag(self, tag):
        if tag in self.open:
            self.open.remove(tag)


def test_there_are_pages_with_the_card():
    assert len(PAGES) >= 4


@pytest.mark.parametrize("page", PAGES, ids=lambda p: p.name)
def test_the_card_stands_in_no_button_and_no_link(page):
    text = re.sub(r"\{#.*?#\}", "", page.read_text(), flags=re.S)
    text = re.sub(CARD.pattern + r".*?%\}", "<session-card-here>", text)
    at = _Around()
    at.feed(text)
    assert at.around and not any(at.around), at.around
