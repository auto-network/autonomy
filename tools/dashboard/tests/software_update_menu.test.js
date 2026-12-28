// The software-update tile and the welcome preference (auto-n25fc; designs
// dc8b737b / c35fe726; operator decision D8). Drives the REAL modules through
// jsdom with a routed, logged fetch, so a dead handler or a stray GitHub
// fetch on panel open cannot pass.
const { describe, it, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const MODULE = '../static/js/identity-indicator.js';
const WELCOME_JS = path.join(__dirname, '../static/js/pages/welcome.js');
const tick = () => new Promise((r) => setTimeout(r, 0));
const settle = async () => { for (let i = 0; i < 6; i++) await tick(); };

function boot(updateStatus, extraRoutes) {
  const dom = new JSDOM(
    '<!DOCTYPE html><body><div id="identity-indicator"></div></body>',
    { url: 'http://localhost/' });
  const w = dom.window;
  const requests = [];
  const routes = Object.assign({
    'GET /api/identity/status': {
      personal_identity: { display_name: 'Alex' }, passkeys: [{ credential_id: 'a' }],
      onboarding_needed: false, signed_in: true, method: 'passkey',
      enforced: true, gate_disabled: false,
    },
    'GET /api/orgs': { orgs: [] },
    'GET /api/identity/unlock-state': {},
    'GET /api/software/update-status?fetch=0': updateStatus,
  }, extraRoutes || {});
  w.fetch = function (url, opts) {
    const method = (opts && opts.method) || 'GET';
    const key = method + ' ' + String(url);
    requests.push(key);
    let payload = routes[key];
    if (payload === undefined) payload = routes[method + ' ' + String(url).split('?')[0]];
    const ok = payload !== undefined;
    let body;
    try { body = typeof payload === 'function' ? payload() : payload; } catch (away) { return Promise.reject(away); }
    return Promise.resolve({ ok: ok, status: ok ? 200 : 404,
      json: function () { return Promise.resolve(body || {}); } });
  };
  global.window = w;
  global.document = w.document;
  global.fetch = w.fetch;
  delete require.cache[require.resolve(MODULE)];
  const ind = require(MODULE);
  return { dom, w, ind, requests };
}

async function openPanel(dom, ind) {
  ind.init();
  await settle();
  dom.window.document.querySelector('#identity-indicator button').click();
  await settle();
}

const tile = (dom) => dom.window.document.querySelector('[data-testid="identity-action-software"]');
const panel = (dom) => dom.window.document.querySelector('.identity-panel');

const BASE = { fetched: false, error: null, current: '70288a6e74', ahead: 0, mode: 'follower',
  checked_at: '2026-09-26T09:15:00Z', last_update: null, auto_install: false };

describe('software update tile', () => {
  afterEach(() => { delete global.window; delete global.document; delete global.fetch; });

  it('auto_check on and nothing to update: no tile, and opening never fetches GitHub', async () => {
    const { dom, ind, requests } = boot(Object.assign({}, BASE, { auto_check: true, behind: 0, can_update: false }));
    await openPanel(dom, ind);
    assert.equal(tile(dom), null);
    assert.ok(requests.includes('GET /api/software/update-status?fetch=0'));
    assert.ok(!requests.some((r) => r === 'GET /api/software/update-status'),
      'panel open must not issue the fetching update-status request');
  });

  it('while an update runs: what it does, nothing to press, and asked again', async () => {
    const running = Object.assign({}, BASE, { auto_check: true, behind: 1, can_update: true,
      doing: 'Getting the new version. This can take some minutes; you can go on working.' });
    const { dom, ind, requests } = boot(running);
    await openPanel(dom, ind);
    const t = tile(dom);
    assert.match(t.textContent, /Updating….*Getting the new version/);
    assert.equal(t.disabled, true);
    const asked = requests.filter((r) => r.includes('update-status')).length;
    await new Promise((resolve) => setTimeout(resolve, 4300));
    assert.ok(requests.filter((r) => r.includes('update-status')).length > asked);
    dom.window.document.querySelector('#identity-indicator button').click();   // closed: it stops asking
    const closed = requests.length;
    await new Promise((resolve) => setTimeout(resolve, 4300));
    assert.equal(requests.length, closed);
  });

  it('nothing answers for six minutes: the way back, from what the page holds', async () => {
    const running = Object.assign({}, BASE, { auto_check: true, behind: 1, can_update: true,
      doing: 'Starting the new version. This page may be away for a moment.', way_back: 'line one\nline two' });
    const { dom, w, ind } = boot(running);
    const real = Date.now;
    try {
      await openPanel(dom, ind);
      w.fetch = global.fetch = () => Promise.reject(new Error('gone'));
      await new Promise((resolve) => setTimeout(resolve, 4300));
      assert.equal(panel(dom).querySelector('[data-testid="identity-software-way-back"]'), null);   // not after seconds
      Date.now = () => real() + 7 * 60 * 1000;
      await new Promise((resolve) => setTimeout(resolve, 4300));
      const said = panel(dom).querySelector('[data-testid="identity-software-way-back"]');
      assert.match(said.textContent, /isn't answering yet/);
      assert.equal(said.querySelector('pre').textContent, 'line one\nline two');
      let copied = null;
      Object.defineProperty(w.navigator, 'clipboard', { configurable: true, value: { writeText: (x) => { copied = x; return Promise.resolve(); } } });
      said.querySelector('button').click();
      await settle();
      assert.equal(copied, 'line one\nline two');
      assert.equal(said.querySelector('button').textContent, 'Copied');
      dom.window.document.querySelector('#identity-indicator button').click();
    } finally { Date.now = real; }
  });

  it('why the last update did not work', async () => {
    const { dom, ind } = boot(Object.assign({}, BASE, { auto_check: true, behind: 1, can_update: true, went_wrong: 'Nothing was changed.' }));
    await openPanel(dom, ind);
    assert.match(panel(dom).textContent, /The last update didn't work\. Nothing was changed\./);
  });

  it('from a release: the version by its name, no commits', async () => {
    const { dom, ind } = boot(Object.assign({}, BASE, { auto_check: true, behind: 40, can_update: true, release: '2026.12.29-two' }));
    await openPanel(dom, ind);
    assert.match(tile(dom).textContent, /Version 2026\.12\.29-two — click to update/);
    assert.doesNotMatch(tile(dom).textContent, /commit/);
  });

  it('what can\'t be had yet is said, also with auto_check on, and never "up to date"', async () => {
    const why = 'A new version is on its way. You can get it when its release is out.';
    const { dom, ind } = boot(Object.assign({}, BASE, { auto_check: true, fetched: true, behind: 0, can_update: false, refusal: why }));
    await openPanel(dom, ind);
    assert.ok(tile(dom).textContent.includes(why));
    assert.doesNotMatch(panel(dom).textContent, /Up to date/);
  });

  it('auto_check on and behind: the update tile', async () => {
    const { dom, ind } = boot(Object.assign({}, BASE, { auto_check: true, behind: 3, can_update: true }));
    await openPanel(dom, ind);
    const t = tile(dom);
    assert.ok(t, 'the update tile renders');
    assert.match(t.textContent, /Software update available/);
    assert.match(t.textContent, /3 commits behind — click to update/);
  });

  it('auto_check off: Check for updates; a check spins, keeps the panel open, then rewrites the tile', async () => {
    let answer;
    const checked = new Promise((resolve) => { answer = resolve; });
    const found = Object.assign({}, BASE, { auto_check: false, fetched: true, behind: 2,
      can_update: true, checked_at: '2026-09-27T14:05:00Z' });
    const { dom, ind, requests } = boot(Object.assign({}, BASE, { auto_check: false, behind: 0, can_update: false }), {
      'GET /api/software/update-status': () => found,
    });
    // Hold the fetching request open so the in-flight state is observable.
    const realFetch = dom.window.fetch;
    dom.window.fetch = function (url, opts) {
      if (String(url) === '/api/software/update-status') {
        requests.push('GET /api/software/update-status');
        return checked.then(() => ({ ok: true, status: 200, json: () => Promise.resolve(found) }));
      }
      return realFetch(url, opts);
    };
    await openPanel(dom, ind);
    assert.match(tile(dom).textContent, /Check for updates/);
    assert.match(tile(dom).textContent, /Last checked/);

    tile(dom).click();
    await settle();
    assert.ok(panel(dom), 'the panel stays open while checking');
    assert.match(tile(dom).textContent, /Checking for updates…/);
    assert.ok(tile(dom).querySelector('.identity-update-spinner'), 'an inline spinner');
    assert.equal(tile(dom).disabled, true);

    answer();
    await settle();
    assert.ok(panel(dom), 'the panel is still open after the result');
    assert.match(tile(dom).textContent, /Software update available/);
    assert.match(tile(dom).textContent, /2 commits behind/);
  });

  it('auto_check off: a check that finds nothing says up to date', async () => {
    const current = Object.assign({}, BASE, { auto_check: false, fetched: true, behind: 0,
      can_update: false, checked_at: '2026-09-27T14:05:00Z' });
    const { dom, ind } = boot(Object.assign({}, BASE, { auto_check: false, behind: 0, can_update: false, checked_at: null }), {
      'GET /api/software/update-status': current,
    });
    await openPanel(dom, ind);
    assert.match(tile(dom).textContent, /Not checked yet/);
    tile(dom).click();
    await settle();
    assert.match(tile(dom).textContent, /Up to date as of/);
    assert.ok(tile(dom).querySelector('.identity-panel-action-detail--ok'));
  });

  it('auto_check off: a check that cannot reach GitHub offers a retry', async () => {
    const failed = Object.assign({}, BASE, { auto_check: false, fetched: false,
      error: 'fetch failed: Could not resolve host: github.com', behind: 0, can_update: false });
    const { dom, ind } = boot(Object.assign({}, BASE, { auto_check: false, behind: 0, can_update: false }), {
      'GET /api/software/update-status': failed,
    });
    await openPanel(dom, ind);
    tile(dom).click();
    await settle();
    assert.match(tile(dom).textContent, /Could not reach GitHub — click to try again/);
    assert.ok(tile(dom).querySelector('.identity-panel-action-detail--error'));
  });

  it('an automatic install is announced in the panel', async () => {
    const { dom, ind } = boot(Object.assign({}, BASE, { auto_check: true, auto_install: true, behind: 0,
      can_update: false, last_update: { automatic: true, at: '2026-09-27T14:02:05Z',
        from: '70288a6e74', to: 'a60361cd41', count: 3 } }));
    await openPanel(dom, ind);
    assert.equal(tile(dom), null);
    const notice = dom.window.document.querySelector('[data-testid="identity-software-auto-updated"]');
    assert.ok(notice);
    assert.match(notice.textContent, /Updated automatically to a60361c \(3 commits\)/);
  });

  it('clicking the update tile posts the update and reports the result', async () => {
    const { dom, ind, requests } = boot(Object.assign({}, BASE, { auto_check: true, behind: 3, can_update: true }), {
      'POST /api/software/update': { updated: true, from: '70288a6e74', to: 'a60361cd41', count: 3, deploy_changed: false },
    });
    await openPanel(dom, ind);
    tile(dom).click();
    await settle();
    assert.ok(requests.includes('POST /api/software/update'));
    const result = dom.window.document.querySelector('[data-testid="identity-software-result"]');
    assert.match(result.textContent, /Updated 3 commits \(70288a6→a60361c\)\. Reloading…/);
  });
});

describe('from the tap to the end of an update', () => {
  afterEach(() => { delete global.window; delete global.document; delete global.fetch; });

  it('stands at "Updating…" while nothing answers, and ends at "Up to date" by itself', async () => {
    const due = Object.assign({}, BASE, { auto_check: true, behind: 1, can_update: true, release: 'r26', at_tip: false });
    let current = due;
    const timers = [];
    const { dom, ind } = boot(null, {
      'GET /api/software/update-status?fetch=0': () => { if (!current) throw new Error('away'); return current; },
      'POST /api/software/update': () => { current = null; return { updated: false, started: true, id: 'u' }; },
    });
    const real = global.setTimeout;
    global.setTimeout = (fn, ms) => (ms === 4000 ? (timers.push(fn), 0) : real(fn, ms));
    try {
      await openPanel(dom, ind);
      assert.match(tile(dom).textContent, /Software update available/);
      tile(dom).click();
      await settle();
      assert.match(tile(dom).textContent, /Updating….*Looking for the new version/);
      assert.ok(tile(dom).disabled, 'a second tap starts nothing');
      timers.pop()(); await settle();                       // still away
      assert.match(tile(dom).textContent, /Updating…/);
      current = Object.assign({}, due, { doing: 'Starting the new version.' });
      timers.pop()(); await settle();
      assert.match(tile(dom).textContent, /Starting the new version/);
      current = Object.assign({}, due, { doing: null, went_wrong: null, behind: 0, can_update: false, at_tip: true });
      timers.pop()(); await settle();
      assert.match(tile(dom).textContent, /Up to date as of/);
      assert.equal(timers.length, 0, 'nobody asks on after the end');
    } finally { global.setTimeout = real; }
  });
});

describe('software update tile across openings', () => {
  afterEach(() => { delete global.window; delete global.document; delete global.fetch; });

  it('re-reads the cached status on every opening, so a changed preference shows', async () => {
    // S7 witness 2026-09-28: a tab open since an earlier check kept the old
    // status; after auto_check was switched off the reopened menu had no tile.
    let current = Object.assign({}, BASE, { auto_check: true, behind: 0, can_update: false });
    const { dom, ind, requests } = boot(null, {
      'GET /api/software/update-status?fetch=0': () => current,
    });
    await openPanel(dom, ind);
    assert.equal(tile(dom), null, 'auto_check on, nothing pending: no tile');

    const trigger = () => dom.window.document.querySelector('[data-testid="identity-trigger"]');
    trigger().click();                  // close
    await settle();
    current = Object.assign({}, current, { auto_check: false, fetched: true, checked_at: '2026-09-28T01:13:40Z' });
    trigger().click();                  // reopen
    await settle();
    assert.ok(tile(dom), 'the check tile appears for the switched-off preference');
    assert.match(tile(dom).textContent, /Check for updates/);
    assert.ok(!requests.some((r) => r === 'GET /api/software/update-status'),
      'reopening still never issues the fetching request');
  });
});

describe('welcome software-update preference', () => {
  // Objects made inside the jsdom realm have its prototypes; compare plain copies.
  const plain = (o) => JSON.parse(JSON.stringify(o));
  function welcome(routes) {
    const dom = new JSDOM('<!DOCTYPE html><body></body>', { url: 'http://localhost/welcome', runScripts: 'outside-only' });
    const w = dom.window;
    const sent = [];
    w.fetch = function (url, opts) {
      const method = (opts && opts.method) || 'GET';
      sent.push({ method, url: String(url), body: opts && opts.body ? JSON.parse(opts.body) : null });
      const r = routes[method + ' ' + String(url)];
      const res = typeof r === 'function' ? r(opts) : r;
      return Promise.resolve(res || { ok: false, status: 404, json: () => Promise.resolve({}) });
    };
    w.eval(fs.readFileSync(WELCOME_JS, 'utf8'));
    return { app: w.welcomeApp(), sent };
  }
  const ok = (body) => ({ ok: true, status: 200, json: () => Promise.resolve(body) });

  it('defaults to check-and-notify on, install off, before and after loading', async () => {
    const { app } = welcome({ 'GET /api/software/preference': ok({ auto_check: true, auto_install: false, interval_minutes: 360 }) });
    assert.deepEqual(plain(app.updatePref), { auto_check: true, auto_install: false });
    await app.loadUpdatePref();
    assert.deepEqual(plain(app.updatePref), { auto_check: true, auto_install: false });
  });

  it('toggling a checkbox PUTs the preference', async () => {
    const { app, sent } = welcome({
      'PUT /api/software/preference': (opts) => ok(Object.assign({ auto_check: true, auto_install: false }, JSON.parse(opts.body))),
    });
    await app.saveUpdatePref({ auto_check: true, auto_install: true });
    const put = sent.find((s) => s.method === 'PUT');
    assert.deepEqual(plain(put.body), { auto_check: true, auto_install: true });
    assert.deepEqual(plain(app.updatePref), { auto_check: true, auto_install: true });
  });

  it('a failed save reverts and says so', async () => {
    const { app } = welcome({ 'PUT /api/software/preference': { ok: false, status: 503, json: () => Promise.resolve({}) } });
    await app.saveUpdatePref({ auto_check: false, auto_install: false });
    assert.deepEqual(plain(app.updatePref), { auto_check: true, auto_install: false });
    assert.match(app.updatePrefError, /^Couldn\u2019t save$/);
  });
});
