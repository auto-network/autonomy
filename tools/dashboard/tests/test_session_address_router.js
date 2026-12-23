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
  Object.assign(w, { asked: [], drawn: [] });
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
      const path = window.location.pathname;
      const isSessionViewPage = _isSessionPath(path);
      if (false) {
      ${slice("} else if (path.startsWith('/session/')) {", "} else if (path === '/collab')")}
      } else { drawn.push('page ' + path + location.search); }
    }
    function renderSessionViewFragment() { drawn.push('viewer ' + location.pathname + location.search); }
    ${slice('function _sessionKnown() {', '// Keep this media query aligned')}
    ${slice('function _frontPagePlace() {', "// The front page's status,")}
    window.addEventListener('popstate', () => route());
  `);
  w.settle = () => new Promise((r) => setTimeout(r, 30));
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
    w.Autonomy.goBackTo('/session/other/auto-1');
    await w.settle();
    assert.equal(w.history.state.mark, 1);
    assert.equal(w.history.length, depth);
  });

  it('opens the session when the design was not opened from it', async () => {
    const w = app(found(place('/session/ws/auto-1', { here: true })));
    w.navigateTo('/design/d');
    w.Autonomy.goBackTo('/session/ws/auto-1');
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
    assert.equal(w.Autonomy.backName(), 'Front page');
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
    const w = app(found());
    for (const [from, name] of Object.entries({ '/sessions': 'Sessions', '/sessions/board': 'Board',
      '/session/ws/a': 'the session before', '/design/x?machine=y': 'the design', '/design': 'Design Studio',
      '/present/x/2': 'the deck', '/graph/x': 'the note', '/bead/x': 'the task', '/search?q=a': 'Search',
      '/missions/x': 'Mission Control', '/mission': 'Mission Control', '/settings': 'the page before' })) {
      w.history.replaceState({ from }, '');
      assert.equal(w.Autonomy.backName(), name, from);
    }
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
