/**
 * Operator-controlled feature flags — Alpine.store('flags') + window.Autonomy.flags.
 *
 * Asks GET /api/feature-flags: the switches as the server itself reads them, from
 * the operator's personal store (tools/dashboard/feature_flags.py). Read as the
 * page's organization, a switch just written there would be missing. Who isn't the
 * operator gets none there and reads `dashboard.feature_flags#1` as an
 * organization may, via Schema.of('dashboard.feature_flags').
 * Live-invalidates on remote changes via Schema.prototype.onChange(),
 * which routes through the existing window.dashboardEvents.onSettingChanged
 * channel and re-dispatches as the page-local CustomEvent
 * 'autonomy:flag-changed' for any Alpine consumer to react to.
 *
 * No client-side cache beyond what Schema.of itself caches (proxy per
 * page lifetime). The store maintains a synchronous {name: bool} cache
 * populated on initial _load() so consumers can read flags reactively
 * inside Alpine x-show / :class bindings without awaiting on every render.
 *
 * Async API (use during first-load, not in render hot paths):
 *   await window.Autonomy.flags.get('voice.client_enabled')   // bool
 *   await window.Autonomy.flags.all()                         // {name: payload}
 *
 * Alpine sync API (use in templates after store has loaded):
 *   Alpine.store('flags').get('voice.client_enabled')         // bool
 *   Alpine.store('flags').isLoaded                            // bool
 *
 * Missing rows always read False. Schema validation rejects non-bool
 * `enabled` at write time; this module also defensively gates on
 * `=== true` so a corrupted row can't silently turn a feature on.
 *
 * Spec: graph://40dd9d7a-23a (S0).
 */
(function() {
  'use strict';

  var FEATURE_FLAGS_SET_ID = 'dashboard.feature_flags';
  var FEATURE_FLAGS_REVISION = 1;
  var CHANGE_EVENT = 'autonomy:flag-changed';
  var URL_ = '/api/feature-flags';
  // A page that slept (a phone's, in the background) may have missed a change.
  var AGAIN_MS = 60000;

  var _proxyPromise = null;
  var _onChangeUnsub = null;

  function _getProxy() {
    if (_proxyPromise) return _proxyPromise;
    if (typeof window === 'undefined' || !window.Schema || typeof window.Schema.of !== 'function') {
      return Promise.reject(new Error('feature-flags: Schema.of is unavailable'));
    }
    var attempt = window.Schema.of(FEATURE_FLAGS_SET_ID, { revision: FEATURE_FLAGS_REVISION });
    _proxyPromise = attempt;
    // Clear the cache on rejection so the next call retries Schema.of.
    // The identity check guards against a stale .catch from an earlier
    // failed attempt nuking a later successful proxy that's already
    // taken the cache slot.
    attempt.catch(function() {
      if (_proxyPromise === attempt) _proxyPromise = null;
    });
    return attempt;
  }

  function _bindOnChange(proxy) {
    if (_onChangeUnsub || typeof proxy.onChange !== 'function') return;
    _onChangeUnsub = proxy.onChange(function(evt) {
      if (typeof window === 'undefined' || typeof window.dispatchEvent !== 'function') return;
      var detail = evt || {};
      try {
        window.dispatchEvent(new CustomEvent(CHANGE_EVENT, { detail: detail }));
      } catch (err) {
        if (typeof console !== 'undefined' && console.warn) {
          console.warn('[feature-flags] dispatch failed:', err);
        }
      }
    });
  }

  // The switches as the server last told them: {name: {enabled}}. Null while it
  // has told nothing, or to somebody who isn't the operator.
  var _told = null;

  // Asks the server. What it says is what counts; when it says nothing (away,
  // locked, signed out), what it said before still does. Only a clear 403,
  // "not yours", and a page that was never told, lead to the organization's list.
  async function _fromServer() {
    var A = window.Autonomy, ask = A && typeof A.fetch === 'function' ? A.fetch : typeof fetch === 'function' ? fetch : null;
    if (!ask) return _told;
    try {
      var res = await ask(URL_, { credentials: 'same-origin' });
      if (res && res.status === 403) return (_told = null);
      var body = res && res.ok ? await res.json() : null;
      if (!body || !body.flags || typeof body.flags !== 'object') return _told;
      var out = {};
      Object.keys(body.flags).forEach(function(k) { out[k] = { enabled: body.flags[k] === true }; });
      return (_told = out);
    } catch (e) { return _told; }
  }

  async function _getFlag(name) {
    var proxy = await _getProxy();
    _bindOnChange(proxy);
    var all = await _fromServer();
    if (all) return !!all[name] && all[name].enabled === true;
    var row = await proxy.read(name);
    if (!row || !row.payload) return false;
    return row.payload.enabled === true;
  }

  async function _allFlags() {
    var proxy = await _getProxy();
    _bindOnChange(proxy);
    var all = await _fromServer();
    if (all) return all;
    var rows = await proxy.all();
    var out = {};
    if (!Array.isArray(rows)) return out;
    for (var i = 0; i < rows.length; i++) {
      var r = rows[i];
      if (r && r.key) out[r.key] = r.payload || {};
    }
    return out;
  }

  // ── window.Autonomy.flags facade ─────────────────────────────

  if (typeof window !== 'undefined') {
    window.Autonomy = window.Autonomy || {};
    window.Autonomy.flags = {
      get: _getFlag,
      all: _allFlags,
      // Test-only seam — clears the cached proxy promise so a fresh
      // Schema.of call lands the next time. Production code does not
      // need this; Schema.of already caches across the page lifetime.
      _resetForTests: function() {
        _proxyPromise = null; _told = null;
        if (_onChangeUnsub) { try { _onChangeUnsub(); } catch (_) {} }
        _onChangeUnsub = null;
      },
    };
  }

  // ── Alpine.store('flags') reactive sync cache ───────────────

  function _installAlpineStore() {
    if (typeof window === 'undefined' || !window.Alpine
        || typeof window.Alpine.store !== 'function') return;
    window.Alpine.store('flags', {
      _values: {},
      isLoaded: false,

      get: function(name) {
        return this._values[name] === true;
      },

      // *again*: asked once more, by a page that has the switches already. An
      // organization's list without an answer comes empty; then it keeps what it has.
      _load: async function(again) {
        var snap;
        try {
          snap = await _allFlags();
        } catch (err) {
          if (typeof console !== 'undefined' && console.warn) {
            console.warn('[feature-flags] store load failed:', err);
          }
          this.isLoaded = true;   // mark loaded even on failure so consumers don't stall
          return;
        }
        if (again && !Object.keys(snap).length) return;
        var next = {};
        for (var name in snap) {
          if (Object.prototype.hasOwnProperty.call(snap, name)) {
            next[name] = snap[name] && snap[name].enabled === true;
          }
        }
        this._values = next;
        this.isLoaded = true;
      },

      _refresh: function() {
        return this._load(true);
      },
    });
    // Kick the initial load asynchronously; consumers see isLoaded=false
    // until it resolves. Subsequent change events re-_load() the cache.
    window.Alpine.store('flags')._load();
    // Live-update listener: when any flag changes server-side, re-_load().
    window.addEventListener(CHANGE_EVENT, function() {
      var store = window.Alpine.store('flags');
      if (store && typeof store._refresh === 'function') store._refresh();
    });
    // Back in view: asked again, at most once a minute, and never while a
    // dictation runs, so that no box changes its shape under it.
    var asked = Date.now();
    document.addEventListener('visibilitychange', function() {
      var voice = window.Alpine.store('voice'), now = Date.now();
      if (document.hidden || now - asked < AGAIN_MS) return;
      if (voice && voice.captureStatus && voice.captureStatus !== 'absent') return;
      asked = now;
      window.Alpine.store('flags')._load(true);
    });
  }

  if (typeof document !== 'undefined' && typeof document.addEventListener === 'function') {
    document.addEventListener('alpine:init', _installAlpineStore);
  }
})();
