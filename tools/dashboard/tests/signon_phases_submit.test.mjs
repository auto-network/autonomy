/* submitSignon must not turn a post-cookie handoff failure into a failed
 * sign-in.
 *
 * By the time submitSignon runs, the credential POST has already minted the
 * session cookie: the operator IS signed in. What follows — the vault-keys
 * handoff and the fleet runtime post — are maintenance that can fail for
 * reasons unrelated to the operator's credential (a stale delegate, a
 * connector that is down, a roster mismatch). Today submitSignon rethrows
 * both, every ceremony awaits it bare, the failure handler renders an error,
 * the redirect never runs, and `finally` nulls the prepared keys so nothing
 * can be retried. Before fa760a61 the vault wake was wrapped and logged.
 *
 * Expected: submitSignon RESOLVES with the report naming the failed step;
 * only the caller decides what a failed maintenance step means.
 *
 *   node --test tools/dashboard/tests/signon_phases_submit.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';

import { submitSignon } from '../static/js/ceremony/signon-phases.js';
import { prepareVault, deriveAuditedRecipient, submitVault } from '../static/js/ceremony/vault-unlock.js';
import {
  deriveOrgPersonaClassRecipient, openRootAnchorEnvelope, resolveOrgPersonaAnchor,
  rootGenerationSigned,
} from '../static/js/ceremony/root-anchor.js';
import { importEd25519RootSigningKey } from '../static/js/ceremony/primitives.js';
import { deriveKemSeed } from '../static/js/ceremony/founding.js';
import { deriveEncapsulationKeypair } from '../static/js/ceremony/primitives.js';
import { derivePersona } from '../static/js/ceremony/ledger-event.js';
import { signedPersonalInventory } from '../static/js/ceremony/tests/signed-inventory.mjs';

function reply(status, body) {
  return { ok: status < 400, status, json: async () => body };
}

function fetchWhere(rules) {
  const calls = [];
  const impl = async (url, options = {}) => {
    calls.push({ url: String(url), method: options.method || 'GET' });
    for (const [prefix, answer] of rules) {
      if (String(url).startsWith(prefix)) return typeof answer === 'function' ? answer() : answer;
    }
    return reply(200, { ok: true });
  };
  impl.calls = calls;
  return impl;
}

function prepared(posts) {
  return {
    ready: ['netorg'],
    fleetEnabled: posts.some((p) => p.step === 'fleet'),
    vault: { keys: { generation_keys: {}, organization_delegates: [] } },
    posts,
  };
}

// RFC 8032 test vector 1: a personal root whose public key is known.
const RFC_ROOT_HEX = '9d61b19deffd5a60ba844af492ec2cc44449c5697b326919703bac031cae7f60';
const RFC_ROOT_PUB = 'd75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a';
const rfcRoot = () => Uint8Array.from(Buffer.from(RFC_ROOT_HEX, 'hex'));

async function provisioningOrg(root) {
  const genesis = 'ab'.repeat(32);
  const persona = await derivePersona(root, genesis);
  return { genesis, persona, org: { slug: 'initial', genesis_id: genesis, encryption_recovery: {
    genesis_id: genesis, counter: 0, credentials: [], provisioning: {
      personas: [persona.publicHex], authority_heads: [genesis], created_hlc: [1000, 0],
    },
  } } };
}

test('missing member credential is signed locally for the existing handoff', async () => {
  const root = rfcRoot();
  const { genesis, persona, org } = await provisioningOrg(root);
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error('network while root is open'); };
  try {
    const result = await prepareVault(root, { root_pub: RFC_ROOT_PUB,
      inventory: await signedPersonalInventory(root, RFC_ROOT_PUB),
    }, await deriveAuditedRecipient(root), [org]);
    assert.deepEqual(result.failures, []);
    const item = result.keys.organization_kem_keys[0];
    assert.equal(item.kem_credential.persona, persona.publicHex);
    assert.equal(item.kem_key_id, item.kem_credential.kem_key_id);
    const kemSeed = await deriveKemSeed(root, 0);
    const pair = await deriveEncapsulationKeypair(kemSeed, 'autonomy/persona-kem/v1/' + genesis);
    kemSeed.fill(0);
    assert.equal(item.kem_credential.kem_public_key, pair.publicKeyHex);
    assert.equal(item.persona_kem_private_key, pair.privateKeyHex);
    // A first credential is version 2, naming a freshly minted anchor's recipient.
    assert.equal(item.kem_credential.version, 2);
    assert.equal(result.org_persona_anchors.length, 1);
    const anchor = result.org_persona_anchors[0];
    assert.equal(anchor.anchor_id, genesis + ':0');
    assert.equal(item.kem_credential.org_persona_class_recipient, anchor.public_key);
    assert.notEqual(anchor.public_key, pair.publicKeyHex);
  } finally { root.fill(0); globalThis.fetch = originalFetch; }
});

test('sign-in publication stores the anchor first and sends no anchor seed or recipient private key (S10)', async () => {
  const root = rfcRoot();
  const { genesis, org } = await provisioningOrg(root);
  const prepared = await prepareVault(root, { root_pub: RFC_ROOT_PUB,
    inventory: await signedPersonalInventory(root, RFC_ROOT_PUB),
  }, await deriveAuditedRecipient(root), [org]);
  const requests = [];
  const fetchImpl = async (url, options = {}) => {
    requests.push({ url, body: options.body || '' });
    return reply(200, { ok: true });
  };
  await submitVault(prepared, fetchImpl);
  assert.deepEqual(requests.map(r => r.url),
    ['/api/identity/vault-anchors', '/api/identity/unlock/vault-keys']);
  const anchor = JSON.parse(requests[0].body).anchor;
  const seed = await openRootAnchorEnvelope(anchor, root);
  const recipient = await deriveOrgPersonaClassRecipient(seed);
  const seedHex = Buffer.from(seed).toString('hex');
  seed.fill(0);
  const handoff = JSON.parse(requests[1].body).organization_kem_keys[0];
  assert.equal(handoff.kem_credential.org_persona_class_recipient, recipient.publicKeyHex);
  assert.notEqual(handoff.persona_kem_private_key, recipient.privateKeyHex);
  for (const request of requests) {
    assert.equal(request.body.includes(seedHex), false, `anchor seed in ${request.url}`);
    assert.equal(request.body.includes(recipient.privateKeyHex), false,
      `recipient private key in ${request.url}`);
  }
  root.fill(0);
});

test('a stored anchor is reused: no second anchor, the credential names its recipient', async () => {
  const root = rfcRoot();
  const { genesis, org } = await provisioningOrg(root);
  const { anchor: stored, recipientPublicKey } = await resolveOrgPersonaAnchor({
    seed: root, signingKey: await importEd25519RootSigningKey(root), rootPub: RFC_ROOT_PUB,
  }, { genesisId: genesis });
  const prepared = await prepareVault(root, { root_pub: RFC_ROOT_PUB, inventory: {
    ...await signedPersonalInventory(root, RFC_ROOT_PUB), org_persona_anchors: [stored],
  } }, await deriveAuditedRecipient(root), [org]);
  assert.deepEqual(prepared.failures, []);
  assert.deepEqual(prepared.org_persona_anchors, []);
  assert.equal(prepared.keys.organization_kem_keys[0].kem_credential.org_persona_class_recipient,
    recipientPublicKey);
  root.fill(0);
});

test('a first sign-in mints the personal class in the browser, root-signed, and stores it after the anchor', async () => {
  const root = rfcRoot();
  const prepared = await prepareVault(root, { root_pub: RFC_ROOT_PUB,
    inventory: { anchors: [], classes: [], org_persona_anchors: [] },
  }, await deriveAuditedRecipient(root), []);
  root.fill(0);
  assert.equal(prepared.root_class.governance.anchor_id, prepared.anchor.anchor_id);
  assert.equal(prepared.root_class.generations[0].wraps[0].public_key, prepared.anchor.public_key);
  assert.equal(await rootGenerationSigned(prepared.root_class, RFC_ROOT_PUB), true);
  const requests = [];
  await submitVault(prepared, async (url, options = {}) => {
    requests.push({ url, body: JSON.parse(options.body) });
    return reply(200, { ok: true });
  });
  assert.deepEqual(requests.map(r => r.url), ['/api/identity/vault-anchors',
    '/api/identity/vault-anchors/personal-root-default/classes',
    '/api/identity/unlock/vault-keys']);
  assert.deepEqual(requests[1].body, { policy_class: prepared.root_class });
});

test('organization derivation matches counter-zero credential and isolates mismatches with no network', async () => {
  const root = rfcRoot();
  const genesis = 'ab'.repeat(32);
  const kemSeed = await deriveKemSeed(root, 0);
  const pair = await deriveEncapsulationKeypair(kemSeed, 'autonomy/persona-kem/v1/' + genesis);
  kemSeed.fill(0);
  const good = { slug: 'good', genesis_id: genesis, encryption_recovery: {
    genesis_id: genesis, counter: 0, credentials: [{ kem_key_id: 'cd'.repeat(32), kem_public_key: pair.publicKeyHex }],
  } };
  const badKey = { ...good, slug: 'bad-key', encryption_recovery: {
    ...good.encryption_recovery, credentials: [{ kem_key_id: 'ef'.repeat(32), kem_public_key: '00'.repeat(32) }],
  } };
  const wrongCounter = { ...good, slug: 'wrong-counter', encryption_recovery: { ...good.encryption_recovery, counter: 1 } };
  const wrongGenesis = { ...good, slug: 'wrong-genesis', genesis_id: 'ff'.repeat(32) };
  const unavailable = { ...good, slug: 'unavailable', encryption_recovery: { error: 'organization-encryption-unavailable' } };
  const originalFetch = globalThis.fetch;
  globalThis.fetch = () => { throw new Error('network while root is open'); };
  try {
    const result = await prepareVault(root, { root_pub: RFC_ROOT_PUB,
      inventory: await signedPersonalInventory(root, RFC_ROOT_PUB),
    }, await deriveAuditedRecipient(root), [badKey, wrongCounter, wrongGenesis, unavailable, good]);
    assert.equal(result.keys.organization_kem_keys.length, 1);
    const item = result.keys.organization_kem_keys[0];
    assert.equal(item.organization, 'good');
    assert.equal(item.genesis_id, genesis);
    assert.equal(item.kem_key_id, good.encryption_recovery.credentials[0].kem_key_id);
    assert.ok(item.persona_kem_private_key === pair.privateKeyHex, 'independent derivation matches');
    assert.deepEqual(result.failures.map(f => f.org), ['bad-key', 'wrong-counter', 'wrong-genesis', 'unavailable']);
    assert.ok(result.failures.every(f => f.step === 'organization-recovery'));
  } finally { root.fill(0); globalThis.fetch = originalFetch; }
});

test('organization delegate refusal stays visible without marking the personal vault or healthy org failed', async () => {
  const fetchImpl = fetchWhere([
    ['/api/identity/unlock/vault-keys', reply(200, { ok: true, organization_delegates: {
      netorg: { ok: false, error: 'organization delegation must cite current heads' },
      healthy: { ok: true },
    } })],
  ]);
  const handoff = prepared([{ step: 'serve-cert', org: 'healthy', url: '/api/network/serve-cert', body: {} }]);
  handoff.ready = ['netorg', 'healthy'];
  const report = await submitSignon(handoff, fetchImpl);
  assert.deepEqual(report.failed, [{ org: 'netorg', step: 'organization-delegate',
    error: 'organization delegation must cite current heads' }]);
  assert.deepEqual(report.ready, ['healthy']);
  assert.deepEqual(report.repaired, ['healthy']);
  assert.equal(handoff.vault.keys, null);
});

test('organization recovery counts and isolated refusal survive submission without private material', async () => {
  const outcomes = { netorg: { ok: false, error: 'organization-encryption-refused' },
    healthy: { ok: true, recovered: 2 } };
  const fetchImpl = fetchWhere([
    ['/api/identity/unlock/vault-keys', reply(200, { ok: true, organization_recovery: outcomes })],
  ]);
  const handoff = prepared([]);
  handoff.ready = ['netorg', 'healthy'];
  handoff.vault.keys.organization_kem_keys = [{ persona_kem_private_key: 'test-private-material' }];
  const report = await submitSignon(handoff, fetchImpl);
  assert.deepEqual(report.organization_recovery, outcomes);
  assert.deepEqual(report.failed, [{ org: 'netorg', step: 'organization-recovery', error: 'organization-encryption-refused' }]);
  assert.deepEqual(report.ready, ['healthy']);
  assert.equal(handoff.vault.keys, null);
  assert.equal(JSON.stringify(report).includes('test-private-material'), false);
});

test('a vault-keys 500 after the cookie is minted resolves with the step reported, and the other posts still run', async () => {
  const fetchImpl = fetchWhere([
    ['/api/identity/unlock/vault-keys', reply(500, { ok: false, error: 'the vault could not be brought up: organization delegate must cite current heads' })],
  ]);
  const posts = [{ step: 'serve-cert', org: 'netorg', url: '/api/network/serve-cert', body: {} }];

  const handoff = prepared(posts);
  const report = await submitSignon(handoff, fetchImpl);

  assert.ok(report, 'submitSignon resolved instead of throwing');
  assert.ok(report.failed.some((f) => f.step === 'vault-wake' || f.step === 'vault'),
    'the vault handoff failure is in the report: ' + JSON.stringify(report.failed));
  assert.ok(fetchImpl.calls.some((c) => c.url === '/api/network/serve-cert' && c.method === 'POST'),
    'per-org maintenance still ran after the vault handoff failed');
  assert.ok(fetchImpl.calls.some((c) => c.url === '/api/network/unlock-report'),
    'the diagnostics report was still posted');
  assert.deepEqual(report.ready, [], 'failed vault handoff is not ready');
  assert.equal(handoff.vault.keys, null, 'key material is still released');
});

test('a fleet runtime 400 resolves with fleet_arming=mint-failed instead of failing the sign-in', async () => {
  const fetchImpl = fetchWhere([
    ['/api/fleet/runtime', reply(400, { ok: false, error: 'reachability credential delivered without a registered org_uuid' })],
  ]);
  const posts = [
    { step: 'serve-cert', org: 'netorg', url: '/api/network/serve-cert', body: {} },
    { step: 'fleet', url: '/api/fleet/runtime', body: {} },
    { step: 'binding', org: 'netorg', url: '/api/network/renew', body: {} },
  ];

  const report = await submitSignon(prepared(posts), fetchImpl);

  assert.ok(report, 'submitSignon resolved instead of throwing');
  assert.equal(report.fleet_arming.attempted, true);
  assert.equal(report.fleet_arming.outcome, 'mint-failed');
  assert.match(report.fleet_arming.error, /registered org_uuid/);
  assert.deepEqual(report.repaired, ['netorg'], 'the serve-cert post before it still counted');
  assert.deepEqual(report.bindings, [{ org: 'netorg', action: 'renewed' }],
    'independent maintenance after the fleet failure still ran');
});

test('a clean handoff is unchanged: resolves with no failures', async () => {
  const fetchImpl = fetchWhere([]);
  const posts = [{ step: 'serve-cert', org: 'netorg', url: '/api/network/serve-cert', body: {} }];

  const report = await submitSignon(prepared(posts), fetchImpl);

  assert.deepEqual(report.failed, []);
  assert.deepEqual(report.repaired, ['netorg']);
});

test('the vault failure remains visible after navigation through the existing session storage report', async () => {
  const previous = globalThis.sessionStorage;
  const values = new Map();
  globalThis.sessionStorage = {
    getItem: key => values.get(key) || null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  try {
    const fetchImpl = fetchWhere([
      ['/api/identity/unlock/vault-keys', reply(500, { error: 'vault handoff refused' })],
    ]);
    await submitSignon(prepared([]), fetchImpl);
    const failures = JSON.parse(values.get('autonomy.unlock.step-failures'));
    // Stored as catalog codes since 13f8a37ed; the server's words stay in reason.
    assert.equal(failures['vault-wake'].reason, 'vault handoff refused');
    assert.deepEqual(failures['vault-wake'].messages.map((m) => m.code),
      ['step.vault-wake', 'reason.unrecognized', 'consequence.vault-wake']);
    await submitSignon(prepared([]), fetchWhere([]));
    assert.equal(values.has('autonomy.unlock.step-failures'), false,
      'only a successful later handoff clears the failure');
  } finally {
    if (previous === undefined) delete globalThis.sessionStorage;
    else globalThis.sessionStorage = previous;
  }
});

// auto-2msul: the serve-cert handoff refused for one cause (no published seed
// checkpoint) must reach the step report as that typed cause, not its text,
// so two organizations refused for it group into one notice.
test('a typed refusal is the failed step’s reason, and the report names it', async () => {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  try {
    const fetchImpl = fetchWhere([
      ['/api/network/serve-cert', reply(409, { ok: false, refusal: 'membership-seed-missing',
        error: 'the registry has no verified membership state for this org yet' })],
    ]);
    const report = await submitSignon(prepared([
      { step: 'serve-cert', url: '/api/network/serve-cert', org: 'boatlore', body: {} },
    ]), fetchImpl);
    const failed = report.failed.find((f) => f.step === 'serve-cert');
    assert.equal(failed.reason, 'membership-seed-missing');
    const failures = JSON.parse(store.get('autonomy.unlock.step-failures'));
    const { messages, ...entry } = failures['serve-cert@boatlore'];
    assert.deepEqual(entry, { step: 'serve-cert', org: 'boatlore', reason: 'membership-seed-missing' });
    assert.deepEqual(messages.map((m) => m.code),
      ['step.serve-cert', 'reason.membership-seed-missing', 'consequence.serve-cert']);
  } finally {
    delete globalThis.sessionStorage;
  }
});

// auto-ddlex: the registry's 410 for an expired binding reaches the step
// report as its own typed cause, with the expiry the route names.
test('an expired registration is the failed step’s reason, with its expiry', async () => {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  try {
    const fetchImpl = fetchWhere([
      ['/api/network/serve-cert', reply(409, { ok: false, refusal: 'registry-binding-expired',
        expired_at: '2026-10-25T00:00:00Z', error: 'the registration expired on 2026-10-25T00:00:00Z' })],
    ]);
    await submitSignon(prepared([
      { step: 'serve-cert', url: '/api/network/serve-cert', org: 'boatlore', body: {} },
    ]), fetchImpl);
    const entry = JSON.parse(store.get('autonomy.unlock.step-failures'))['serve-cert@boatlore'];
    assert.equal(entry.reason, 'registry-binding-expired');
    assert.equal(entry.expired_at, '2026-10-25T00:00:00Z');
  } finally {
    delete globalThis.sessionStorage;
  }
});

// auto-vy0wl: organization-preparation reported only its failures, so an
// organization whose sign-in inputs could not be read kept that message for
// the rest of the tab session, after the cause was gone. A sign-in that reads
// the organization's inputs is the step's success and clears it; another
// organization's failure stands.
test('an organization whose inputs were read clears its organization-preparation failure', async () => {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  try {
    await submitSignon({ ...prepared([]), failures: [
      { step: 'organization-preparation', org: 'acme', error: 'organization-preparation-unavailable' },
      { step: 'organization-preparation', org: 'other', error: 'organization-preparation-unavailable' },
    ] }, fetchWhere([]));
    assert.deepEqual(Object.keys(JSON.parse(store.get('autonomy.unlock.step-failures'))).sort(),
      ['organization-preparation@acme', 'organization-preparation@other']);
    await submitSignon({ ...prepared([]), preparedOrganizations: ['acme'] }, fetchWhere([]));
    assert.deepEqual(Object.keys(JSON.parse(store.get('autonomy.unlock.step-failures'))),
      ['organization-preparation@other']);
  } finally {
    delete globalThis.sessionStorage;
  }
});

// auto-zhx1o: a first join posts the enrollment completion and then the
// runtime, both as step `fleet` in one report slot. A refused completion
// left the machine id unset, the runtime then failed with "this Dashboard has
// no active Fleet roster identity", and that replaced the real cause. The
// runtime is not sent after a refused completion; a completion that succeeds
// still arms the runtime.
test('a refused fleet completion is the reported cause, not the runtime that depends on it', async () => {
  const store = new Map();
  globalThis.sessionStorage = {
    getItem: (k) => (store.has(k) ? store.get(k) : null),
    setItem: (k, v) => store.set(k, String(v)),
    removeItem: (k) => store.delete(k),
  };
  const posts = [
    { step: 'fleet', url: '/api/fleet/enrollment/local-completion', body: {} },
    { step: 'fleet', url: '/api/fleet/runtime', body: {} },
  ];
  try {
    const seen = [];
    const refused = fetchWhere([
      ['/api/fleet/enrollment/local-completion', reply(400, { error: 'completion is for a different enrollment request' })],
      ['/api/fleet/runtime', reply(400, { error: 'this Dashboard has no active Fleet roster identity' })],
    ]);
    const report = await submitSignon(prepared(posts), async (url, options) => { seen.push(url); return refused(url, options); });
    assert.ok(!seen.includes('/api/fleet/runtime'), seen.join(' '));
    const entry = JSON.parse(store.get('autonomy.unlock.step-failures')).fleet;
    assert.equal(entry.reason, 'completion is for a different enrollment request');
    assert.equal(entry.messages[0].code, 'step.fleet');
    assert.equal(report.fleet_arming.error, 'completion is for a different enrollment request');

    seen.length = 0;
    await submitSignon(prepared(posts), async (url, options) => { seen.push(url); return fetchWhere([])(url, options); });
    assert.ok(seen.includes('/api/fleet/runtime'), 'a completed join arms its runtime');
  } finally {
    delete globalThis.sessionStorage;
  }
});

// auto-2cs2b (from the auto-jq9yt inventory): each organization's storage-key
// and decryption-key outcome comes back only in a successful vault-keys reply.
// When the vault handoff failed, no organization step was reported at all,
// so nothing told the operator that those organizations' keys were not
// activated (or not confirmed). Each organization that the handoff carried
// now has its dependent step reported, naming the dependency; nothing is
// reported twice, and an organization the handoff did not carry is left alone.
test('a failed vault handoff reports each dependent organization step, naming the dependency', async () => {
  const previous = globalThis.sessionStorage;
  const values = new Map();
  globalThis.sessionStorage = {
    getItem: key => values.get(key) || null,
    setItem: (key, value) => values.set(key, value),
    removeItem: key => values.delete(key),
  };
  try {
    const fetchImpl = fetchWhere([
      ['/api/identity/unlock/vault-keys', reply(500, { ok: false, error: 'the vault could not be brought up: boom' })],
    ]);
    const handoff = prepared([]);
    handoff.ready = ['acme', 'beta'];
    handoff.vault.keys.organization_delegates = [
      { action: 'reuse', organization: 'acme', key_reference: 'k' },
      { action: 'reuse', organization: 'beta', key_reference: 'k2' },
    ];
    handoff.vault.keys.organization_kem_keys = [{ organization: 'acme', persona_kem_private_key: 'x' }];
    // gamma's decryption key already failed in phase 2: reported once, as that.
    handoff.failures = [{ org: 'gamma', step: 'organization-recovery', error: 'organization-encryption-key-mismatch' }];
    const report = await submitSignon(handoff, fetchImpl);
    const dependent = report.failed.filter(f => f.error === 'vault-wake-failed')
      .map(f => f.step + '@' + f.org).sort();
    assert.deepEqual(dependent, ['organization-delegate@acme', 'organization-delegate@beta',
      'organization-recovery@acme']);
    assert.equal(report.failed.filter(f => f.org === 'gamma').length, 1);
    const stored = JSON.parse(values.get('autonomy.unlock.step-failures'));
    assert.equal(stored['organization-delegate@acme'].reason, 'vault-wake-failed');
    assert.deepEqual(stored['organization-delegate@acme'].messages.map((m) => m.code),
      ['step.organization-delegate', 'reason.vault-wake-failed', 'consequence.organization-delegate']);
    assert.equal(stored['organization-recovery@gamma'].reason, 'organization-encryption-key-mismatch');
    assert.deepEqual(report.ready, []);
    assert.equal(handoff.vault.keys, null, 'key material is still released');
  } finally {
    if (previous === undefined) delete globalThis.sessionStorage;
    else globalThis.sessionStorage = previous;
  }
});
