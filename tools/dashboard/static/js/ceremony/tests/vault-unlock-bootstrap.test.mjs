import assert from 'node:assert/strict';
import test from 'node:test';

import {
  ensurePersonalRootVault, wakeVault,
} from '../vault-unlock.js';
import { openRootAnchorEnvelope, rootGenerationSigned } from '../root-anchor.js';
import { signedPersonalInventory } from './signed-inventory.mjs';

// RFC 8032 test vector 1: a known Ed25519 seed and its public key.
const ROOT_SEED = Uint8Array.from(Buffer.from(
  '9d61b19deffd5a60ba844af492ec2cc4'
  + '4449c5697b326919703bac031cae7f60',
  'hex',
));
const ROOT_PUB = 'd75a980182b10ab7d54bfed3c964073a'
  + '0ee172f3daa62325af021a68f707511a';

function reply(status, value) {
  return {
    status,
    ok: status >= 200 && status < 300,
    async json() { return value; },
  };
}

test('first root-opening login creates the stable anchor and class automatically', async () => {
  const calls = [];
  let enrolledAnchor = null;
  let mintedClass = null;
  const fetchImpl = async (url, options = {}) => {
    const method = options.method || 'GET';
    calls.push([method, url]);
    if (method === 'GET' && url === '/api/identity/vault-anchors') {
      return reply(200, { anchors: [], classes: [] });
    }
    if (method === 'GET' && url === '/api/identity/personal') {
      return reply(200, { root_pub: ROOT_PUB });
    }
    if (method === 'POST' && url === '/api/identity/vault-anchors') {
      enrolledAnchor = JSON.parse(options.body).anchor;
      return reply(201, { anchor: enrolledAnchor });
    }
    if (method === 'POST' && url.endsWith('/classes')) {
      mintedClass = JSON.parse(options.body).policy_class;
      return reply(201, { policy_class: mintedClass });
    }
    throw new Error(`unexpected request ${method} ${url}`);
  };

  const result = await ensurePersonalRootVault({
    personalRootSeed: ROOT_SEED,
    fetchImpl,
    now: Date.parse('2026-08-24T08:00:00Z'),
  });
  // The browser minted the class and the personal root signed its generation.
  assert.equal(mintedClass.governance.anchor_id, 'personal-root-default');
  assert.equal(await rootGenerationSigned(mintedClass, ROOT_PUB), true);

  assert.deepEqual(result, { ready: true, created: true, reason: null });
  assert.equal(enrolledAnchor.anchor_id, 'personal-root-default');
  assert.equal(enrolledAnchor.root_pub, ROOT_PUB);
  const openedAnchorSeed = await openRootAnchorEnvelope(enrolledAnchor, ROOT_SEED);
  assert.equal(openedAnchorSeed.length, 32);
  openedAnchorSeed.fill(0);
  assert.deepEqual(calls, [
    ['GET', '/api/identity/vault-anchors'],
    ['GET', '/api/identity/personal'],
    ['POST', '/api/identity/vault-anchors'],
    ['POST', '/api/identity/vault-anchors/personal-root-default/classes'],
  ]);
});

test('later logins reuse the existing root-reachable class without writes', async () => {
  const calls = [];
  const fetchImpl = async (url, options = {}) => {
    calls.push([options.method || 'GET', url]);
    return reply(200, inventory);
  };
  const inventory = await signedPersonalInventory(ROOT_SEED, ROOT_PUB);

  const result = await ensurePersonalRootVault({
    personalRootSeed: ROOT_SEED,
    fetchImpl,
  });

  assert.deepEqual(result, { ready: true, created: false, reason: null });
  assert.deepEqual(calls, [['GET', '/api/identity/vault-anchors']]);
});

test('a partial bootstrap finishes the class without reopening or replacing the anchor', async () => {
  const calls = [];
  const [anchor] = (await signedPersonalInventory(ROOT_SEED, ROOT_PUB)).anchors;
  const fetchImpl = async (url, options = {}) => {
    const method = options.method || 'GET';
    calls.push([method, url]);
    if (method === 'GET') return reply(200, { anchors: [anchor], classes: [] });
    if (method === 'POST' && url.endsWith('/classes')) {
      return reply(201, { policy_class: { class_id: 'class-1' } });
    }
    throw new Error(`unexpected request ${method} ${url}`);
  };

  const result = await ensurePersonalRootVault({
    personalRootSeed: ROOT_SEED,
    fetchImpl,
  });
  assert.deepEqual(result, { ready: true, created: true, reason: null });
  assert.deepEqual(calls, [
    ['GET', '/api/identity/vault-anchors'],
    ['POST', '/api/identity/vault-anchors/personal-root-default/classes'],
  ]);
});

test('a legacy unsigned class gains a root-signed generation, never a signature on the old one', async () => {
  const inventory = await signedPersonalInventory(ROOT_SEED, ROOT_PUB);
  const legacy = inventory.classes[0];
  delete legacy.generations[0].root_signature;
  const calls = [];
  let appended = null;
  const fetchImpl = async (url, options = {}) => {
    const method = options.method || 'GET';
    calls.push([method, url]);
    if (method === 'GET') return reply(200, inventory);
    if (method === 'POST' && url.endsWith('/generations')) {
      appended = JSON.parse(options.body).generation;
      return reply(201, {});
    }
    throw new Error(`unexpected request ${method} ${url}`);
  };

  const result = await ensurePersonalRootVault({ personalRootSeed: ROOT_SEED, fetchImpl });
  assert.deepEqual(result, { ready: true, created: true, reason: null });
  assert.deepEqual(calls, [
    ['GET', '/api/identity/vault-anchors'],
    ['POST', '/api/identity/vault-anchors/personal-root-default/classes/'
      + legacy.class_id + '/generations'],
  ]);
  assert.notEqual(appended.gen_id, legacy.generations[0].gen_id);
  assert.notEqual(appended.sealing_public_key, legacy.generations[0].sealing_public_key);
  assert.equal(await rootGenerationSigned(
    { ...legacy, generations: [...legacy.generations, appended] }, ROOT_PUB), true);
});

test('warm-up uses decryption keys only', async () => {
  const handoffs = [];
  const inventory = await signedPersonalInventory(ROOT_SEED, ROOT_PUB);
  const fetchImpl = async (url, options = {}) => {
    if (url === '/api/identity/vault-anchors') return reply(200, inventory);
    if (url === '/api/identity/unlock/vault-keys' && options.method === 'POST') {
      handoffs.push(JSON.parse(options.body));
      return reply(200, { ok: true });
    }
    if (url === '/api/network/unlock-maintenance-report') return reply(200, {});
    throw new Error('Unexpected request, including any ledger call: '
      + (options.method || 'GET') + ' ' + url);
  };
  for (let i = 0; i < 2; i++) {
    const result = await wakeVault({ personalRootSeed: ROOT_SEED, fetchImpl });
    assert.equal(result.ready, true);
  }
  assert.deepEqual(handoffs[0], handoffs[1]);
  const handoff = handoffs[0];
  assert.equal(handoff.delegate_audited_private_key.length, 64);
  assert.equal(handoff.delegate_audited_public_key.length, 64);
  assert.equal('persona_kem_private_key' in handoff, false);
  assert.equal('delegate_signing_key' in handoff, false);
  assert.equal('kem_credential' in handoff, false);
});
