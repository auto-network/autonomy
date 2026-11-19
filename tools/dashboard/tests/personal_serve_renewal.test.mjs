/* The personal scope renews its serving credential by the one renewal rule
 * (serve_cert_requirement's ``required``), not only once it has expired.
 *
 * Before this, prepareRootMaintenance re-minted the personal serve-cert only
 * when ``status !== 'ok'``: a credential inside its renewal window still reads
 * ``ok``, so every unlock skipped it and it died (Home, 2026-11-19 14:37 UTC).
 *
 *   node --test tools/dashboard/tests/personal_serve_renewal.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

globalThis.window = globalThis.window || { fetch: async () => { throw new Error('no network in this test'); } };
// The module's 30 s session watchdog starts whenever ``window`` exists; unref
// it so the test process can exit.
const realSetInterval = globalThis.setInterval;
globalThis.setInterval = (...args) => realSetInterval(...args).unref();
await import('../static/js/network-signon.mjs');
globalThis.setInterval = realSetInterval;
const { prepareRootMaintenance } = window.AutonomyNetworkSession._internals;

async function runtime() {
  const seed = webcrypto.getRandomValues(new Uint8Array(32));
  return { seed, runtime: { enabled: true, serves: true, org_uuid: '7d1c0d1e-0000-4000-8000-000000000001',
    personal_org_uuid: '7d1c0d1e-0000-4000-8000-000000000001', personal_root_pub: 'ab'.repeat(32) } };
}

async function steps(personalServe) {
  const { seed, runtime: rt } = await runtime();
  const posts = await prepareRootMaintenance(seed, [], rt, personalServe);
  return posts.map(post => post.error ? post.step + ':error:' + post.error : post.step);
}

test('a valid personal credential inside its renewal window is renewed', async () => {
  assert.ok((await steps({ status: 'ok', required: true })).includes('serve-cert'));
});

test('a valid personal credential outside the window is left alone', async () => {
  assert.ok(!(await steps({ status: 'ok', required: false })).includes('serve-cert'));
});

test('an expired personal credential is renewed', async () => {
  assert.ok((await steps({ status: 'expired', required: true })).includes('serve-cert'));
});
