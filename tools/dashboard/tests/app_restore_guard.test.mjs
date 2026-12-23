/* The cold-boot last-session restore must NOT jump into a session while a
 * device enrollment is pending — the ruled flow: a locked system unlocked by
 * an under-enrolled passkey lands on the shell home and the drawer greets with
 * the enrollment dialog (which session views do not render). This drives the
 * REAL _maybeRestoreLastSession from app.js, extracted verbatim, so a
 * regression in the shipped code fails here. */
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

function harness({ pendingKey, live = true, last = '/session/autonomy/auto-123', place, entry = null, pathname = '/', search = '' } = {}) {
  const calls = { navigated: null, fetched: [] };
  const storage = () => {
    const m = new Map();
    return { getItem: (k) => (m.has(k) ? m.get(k) : null), setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k) };
  };
  const sandbox = {
    window: { location: { pathname, search, hash: '' }, SessionAddress },
    localStorage: storage(),
    sessionStorage: storage(),
    fetch: async (url) => { calls.fetched.push(url); return { ok: true, json: async () => ({ is_live: live }) }; },
    navigateTo: (p, o) => { calls.navigated = p; calls.opts = o; },
    encodeURIComponent,
  };
  sandbox.localStorage.setItem('lastSessionPath', last);
  if (place !== undefined) sandbox.localStorage.setItem('frontPagePlace', place);
  if (pendingKey) sandbox.sessionStorage.setItem(pendingKey, '{"factor_id":"pk.1"}');
  const src = "const _LAST_SESSION_KEY = 'lastSessionPath', _FRONT_PLACE_KEY = 'frontPagePlace';"
    + slice('function _storedFrontPlace')
    + slice('function _isSessionPath') + slice('async function _maybeRestoreLastSession')
    + '\n;__run = _maybeRestoreLastSession;';
  const fn = new Function('window', 'localStorage', 'sessionStorage', 'fetch', 'navigateTo', 'history',
    'let __run;' + src + 'return __run;');
  const history = { state: entry, replaceState: (_s, _t, url) => { calls.replaced = url; } };
  const run = fn(sandbox.window, sandbox.localStorage, sandbox.sessionStorage, sandbox.fetch, sandbox.navigateTo, history);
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

test('last on the front page: back there, on the same card, without asking about any session', async () => {
  const place = { org: 'o', topic: 'b', card: 'q2', open: true };
  const { run, calls } = harness({ last: '/summary', place: JSON.stringify(place) });
  await run();
  assert.equal(calls.navigated, '/summary');
  assert.deepEqual(calls.opts, { unasked: true, front: place });
  assert.equal(calls.fetched.length, 0);
});

test('Beads reached inside the app and reloaded stays Beads, whatever came last', async () => {
  for (const last of ['/summary', '/session/autonomy/auto-123']) {
    const { run, calls } = harness({ last, entry: { from: '/summary' } });
    await run();
    assert.equal(calls.navigated, null);
    assert.equal(calls.fetched.length, 0);
  }
});

test('a place that cannot be read: the front page as usual', async () => {
  for (const place of [undefined, '{broken', 'null']) {
    const { run, calls } = harness({ last: '/summary', place });
    await run();
    assert.deepEqual([calls.navigated, calls.opts.front], ['/summary', null]);
  }
});

for (const key of ['autonomy.factor.pending-slot', 'autonomy.factor.slot-enrolled', 'autonomy.factor.open-credentials']) {
  test('a pending enrollment stash (' + key + ') keeps the boot on the shell home', async () => {
    const { run, calls } = harness({ pendingKey: key });
    await run();
    assert.equal(calls.navigated, null, 'no jump into the session');
    assert.equal(calls.fetched.length, 0, 'restore bails before the liveness check');
  });
}

test('a machine set up through the onboarding lands on /summary?home=1 and still resumes', async () => {
  const { run, calls } = harness({ pathname: '/summary', search: '?home=1' });
  await run();
  assert.equal(calls.replaced, '/summary', 'the address is tidied');
  assert.equal(calls.navigated, '/session/autonomy/auto-123');
});

test('/summary opened on purpose is no landing: nothing is restored', async () => {
  const { run, calls } = harness({ pathname: '/summary', search: '' });
  await run();
  assert.equal(calls.navigated, null);
  assert.equal(calls.fetched.length, 0);
});
