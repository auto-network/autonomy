/* Where the app opens: at home, on the card they were on, or in the session they
 * were in last. Never in a session while a device enrollment is pending — the
 * ruled flow: a locked system unlocked by an under-enrolled passkey lands at home
 * and the drawer greets with the enrollment dialog (which session views do not
 * render). This drives the REAL _landAtHome from app.js, extracted verbatim, so
 * a regression in the shipped code fails here. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';
import { createRequire } from 'node:module';

const SessionAddress = createRequire(import.meta.url)('../static/js/lib/session-address.js');

const appSrc = readFileSync(
  path.join(path.dirname(fileURLToPath(import.meta.url)), '../static/app.js'), 'utf8');

function slice(name) {
  const i = appSrc.indexOf(name);
  assert.ok(i > -1, name + ' present in app.js');
  // function body: from its declaration to the next top-of-line closing brace
  const start = appSrc.lastIndexOf('\n', i);
  const end = appSrc.indexOf('\n}\n', i);
  return appSrc.slice(start, end + 3);
}

function harness({ pendingKey, live = true, last = '/session/autonomy/auto-123', place, entry = null, pathname = '/summary', search = '?home=1', takes = 0, touch = '' } = {}) {
  const calls = { navigated: null, fetched: [], state: entry };
  const storage = () => {
    const m = new Map();
    return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
  };
  // As at a start: the scripts after app.js are there only when the document is.
  const document = { readyState: 'loading', getElementById: () => null, addEventListener: (_n, ready) => setTimeout(() => { document.readyState = 'interactive'; sandbox.window.SessionAddress = SessionAddress; ready(); }) };
  let clock = 1e12; const heard = {};
  const sandbox = {
    window: { location: { pathname, search, hash: '' }, addEventListener: (what, then) => { heard[what] = then; } },
    localStorage: storage(),
    sessionStorage: storage(),
    fetch: async (url) => { calls.fetched.push(url); clock += takes; if (touch === 'in the frame') sandbox.window.HOME_TOUCHED = true; else if (touch) (heard[touch] || (() => {}))(); return { ok: true, json: async () => ({ is_live: live }) }; },
    navigateTo: (p, o) => { calls.navigated = p; calls.opts = o; },
    encodeURIComponent,
  };
  if (last) sandbox.localStorage.setItem('lastSessionPath', last);
  if (place !== undefined) sandbox.localStorage.setItem('frontPagePlace', place);
  if (pendingKey) sandbox.sessionStorage.setItem(pendingKey, '{"factor_id":"pk.1"}');
  const src = "const _LAST_SESSION_KEY = 'lastSessionPath', _FRONT_PLACE_KEY = 'frontPagePlace';"
    + slice('function _storedFrontPlace')
    + slice('function _isSessionPath') + slice('async function _landAtHome')
    + '\n;__run = _landAtHome;';
  const fn = new Function('window', 'localStorage', 'sessionStorage', 'fetch', 'navigateTo', 'history', 'document', 'Date',
    'let __run;' + src + 'return __run;');
  // Home remembers itself as the last page as soon as it is drawn, which is right after this has started.
  const history = { state: entry, replaceState: (st, _t, url) => { history.state = calls.state = st; calls.replaced = url; } };
  const land = fn(sandbox.window, sandbox.localStorage, sandbox.sessionStorage, sandbox.fetch, sandbox.navigateTo, history, document, { now: () => clock });
  const run = () => { const done = land(); sandbox.localStorage.setItem('lastSessionPath', '/summary'); return done; };
  return { run, calls };
}

test('without a pending enrollment, cold boot resumes the live last session', async () => {
  const { run, calls } = harness({});
  await run();
  assert.equal(calls.navigated, '/session/autonomy/auto-123');
});

test('a session on another machine resumes, also from a path stored with %40', async () => {
  const address = 'auto-123@' + 'b'.repeat(64);
  for (const stored of ['/session/ws/' + address, '/session/ws/' + address.replace('@', '%40')]) {
    const { run, calls } = harness({ last: stored });
    await run();
    assert.deepEqual(calls.fetched, ['/api/session/' + encodeURIComponent(address)]);
    assert.equal(calls.navigated, stored);
  }
});

test('last at home, or nowhere yet: home, on the same card, without asking about any session', async () => {
  const place = { org: 'o', topic: 'b', card: 'q2', open: true };
  for (const last of ['/summary', null]) {
    const { run, calls } = harness({ last, place: JSON.stringify(place) });
    await run();
    assert.equal(calls.navigated, null);
    assert.deepEqual([calls.replaced, calls.state], ['/summary', { from: '', front: place }], 'the address is tidied');
    assert.equal(calls.fetched.length, 0);
  }
});

test('the last session has ended: home, on the card they were on before it', async () => {
  const { run, calls } = harness({ live: false, place: '{"card":"q2"}' });
  await run();
  assert.deepEqual([calls.navigated, calls.state.front], [null, { card: 'q2' }]);
});

test('nobody is taken away after they have begun something, or after more than a moment', async () => {
  for (const [more, goes] of [[{ takes: 1400 }, true], [{ takes: 1600 }, false], [{ touch: 'pointerdown' }, false], [{ touch: 'touchstart' }, false], [{ touch: 'keydown' }, false], [{ touch: 'in the frame' }, false]]) {
    const { run, calls } = harness(more);
    await run();
    assert.equal(calls.navigated, goes ? '/session/autonomy/auto-123' : null, JSON.stringify(more));
  }
});

test('a page reached inside the app and reloaded stays, whatever came last', async () => {
  for (const last of ['/summary', '/session/autonomy/auto-123']) {
    const { run, calls } = harness({ last, entry: { from: '/sessions' } });
    await run();
    assert.deepEqual([calls.navigated, calls.fetched.length, calls.state], [null, 0, { from: '/sessions' }]);
  }
});

test('a link or a notification opens its own page, and home by its own address is just home', async () => {
  for (const [pathname, search] of [['/session/autonomy/auto-9', ''], ['/graph/abc', '?home=1'], ['/beads', ''], ['/summary', ''], ['/summary', '?document=n1']]) {
    const { run, calls } = harness({ pathname, search });
    await run();
    assert.deepEqual([calls.navigated, calls.replaced, calls.fetched.length], [null, undefined, 0]);
  }
});

test('a place that cannot be read: home as usual', async () => {
  for (const place of [undefined, '{broken', 'null']) {
    const { run, calls } = harness({ last: '/summary', place });
    await run();
    assert.deepEqual([calls.navigated, calls.state.front], [null, null]);
  }
});

for (const key of ['autonomy.factor.pending-slot', 'autonomy.factor.slot-enrolled', 'autonomy.factor.open-credentials']) {
  test('a pending enrollment stash (' + key + ') keeps the boot at home', async () => {
    const { run, calls } = harness({ pendingKey: key });
    await run();
    assert.equal(calls.navigated, null, 'no jump into the session');
    assert.equal(calls.fetched.length, 0, 'restore bails before the liveness check');
  });
}
