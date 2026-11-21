// prepareRootMaintenance is exported for Node callers (auto-sb3dk): a driver
// with no window hands it to signon-phases.prepareSignon as
// { _internals: { prepareRootMaintenance } }, and it must be the very function
// the browser reaches through window.AutonomyNetworkSession._internals.
import assert from 'node:assert/strict';
import { test } from 'node:test';

// The module's expiry watchdog runs a 30 s setInterval whenever window exists;
// unref it so the test process can exit.
const setIntervalImpl = globalThis.setInterval;
globalThis.setInterval = (...args) => setIntervalImpl(...args).unref();

// A bare window, so the IIFE also publishes the browser globals to compare
// against. configure() only stores the adapters; nothing touches IndexedDB.
globalThis.window = { fetch: () => Promise.reject(new Error('no network in this test')) };
const signon = await import('../../network-signon.mjs');

test('the module exports prepareRootMaintenance as a function', () => {
  assert.equal(typeof signon.prepareRootMaintenance, 'function');
});

test('the export is the function behind the browser session internals', () => {
  assert.equal(signon.prepareRootMaintenance,
    globalThis.window.AutonomyNetworkSession._internals.prepareRootMaintenance);
});
