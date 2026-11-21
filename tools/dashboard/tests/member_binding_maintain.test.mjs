/* The root-ceremony 'binding' step (_maintainBinding) renews as a MEMBER when
 * this node holds no sealed organization root (auto-bs93h). Passkey unlock
 * and the serve-credential sweep reach renewal this way; the three-phase
 * sign-in reaches it through prepareRootMaintenance
 * (test_member_binding_renewal.py drives that one against the registry).
 *
 *   node --test tools/dashboard/tests/member_binding_maintain.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

globalThis.window = globalThis.window || { fetch: async () => { throw new Error('no network in this test'); } };
const realSetInterval = globalThis.setInterval;
globalThis.setInterval = (...args) => realSetInterval(...args).unref();
await import('../static/js/network-signon.mjs');
globalThis.setInterval = realSetInterval;
const session = window.AutonomyNetworkSession;
const { orgRootSteps, derivePersona, canonicalJson, domains } = session._internals;
const bindingStep = orgRootSteps.find(step => step.name === 'binding');

const ORG_UUID = '33333333-3333-4333-8333-333333333333';
const GENESIS = 'c3'.repeat(32);

function iso(secondsFromNow) {
  return new Date(Date.now() + secondsFromNow * 1000).toISOString().replace(/\.\d+Z$/, 'Z');
}

async function run({ daysLeft, orgKey = null, genesisId = GENESIS }) {
  const posts = [];
  await session.configure({
    storage: { getSession: async () => null, putSession: async () => {}, clearSession: async () => {},
      getSubjectId: async () => null, setSubjectId: async () => {} },
    transport: { fetch: async (url, options) => {
      if (url.startsWith('/api/network/org-key')) {
        return orgKey ? { ok: true, status: 200, json: async () => orgKey }
          : { ok: false, status: 404, json: async () => ({ error: 'no network org key configured' }) };
      }
      posts.push({ url, body: JSON.parse(options.body) });
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    } },
  });
  const seed = webcrypto.getRandomValues(new Uint8Array(32));
  const binding = { org_uuid: ORG_UUID, root_pub: 'ab'.repeat(32), registry_url: 'https://registry.test',
    binding_expires_at: iso(daysLeft * 86400), recovery_policy: { mode: 'none' } };
  const result = await bindingStep.run({ slug: 'netorg', binding, seed: new Uint8Array(seed), genesisId });
  return { result, posts, seed };
}

async function verify(pubHex, sigHex, bytes) {
  const key = await webcrypto.subtle.importKey('raw', Buffer.from(pubHex, 'hex'), { name: 'Ed25519' }, false, ['verify']);
  return webcrypto.subtle.verify('Ed25519', key, Buffer.from(sigHex, 'hex'), bytes);
}

test('a member node inside the window renews with a persona-certified key', async () => {
  const { result, posts, seed } = await run({ daysLeft: 10 });
  assert.equal(result.action, 'renewed');
  assert.equal(result.rootOpened, false);
  assert.equal(posts.length, 1);
  assert.equal(posts[0].url, '/api/network/renew?org=netorg');
  const envelope = posts[0].body.envelope;
  const cert = JSON.parse(envelope.cert);
  const persona = await derivePersona(seed, GENESIS);
  assert.deepEqual(cert.subject, { kind: 'persona', id: persona.publicHex });
  assert.equal(cert.child_pub, envelope.signer);
  assert.equal(cert.org, ORG_UUID);
  const { sig, ...unsigned } = cert;
  const enc = new TextEncoder();
  assert.ok(await verify(persona.publicHex, sig, enc.encode(domains.cert + canonicalJson(unsigned))),
    'the persona signed the certificate');
  const signingInput = enc.encode(domains.request + canonicalJson({ v: 1, method: 'POST',
    path: '/v1/orgs/' + ORG_UUID + '/renew', ts: envelope.ts, signer: envelope.signer, payload: {} }));
  assert.ok(await verify(envelope.signer, envelope.sig, signingInput), 'the certified key signed the renewal');
});

test('a member node outside the window does nothing', async () => {
  const { result, posts } = await run({ daysLeft: 25 });
  assert.equal(result.action, 'current');
  assert.equal(posts.length, 0);
});

test('a member node leaves a lapsed binding alone', async () => {
  const { result, posts } = await run({ daysLeft: -1 });
  assert.equal(result.action, 'no-sealed-org-key');
  assert.equal(posts.length, 0);
});

test('without a genesis id there is no persona to renew with', async () => {
  const { result, posts } = await run({ daysLeft: 10, genesisId: null });
  assert.equal(result.action, 'no-sealed-org-key');
  assert.equal(posts.length, 0);
});
