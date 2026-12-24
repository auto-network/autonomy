/**
 * S0 — Browser-facing live-update test for the feature-flags Alpine store.
 *
 * Loads tools/dashboard/static/js/lib/feature-flags.js in a vm sandbox
 * with a stubbed Schema.of + Alpine, then exercises:
 *
 *   1. window.Autonomy.flags.get / .all delegate to Schema.of(...).read/all.
 *   2. Strict `=== true` gate on `enabled` so non-bool truthy never reads true.
 *   3. Alpine.store('flags')._load() populates a sync cache from .all().
 *   4. store.get(name) returns false until _load resolves, then the cached bool.
 *   5. Dispatching 'autonomy:flag-changed' triggers _refresh which re-loads.
 *   6. onChange callback registered via Schema.prototype.onChange dispatches
 *      'autonomy:flag-changed' with the change event detail.
 *
 * Spec: graph://40dd9d7a-23a (S0).
 * Run: node --test tools/dashboard/tests/test_feature_flags_store.js
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const FF_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/feature-flags.js');

function flush() {
  return new Promise((resolve) => setImmediate(resolve));
}

function makeHarness(rows) {
  // rows: {key: {enabled: bool, description: str, owner: str}}
  let onChangeCb = null;
  const proxy = {
    set_id: 'dashboard.feature_flags',
    read: async function(key) {
      if (!Object.prototype.hasOwnProperty.call(rows, key)) return null;
      return { key, payload: rows[key] };
    },
    all: async function() {
      const out = [];
      for (const k of Object.keys(rows)) out.push({ key: k, payload: rows[k] });
      return out;
    },
    onChange: function(cb) {
      onChangeCb = cb;
      return function() { onChangeCb = null; };
    },
  };

  const stores = {};
  const winListeners = {};
  const docListeners = {};

  const document = {
    addEventListener(name, cb) {
      (docListeners[name] ||= []).push(cb);
    },
  };

  const windowObj = {
    Schema: {
      of: async function(setId, opts) {
        assert.equal(setId, 'dashboard.feature_flags');
        // Cross-context objects don't reference-equal; check the field.
        assert.equal(opts && opts.revision, 1);
        return proxy;
      },
    },
    Alpine: {
      store(name, value) {
        if (value !== undefined) stores[name] = value;
        return stores[name];
      },
    },
    Autonomy: undefined,
    addEventListener(name, cb) {
      (winListeners[name] ||= []).push(cb);
    },
    dispatchEvent(evt) {
      const cbs = winListeners[evt.type] || [];
      for (const cb of cbs) cb(evt);
      return true;
    },
    CustomEvent: function(type, init) {
      this.type = type;
      this.detail = (init && init.detail) || null;
    },
    console: console,
  };
  windowObj.window = windowObj;

  // Fire the change event via the proxy's onChange (the way schemas.js does).
  function fireSettingChanged(detail) {
    if (typeof onChangeCb === 'function') onChangeCb(detail);
  }

  // Fire alpine:init (the way the document does on Alpine boot).
  function fireAlpineInit() {
    const cbs = docListeners['alpine:init'] || [];
    for (const cb of cbs) cb();
  }

  // The module body uses bare `CustomEvent` (browser-global). In vm
  // sandboxes, only properties on the sandbox object are globals — so
  // mirror it there as well as on windowObj.
  function CustomEventCtor(type, init) {
    this.type = type;
    this.detail = (init && init.detail) || null;
  }
  windowObj.CustomEvent = CustomEventCtor;

  const sandbox = {
    window: windowObj,
    document,
    console,
    setTimeout, setImmediate, clearTimeout, clearImmediate,
    Promise,
    CustomEvent: CustomEventCtor,
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(FF_JS, 'utf8'), sandbox, { filename: 'feature-flags.js' });

  return {
    sandbox,
    window: windowObj,
    document,
    stores,
    fireSettingChanged,
    fireAlpineInit,
    fireDocument(name) { for (const cb of docListeners[name] || []) cb(); },
    winListeners,
  };
}


describe('window.Autonomy.flags async API', () => {
  it('get() returns true for an enabled flag', async () => {
    const h = makeHarness({ 'voice.client_enabled': { enabled: true, description: 'x', owner: 'S5' } });
    assert.equal(await h.window.Autonomy.flags.get('voice.client_enabled'), true);
  });

  it('get() returns false for a disabled flag', async () => {
    const h = makeHarness({ 'voice.pipe_enabled': { enabled: false, description: 'x', owner: 'S3' } });
    assert.equal(await h.window.Autonomy.flags.get('voice.pipe_enabled'), false);
  });

  it('get() returns false for an absent flag', async () => {
    const h = makeHarness({});
    assert.equal(await h.window.Autonomy.flags.get('not.set'), false);
  });

  it('get() gates strictly on `=== true` (truthy non-bool returns false)', async () => {
    const h = makeHarness({ 'voice.corrupted': { enabled: 1, description: 'x', owner: 'x' } });
    assert.equal(await h.window.Autonomy.flags.get('voice.corrupted'), false);
  });

  it('all() returns {name: payload} for every row', async () => {
    const h = makeHarness({
      'a': { enabled: true, description: 'A', owner: 'S0' },
      'b': { enabled: false, description: 'B', owner: 'S0' },
    });
    const snap = await h.window.Autonomy.flags.all();
    // Sandbox-context objects compare by JSON round-trip to avoid the
    // cross-realm reference-equality check that strict deepEqual does.
    assert.equal(
      JSON.stringify(snap),
      JSON.stringify({
        'a': { enabled: true, description: 'A', owner: 'S0' },
        'b': { enabled: false, description: 'B', owner: 'S0' },
      }),
    );
  });
});


describe('Alpine.store("flags") sync cache + live update', () => {
  it('store.get() returns false before _load resolves', async () => {
    const h = makeHarness({ 'voice.client_enabled': { enabled: true, description: 'x', owner: 'S5' } });
    h.fireAlpineInit();
    // _load() is async; before flush, the synchronous read still returns false.
    const store = h.stores.flags;
    assert.equal(store.isLoaded, false);
    assert.equal(store.get('voice.client_enabled'), false);
  });

  it('store.get() returns the cached bool after _load resolves', async () => {
    const h = makeHarness({
      'voice.client_enabled': { enabled: true, description: 'x', owner: 'S5' },
      'voice.pipe_enabled': { enabled: false, description: 'x', owner: 'S3' },
    });
    h.fireAlpineInit();
    await flush();
    await flush();
    const store = h.stores.flags;
    assert.equal(store.isLoaded, true);
    assert.equal(store.get('voice.client_enabled'), true);
    assert.equal(store.get('voice.pipe_enabled'), false);
    assert.equal(store.get('not.set'), false);
  });

  it('autonomy:flag-changed event triggers _refresh which re-reads', async () => {
    const rows = { 'voice.client_enabled': { enabled: false, description: 'x', owner: 'S5' } };
    const h = makeHarness(rows);
    h.fireAlpineInit();
    await flush(); await flush();
    const store = h.stores.flags;
    assert.equal(store.get('voice.client_enabled'), false);

    // Flip the row server-side; fire the change event the way schemas.js would.
    rows['voice.client_enabled'].enabled = true;
    h.fireSettingChanged({ key: 'voice.client_enabled' });
    // The onChange handler dispatches autonomy:flag-changed which triggers _refresh.
    await flush(); await flush();

    assert.equal(store.get('voice.client_enabled'), true);
  });

  it('onChange dispatches autonomy:flag-changed with the event detail', async () => {
    const h = makeHarness({ 'voice.client_enabled': { enabled: true, description: 'x', owner: 'S5' } });
    // Manually trigger the proxy registration by reading once via the async API
    // (which calls _bindOnChange under the hood).
    await h.window.Autonomy.flags.get('voice.client_enabled');

    const seen = [];
    h.window.addEventListener('autonomy:flag-changed', (evt) => seen.push(evt.detail));

    h.fireSettingChanged({ key: 'voice.client_enabled', flipped: true });
    await flush();

    assert.equal(seen.length, 1);
    assert.deepEqual(seen[0], { key: 'voice.client_enabled', flipped: true });
  });

  it('_getProxy retries Schema.of after a transient failure (regression for codex F1)', async () => {
    const rows = { 'voice.client_enabled': { enabled: true, description: 'x', owner: 'S5' } };
    const h = makeHarness(rows);

    let calls = 0;
    h.window.Schema.of = async function(setId, opts) {
      calls++;
      if (calls === 1) throw new Error('transient');
      return {
        set_id: setId,
        read: async function(k) {
          if (!Object.prototype.hasOwnProperty.call(rows, k)) return null;
          return { key: k, payload: rows[k] };
        },
        all: async function() {
          return Object.keys(rows).map(function(k) { return { key: k, payload: rows[k] }; });
        },
        onChange: function() { return function() {}; },
      };
    };
    h.window.Autonomy.flags._resetForTests();

    // First call: rejects (Schema.of throws).
    let firstErr = null;
    try { await h.window.Autonomy.flags.get('voice.client_enabled'); }
    catch (e) { firstErr = e; }
    assert.ok(firstErr, 'first call must reject');
    assert.equal(calls, 1);

    // Wait for the .catch handler to clear the cached rejected promise.
    await flush(); await flush();

    // Second call: succeeds (Schema.of returns the fresh proxy).
    const result = await h.window.Autonomy.flags.get('voice.client_enabled');
    assert.equal(result, true);
    assert.equal(calls, 2, 'Schema.of must be called a second time after the failure clears');
  });

  it('store._load survives an underlying fetch failure without stalling consumers', async () => {
    const h = makeHarness({});
    // Replace Schema.of to throw.
    h.window.Schema.of = async () => { throw new Error('synthetic'); };
    h.window.Autonomy.flags._resetForTests();
    h.fireAlpineInit();
    await flush(); await flush();
    const store = h.stores.flags;
    assert.equal(store.isLoaded, true);   // marked loaded even on failure
    assert.equal(store.get('voice.client_enabled'), false);
  });

  // The server's own reader, and the way back into view.
  function served(h, answers) {
    const asked = [];
    h.window.Autonomy.fetch = async (url) => { asked.push(url); const a = answers.shift(); if (!a) throw new Error('away'); return typeof a === 'number' ? { ok: false, status: a, json: async () => ({}) } : { ok: true, status: 200, json: async () => a }; };
    return asked;
  }

  it('takes the switches as the server reads them, and nothing else', async () => {
    const h = makeHarness({ 'voice.client_enabled': { enabled: false } });
    const asked = served(h, [{ flags: { 'voice.client_enabled': true, 'front_page.words_wide': true, 'x.off': false } }]);
    h.fireAlpineInit(); await flush(); await flush(); await flush();
    assert.deepEqual(asked, ['/api/feature-flags']);
    assert.equal(h.stores.flags.get('front_page.words_wide'), true);
    assert.equal(h.stores.flags.get('voice.client_enabled'), true);
    assert.equal(h.stores.flags.get('x.off'), false);
  });

  it('who is not the operator reads what the organization shows, as before', async () => {
    const h = makeHarness({ 'voice.client_enabled': { enabled: true } });
    served(h, [403]);
    h.fireAlpineInit(); await flush(); await flush(); await flush();
    assert.equal(h.stores.flags.get('voice.client_enabled'), true);
  });

  it('without an answer, or with an error, it keeps what the server said, also after a change', async () => {
    // The organization's list has the voice switch alone: read in the server's place, it would put the other one off.
    const h = makeHarness({ 'voice.client_enabled': { enabled: true } }), on = { flags: { 'voice.client_enabled': true, 'front_page.words_wide': true } };
    served(h, [on, null, 503, 401, on, 403]);
    h.fireAlpineInit(); await flush(); await flush(); await flush();
    const wide = async () => { h.fireSettingChanged({ key: 'x' }); await flush(); await flush(); await flush(); await flush(); return h.stores.flags.get('front_page.words_wide'); };
    assert.equal(await wide(), true); assert.equal(await wide(), true); assert.equal(await wide(), true);
    assert.equal(await h.window.Autonomy.flags.get('front_page.words_wide'), true);
    assert.equal(await wide(), false);                  // 403: not theirs any more
    assert.equal(h.stores.flags.get('voice.client_enabled'), true);
  });

  it('a first question without an answer: the organization\'s list, and the server\'s when it answers', async () => {
    const h = makeHarness({ 'voice.client_enabled': { enabled: true } });
    served(h, [null, { flags: { 'voice.client_enabled': true, 'front_page.words_wide': true } }]);
    h.fireAlpineInit(); await flush(); await flush(); await flush();
    assert.equal(h.stores.flags.get('voice.client_enabled'), true); assert.equal(h.stores.flags.get('front_page.words_wide'), false);
    h.fireSettingChanged({ key: 'x' }); await flush(); await flush(); await flush(); await flush();
    assert.equal(h.stores.flags.get('front_page.words_wide'), true);
  });

  it('back in view it asks again: once a minute, not during a dictation, and keeps what it has', async () => {
    const h = makeHarness({ 'voice.client_enabled': { enabled: true } }), on = { flags: { 'voice.client_enabled': true } };
    const asked = served(h, [on, { flags: { 'voice.client_enabled': true, 'a.new': true } }, null]);
    const real = h.sandbox.Date = class extends Date { static now() { return real.at; } }; real.at = 1e6;
    h.fireAlpineInit(); await flush(); await flush(); await flush();
    const back = async (ms, capture) => { real.at += ms; h.stores.voice = { captureStatus: capture }; h.document.hidden = false; h.fireDocument('visibilitychange'); await flush(); await flush(); await flush(); await flush(); };
    await back(30000, 'absent'); assert.equal(asked.length, 1);
    await back(40000, 'live'); assert.equal(asked.length, 1);
    await back(1000, 'absent'); assert.equal(asked.length, 2); assert.equal(h.stores.flags.get('a.new'), true);
    await back(61000, 'absent'); assert.equal(asked.length, 3);
    assert.equal(h.stores.flags.get('a.new'), true); assert.equal(h.stores.flags.get('voice.client_enabled'), true);
  });
});
