"""One tap on the way back leads where it says, whatever else added entries to the history (OD-110)."""
import json

import pytest

from tools.dashboard.tests.sessions.test_browser import ab_eval, ab_eval_until, h  # noqa: F401  (the server, its sessions and the browser)

SESSION = "/session/autonomy/auto-test-alpha"
ALPHA = "Back to Session - Alpha \u2014 card redesign"
#: What a design or a deck may do in its frame: go to three places of its own.
MOVES = "<p id=a>a</p><p id=b>b</p><script>['a','b','a'].forEach(function(x,i){setTimeout(function(){location.hash=x},60*i)})</script>"


def way():
    return ab_eval("""
        const bar = [...document.querySelectorAll('[data-way-back] button')].filter(e => e.offsetHeight);
        return {at: location.pathname, back: bar.length ? bar[bar.length - 1].getAttribute('aria-label') : '',
                sheet: !!history.state.profileSheet || [...document.querySelectorAll('[x-data]')].some(e => { try { return Alpine.$data(e).menuOpen === true; } catch (x) { return false; } })};
    """)


def go(path):
    said = ab_eval(f"navigateTo({json.dumps(path)}); const b = [...document.querySelectorAll('[data-way-back] button')].filter(e => e.offsetHeight).pop(); return [_waySteps().slice(-2)[0].kind, b ? b.getAttribute('aria-label') : ''];")
    if not path.startswith("/session/"):                    # opened over the list, that one brings its bar along
        assert said[1].startswith(f"Back to {said[0]} - ") or said[1] == f"Back to {said[0]}", said   # before the page itself is here
    ab_eval_until("return location.pathname + ' ' + (history.state.step || 0);", lambda x: x.startswith(path.split('?')[0]))
    ab_eval_until("return !!document.querySelector('[data-way-back] button');", bool)


def tap():
    ab_eval("[...document.querySelectorAll('[data-way-back] button')].filter(e => e.offsetHeight).pop().click(); return true;")


def lands(path, back):
    got = ab_eval_until("return location.pathname + ' | ' + _going;", lambda x: x == f"{path} | null", timeout=8)
    assert got == f"{path} | null"
    ab_eval_until("return [...document.querySelectorAll('[data-way-back] button')].some(e => e.offsetHeight);", bool)
    assert way() == {"at": path, "back": back, "sheet": False}


@pytest.fixture
def start(h):  # noqa: F811
    ab_eval("history.replaceState({}, '', '/sessions'); route(); return true;")
    ab_eval_until("return !!document.querySelector('[data-testid=\"session-card\"]');", bool)
    go(SESSION)


def test_the_profile_sheet_in_between(start):
    ab_eval_until("return _thisStep().name;", lambda x: x.startswith("Alpha"))
    ab_eval("AutonomyProfileSheet.open(); return true;")
    ab_eval("AutonomyProfileSheet.close(); return true;")
    ab_eval_until("return !history.state.profileSheet;", bool)
    assert ab_eval("return _thisStep().name;") == "Alpha \u2014 card redesign"      # the same page as before, by its name
    go("/graph/abc")
    before = way()
    assert before["back"] == ALPHA
    ab_eval("AutonomyProfileSheet.open(); return true;")
    assert way()["sheet"]
    ab_eval("AutonomyProfileSheet.close(); return true;")
    ab_eval_until("return !history.state.profileSheet;", bool)
    assert way() == before                                  # closed, the way is as it was
    ab_eval("AutonomyProfileSheet.open(); return true;")
    go("/bead/auto-1")                                      # a link in the sheet
    assert way()["back"] == "Back to Note"
    tap()
    lands("/graph/abc", before["back"])
    tap()
    lands(SESSION, "Back to Sessions")


def test_a_design_changed_three_times_and_moving_in_its_frame(start):
    ab_eval(f"""
        const f = window.fetch, of = (id) => ({{id, design_id: 'd1', title: 'A drawing', org: 'autonomy', revisions: ['r1', 'r2', 'r3', 'r4'], variants: [{{id: 'main', html: {json.dumps(MOVES)}}}]}});
        window.fetch = (u, o) => {{ const m = /api[/]design[/]([^/?]+)[/]full/.exec(String(u && u.url || u)); return m ? Promise.resolve(new Response(JSON.stringify(of(m[1] === 'd1' ? 'r4' : m[1])), {{headers: {{'Content-Type': 'application/json'}}}})) : f(u, o); }};
        window.page = () => Alpine.$data(document.querySelector('.design-viewer-root')); return true;
    """)
    go("/design/d1")
    ab_eval_until("return page().state;", lambda x: x == "ready")
    first = ab_eval("return history.length;")
    for want in ("r3", "r2", "r1"):
        ab_eval("page().prevIteration(); return true;")
        assert ab_eval_until("return page().revisionId;", lambda x, w=want: x == w) == want
        ab_eval_until("return document.getElementById('design-iframe').contentWindow.location.hash;", lambda x: x == "#a", timeout=2)
    links = "const w = document.getElementById('design-iframe').contentWindow; ['b', 'a', 'b'].forEach(x => { const l = w.document.createElement('a'); l.href = '#' + x; w.document.body.append(l); l.click(); }); return true;"
    ab_eval(links)
    added = ab_eval_until("return history.length;", lambda n: n >= first + 6) - first
    assert added >= 6, "the frame added no entries of its own, so this proves nothing"
    assert way()["back"] == ALPHA
    go("/graph/abc")                                        # deeper, and back onto the design, whose frame moves again
    tap()
    lands("/design/r1", ALPHA)
    ab_eval_until("return page().state;", lambda x: x == "ready")
    ab_eval_until("return document.getElementById('design-iframe').contentWindow.location.hash;", lambda x: x == "#a", timeout=3)
    ab_eval(links)
    ab_eval("window.jumps = 0; const g = history.go.bind(history); history.go = n => { jumps += 1; g(n); }; return true;")
    tap()
    lands(SESSION, "Back to Sessions")
    jumps = ab_eval("const n = jumps; delete history.go; return n;")
    assert jumps <= 2, f"it felt its way back in {jumps} jumps"


def test_a_design_that_loads_or_fails_is_no_dead_end(start):
    ab_eval("""
        const f = window.fetch; window.fetch = (u, o) => /api[/]design[/].*[/]full/.test(String(u && u.url || u)) ? new Promise(ok => { window.answer = ok; }) : f(u, o); return true;
    """)
    go("/design/d1")
    root = "const d = Alpine.$data(document.querySelector('.design-viewer-root'));"
    assert ab_eval_until(f"if (!document.querySelector('.design-viewer-root') || !window.answer) return ''; {root} return d.state;", lambda x: x == "loading") == "loading"
    ab_eval_until("return [...document.querySelectorAll('[data-way-back] button')].some(e => e.offsetHeight);", bool)
    assert way()["back"] == ALPHA
    ab_eval("answer(new Response(JSON.stringify({error: 'gone'}), {headers: {'Content-Type': 'application/json'}})); return true;")
    assert ab_eval_until(f"{root} return d.state;", lambda x: x == "error") == "error"
    assert way()["back"] == ALPHA
    tap()
    lands(SESSION, "Back to Sessions")


def test_a_design_that_arrives_after_they_have_gone_names_nothing(start):
    drawing = json.dumps({"id": "r1", "design_id": "d1", "title": "A drawing", "org": "autonomy", "revisions": ["r1"], "variants": [{"id": "main", "html": "<p>x</p>"}]})
    ab_eval(f"""
        const f = window.fetch; window.fetch = (u, o) => /api[/]design[/].*[/]full/.test(String(u && u.url || u)) ? new Promise(ok => {{ window.answer = ok; }}) : f(u, o);
        window.late = () => {{ removeEventListener('popstate', late); window.stood = !!document.querySelector('.design-viewer-root'); answer(new Response({json.dumps(drawing)}, {{headers: {{'Content-Type': 'application/json'}}}})); }}; return true;
    """)
    go("/graph/abc")
    go("/design/d1")
    ab_eval_until("return !!window.answer && !!document.querySelector('.design-viewer-root');", bool)
    ab_eval("addEventListener('popstate', late); return true;")      # it arrives the moment they are back, before the design is taken down
    tap()
    lands("/graph/abc", ALPHA)
    assert ab_eval("return stood;"), "the design was gone already, so this proves nothing"
    go("/bead/auto-1")
    assert ab_eval("return history.state.trail.map(x => x.name);")[-1] != "A drawing" and way()["back"] == "Back to Note"
    tap()
    lands("/graph/abc", ALPHA)


def test_a_deck_paged_through_and_reopened(start):
    html = "".join(f"<section id=s{i}><h1>{i}</h1></section>" for i in range(4)) + MOVES
    deck = {"deck": {"design_id": "k1", "name": "A deck", "slide_count": 4, "latest_revision_id": "r1", "org": "autonomy"},
            "design": {"id": "r1", "design_id": "k1", "title": "A deck", "variants": [{"id": "main", "html": html}]}}
    ab_eval(f"""
        const f = window.fetch; window.fetch = (u, o) => /api[/]presentations[/]deck[/]/.test(String(u && u.url || u)) ? Promise.resolve(new Response({json.dumps(json.dumps(deck))}, {{headers: {{'Content-Type': 'application/json'}}}})) : f(u, o); return true;
    """)
    for _ in range(2):
        go("/present/k1")
        ab_eval_until("return document.getElementById('present-iframe') && document.getElementById('present-iframe').contentDocument.querySelectorAll('section').length;", lambda x: x == 4)
        for n in (1, 2, 3):
            ab_eval(f"document.getElementById('present-iframe').contentWindow.__presentGoToSlide({n}); return true;")
        ab_eval_until("return location.pathname;", lambda x: x.endswith("/4"), timeout=3)
        assert way()["back"] == ALPHA
        tap()
        lands(SESSION, "Back to Sessions")


def top_edge():
    """What iOS looks at before it blurs the top of an installed app: 4 points
    down at the middle, the first fixed or sticky box, nearly as wide as the
    screen, over 10 points tall and opaque (base.html, WebKit bug 301994)."""
    return ab_eval("""
        const wide = document.documentElement.clientWidth;
        let e = document.elementFromPoint(wide / 2, 4);
        const hit = e && (e.className || e.tagName);
        while (e && !['fixed', 'sticky'].includes(getComputedStyle(e).position)) e = e.parentElement;
        if (!e) return {hit, holds: false};
        const r = e.getBoundingClientRect(), c = getComputedStyle(e).backgroundColor.match(/[0-9.]+/g).map(Number);
        const solid = c.length === 3 || c[3] >= 0.75;
        return {hit, by: e.className || e.tagName, top: r.top, holds: r.width >= wide * 0.9 && r.height > 10 && solid};
    """)


def test_the_top_edge_keeps_ios_from_blurring_it(start):
    session = top_edge()
    assert session["holds"] and "way-back" in session["by"] and session["top"] == 0, session
    go("/design/exp-none")
    design = top_edge()
    assert design["holds"] and "way-back" in design["by"], design
    ab_eval("history.replaceState({}, '', '/sessions'); route(); return true;")
    ab_eval_until("return !!document.querySelector('[data-testid=\"session-card\"]');", bool)
    assert top_edge()["holds"], top_edge()
