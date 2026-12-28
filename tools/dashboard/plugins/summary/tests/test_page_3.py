"""The served page in Chromium, part 3 (browser/__init__.py says why there are parts)."""
import pytest

from tools.dashboard.plugins.summary.tests import browser


@pytest.mark.parametrize("name", browser.part(3))
def test_in_chromium(name):
    assert "PASS" in browser.run(name)
