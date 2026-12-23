"""The real app opened at /summary, in Chromium. In a file of its own, so that
a pass that leaves out the front page's other browser checks still runs it."""
from tools.dashboard.plugins.summary.tests import browser


def test_the_front_page_stands_in_the_whole_app():
    assert "PASS" in browser.run("whole_app")
