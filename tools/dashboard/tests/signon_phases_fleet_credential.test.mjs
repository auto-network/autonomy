/* prepareSignon's Fleet runtime credential and the personal registry binding.
 *
 * History: the paragraph below is the fa760a61 regression this file was
 * written for. 088b3872 since made the registering sign-on activate under the
 * uuid it registers in the same submission; the server activates sync-only,
 * with a warning, if reachability material ever arrives before the binding.
 *
 * Onboarding does not require registering, so an enrolled fleet machine
 * whose personal org has no registry binding is a normal state. The runtime
 * preparation carries `org_uuid` (the registered binding, null when
 * unregistered) and `personal_org_uuid` (the org's own id, always present).
 * Since fa760a61 the fleet body is minted with
 * `orgUuid = rc.org_uuid || rc.personal_org_uuid`, so an unregistered
 * machine attaches `machine_private_seed` + `reachability_cert` under an
 * org the registry has never bound. The server refuses that credential
 * ("reachability credential delivered without a registered org_uuid" →
 * 400) and fleet arming fails instead of using the sync-only
 * credential the pre-commit flow minted with `rc.org_uuid || null`.
 *
 *   node --test tools/dashboard/tests/signon_phases_fleet_credential.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

import { prepareSignon, submitSignon } from '../static/js/ceremony/signon-phases.js';
import { deriveAuditedRecipient } from '../static/js/ceremony/vault-unlock.js';
import { sealToEncapsulationKey } from '../static/js/ceremony/sealing.js';
import { bytesToHex } from '../static/js/ceremony/primitives.js';
import { FLEET_MACHINE_KEY_SALT, mintFleetEnrollmentEvidence } from '../static/js/ceremony/fleet-enrollment.js';
import { fleetRuntimePost } from '../static/js/ceremony/fleet-enrollment.js';

const PURPOSE = 'autonomy/identity/sign-in-preparation/v1';
const PKCS8_ED25519_PREFIX = Uint8Array.from([
  0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20,
]);
const enc = new TextEncoder();

async function ed25519PublicHex(seed) {
  const pkcs8 = new Uint8Array(PKCS8_ED25519_PREFIX.length + 32);
  pkcs8.set(PKCS8_ED25519_PREFIX, 0); pkcs8.set(seed, PKCS8_ED25519_PREFIX.length);
  const key = await webcrypto.subtle.importKey('pkcs8', pkcs8, { name: 'Ed25519' }, true, ['sign']);
  const jwk = await webcrypto.subtle.exportKey('jwk', key);
  return bytesToHex(Buffer.from(jwk.x, 'base64url'));
}

async function deriveMachineSeed(seed, machineId) {
  const key = await webcrypto.subtle.importKey('raw', seed, 'HKDF', false, ['deriveBits']);
  return new Uint8Array(await webcrypto.subtle.deriveBits({
    name: 'HKDF', hash: 'SHA-256', salt: enc.encode(FLEET_MACHINE_KEY_SALT), info: enc.encode(machineId),
  }, key, 256));
}

async function fixture({ orgUuid, firstCompletion = false, organizations = [], completionRoot = null, runtimeRoot = null,
  vaultInventory = null }) {
  const rootSeed = webcrypto.getRandomValues(new Uint8Array(32));
  const rootPub = await ed25519PublicHex(rootSeed);
  const machineId = 'ab'.repeat(32);
  const machinePub = await ed25519PublicHex(await deriveMachineSeed(rootSeed, machineId));
  const inputs = {
    vault: { root_pub: rootPub, inventory: vaultInventory || { anchors: [], classes: [{ governance: { form: 'root-reachable' } }] } },
    organizations,
    completion: null,
    personal_serve: {},
    runtime: {
      enabled: true,
      org_uuid: orgUuid,                                   // registered binding, or null
      personal_org_uuid: '7d8c2e1a-1111-4111-8111-111111111111',
      personal_root_pub: runtimeRoot || rootPub, machine_id: machineId, machine_pub: machinePub,
      serving_orgs: [],
    },
  };
  if (firstCompletion) {
    const request = {machine_id: machineId, personal_root_pub: rootPub, invite_id: 'cd'.repeat(32)};
    const channelBinding = 'ef'.repeat(32);
    const delivery = await mintFleetEnrollmentEvidence({
      personalRootSeed: new Uint8Array(rootSeed), rootPub, request, channelBinding,
    });
    inputs.completion = {
      request_id: '01'.repeat(32), request: completionRoot ? { ...request, personal_root_pub: completionRoot } : request,
      channel_binding: channelBinding,
      approval: delivery.approval, roster_entry: delivery.rosterEntry,
      personal_org_uuid: inputs.runtime.personal_org_uuid,
    };
    inputs.runtime = {enabled: false};
  }
  const audited = await deriveAuditedRecipient(rootSeed);
  const sealed = await sealToEncapsulationKey(enc.encode(JSON.stringify(inputs)), audited.publicKeyHex, PURPOSE);
  const encrypted = { sealed: typeof sealed === 'string' ? sealed : bytesToHex(sealed) };
  const signon = { _internals: { prepareRootMaintenance: async (_seed, _orgs, runtime) => {
    // Mirrors network-signon.mjs: an enabled runtime with no registered
    // binding posts the registration in this same submission.
    if (!firstCompletion) {
      return runtime && runtime.enabled && runtime.personal_org_uuid && !runtime.org_uuid
        ? [{step: 'binding', url: '/api/network/register'}] : [];
    }
    // A completion that failed prepares no personal runtime (auto-1fwa2);
    // network-signon.mjs posts nothing personal for a null runtime.
    if (!runtime) return [];
    assert.equal(runtime.personal_root_pub, rootPub);
    assert.equal(runtime.machine_pub, machinePub);
    assert.equal(runtime.serves, true);
    return [
      {step: 'binding', url: '/api/network/register'},
      {step: 'serve-cert', url: '/api/network/serve-cert'},
    ];
  } } };
  return { rootSeed, encrypted, signon, runtime: inputs.runtime };
}

function fleetPost(prepared) {
  const post = prepared.posts.find((p) => p.step === 'fleet');
  assert.ok(post, 'a fleet post was prepared');
  return post;
}

test('first completion prepares connection setup before full runtime activation', async () => {
  const {rootSeed, encrypted, signon} = await fixture({orgUuid: null, firstCompletion: true});
  const prepared = await prepareSignon(rootSeed, encrypted, signon);
  assert.deepEqual(prepared.posts.map(p => p.url), [
    '/api/fleet/enrollment/local-completion', '/api/network/register',
    '/api/network/serve-cert', '/api/identity/personal-persona', '/api/fleet/runtime',
  ]);
  const body = prepared.posts.at(-1).body;
  assert.equal(body.reachability_cert.org, '7d8c2e1a-1111-4111-8111-111111111111');
  assert.match(body.machine_private_seed, /^[0-9a-f]{64}$/);
});

test('unregistered personal org → the sign-on registers it, then activates under it', async () => {
  // Since 088b3872 (Windows run 5, blocker 2) a sign-on that registers the
  // personal binding activates under the uuid it registers, a post earlier in
  // the same submission; minting sync-only here left the personal connector
  // UNARMED on every fresh node until an organization was founded.
  const { rootSeed, encrypted, signon } = await fixture({ orgUuid: null });
  const prepared = await prepareSignon(rootSeed, encrypted, signon);
  const urls = prepared.posts.map(p => p.url);
  assert.ok(urls.indexOf('/api/network/register') >= 0, 'the binding is registered');
  assert.ok(urls.indexOf('/api/network/register') < urls.indexOf('/api/fleet/runtime'),
    'registration precedes the runtime that relies on it');
  const body = fleetPost(prepared).body;
  assert.equal(body.reachability_cert.org, '7d8c2e1a-1111-4111-8111-111111111111');
  assert.match(body.machine_private_seed, /^[0-9a-f]{64}$/);
});

test('registered personal org → reachability material is delivered (unchanged)', async () => {
  const { rootSeed, encrypted, signon } = await fixture({ orgUuid: '3f2a9c10-2222-4222-8222-222222222222' });
  const prepared = await prepareSignon(rootSeed, encrypted, signon);
  const body = fleetPost(prepared).body;
  assert.ok(body.reachability_cert, 'reachability cert delivered for a registered org');
  assert.ok(body.machine_private_seed);
});

test('the single mint carries every runtime field: serving seeds AND org sync certificates', async () => {
  const { rootSeed, runtime } = await fixture({ orgUuid: null });
  runtime.serving_orgs = [{ scope: 'fresh-org', org_uuid: 'fresh-registry-id', genesis_id: 'cd'.repeat(32) }];
  runtime.sync_orgs = [{ scope: 'fresh-org', org_uuid: 'fresh-registry-id', genesis_id: 'cd'.repeat(32), persona_pub: 'ab'.repeat(32) }];
  const post = await fleetRuntimePost(rootSeed, runtime);
  assert.equal(post.url, '/api/fleet/runtime');
  assert.match(post.body.serving_machine_private_seeds['fresh-registry-id'], /^[a-f0-9]{64}$/);
  assert.ok(post.body.org_sync_certs && post.body.org_sync_certs['fresh-org'],
    'the org sync certificate is minted by the one mint; on 2026-09-13 it was added to a copy and missed');
  assert.ok(rootSeed.some(byte => byte !== 0), 'the caller keeps its own seed');
});

// auto-0qnj0 (63 live rows, Oct 4 to Nov 20): the secured layer was
// reconciled inside phase 2, which runs before the unlock page's sign-in sets
// the session cookie, so every request answered 401 "authentication
// required". Phase 2 has no transport: it derives only what needs the root
// (each org's persona key, anchor, KEM seed), and the reconciliation runs in
// phase 3, signed in, reporting through the post loop.
test('the secured layer is reconciled signed in, after the root closes, and reports success (auto-0qnj0)', async () => {
  const genesis = 'a'.repeat(64);
  const org = { slug: 'acme', genesis_id: genesis, serve_cert: { required: false },
    storage_delegate: { organization: 'acme', genesis_id: genesis, remint_below_ms: 0,
      delegate_metadata: { key_exists: true, expires_at: Date.now() + 1e9, key_reference: 'k' } } };
  const { rootSeed, encrypted, signon } = await fixture({ orgUuid: 'o', organizations: [org] });
  const realFetch = globalThis.fetch;
  const duringPrepare = [];
  globalThis.fetch = async (url) => { duringPrepare.push(url); throw new Error('network while root is open'); };
  let prepared;
  try {
    prepared = await prepareSignon(rootSeed, encrypted, signon);
  } finally {
    globalThis.fetch = realFetch;
  }
  assert.deepEqual(duringPrepare, [], 'phase 2 makes no request');
  assert.ok(!prepared.failures.some(f => f.step === 'secured-layer'), JSON.stringify(prepared.failures));
  const post = prepared.posts.find(p => p.step === 'secured-layer' && p.org === 'acme');
  assert.ok(post && typeof post.run === 'function');
  rootSeed.fill(0);                                   // the root closes before phase 3

  const requests = [];
  const report = await submitSignon({ ...prepared, vault: null, posts: [post] }, async (url, options = {}) => {
    requests.push(url);
    if (url === '/api/vault/secured-layer?org=acme') {
      return { ok: true, status: 200, json: async () => ({ genesis_id: genesis, heads: [], audiences: [] }) };
    }
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  });
  assert.ok(requests.includes('/api/vault/secured-layer?org=acme'), requests.join(' '));
  assert.ok(!report.failed.some(f => f.step === 'secured-layer'), JSON.stringify(report.failed));
  assert.equal(post.keys.persona.signingKey, null, 'the persona key is dropped after submission');
  assert.equal(post.keys.kemSeed, null);
});

// auto-1fwa2: completeFleetEnrollment and fleetRuntimePost ran unguarded in
// prepareSignon, so a fleet input that could not complete (here a pending
// completion, or a runtime, naming another personal root) rejected the whole
// preparation. Every caller prepares before posting the credential, so the
// operator was not signed in at all and saw the raw text. Each throw is now
// the sign-in's fleet step failure; the runtime post that depends on it is
// not prepared, and everything else is.
test('a fleet completion that cannot complete is the fleet step failure, not an aborted sign-in', async () => {
  const { rootSeed, encrypted, signon } = await fixture({ orgUuid: null, firstCompletion: true,
    completionRoot: 'cc'.repeat(32) });
  const prepared = await prepareSignon(rootSeed, encrypted, signon);
  assert.deepEqual(prepared.failures.filter(f => f.step === 'fleet'),
    [{ step: 'fleet', error: 'opened personal root does not match this Fleet request' }]);
  assert.equal(prepared.posts.some(p => p.step === 'fleet'), false, 'no completion and no runtime post');
  assert.ok(prepared.posts.some(p => p.step === 'personal-persona'), 'the rest of the sign-in is prepared');
  assert.equal(prepared.fleetEnabled, false);
});

test('a runtime that cannot be minted is the fleet step failure, not an aborted sign-in', async () => {
  const { rootSeed, encrypted, signon } = await fixture({ orgUuid: '3f2a9c10-2222-4222-8222-222222222222',
    runtimeRoot: 'cc'.repeat(32) });
  const prepared = await prepareSignon(rootSeed, encrypted, signon);
  assert.deepEqual(prepared.failures.filter(f => f.step === 'fleet'),
    [{ step: 'fleet', error: 'opened personal root does not match this Fleet' }]);
  assert.equal(prepared.posts.some(p => p.url === '/api/fleet/runtime'), false);
  assert.ok(prepared.posts.some(p => p.step === 'personal-persona'));
  assert.equal(prepared.fleetEnabled, false);
});

// auto-epaph: prepareStorageDelegate and prepareVault ran unguarded in
// prepareSignon, so one organization's malformed delegate context, or a
// malformed stored vault anchor, rejected the whole preparation; every caller
// prepares before it posts the credential, so nobody was signed in. Each
// throw is now its step's failure, and everything independent of it is
// prepared.
const unencrypted = (slug, storage_delegate) => ({ slug, genesis_id: null, serve_cert: { required: false },
  encryption_recovery: { error: 'organization-encryption-unavailable' }, storage_delegate });
const reuse = slug => ({ organization: slug, delegate_metadata: { key_exists: true,
  expires_at: Date.now() + 1e9, key_reference: 'k-' + slug }, remint_below_ms: 0 });

test('one organization whose storage key cannot be prepared is that organization’s failure, not an aborted sign-in', async () => {
  const bad = { organization: 'bad', genesis_id: null, delegate_metadata: {}, remint_below_ms: 0,
    parents: [], scope: [], ttl_ms: 1 };
  const { rootSeed, encrypted, signon } = await fixture({ orgUuid: 'o',
    organizations: [unencrypted('bad', bad), unencrypted('good', reuse('good'))] });
  const prepared = await prepareSignon(rootSeed, encrypted, signon);
  assert.deepEqual(prepared.failures.filter(f => f.step === 'organization-delegate'),
    [{ step: 'organization-delegate', org: 'bad', error: 'genesisId must be 64 lowercase hex chars' }]);
  assert.deepEqual(prepared.vault.keys.organization_delegates.map(d => d.organization), ['good']);
  assert.ok(prepared.posts.some(p => p.step === 'personal-persona'));
});

test('a vault that cannot be prepared is the vault step failure, and each organization’s key steps name it', async () => {
  const { rootSeed, encrypted, signon } = await fixture({ orgUuid: 'o',
    vaultInventory: { anchors: [{ anchor_id: 'personal-root-default', public_key: 'zz', root_pub: 'aa'.repeat(32) }], classes: [] },
    organizations: [unencrypted('acme', reuse('acme'))] });
  const prepared = await prepareSignon(rootSeed, encrypted, signon);
  assert.equal(prepared.vault, null, 'no vault handoff is prepared');
  assert.deepEqual(prepared.failures.filter(f => f.step === 'vault-wake'),
    [{ step: 'vault-wake', error: 'X25519 encapsulation public key must be lowercase hexadecimal' }]);
  assert.deepEqual(prepared.failures.filter(f => f.error === 'vault-wake-failed').map(f => f.step + '@' + f.org).sort(),
    ['organization-delegate@acme', 'organization-recovery@acme']);
  assert.ok(prepared.posts.some(p => p.step === 'personal-persona'));
});
