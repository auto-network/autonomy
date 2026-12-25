'use strict';
// A session link clicked in the app (auto-m5prt): the router asks the server
// where the session is before it draws it, going back asks nothing, and a
// design's way back is the history entry it was opened from.
//
// Run: node --test tools/dashboard/tests/test_session_address_router.js
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const { JSDOM } = require('jsdom');

const STATIC = path.resolve(__dirname, '../static');
const APP = fs.readFileSync(path.join(STATIC, 'app.js'), 'utf8');
const HOME = 'b'.repeat(64);

function slice(from, to) {
  const a = APP.indexOf(from);
  const b = APP.indexOf(to, a);
  assert.ok(a >= 0 && b > a, `app.js no longer has ${from}`);
  return APP.slice(a, b);
}

function app(answer, start = '/design') {
  const dom = new JSDOM('<div id="content"></div>', { url: `https://dash.test${start}`, runScripts: 'outside-only' });
  const w = dom.window;
  Object.assign(w, { asked: [], drawn: [], room: { matches: false } });
  w.matchMedia = () => w.room;
  w.scrollTo = () => {};
  w.fetch = async (url) => {
    w.asked.push(url);
    const body = typeof answer === 'function' ? answer(url) : answer;
    if (body instanceof Error) throw body;
    return { ok: true, json: async () => body };
  };
  w.eval(fs.readFileSync(path.join(STATIC, 'js/lib/session-address.js'), 'utf8'));
  // The shell around the functions under test, and the router's session branch.
  w.eval(`
    var content = document.getElementById('content'), pageTitle = {};
    window.Autonomy = {};
    function _replaceFragment(host, html) { host.innerHTML = html; }
    function _recordOperatorActivity() {}
    function _recordLastSessionView() {}
    function _sessionOverlayCanHandle() { return false; }
    function _openSessionOverlay() {}
    function _closeSessionOverlayToList() { drawn.push('the Sessions list'); }
    function route() {
      _visit += 1;
      const path = window.location.pathname;
      const isSessionViewPage = _isSessionPath(path);
      if (false) {
      ${slice("} else if (path.startsWith('/session/')) {", "} else if (path === '/collab')")}
      } else { drawn.push('page ' + path + location.search); }
    }
    function renderSessionViewFragment() { drawn.push('viewer ' + location.pathname + location.search); }
    ${slice('function _sessionKnown() {', '// Keep this media query aligned')}
    ${slice('function _frontPagePlace() {', "// The front page's status,")}
    window.addEventListener('popstate', (e) => { if (!_passingBy(e.state)) route(); });
  `);
  // A step back is done when the page hears of it, however busy the machine is.
  let going = 0;
  for (const name of ['back', 'go']) { const real = w.history[name].bind(w.history); w.history[name] = (...a) => { going = Date.now(); real(...a); }; }
  w.addEventListener('popstate', () => { going = 0; });
  w.settle = async () => { do await new Promise((r) => setTimeout(r, 30)); while (going && Date.now() - going < 600); };
  w.text = () => w.document.getElementById('content').textContent;
  w.links = () => [...w.document.querySelectorAll('#content a')].map((a) => a.getAttribute('href'));
  return w;
}
const place = (href, more) => ({ href, machine: 'Home', here: false, live: false, label: '', ...more });
const found = (...places) => ({ places, unanswered: [], source: null, readable: false });

describe('a session link clicked in the app', () => {
  it('opens the session on the machine that has it', async () => {
    const w = app(found(place(`/session/ws/auto-1@${HOME}`)));
    w.navigateTo('/session/autonomy/auto-1');
    assert.match(w.text(), /Opening the session/);   // something at once, not a blank wait
    await w.settle();
    assert.deepEqual(w.asked, ['/api/session-address/auto-1']);
    assert.deepEqual(w.drawn, [`viewer /session/ws/auto-1@${HOME}`]);
  });

  it('settles both forms of address, and an encoded one', async () => {
    for (const from of ['/session/auto-1', '/session/x/auto-1%40Home', '/session/x/auto-1@Home?tmux=a']) {
      const w = app(found(place(`/session/ws/auto-1@${HOME}`)));
      w.navigateTo(from);
      await w.settle();
      assert.deepEqual(w.drawn, [`viewer /session/ws/auto-1@${HOME}`], from);
    }
  });

  it('keeps the query and turn of an address that was right already', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })));
    w.navigateTo('/session/ws/auto-1?tmux=auto-1#turn-4');
    await w.settle();
    assert.equal(w.location.pathname + w.location.search + w.location.hash, '/session/ws/auto-1?tmux=auto-1#turn-4');
    assert.equal(w.drawn.length, 1);
  });

  it('asks nothing for a card of the Sessions list, nor when going back', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })));
    w.navigateTo('/session/ws/auto-1', { sessionKnown: true });
    assert.deepEqual([w.asked, w.drawn], [[], ['viewer /session/ws/auto-1']]);
    w.navigateTo('/session/ws/auto-1x');
    await w.settle();
    w.navigateTo('/design/d');
    w.history.back();
    await w.settle();
    assert.equal(w.asked.length, 1);
    assert.equal(w.drawn.at(-1), 'viewer /session/ws/auto-1');
  });

  it('asks nothing for a running session the page lists, unless it has a namesake', async () => {
    for (const [store, asks] of [
      [{ 'auto-1': { isLive: true } }, 0],
      [{ 'auto-1': { isLive: false } }, 1],                                            // ended, or only looked at
      [{ 'auto-1': { isLive: true }, [`auto-1@${HOME}`]: { isLive: true } }, 1],       // on two machines
      [{ 'auto-10': { isLive: true } }, 1],
    ]) {
      const w = app(found(place('/session/ws/auto-1', { here: true })));
      w.Alpine = { store: () => store };
      w.navigateTo('/session/ws/auto-1?tmux=auto-1');
      await w.settle();
      assert.deepEqual([w.asked.length, w.drawn.length], [asks, 1], JSON.stringify(store));
    }
  });

  it('offers both when two machines have the name', async () => {
    const w = app(found(place(`/session/ws/auto-1?machine=${HOME}`, { machine: 'SJC', here: true, live: true }),
      place(`/session/ws/auto-1@${HOME}`, { live: true })));
    w.navigateTo('/session/ws/auto-1');
    await w.settle();
    assert.deepEqual(w.drawn, []);
    assert.deepEqual(w.links(), [`/session/ws/auto-1?machine=${HOME}`, `/session/ws/auto-1@${HOME}`, '/sessions']);
    assert.match(w.text(), /SJC \(this machine\) · running/);
  });

  it('names a machine that does not answer, and can try again', async () => {
    const w = app({ places: [], unanswered: ['Home'], source: 'src-1', readable: false });
    w.navigateTo('/session/ws/auto-1');
    await w.settle();
    assert.match(w.text(), /Home isn’t answering/);
    assert.doesNotMatch(w.text(), /not found/);
    assert.deepEqual(w.links(), ['/graph/src-1', '/sessions']);
    w.document.querySelector('#content button').click();
    await w.settle();
    assert.equal(w.asked.length, 2);
  });

  it('opens the saved transcript when no machine has the session', async () => {
    const w = app({ places: [], unanswered: [], source: 'src-1', readable: false });
    w.navigateTo('/session/ws/auto-1');
    await w.settle();
    assert.deepEqual(w.drawn, ['page /graph/src-1']);
  });

  it('says not found only when every machine said so', async () => {
    const w = app(found());
    w.navigateTo('/session/ws/auto-1');
    await w.settle();
    assert.match(w.text(), /Session not found/);
  });

  it('leaves the page alone when the operator has moved on', async () => {
    const w = app(found(place(`/session/ws/auto-1@${HOME}`)));
    w.navigateTo('/session/ws/auto-1');
    w.navigateTo('/design');
    await w.settle();
    assert.equal(w.location.pathname, '/design');
    assert.deepEqual(w.drawn, ['page /design']);
  });
});

describe('back to the session', () => {
  it('is one step back to the entry the design was opened from', async () => {
    const w = app(found(), `/session/ws/auto-1@${HOME}`);
    w.history.replaceState({ sessionKnown: true, mark: 1 }, '');
    w.navigateTo('/design/d');
    const depth = w.history.length;
    w.navigateTo('/session/other/auto-1');
    await w.settle();
    assert.equal(w.history.state.mark, 1);
    assert.equal(w.history.length, depth);
  });

  it('opens the session when the design was not opened from it', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })));
    w.navigateTo('/design/d');
    w.navigateTo('/session/ws/auto-1');
    await w.settle();
    assert.equal(w.location.pathname, '/session/ws/auto-1');
  });
});

describe('a session\u2019s back button', () => {
  it('is one step back to the page it was opened from, and says which', async () => {
    const w = app(found(place(`/session/ws/auto-1@${HOME}`)), '/summary');
    w.history.replaceState({ front: { card: 'c2' } }, '');
    w.navigateTo('/session/auto-1@Home');
    await w.settle();   // finding the machine must not lose where it came from
    assert.equal(w.Autonomy.backName(), 'Home');
    const depth = w.history.length;
    w.Autonomy.goBack();
    await w.settle();
    assert.deepEqual([w.location.pathname, w.history.state.front.card, w.history.length], ['/summary', 'c2', depth]);
  });

  it('is the Sessions list when nothing came before', () => {
    for (const opts of [null, { sessionKnown: true, unasked: true }]) {   // a link, or reopened by the app
      const w = app(found(), opts ? '/beads' : '/session/ws/auto-1');
      if (opts) w.navigateTo('/session/ws/auto-1', opts);
      assert.equal(w.Autonomy.backName(), 'Sessions');
      w.Autonomy.goBack();
      assert.equal(w.drawn.at(-1), 'the Sessions list');
    }
  });

  it('names every kind of page it can lead to in words', () => {
    for (const [from, name] of Object.entries({ '/sessions': 'Sessions', '/sessions/board': 'Board',
      '/session/ws/a': 'Session', '/design/x?machine=y': 'Design', '/design': 'Design Studio',
      '/present/x/2': 'Deck', '/graph/x': 'Note', '/bead/x': 'Task', '/search?q=a': 'Search',
      '/missions/x': 'Mission Control', '/mission': 'Mission Control', '/settings': 'the page before' })) {
      const w = app(found(), from);
      w.navigateTo('/graph/z');
      assert.equal(w.Autonomy.backName(), name, from);
    }
  });
});

describe('the way back', () => {
  const at = (w) => w.location.pathname + w.location.search;
  const bar = (w) => {
    w.eval(fs.readFileSync(path.join(STATIC, 'js/lib/way-back.js'), 'utf8'));
    w.document.body.insertAdjacentHTML('beforeend', '<nav data-way-back="page"></nav><nav data-way-back="header"></nav>');
    const seen = () => { w.dispatchEvent(new w.Event('app:navigated')); return w.document.querySelector('[data-way-back="page"] button')?.getAttribute('aria-label') || ''; };
    return { seen };
  };

  it('names the page before, as it was called when it was left, and goes there step by step', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })), '/search?q=backups');
    const { seen } = bar(w);
    assert.equal(seen(), '');                                   // the first page keeps the menu
    w.navigateTo('/graph/n1'); assert.equal(seen(), 'Back to Search - backups');
    w.Autonomy.nameThisPage('How backups work');
    w.navigateTo('/session/ws/auto-1'); await w.settle(); assert.equal(seen(), 'Back to Note - How backups work');
    w.Autonomy.nameThisPage('Backup builder'); w.navigateTo('/bead/b1'); assert.equal(seen(), 'Back to Session - Backup builder');
    w.document.querySelector('[data-way-back="page"] button').click(); await w.settle();
    assert.equal(at(w), '/session/ws/auto-1'); assert.equal(seen(), 'Back to Note - How backups work');
    w.document.querySelector('[data-way-back="page"] button').click(); await w.settle(); assert.equal(at(w), '/graph/n1');
  });

  it('a name that arrives after they have gone names nothing', async () => {
    const w = app(found(), '/search?q=a'), { seen } = bar(w);
    w.navigateTo('/graph/n'); const was = w.Autonomy.visit(); w.navigateTo('/bead/b'); w.Autonomy.nameThisPage('The note', null, was);
    w.navigateTo('/graph/z'); assert.equal(seen(), 'Back to Task'); w.Autonomy.goBack(); await w.settle(); w.Autonomy.nameThisPage('A task', null, w.Autonomy.visit());
    w.navigateTo('/graph/z'); assert.equal(seen(), 'Back to Task - A task');
  });

  it('going to the page one step up is going back, not deeper', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })), '/session/ws/auto-1');
    w.navigateTo('/design/d'); const depth = w.history.length;
    for (let i = 0; i < 3; i++) { w.navigateTo('/session/ws/auto-1'); await w.settle(); assert.equal(at(w), '/session/ws/auto-1'); w.navigateTo('/design/d'); }
    assert.equal(w.history.length, depth);
  });

  it('leads where it says when others have added entries in between', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })), '/graph/n'), { seen } = bar(w), h = w.history;
    w.navigateTo('/session/ws/auto-1'); await w.settle(); w.Autonomy.nameThisPage('Builder');
    h.pushState({ ...h.state, profileSheet: 1 }, ''); h.pushState({ ...h.state, profileSheet: 2 }, '');      // the sheet, and a page in it
    w.navigateTo('/bead/b'); assert.equal(seen(), 'Back to Session - Builder');
    const drawn = w.drawn.length; w.Autonomy.goBack(); await new Promise((r) => setTimeout(r, 120));
    assert.equal(at(w), '/session/ws/auto-1'); assert.equal(h.state.profileSheet, undefined); assert.equal(seen(), 'Back to Note'); assert.equal(w.drawn.length, drawn + 1);
    w.navigateTo('/design/d'); for (let i = 0; i < 3; i++) h.pushState(h.state, '');                        // as a frame's own entries look from here
    w.Autonomy.goBack(); await new Promise((r) => setTimeout(r, 900)); assert.equal(at(w), '/session/ws/auto-1'); assert.equal(seen(), 'Back to Note');
  });

  // A browser that does only what the test says: moves are noted, and arriving is told by hand.
  const slow = async (from = '/graph/n') => {
    const w = app(found(place('/session/ws/auto-1', { here: true })), from), moves = [], wait = (ms) => new Promise((r) => setTimeout(r, ms));
    w.navigateTo('/session/ws/auto-1'); await w.settle(); w.navigateTo('/design/d'); w.drawn.length = 0;
    w.history.go = (n) => { moves.push(n); };
    const arrive = (state, path) => { w.history.replaceState(state, '', path); w.dispatchEvent(new w.PopStateEvent('popstate', { state })); };
    return { w, moves, wait, arrive };
  };

  it('too far, onto an entry of a frame: it goes on in the direction that is left', async () => {
    const { w, moves, wait, arrive } = await slow();
    w.Autonomy.goBack(); arrive({ step: 0 }, '/graph/n');                                  // one page too far
    assert.deepEqual(moves, [-1, 1]); await wait(350); assert.deepEqual(moves, [-1, 1, 1]);   // nobody said that it arrived
    arrive({ step: 1, sessionKnown: true, trail: [{ kind: 'Note', name: '' }] }, '/session/ws/auto-1');
    await wait(700); assert.equal(moves.length, 3); assert.deepEqual(w.drawn, ['viewer /session/ws/auto-1']);
  });

  it('ends: after a few tries the page is opened by its address, at its place', async () => {
    const w0 = app(found(), '/summary'); w0.history.replaceState({ front: { card: 'q2' } }, ''); w0.document.body.insertAdjacentHTML('beforeend', '<iframe id="summary-frame"></iframe>');
    w0.document.getElementById('summary-frame').contentWindow.SUMMARY_VIEW = { place: () => ({ card: 'q2' }), where: () => 'Desk' };
    w0.navigateTo('/bead/b'); const moves = []; w0.history.go = (n) => { moves.push(n); }; w0.drawn.length = 0;
    w0.Autonomy.goBack(); for (let i = 0; i < 40 && moves.length < 30 && at(w0) === '/bead/b'; i++) { w0.dispatchEvent(new w0.PopStateEvent('popstate', { state: { step: i % 2 ? 3 : -2 } })); }   // it bounces
    assert.equal(at(w0), '/summary'); assert.equal(moves.length, 8); assert.equal(w0.history.state.front.card, 'q2'); assert.deepEqual(w0.drawn, ['page /summary']); assert.equal(w0.history.state.step, 0);
  });

  it('they tap something else, or the bar again, while it is on its way', async () => {
    const { w, moves, wait } = await slow();
    w.Autonomy.goBack(); w.Autonomy.goBack(); assert.deepEqual(moves, [-1]);
    w.navigateTo('/bead/b'); await wait(700); assert.deepEqual(moves, [-1]); assert.equal(at(w), '/bead/b');
  });

  it('put away in the middle of it, the app is on the right page when it is back', async () => {
    const { w, moves, wait } = await slow();
    w.Autonomy.goBack(); Object.defineProperty(w.document, 'hidden', { value: true }); w.document.dispatchEvent(new w.Event('visibilitychange'));
    await wait(700); assert.deepEqual(moves, [-1]); assert.equal(at(w), '/session/ws/auto-1'); assert.equal(w.history.state.trail.length, 1);
  });

  it('knows a design and a deck by any of their addresses', async () => {
    for (const [from, link] of [['/design/d?machine=SJC', '/design/d'], ['/present/k/7', '/present/k?machine=Home']]) {
      const w = app(found(place('/session/ws/auto-1', { here: true })), from); w.navigateTo('/session/ws/auto-1'); await w.settle();
      const depth = w.history.length; w.navigateTo(link); await w.settle(); assert.deepEqual([at(w), w.history.length], [from, depth]);
    }
    const w = app(found(place('/session/ws/auto-1', { here: true })), '/design/d'); w.navigateTo('/session/ws/auto-1'); await w.settle(); w.navigateTo('/design/e'); await w.settle(); assert.equal(at(w), '/design/e');
  });

  it('any step of the whole way can be taken at once', async () => {
    const w = app(found(), '/design');
    const { seen } = bar(w); w.room.matches = true;
    for (const p of ['/design/d', '/graph/n', '/bead/b']) w.navigateTo(p);
    seen(); const row = [...w.document.querySelectorAll('[data-way-back="header"] li')].map((x) => x.textContent);
    assert.deepEqual(row, ['Design Studio', 'Design', 'Note', 'Task']);
    w.document.querySelectorAll('[data-way-back="header"] button')[1].click(); await w.settle(); assert.equal(at(w), '/design/d');
  });

  it('opened by a link, it leads to where that kind of page lives', async () => {
    for (const [from, name, home] of [['/bead/x', 'Beads', '/beads'], ['/graph/x', 'Search', '/search'], ['/design/x', 'Design Studio', '/design'], ['/present/x', 'Slides', '/presentations']]) {
      const w = app(found(), from), { seen } = bar(w), depth = w.history.length;
      assert.equal(seen(), 'Back to ' + name); w.Autonomy.goBack(); await w.settle(); assert.deepEqual([at(w), w.history.length, seen()], [home, depth, '']);
    }
  });

  it('a page may know a better home than its kind', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })), '/design/x'), { seen } = bar(w);
    w.Autonomy.nameThisPage('A drawing', { kind: 'Session', name: 'Builder', path: '/session/ws/auto-1' });
    assert.equal(seen(), 'Back to Session - Builder'); w.Autonomy.goBack(); await w.settle(); assert.equal(at(w), '/session/ws/auto-1');
  });

  it('the page it leads to by itself is not called by the name of the one before', async () => {
    const w = app(found(), '/bead/x'), { seen } = bar(w); w.Autonomy.nameThisPage('A task'); w.Autonomy.goBack(); await w.settle(); assert.equal(at(w), '/beads');
    w.navigateTo('/bead/y'); assert.equal(seen(), 'Back to Beads');
  });

  it('a fault in the bar leaves out the bar, never a page', async () => {
    const w = app(found(), '/search?q=a'); bar(w); w.console.error = () => {}; w.WayBack.draw = () => { throw new Error('broken'); };
    w.navigateTo('/bead/b'); w.Autonomy.nameThisPage('A task'); w.eval('_drawWayBack()'); assert.deepEqual([at(w), w.drawn.at(-1)], ['/bead/b', 'page /bead/b']);
    assert.equal(w.document.body.classList.contains('has-way-back'), false);      // the menu is there instead
    w.Autonomy.goBack(); await w.settle(); assert.equal(at(w), '/search?q=a');
  });

  it('a first page of its kind starts the way anew', () => {
    const w = app(found(), '/design'), { seen } = bar(w);
    w.navigateTo('/design/d'); w.navigateTo('/beads'); assert.equal(seen(), ''); w.navigateTo('/bead/b'); assert.equal(seen(), 'Back to Beads'); assert.equal(w.history.state.trail.length, 1);
  });
});

describe('SessionAddress', () => {
  it('writes the address the way the server does', () => {
    const { href } = app(found()).SessionAddress;
    assert.equal(href(`auto-1@${HOME}`, 'my ws'), `/session/my%20ws/auto-1@${HOME}`);
    assert.equal(href('a/b', ''), '/session/session/a%2Fb');
  });

  it('keys a session by its machine as the sessions store does', () => {
    const w = app(found());
    const store = { [`auto-9@${HOME}`]: { machine: 'Home' }, 'auto-2': { isLive: true } };
    w.Alpine = { store: () => store };
    const { at } = w.SessionAddress;
    assert.equal(at('auto-1', 'home'), `auto-1@${HOME}`);
    assert.equal(at('auto-1', HOME), `auto-1@${HOME}`);
    assert.equal(at('auto-2', 'SJC'), 'auto-2');           // ours: live here, SJC is nobody else
    assert.equal(at('auto-3', 'SJC'), 'auto-3@SJC');       // the server settles it
    assert.equal(at('auto-1', ''), 'auto-1');
    assert.equal(at('presentations:x:unowned', HOME), 'presentations:x:unowned');
  });
});
