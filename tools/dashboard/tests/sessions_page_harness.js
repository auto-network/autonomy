/**
 * Shared harness: evaluate static/js/pages/sessions.js in a bare vm sandbox
 * and hand back the Alpine sessionsPage component for direct unit testing.
 */
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const SESSIONS_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/pages/sessions.js');
// Loaded before sessions.js, as base.html loads it: the page reads
// window.Autonomy.lifecycle (machineTitle's unreachableText, the inline actions).
const LIFECYCLE_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/lifecycle.js');
// Loaded before sessions.js too: the chooser's meters (MachineMeter).
const METER_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/meter.js');
const SESSIONS_HTML = path.join(REPO_ROOT, 'tools/dashboard/templates/pages/sessions.html');

function makeLocalStorage() {
  const values = {};
  return {
    getItem(key) { return Object.prototype.hasOwnProperty.call(values, key) ? values[key] : null; },
    setItem(key, value) { values[key] = String(value); },
  };
}

function makeSessionsPage(overrides) {
  overrides = overrides || {};
  const listeners = {};
  const components = {};
  const localStorage = makeLocalStorage();
  const document = {
    body: { classList: { add() {}, remove() {} } },
    addEventListener(name, callback) { (listeners[name] ||= []).push(callback); },
    removeEventListener() {},
    getElementById() { return null; },
  };
  // Alpine's stores, by name: Alpine.store(name, value) sets, store(name) reads.
  const stores = {};
  const Alpine = {
    data(name, factory) { components[name] = factory; },
    store(name, value) {
      if (arguments.length > 1) { stores[name] = value; return undefined; }
      return stores[name];
    },
  };
  const window = {
    SessionStats: {
      turnsStr() {}, ctxStr() {}, idleStr() {}, ctxWarn() {}, recencyColor() {},
    },
    addEventListener(name, callback) { (listeners[name] ||= []).push(callback); },
    removeEventListener() {},
    dispatchEvent(event) {
      (listeners[event && event.type] || []).forEach((callback) => callback(event));
      return true;
    },
  };
  const sandbox = Object.assign({
    window, document, Alpine, localStorage,
    console, fetch() {}, setTimeout, clearTimeout, setInterval, clearInterval,
    Date, Math, Object, Array, JSON, URLSearchParams, encodeURIComponent,
  }, overrides);
  window.localStorage = localStorage;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(LIFECYCLE_JS, 'utf8'), sandbox, { filename: LIFECYCLE_JS });
  vm.runInContext(fs.readFileSync(METER_JS, 'utf8'), sandbox, { filename: METER_JS });
  vm.runInContext(fs.readFileSync(SESSIONS_JS, 'utf8'), sandbox, { filename: SESSIONS_JS });
  (listeners['alpine:init'] || []).forEach((callback) => callback());
  const page = components.sessionsPage();
  // The sandbox window, for tests that stub page globals (actionSheet, ...).
  Object.defineProperty(page, '__window', { value: window });
  Object.defineProperty(page, '__document', { value: sandbox.document });
  // The sandbox's Alpine stores, for tests that seed one ('sessions', ...).
  Object.defineProperty(page, '__stores', { value: stores });
  // The page mounted once more in the same app, as after a visit to a session.
  Object.defineProperty(page, '__again', { value: () => components.sessionsPage() });
  return page;
}

module.exports = { REPO_ROOT, SESSIONS_JS, SESSIONS_HTML, makeSessionsPage };
