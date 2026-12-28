"""A dictation to Auto goes on through the app (voice-store.js, carried), in Chromium over the real app."""
from tools.dashboard.plugins.summary.tests import browser


def test_a_dictation_goes_on_through_the_app():
    assert "PASS" in browser.run("carried")
