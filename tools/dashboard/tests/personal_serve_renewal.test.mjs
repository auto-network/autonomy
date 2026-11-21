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

// auto-4xgyi: a founder's sign-on after the org's registration lapsed posted
// the reclaim (register) AFTER that org's checkpoint and serving credential,
// which the registry refuses while the binding is expired: the reclaim
// worked, this sign-on's serve-cert was still refused, and recovery took a
// second sign-on. The binding comes first. A live binding outside its
// renewal window posts no binding at all.
test('an expired registration is reclaimed before the organization’s serving credential', async () => {
  const { generateSealedOrgRoot } = await import('../static/js/ceremony/founding.js');
  const seed = webcrypto.getRandomValues(new Uint8Array(32));
  const { sealedOrgKey, rootPub } = await generateSealedOrgRoot({ personalRootSeed: seed });
  const iso = s => new Date(s * 1000).toISOString().replace(/\.\d{3}Z$/, 'Z');
  const entry = (slug, expiresS) => ({ slug, genesis_id: 'c'.repeat(64),
    org_uuid: '7d1c0d1e-0000-4000-8000-0000000000aa', root_pub: rootPub,
    binding_expires_at: iso(expiresS), recovery_policy: { mode: 'none' },
    org_key: sealedOrgKey, checkpoint_work: null, serve_cert: { required: true } });
  const now = Math.floor(Date.now() / 1000);
  const posts = await prepareRootMaintenance(seed,
    [entry('boatlore', now - 86400), entry('live', now + 90 * 86400)], null, null);
  const order = posts.map(p => `${p.step}@${p.org}` + (p.error ? ':error' : ''));
  assert.deepEqual(order.filter(o => o.endsWith('@boatlore')), ['binding@boatlore', 'serve-cert@boatlore'], order.join(' '));
  assert.equal(posts.find(p => p.step === 'binding' && p.org === 'boatlore').url, '/api/network/register');
  assert.deepEqual(order.filter(o => o.endsWith('@live')), ['serve-cert@live'], order.join(' '));
});
