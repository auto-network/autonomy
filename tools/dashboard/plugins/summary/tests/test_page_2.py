"""The served page in Chromium, part 2 (browser/__init__.py says why there are parts)."""
import pytest

from tools.dashboard.plugins.summary.tests import browser


@pytest.mark.parametrize("name", browser.part(2))
def test_in_chromium(name):
    assert "PASS" in browser.run(name)
