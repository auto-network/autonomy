"""The front page opened by its address, by a reload, by '/' or by a link: the whole app, header and menu, with the page in its frame."""
import json

from tools.dashboard.tests.sessions import test_browser as browser
from tools.dashboard.tests.sessions.test_browser import ab_eval, ab_eval_until, ab_raw, h  # noqa: F401  (the server, its sessions and the browser)

SEE = """
    const box = e => { const r = e.getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom, y: (r.top + r.bottom) / 2}; };
    const seen = s => [...document.querySelectorAll(s)].filter(e => e.offsetWidth && getComputedStyle(e).visibility !== 'hidden');
"""


def load(path, kept=None):
    """A fresh start of the app on *path*, with what this device remembers. Written on a
    file: home keeps its place as it is left, over what was written there."""
    ab_raw("open", f"http://localhost:{browser.TEST_PORT}/static/manifest.json")
    # The mock refuses the page its content, which sends the app to sign in, once in a minute: that has just been.
    ab_eval(f"sessionStorage.setItem('autonomy.frontPage.signIn', Date.now()); localStorage.clear(); Object.entries({json.dumps(kept or {})}).forEach(([k, v]) => localStorage.setItem(k, v)); return true;")
    ab_raw("open", f"http://localhost:{browser.TEST_PORT}{path}")
    ab_eval_until("return document.readyState === 'complete' && !!window.Alpine && !!document.querySelector('#content > *');", bool, timeout=20)


def at(path):
    return ab_eval_until("return location.pathname + location.search;", lambda x: x == path)


def test_opened_by_its_address_it_is_the_whole_app(h):  # noqa: F811
    for size, path in (((390, 844), "/summary"), ((1440, 900), "/summary"), ((390, 844), "/summary?home=1")):
        ab_raw("set", "viewport", *map(str, size))
        load(path)
        for again in range(2):                                          # and reloaded
            assert ab_eval_until(SEE + """
                const f = document.getElementById('summary-frame'), d = f && f.contentDocument;
                return seen('header[data-app-chrome]').length === 1 && seen('#nav-toggle').length === 1 && seen('#identity-indicator').length === 1 && !!d && !!d.querySelector('.stack') && !d.querySelector('header[data-app-chrome]');
            """, bool) is True, (size, path, again)
            ab_eval("toggleSidebar(); return true;")
            assert ab_eval_until(SEE + "return seen('#sidebar .nav-link').length;", lambda n: n > 5) > 5      # one gets on from here
            ab_eval("location.reload(); return true;")
            ab_eval_until("return document.readyState === 'complete' && !document.body.classList.contains('mobile-nav-open') && !!window.Alpine;", bool, timeout=20)


def test_an_app_loaded_before_gets_the_page_not_itself_in_its_frame(h):  # noqa: F811
    load("/dispatch")
    ab_eval("const f = document.createElement('iframe'); f.id = 'old'; f.src = '/summary'; document.body.append(f); return true;")
    got = ab_eval_until("const d = document.getElementById('old').contentDocument; return d && d.querySelector('.stack') ? [d.querySelectorAll('header[data-app-chrome]').length, d.querySelectorAll('#summary-frame').length] : null;", bool)
    assert got == [0, 0]


def test_not_signed_in_it_goes_to_sign_in_once_and_comes_back(h):  # noqa: F811
    """The mock lets everybody past the unlock page and still refuses the content: the worst case."""
    load("/dispatch")
    ab_eval("sessionStorage.removeItem('autonomy.frontPage.signIn'); return true;")
    ab_raw("open", f"http://localhost:{browser.TEST_PORT}/summary?document=n1")
    ab_eval_until("return !!sessionStorage.getItem('autonomy.frontPage.signIn') && !!document.getElementById('summary-frame');", bool, timeout=15)
    ab_eval_until("return document.referrer.includes('/unlock') || performance.getEntriesByType('navigation')[0].name;", bool)
    asked = ab_eval_until("window.stays = window.stays || Date.now(); return Date.now() - window.stays > 2500 && [location.pathname + location.search, document.getElementById('summary-frame').getAttribute('src')];", bool, timeout=15)
    assert asked == ["/summary?document=n1", "/summary?document=n1&frame=1"]      # back at the same place, which reaches the frame, and at rest
