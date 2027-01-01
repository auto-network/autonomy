"""Choosing the icon of one's own workspace in the profile sheet."""
import pytest

from tools.dashboard.tests.sessions.test_browser import ab_eval, ab_eval_until, ab_raw, h  # noqa: F401  (the server and the browser)
from tools.dashboard.tests.sessions.test_home import load


@pytest.mark.parametrize("screen", [(390, 844), (1440, 900)], ids=["phone", "desktop"])
def test_a_tap_chooses_and_saves(h, screen):  # noqa: F811
    ab_raw("set", "viewport", *map(str, screen))
    load("/sessions")
    ab_eval("window.AutonomyProfileSheet.open(); return true;")
    ab_eval_until("return !!document.querySelector('[data-testid=\"identity-org-screen-emblem\"]');", bool)
    ab_eval("document.querySelector('[data-testid=\"identity-org-screen-emblem\"]').click(); return true;")
    ab_eval_until("return document.querySelectorAll('.emb-grid button').length;", lambda n: n == 72)
    fits = ab_eval("var p = document.querySelector('[data-testid=\"identity-emblem\"]'); return p.offsetWidth > 0 && p.scrollWidth <= p.clientWidth;")
    assert fits
    try:
        ab_eval("""
            ['emblem-star', 'emblem-anchor-simple', 'emblem-color-violet'].forEach(function (id) { document.querySelector('[data-testid="' + id + '"]').click(); });
            return true;
        """)
        ab_eval("window.__kept = null; window.__ask = setInterval(function () { fetch('/api/personal/emblem').then(function (r) { return r.json(); }).then(function (k) { window.__kept = k; }); }, 100); return true;")
        kept = ab_eval_until("return window.__kept && {icon: window.__kept.icon, color: window.__kept.color};", lambda k: k == {"icon": "anchor-simple", "color": "violet"})
        assert kept == {"icon": "anchor-simple", "color": "violet"}
        pressed = ab_eval("return Array.from(document.querySelectorAll('.emb [aria-pressed=\"true\"]')).map(function (b) { return b.dataset.testid; }).sort();")
        assert pressed == ["emblem-anchor-simple", "emblem-color-violet"]
    finally:
        ab_eval("""
            clearInterval(window.__ask);
            fetch('/api/personal/emblem', {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: '{"icon": "fingerprint", "color": "plain"}'});
            window.AutonomyProfileSheet.close(); return true;
        """)
        ab_raw("set", "viewport", "1440", "900")
