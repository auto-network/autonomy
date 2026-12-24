"""Home (the operator, 2026-12-23): an icon left of Central on every page but itself, no entry in the menu, and the app opens there."""
import json

import pytest

from tools.dashboard.tests.sessions import test_browser as browser
from tools.dashboard.tests.sessions.test_browser import ab_eval, ab_eval_until, ab_raw, h  # noqa: F401  (the server, its sessions and the browser)

SESSION = "/session/autonomy/auto-test-alpha"
PLACE = {"org": "o", "topic": "b", "card": "q2"}
SEE = """
    const box = e => { const r = e.getBoundingClientRect(); return {l: r.left, r: r.right, t: r.top, b: r.bottom, y: (r.top + r.bottom) / 2}; };
    const seen = s => [...document.querySelectorAll(s)].filter(e => e.offsetWidth && getComputedStyle(e).visibility !== 'hidden');
"""


@pytest.fixture(params=[(390, 844), (1440, 900)], ids=["phone", "wide"])
def width(h, request):  # noqa: F811
    ab_raw("set", "viewport", *map(str, request.param))
    load("/dispatch")
    return request.param[0]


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


def test_the_icon_is_left_of_central_and_leads_to_the_card_they_left(width):
    ab_eval(f"localStorage.setItem('frontPagePlace', {json.dumps(json.dumps(PLACE))}); return true;")
    got = ab_eval_until(SEE + """
        const c = document.querySelector('[data-testid=central-attention-root]'); Alpine.$data(c).badgeCount = 120;
        const [i] = seen('.home-button'), [t] = seen('[data-testid=central-attention-button]'), [n] = seen('[data-testid=central-attention-badge]');
        if (!i || !t || !n) return null;
        const a = box(i), b = box(t), y = a.y, hit = x => (document.elementFromPoint(x, y) || i).closest('.home-button') === i;
        return {icons: seen('.home-button').length, name: i.getAttribute('aria-label'), gap: b.l - a.r, level: Math.abs(a.y - b.y), size: [a.r - a.l, a.b - a.t],
                thumb: hit(a.l - 1.5) && hit(a.r + 1.5) && document.elementFromPoint(a.l + 20, a.t - 1.5) === i && document.elementFromPoint(a.l + 20, a.b + 1.5) === i, badge: box(n).l - a.r,
                between: seen('header[data-app-chrome] > *').some(e => { const q = box(e); return q.l >= a.r && q.r <= b.l; }), header: document.querySelector('header[data-app-chrome]').offsetHeight};
    """, bool)
    assert got["icons"] == 1 and got["name"] == "Home"
    assert 0 < got["gap"] <= 20 and got["level"] < 1 and not got["between"], got      # directly left of it
    assert got["size"] == [40, 40] and got["thumb"], got                                # drawn like its neighbours, 44 and more for the thumb
    assert got["badge"] > 0, "what Central has to say touches it"
    assert got["header"] == 65
    ab_eval("document.querySelector('#home-button').click(); return true;")
    assert at("/summary") == "/summary"
    assert ab_eval_until("return [window.FRONT_PAGE_PLACE, history.state.from];", lambda x: x[0]) == [PLACE, "/dispatch"]
    assert ab_eval_until(SEE + "return document.body.classList.contains('front-page') && seen('.home-button').length;", lambda n: n == 0) == 0      # not on itself


def test_the_menu_has_no_entry_for_it_and_starts_at_the_top(width):
    entries = "return [...document.querySelectorAll('#sidebar a')].filter(e => e.pathname === '/summary' || e.pathname === '/' || /front page/i.test(e.textContent)).length;"
    assert ab_eval(entries) == 0
    if width < 768:
        ab_eval("toggleSidebar(); return true;")
        got = ab_eval_until(SEE + """
            const [first] = seen('#sidebar .nav-link'), [who] = seen('#identity-indicator');
            return first && who && box(first).l >= 0 ? {first: first.textContent.trim(), off: Math.abs(box(first).y - box(who).y), title: seen('.identity-brand-name').length} : null;
        """, bool)
        assert got["first"].startswith("Beads") and got["off"] <= 2 and got["title"] == 0, got     # level with the profile button
    else:
        assert ab_eval(SEE + "return seen('.identity-brand-name').length;") == 1                    # the profile button stands beside it


def test_there_is_no_way_home_before_the_set_up_is_through(h):  # noqa: F811
    load("/welcome")
    assert at("/welcome") == "/welcome"
    assert ab_eval_until(SEE + "return document.body.classList.contains('route-welcome') ? seen('.home-button').length : -1;", lambda n: n == 0) == 0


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


def test_on_a_phones_session_page_it_ends_the_bar_back(h):  # noqa: F811
    ab_raw("set", "viewport", "390", "844")
    load(SESSION)
    got = ab_eval_until(SEE + """
        const [i] = seen('.home-button'), [b] = seen('.way-one'), row = seen('.sv-header-row1 button, .sv-header-row1 [role=button]');
        return i && b && row.length ? {icons: seen('.home-button').length, bar: box(i).l - box(b).r, end: innerWidth - box(i).r, size: [i.offsetWidth, i.offsetHeight], below: Math.min(...row.map(e => box(e).t)) - box(i).b} : null;
    """, bool)
    assert got["icons"] == 1 and got["bar"] >= 0 and got["end"] <= 12 and got["size"] == [44, 44], got
    assert got["below"] >= 0, "it lies on the session's own buttons"
    ab_eval("[...document.querySelectorAll('.home-button')].find(e => e.offsetWidth).click(); return true;")
    assert at("/summary") == "/summary"


def test_the_app_opens_at_home_or_where_they_were(h):  # noqa: F811
    ab_raw("set", "viewport", "390", "844")
    start = "/summary?home=1"                                           # where the server leads '/' (test_onboarding_state)
    kept = {"frontPagePlace": json.dumps(PLACE)}
    load(start, kept)
    assert at("/summary") == "/summary"
    assert ab_eval_until(SEE + "return seen('header[data-app-chrome]').length === 1 && seen('#nav-toggle').length === 1 && !!document.getElementById('summary-frame').contentDocument.querySelector('.stack');", bool)
    assert ab_eval_until("return window.FRONT_PAGE_PLACE;", bool) == PLACE       # what the page was given to open on
    load(start, {**kept, "lastSessionPath": SESSION})                   # home remembers itself on being drawn: the session was read before
    assert at(SESSION) == SESSION
    load(start, {**kept, "lastSessionPath": "/session/autonomy/auto-gone"})
    ab_eval_until("return document.body.classList.contains('front-page');", bool)
    assert at("/summary") == "/summary"
    for link in ("/dispatch", "/session/autonomy/auto-test-beta"):      # a link or a notification: its own page, never home first
        load(link, {**kept, "lastSessionPath": SESSION})
        assert at(link) == link
        assert ab_eval("return window.FRONT_PAGE_PLACE === undefined;")


def whereabouts():
    """What the app's page knows of itself, for a failure that is seldom seen."""
    return json.dumps(ab_eval("""
        const f = document.getElementById('summary-frame');
        return {at: location.pathname + location.search, state: JSON.stringify(history.state), begin: typeof window.begin, answer: typeof window.answer, touched: String(window.HOME_TOUCHED),
                frame: f && f.getAttribute('src'), opened: performance.getEntriesByType('navigation').map(n => n.name + ' ' + n.type), ms: Math.round(performance.now())};
    """))


@pytest.mark.parametrize("where", ["nowhere", "on the page", "in its frame", "in its frame, there first"])
def test_who_has_begun_something_at_home_stays(h, where):  # noqa: F811
    """The question whether the last session is live is slow, and they don't wait for it. The clock
    stands still meanwhile: after more than a moment nobody is taken away (app_restore_guard)."""
    load("/dispatch")
    ab_eval(f"""
        const f = window.fetch; window.fetch = (u, o) => /api[/]session[/]auto-test-alpha$/.test(String(u && u.url || u)) ? new Promise(ok => {{ window.answer = () => ok(f(u, o)); }}) : f(u, o);
        localStorage.setItem('lastSessionPath', '{SESSION}'); history.replaceState(null, '', '/summary?home=1'); window.clock = Date.now; const t = Date.now(); Date.now = () => t; window.begin = _landAtHome; if ('{where}' !== 'in its frame, there first') begin(); route({{atOnce: true}}); return true;
    """)
    before = ""
    if where.endswith("there first"):                          # loaded, and its own script not through yet, when it is looked for
        ab_eval_until("const f = document.getElementById('summary-frame'); return !!f && f.contentWindow.location.href !== 'about:blank' && f.contentDocument.readyState === 'complete' && !!f.contentWindow.SUMMARY_VIEW;", bool)
        before = whereabouts()
        ab_eval(f"""
            const w = document.getElementById('summary-frame').contentWindow, v = w.SUMMARY_VIEW; delete w.SUMMARY_VIEW; setTimeout(() => {{ w.SUMMARY_VIEW = v; }}, 300);
            localStorage.setItem('lastSessionPath', '{SESSION}'); history.replaceState(null, '', '/summary?home=1'); begin(); return true;
        """)
    ab_eval_until("const f = document.getElementById('summary-frame'); return !!window.answer && !!f && !!f.contentWindow.SUMMARY_VIEW && f.contentDocument.readyState === 'complete';", bool)
    ab_eval(f"""
        const w = {{'on the page': window, 'in its frame': document.getElementById('summary-frame').contentWindow}}['{where}'.split(',')[0]];
        if (w) w.document.body.dispatchEvent(new w.PointerEvent('pointerdown', {{bubbles: true}}));
        answer(); return true;
    """)
    if where == "nowhere":
        assert at(SESSION) == SESSION
    else:
        ab_eval_until("Date.now = window.clock; window.since = window.since || Date.now(); return Date.now() - window.since > 1500;", bool)
        assert at("/summary") == "/summary", f"{before} THEN {whereabouts()}"
