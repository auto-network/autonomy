// A failed vault wake must be VISIBLE (auto-uhdxm). The 2026-09-06 incident:
// wakeVault's failure reasons were returned and dropped by every caller, so a
// completed sign-in with a dead vault left no trace anywhere. wakeVault now
// reports its own outcome centrally: console.error, a ceremony-error POST,
// and a sessionStorage message the shell renders. A refused key hand-off is
// visible; personal warm-up no longer consults an authority ledger.
import assert from 'node:assert/strict';
import test from 'node:test';

import { wakeVault } from '../vault-unlock.js';
import { signedPersonalInventory } from './signed-inventory.mjs';
import {
  STEP_FAILURES_STORAGE_KEY,
  failureMessages,
} from '../step-report.js';

// Each entry is {step, org, reason, message} (auto-2msul): the message is
// what the shell renders.
function storedCodes(storage) {
  const raw = storage.getItem(STEP_FAILURES_STORAGE_KEY);
  const failures = raw ? JSON.parse(raw) : {};
  return Object.fromEntries(Object.entries(failures).map(
    ([entry, value]) => [entry, value.messages.map(m => m.code)]));
}

const ROOT_SEED = Uint8Array.from(Buffer.from(
  '9d61b19deffd5a60ba844af492ec2cc4'
  + '4449c5697b326919703bac031cae7f60',
  'hex',
));

function reply(status, value) {
  return {
    status,
    ok: status >= 200 && status < 300,
    async json() { return value; },
  };
}

function fakeSessionStorage() {
  const items = new Map();
  return {
    items,
    getItem(k) { return items.has(k) ? items.get(k) : null; },
    setItem(k, v) { items.set(k, String(v)); },
    removeItem(k) { items.delete(k); },
  };
}

// Anchor inventory answering "ready, nothing to create" so wakeVault reaches
// the key hand-off with minimal stubbing.
const READY_INVENTORY = await signedPersonalInventory(ROOT_SEED,
  'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a');

function handoffFetch(handoffStatus, captured) {
  return async (url, options = {}) => {
    const method = options.method || 'GET';
    captured.push([method, url, options.body || null]);
    if (url === '/api/identity/vault-anchors') return reply(200, READY_INVENTORY);
    if (method === 'POST' && url === '/api/identity/unlock/vault-keys') {
      return reply(handoffStatus, {});
    }
    if (url === '/api/identity/ceremony-error') return reply(200, { ok: true });
    throw new Error(`unexpected request ${method} ${url}`);
  };
}

test('a refused key hand-off surfaces in all three channels', async () => {
  const storage = fakeSessionStorage();
  globalThis.sessionStorage = storage;
  const errors = [];
  const origError = console.error;
  console.error = (...args) => errors.push(args.join(' '));
  try {
    const captured = [];
    const result = await wakeVault({
      personalRootSeed: ROOT_SEED,
      fetchImpl: handoffFetch(409, captured),
    });
    assert.equal(result.ready, false);
    assert.equal(result.reason, 'vault-keys-409');

    // 1. The shell notice names the refused key hand-off.
    assert.deepEqual(storedCodes(storage)['vault-wake'],
      ['step.vault-wake', 'reason.vault-keys', 'consequence.vault-wake']);
    // 2. The console.
    assert.ok(errors.some((line) => line.includes('vault-keys-409')));
    // 3. The capped client-error log.
    const report = captured.find(([, url]) => url === '/api/identity/ceremony-error');
    assert.ok(report, 'ceremony-error POST must fire');
    const body = JSON.parse(report[2]);
    assert.equal(body.ceremony, 'vault-wake');
    assert.equal(body.action, 'vault-keys-409');
  } finally {
    console.error = origError;
    delete globalThis.sessionStorage;
  }
});

test('reporting failures never break the wake result', async () => {
  // No sessionStorage at all, and the ceremony-error POST itself fails:
  // the caller still gets the honest result.
  const fetchImpl = async (url, options = {}) => {
    if (url === '/api/identity/vault-anchors') return reply(200, READY_INVENTORY);
    if (options.method === 'POST' && url === '/api/identity/unlock/vault-keys') {
      return reply(500, {});
    }
    if (url === '/api/identity/ceremony-error') throw new Error('offline');
    throw new Error(`unexpected request ${url}`);
  };
  const origError = console.error;
  console.error = () => {};
  try {
    const result = await wakeVault({
      personalRootSeed: ROOT_SEED, fetchImpl,
    });
    assert.deepEqual(
      { ready: result.ready, reason: result.reason },
      { ready: false, reason: 'vault-keys-500' },
    );
  } finally {
    console.error = origError;
  }
});

test('every vault-wake gate maps to its cause sentence', () => {
  for (const [reason, code] of [
    ['anchor-inventory-503', 'reason.anchor-inventory'],
    ['personal-root-500', 'reason.personal-root'],
    ['personal-root-public-key', 'reason.personal-root-public-key'],
    ['anchor-race-409', 'reason.anchor-race'],
    ['anchor-enroll-400', 'reason.anchor-enroll'],
    ['root-class-500', 'reason.root-class'],
    ['vault-keys-400', 'reason.vault-keys'],
    ['something-unmapped', 'reason.unrecognized'],
  ]) {
    assert.deepEqual(failureMessages('vault-wake', reason).map(m => m.code),
      ['step.vault-wake', code, 'consequence.vault-wake']);
  }
});
