"""Words changed by hand while one speaks stay changed, in every box one can speak into (voice-capture.js, edited), in Chromium over the real app."""
import pytest

from tools.dashboard.plugins.summary.tests import browser

BOXES = [["under a card", "a card's conversation"], ["a document", "Auto's page"], ["the capsule's keyboard"], ["over a design"]]


@pytest.mark.parametrize("mode", ["switched on", "plain"])
@pytest.mark.parametrize("boxes", BOXES, ids=lambda b: b[0])
def test_what_was_deleted_stays_deleted(boxes, mode, monkeypatch):
    if mode == "plain" and boxes == ["over a design"]:
        pytest.skip("without the switch no dictation goes on over a design")
    monkeypatch.setenv("MODE", mode)
    monkeypatch.setenv("BOX", ";".join(boxes))
    assert "PASS" in browser.run("every_box")
