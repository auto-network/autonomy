"""Dictating in each of the front page's boxes and then leaving it, and the way back (voice-store.js, dictate.js, document.js), in Chromium
over the real app. In parts, because each place loads the app anew."""
import re
from pathlib import Path

import pytest

from tools.dashboard.plugins.summary.tests import browser

PARTS = [
    ["the box under a status", "the box under a question", "a status, whole", "a question, whole"],
    ["the conversation of a card", "the overview, on a phone", "a comment to nobody in particular", "a line, on a phone"],
    ["a document, all of it", "a sentence of a document", "Auto's page", "back"],
    ["a line, on a computer", "the overview, on a computer", "a question, on a computer"],
]


@pytest.mark.parametrize("places", PARTS, ids=lambda p: p[0])
def test_from_every_box_it_goes_on_and_comes_back(places, monkeypatch):
    monkeypatch.setenv("PLACE", ";".join(places))
    assert "PASS" in browser.run("leaves_from")


def test_every_place_of_the_script_is_in_a_part():
    script = (Path(browser.__file__).parent / "leaves_from.cjs").read_text()
    places = script[script.index("const PLACES = {"):script.index("/* its own link")]
    names = {n.replace("\\'", "'") for n in re.findall(r"^    '((?:[^'\\]|\\.)*)': \{", places, re.M)}
    assert names | {"back"} == {n for part in PARTS for n in part}
