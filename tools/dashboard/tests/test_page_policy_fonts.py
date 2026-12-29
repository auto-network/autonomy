"""A page may carry its typeface inside itself; it still fetches nothing from outside."""
import pytest

from tools.dashboard.server import _CSPMiddleware


@pytest.mark.parametrize("policy", ["_CSP", "_CSP_FRAMEABLE", "_CSP_FRONT_PAGE"])
def test_app_pages_allow_a_typeface_inside_the_page_and_no_outside_data(policy):
    rules = dict(rule.split(" ", 1) for rule in getattr(_CSPMiddleware, policy).split("; "))
    assert rules["font-src"] == "'self' data:"
    assert rules["connect-src"] == "'self' ws: wss:"
    assert rules["default-src"] == "'self'"
