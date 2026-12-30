/* The unlock page's REAL login flow in jsdom — the trigger coverage that was
 * missing while three wiring defects shipped in this file.
 *
 * Drives the actual tools/dashboard/static/js/unlock.js (one mechanical
 * transform only: `import(` → `__dynImport(`, because jsdom cannot evaluate
 * dynamic import inside classic scripts; __dynImport resolves the same
 * specifiers against the same directory, so the same real ceremony modules
 * load). The fixture is the operator's exact post-migration state: a v3
 * armor whose password holds individual root authority and whose passkey is
 * ENROLLED (credential registered) with ZERO device slots and NO root
 * authority. The virtual authenticator holds that credential with its own
 * PRF secret — the new-device situation.
 *
 * Proven end-to-end from the login button:
 *   1. the WebAuthn get() REQUESTS the PRF evaluation in the login gesture;
 *   2. the access login POST succeeds;
 *   3. detection runs EVEN THOUGH no passkey holds root authority (the gate
 *      regression the operator hit live), and the pending-slot stash is
 *      written with the correctly derived recipient public key — the exact
 *      payload the factor panel's first-device dialog consumes.
 *
 *   node --test tools/dashboard/tests/unlock_login.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import { createRequire } from 'node:module';
import { signedPersonalInventory } from '../static/js/ceremony/tests/signed-inventory.mjs';

const here = path.dirname(fileURLToPath(import.meta.url));
const { JSDOM } = createRequire(import.meta.url)('jsdom');

import { VirtualAuthenticator } from '../static/js/ceremony/authenticator-node.js';
import { deriveEncapsulationKeypair, bytesToHex, importEd25519RootSigningKey } from '../static/js/ceremony/primitives.js';
import { sealToEncapsulationKey } from '../static/js/ceremony/sealing.js';
import { prfOutputFromResults, prfEvalExtension } from '../static/js/ceremony/enrollment.js';
import { generateRecoveryCode, deriveRecoveryFactors, encodeRecoveryCode } from '../static/js/ceremony/recovery.js';
import {
  canonicalExpression, createPasswordFactor, buildFactorPolicyArmor,
  addRecoverySlot, recoveryRecipientPublicKey,
  FACTOR_RECIPIENT_PURPOSE,
} from '../static/js/ceremony/root-factor-policy.js';

const RP = 'localhost';
const ORIGIN = 'https://localhost/';
const JS_DIR = path.join(here, '..', 'static', 'js');

function b64uToBytes(s) {
  let b = s.replace(/-/g, '+').replace(/_/g, '/'); while (b.length % 4) b += '=';
  const bin = atob(b); const out = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i += 1) out[i] = bin.charCodeAt(i);
  return out;
}
function bytesToB64u(bytes) {
  const v = new Uint8Array(bytes); let bin = '';
  for (let i = 0; i < v.length; i += 1) bin += String.fromCharCode(v[i]);
  return btoa(bin).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}
function toBuf(x) {
  const b = typeof x === 'string' ? b64uToBytes(x) : new Uint8Array(x);
  return b.buffer.slice(b.byteOffset, b.byteOffset + b.byteLength);
}

// ── fixture: the operator's live post-migration identity ───────────────────
const authenticator = new VirtualAuthenticator();
const SERVER = { armor: null, state: null, credId: null, posts: [], getRequests: [] };

async function buildFixture() {
  SERVER.posts.length = 0;
  SERVER.vaultLocked = false;
  SERVER.madeAt = null;
  SERVER.preparationFailure = null;
  SERVER.submissionFailure = null;
  SERVER.getRequests.length = 0;
  SERVER.organizations = [];
  const kp = await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify']);
  const rootSeed = new Uint8Array(await crypto.subtle.exportKey('pkcs8', kp.privateKey)).slice(-32);
  const rootPub = bytesToHex(new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey)));
  const pw = await createPasswordFactor(rootPub, 'legacy.password', 'unused-here', 10000);
  pw.seed.fill(0);
  const cred = await authenticator.createCredential({
    rpId: RP, origin: ORIGIN, challenge: 'c0', prf: prfEvalExtension().prf, evalAtCreate: true,
  });
  SERVER.credId = cred.rawId;
  const pk = {
    factor_id: 'pk.mac', type: 'passkey', credential_id: cred.rawId, recipients: [],
  };
  SERVER.state = {
    generation: 1,
    factors: [pw.factor, pk].sort((a, b) => a.factor_id.localeCompare(b.factor_id)),
    access: ['legacy.password', 'pk.mac'],
    policy: canonicalExpression({ op: 'factor', factor_id: 'legacy.password' }),
  };
  SERVER.armor = await buildFactorPolicyArmor({
    rootSeed, rootPub, generation: 1,
    factors: SERVER.state.factors, access: SERVER.state.access, policy: SERVER.state.policy,
  });
  SERVER.rootPub = rootPub;
  SERVER.rootSeed = new Uint8Array(rootSeed);
}

const SECURED_GENESIS = 'a'.repeat(64);

// An organization for the sign-on's maintenance: its secured layer is
// reconciled every sign-in (auto-0qnj0).
function securedOrganization() {
  return { slug: 'acme', genesis_id: SECURED_GENESIS,
    org_uuid: '8a2d6c7a-498c-42ba-a4a6-b3b27a024bac',
    serve_cert: { required: false }, checkpoint_work: null,
    storage_delegate: { organization: 'acme', genesis_id: SECURED_GENESIS,
      remint_below_ms: 30 * 86400000,
      delegate_metadata: { key_exists: true, expires_at: Date.now() + 90 * 86400000,
        key_reference: 'stored-acme' } } };
}

// The passkey as a root factor too: its PRF recipient joins its slot and the
// policy accepts either factor, so a passkey sign-in opens the root.
async function makePasskeyRootAuthorizing() {
  const asrt = await authenticator.getAssertion({
    rpId: RP, origin: ORIGIN, challenge: 'enrol', credentialId: SERVER.credId,
    prf: prfEvalExtension().prf,
  });
  const prf = new Uint8Array(prfOutputFromResults(asrt.clientExtensionResults));
  const recipient = (await deriveEncapsulationKeypair(prf, FACTOR_RECIPIENT_PURPOSE)).publicKeyHex;
  prf.fill(0);
  const pk = SERVER.state.factors.find(f => f.type === 'passkey');
  pk.recipients = [{ recipient_public_key: recipient, label: 'This device', created_at: '2026-08-01T00:00:00Z' }];
  SERVER.state.policy = canonicalExpression({ op: 'or', children: [
    { op: 'factor', factor_id: 'legacy.password' }, { op: 'factor', factor_id: 'pk.mac' }] });
  SERVER.armor = await buildFactorPolicyArmor({
    rootSeed: SERVER.rootSeed, rootPub: SERVER.rootPub, generation: 1,
    factors: SERVER.state.factors, access: SERVER.state.access, policy: SERVER.state.policy,
  });
}

function view() {
  return {
    version: 1, armor_version: 3, generation: 1, root_pub: SERVER.rootPub,
    root_policy: SERVER.state.policy, migration_required: false,
    factors: SERVER.state.factors.map((f) => (f.type === 'password'
      ? {
        factor_id: f.factor_id, type: 'password', label: 'Password', access: 'enabled',
        root_role: 'individual', kdf: { name: 'PBKDF2', hash: 'SHA-256', iterations: 10000 },
      }
      : {
        factor_id: f.factor_id, type: 'passkey', label: 'This device', access: 'enabled',
        root_role: f.recipients.length ? 'individual' : 'none', credential_id: f.credential_id, rp_id: RP,
        transports: ['internal'], created_at: '2026-08-01T00:00:00Z',
        backup_eligible: true, backed_up: true, recipients: f.recipients,
      })),
  };
}

const ok = (data) => ({ ok: true, status: 200, json: async () => data });
async function router(url, opts) {
  const u = String(url);
  const body = opts && opts.body ? JSON.parse(opts.body) : null;
  if (u.includes('/unlock/preparation')) {
    if (SERVER.preparationFailure === 'ciphertext') return ok({ sealed: '00' });
    const pair = await deriveEncapsulationKeypair(SERVER.rootSeed,
      'autonomy/vault/delegate-audited-recipient/v1');
    const payload = { vault: { root_pub: SERVER.rootPub,
      inventory: await signedPersonalInventory(SERVER.rootSeed, SERVER.rootPub) },
      organizations: SERVER.organizations || [], runtime: { enabled: false }, completion: null,
      personal_serve: {} };
    if (SERVER.preparationFailure === 'vault') payload.vault = { error: 'recovery-unavailable' };
    if (SERVER.preparationFailure === 'runtime') payload.runtime = { error: 'runtime-status-unreadable' };
    // A stored vault anchor, or one organization's storage-key context, that
    // cannot be prepared (auto-epaph).
    if (SERVER.preparationFailure === 'vault-anchor-malformed') payload.vault.inventory = {
      anchors: [{ anchor_id: 'personal-root-default', public_key: 'zz', root_pub: SERVER.rootPub }], classes: [] };
    if (SERVER.preparationFailure === 'delegate-context-malformed') payload.organizations = [{ slug: 'acme',
      genesis_id: null, serve_cert: { required: false },
      encryption_recovery: { error: 'organization-encryption-unavailable' },
      storage_delegate: { organization: 'acme', genesis_id: null, delegate_metadata: {}, remint_below_ms: 0,
        parents: [], scope: [], ttl_ms: 1 } }];
    // A pending fleet completion that cannot complete: its request names
    // another personal root (auto-1fwa2).
    if (SERVER.preparationFailure === 'completion-mismatch') payload.completion = { request_id: '01'.repeat(32),
      request: { machine_id: 'ab'.repeat(32), personal_root_pub: 'cc'.repeat(32), invite_id: 'cd'.repeat(32) },
      channel_binding: 'ef'.repeat(32), approval: {}, roster_entry: { machine_pub: 'dd'.repeat(32) },
      personal_org_uuid: '7d8c2e1a-1111-4111-8111-111111111111' };
    if (SERVER.preparationFailure === 'organization') payload.organizations = [
      { slug: 'bad', error: 'organization-preparation-unavailable' }];
    return ok({ sealed: bytesToHex(await sealToEncapsulationKey(
      new TextEncoder().encode(JSON.stringify(payload)), pair.publicKeyHex,
      'autonomy/identity/sign-in-preparation/v1')) });
  }
  if (u.startsWith('/api/vault/secured-layer?org=')) {
    return ok({ genesis_id: SECURED_GENESIS, heads: [], audiences: [] });
  }
  if (u.includes('/api/identity/vault-anchors')) return ok({ org_persona_anchors: [] });
  if (u.includes('/api/identity/ceremony-error')) { SERVER.posts.push({ route: 'ceremony-error', ...body }); return ok({ ok: true }); }
  if (u.includes('/api/vault/status')) {
    return ok({ pid: 4242, audited_delegate_warm: !SERVER.vaultLocked, locked: !!SERVER.vaultLocked });
  }
  if (u.includes('/api/identity/status')) {
    return ok({
      personal_identity: { display_name: 'Jordan Sample' },
      rp_id: RP,
      passkeys_for_host: SERVER.madeAt ? 0 : 1,
      passkeys: [{ credential_id: SERVER.credId, rp_id: SERVER.madeAt || RP, transports: ['internal'], label: 'This device' }],
    });
  }
  if (u.includes('/api/identity/personal')) return ok({ armored_private_key: SERVER.armor });
  if (u.includes('/api/identity/factor-policy/preview')) {
    const factors = structuredClone(SERVER.state.factors);
    let policy = SERVER.state.policy;
    for (const op of body.operations) {
      if (op.op === 'add_passkey_recipient') {
        factors.find((f) => f.factor_id === op.factor_id).recipients.push(op.recipient);
      } else if (op.op === 'set_root_policy') policy = op.policy;
    }
    return ok({ generation: 2, factors, access: SERVER.state.access, root_policy: policy });
  }
  if (u.includes('/api/identity/factor-policy/commit')) {
    SERVER.posts.push({ route: 'commit', ...body });
    return ok({ ok: true });
  }
  if (u.includes('/api/identity/factor-policy')) return ok(view());
  if (u.includes('/unlock/passkey/options')) {
    return ok({
      ok: true,
      options: {
        challenge: bytesToB64u(crypto.getRandomValues(new Uint8Array(16))),
        allowCredentials: [{ type: 'public-key', id: SERVER.credId }],
        rpId: RP,
      },
    });
  }
  if (u.includes('/unlock/password/options')) {
    return ok({ ok: true, challenge: bytesToB64u(crypto.getRandomValues(new Uint8Array(16))), origin: ORIGIN });
  }
  if (u.includes('/unlock/password')) { SERVER.posts.push({ route: 'password', ...body }); return ok({ ok: true }); }
  if (u.includes('/api/network/unlock-report')) { SERVER.posts.push({ route: 'report', ...body }); return ok({ ok: true }); }
  if (u.includes('/unlock/passkey')) { SERVER.posts.push(body); return ok({ ok: true }); }
  if (u.includes('/fleet/enrollment/local-completion')) return ok({ pending: false });
  if (u.includes('/fleet/runtime')) return ok({ enabled: false });
  if (u.includes('/unlock/vault-keys') && SERVER.submissionFailure === 'vault') {
    return { ok: false, status: 500, json: async () => ({ error: 'vault handoff refused' }) };
  }
  if (u.includes('/unlock/vault-keys') || u.includes('/api/session')) return ok({ ok: true });
  return ok({ ok: false, error: 'unrouted: ' + u });
}

function browserCredential(sim) {
  return {
    id: sim.id,
    rawId: toBuf(sim.rawId),
    type: sim.type,
    authenticatorAttachment: sim.authenticatorAttachment,
    getClientExtensionResults() {
      const out = JSON.parse(JSON.stringify(sim.clientExtensionResults || {}));
      if (out.prf && out.prf.results && typeof out.prf.results.first === 'string') {
        out.prf.results.first = toBuf(out.prf.results.first);
      }
      return out;
    },
    response: {
      clientDataJSON: toBuf(sim.response.clientDataJSON),
      authenticatorData: toBuf(sim.response.authenticatorData),
      signature: toBuf(sim.response.signature),
      userHandle: null,
    },
  };
}

// ── the harness: run the REAL unlock.js against a jsdom window ─────────────
async function bootUnlock(sourcePath, { search = '', traceRoot = false, userAgent = '' } = {}) {
  const dom = new JSDOM(
    '<!doctype html><html><body><div class="unlock-shell"><div id="unlock-card" class="unlock-card"></div></div></body></html>',
    { url: 'https://localhost/unlock' + search, pretendToBeVisual: true },
  );
  const win = dom.window;
  if (userAgent) Object.defineProperty(win.navigator, 'userAgent', { value: userAgent, configurable: true });
  const credentials = {
    async get({ publicKey }) {
      SERVER.getRequests.push({
        prfRequested: !!(publicKey.extensions && publicKey.extensions.prf),
        allow: (publicKey.allowCredentials || []).length,
      });
      const sim = await authenticator.getAssertion({
        rpId: RP, origin: ORIGIN,
        challenge: bytesToB64u(publicKey.challenge),
        credentialId: bytesToB64u(publicKey.allowCredentials[0].id),
        prf: publicKey.extensions && publicKey.extensions.prf,
      });
      return browserCredential(sim);
    },
  };
  Object.defineProperty(win.navigator, 'credentials', { value: credentials, configurable: true });
  win.PublicKeyCredential = function PublicKeyCredential() {};
  win.AutonomyNetworkSession = { _internals: {
    canonicalJson: (v) => JSON.stringify(v, Object.keys(v).sort()),
    bytesToHex,
    wakeVault: async () => ({}),
    prepareRootMaintenance: async () => [],
    ready: async () => {},
  } };
  win.AutonomyNetworkIdentity = { _internals: { importSigningKey: importEd25519RootSigningKey } };
  const trace = { roots: [], seeds: [], events: [] };
  const checkedFetch = async (url, opts) => {
    if (traceRoot) {
      for (const opened of trace.roots) {
        assert.ok(opened.seed.every((v) => v === 0), 'opened root bytes cleared before fetch');
        assert.equal(opened.signingKey, null, 'root signing key released before fetch');
      }
      for (const seed of trace.seeds) assert.ok(seed.every((v) => v === 0), 'working root cleared before fetch');
      trace.events.push((opts?.method || 'GET') + ' ' + url);
    }
    return router(url, opts);
  };
  win.fetch = checkedFetch;

  let src = fs.readFileSync(sourcePath, 'utf8');
  // jsdom cannot evaluate dynamic import in classic scripts; route the same
  // specifiers to the same real modules through the test's ESM loader
  src = src.replace(/\bimport\(/g, '__dynImport(');
  const dynImport = async (spec) => {
    const mod = await import(pathToFileURL(path.join(JS_DIR, spec)).href);
    if (!traceRoot) return mod;
    if (spec.endsWith('/root-factor-policy.js')) return { ...mod,
      openFactorPolicyArmor: async (...args) => {
        const opened = await mod.openFactorPolicyArmor(...args);
        trace.roots.push(opened); trace.events.push('root-open');
        return opened;
      },
    };
    if (spec.endsWith('/signon-phases.js')) return { ...mod,
      prepareSignon: async (seed, ...args) => {
        trace.seeds.push(seed);
        return mod.prepareSignon(seed, ...args);
      },
    };
    return mod;
  };
  const nav = { target: null };
  const location = {
    href: 'https://localhost/unlock' + search,
    search,
    assign(t) { nav.target = t; },
    replace(t) { nav.target = t; },
  };
  const run = new Function(
    'window', 'document', 'navigator', 'sessionStorage', 'fetch', 'crypto',
    'location', '__dynImport', 'PublicKeyCredential',
    src,
  );
  run(
    win, win.document, win.navigator, win.sessionStorage, checkedFetch, crypto,
    location, dynImport, win.PublicKeyCredential,
  );
  return { dom, win, nav, trace };
}

const flush = () => new Promise((r) => setImmediate(r));
async function until(fn, what = 'condition', ms = 15000) {
  const t0 = Date.now();
  for (;;) {
    const v = fn(); if (v) return v;
    if (Date.now() - t0 > ms) throw new Error('timed out waiting for ' + what);
    await flush();
  }
}

for (const trigger of ['click', 'Enter']) {
  test(`password ${trigger} keeps autofill mounted and keyboard dismissed until navigation`, async () => {
    await buildFixture();
    const { dom, win, nav } = await bootUnlock(path.join(JS_DIR, 'unlock.js'));
    try {
      const card = win.document.querySelector('#unlock-card');
      await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
      card.querySelector('#unlock-trouble-toggle').click();
      card.querySelector('#unlock-use-password').click();
      const input = card.querySelector('#unlock-password');
      input.value = 'unused-here'; // password manager autofill need not emit input events
      if (trigger === 'click') input.blur(); // keyboard already dismissed after autofill
      let focusedInputs = 0;
      card.addEventListener('focusin', (event) => {
        if (event.target.tagName === 'INPUT') focusedInputs += 1;
      });
      const button = card.querySelector('#unlock-primary');
      if (trigger === 'click') button.click();
      else input.dispatchEvent(new win.KeyboardEvent('keydown', { key: 'Enter', bubbles: true }));
      assert.equal(card.querySelector('#unlock-password'), input, 'autofilled field is not replaced');
      assert.equal(input.value, 'unused-here');
      assert.notEqual(win.document.activeElement, input, 'software keyboard has no focused input');
      assert.equal(input.disabled, true);
      assert.equal(button.disabled, true);
      assert.equal(card.getAttribute('aria-busy'), 'true');
      assert.equal(button.querySelector('[role="status"]').textContent, 'Logging In…');
      assert.equal(card.querySelector('#unlock-busy'), null, 'old working text removed');
      button.click(); // duplicate taps must not start another ceremony
      await until(() => nav.target, 'dashboard navigation');
      assert.equal(focusedInputs, 0, 'login never refocuses a password field');
      assert.equal(SERVER.posts.filter((post) => post.route === 'password').length, 1);
      assert.equal(button.disabled, true, 'progress persists through navigation');
    } finally { dom.window.close(); }
  });
}

test('failed password login restores an editable field and retry button', async () => {
  await buildFixture();
  const { dom, win, nav } = await bootUnlock(path.join(JS_DIR, 'unlock.js'));
  try {
    const card = win.document.querySelector('#unlock-card');
    await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
    card.querySelector('#unlock-trouble-toggle').click();
    card.querySelector('#unlock-use-password').click();
    card.querySelector('#unlock-password').value = 'incorrect';
    card.querySelector('#unlock-primary').click();
    await until(() => !win.AutonomyUnlock._internals.state().busy, 'password failure');
    assert.equal(card.getAttribute('aria-busy'), 'false');
    assert.equal(card.querySelector('#unlock-password').disabled, false);
    assert.equal(card.querySelector('#unlock-password').value, 'incorrect');
    assert.equal(card.querySelector('#unlock-primary').disabled, false);
    assert.equal(card.querySelector('#unlock-primary').textContent, 'Unlock');
    assert.match(card.querySelector('#unlock-error').textContent, /password/);
    assert.equal(nav.target, null);
    card.querySelector('#unlock-password').value = 'unused-here';
    card.querySelector('#unlock-primary').click();
    await until(() => nav.target, 'successful retry');
  } finally { dom.window.close(); }
});

test('a request that never arrived is said in plain words, whatever the browser calls it', async () => {
  await buildFixture();
  for (const says of ['Failed to fetch', 'Failed to fetch dynamically imported module: https://localhost/static/js/a.js', 'Load failed',
    'NetworkError when attempting to fetch resource.', 'error loading dynamically imported module: https://localhost/static/js/a.js']) {
    const { dom, win, nav } = await bootUnlock(path.join(JS_DIR, 'unlock.js'));
    try {
      const card = win.document.querySelector('#unlock-card'), reachable = win.fetch;
      await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
      card.querySelector('#unlock-trouble-toggle').click();
      card.querySelector('#unlock-use-password').click();
      card.querySelector('#unlock-password').value = 'unused-here';
      win.fetch = async () => { throw new TypeError(says); };
      card.querySelector('#unlock-primary').click();
      await until(() => !win.AutonomyUnlock._internals.state().busy, 'the lost request');
      assert.equal(card.querySelector('#unlock-error').textContent.trim(), 'The connection was interrupted. Try again.');
      win.fetch = reachable;
      card.querySelector('#unlock-primary').click();
      await until(() => nav.target, 'the second tap');
    } finally { dom.window.close(); }
  }
});

test('password sign-in previews pending enrollment upfront and submits only after root cleanup', async () => {
  SERVER.posts.length = 0;
  await buildFixture();
  const { win, trace } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { traceRoot: true });
  await until(() => win.AutonomyUnlock._internals.state().factorPolicy, 'factor policy loaded');
  const recipient = await deriveEncapsulationKeypair(crypto.getRandomValues(new Uint8Array(32)),
    FACTOR_RECIPIENT_PURPOSE);
  win.sessionStorage.setItem('autonomy.factor.pending-slot', JSON.stringify({
    factor_id: 'pk.mac', credential_id: SERVER.credId,
    recipient_public_key: recipient.publicKeyHex, label: 'New device',
  }));
  await win.AutonomyUnlock._internals.unlockWithPassword('unused-here');
  const events = trace.events;
  const opened = events.indexOf('root-open');
  assert.ok(opened > events.indexOf('GET /api/identity/unlock/preparation'));
  assert.ok(opened > events.indexOf('POST /api/identity/factor-policy/preview'));
  assert.ok(opened > events.indexOf('POST /api/identity/unlock/password/options'));
  assert.ok(events.indexOf('POST /api/identity/unlock/password') > opened);
  assert.ok(events.indexOf('POST /api/identity/factor-policy/commit') > opened);
  assert.ok(events.indexOf('POST /api/identity/unlock/vault-keys') > opened);
  assert.equal(trace.roots.length, 1, 'one root opening');
  assert.equal(win.sessionStorage.getItem('autonomy.factor.pending-slot'), null);
  assert.ok(SERVER.posts.some((p) => p.route === 'commit' && p.root_signature));
});

for (const failure of ['vault', 'runtime', 'organization']) {
  test(`password sign-in survives unavailable ${failure} inputs and reports failure after root cleanup`, async () => {
    await buildFixture();
    SERVER.preparationFailure = failure;
    const { win, trace, dom } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { traceRoot: true });
    await until(() => win.AutonomyUnlock._internals.state().factorPolicy, 'factor policy loaded');
    await win.AutonomyUnlock._internals.unlockWithPassword('unused-here');
    assert.ok(SERVER.posts.some(post => post.route === 'password' && post.signature));
    const report = SERVER.posts.find(post => post.route === 'report');
    const step = { vault: 'vault-wake', runtime: 'fleet', organization: 'organization-preparation' }[failure];
    assert.ok(report.failed.some(item => item.step === step));
    assert.deepEqual(report.ready, [], 'unprepared work is not ready');
    const handedOff = trace.events.includes('POST /api/identity/unlock/vault-keys');
    assert.equal(handedOff, failure !== 'vault', 'unreadable vault inputs never cause an empty handoff');
    if (failure === 'runtime') assert.equal(report.fleet_arming.outcome, 'runtime-status-unreadable');
    assert.equal(trace.roots.length, 1);
    dom.window.close();
  });
}

test('invalid preparation ciphertext still fails before authentication', async () => {
  await buildFixture();
  SERVER.preparationFailure = 'ciphertext';
  const { win, dom } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { traceRoot: true });
  await until(() => win.AutonomyUnlock._internals.state().factorPolicy, 'factor policy loaded');
  await assert.rejects(win.AutonomyUnlock._internals.unlockWithPassword('unused-here'));
  assert.equal(SERVER.posts.some(post => post.route === 'password'), false);
  dom.window.close();
});

test('password UI enters dashboard after a post-authentication vault failure', async () => {
  await buildFixture();
  SERVER.submissionFailure = 'vault';
  const { win, nav, dom } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { traceRoot: true });
  const card = win.document.getElementById('unlock-card');
  await until(() => card.querySelector('#unlock-primary'), 'unlock button');
  card.querySelector('#unlock-trouble-toggle').click();
  card.querySelector('#unlock-use-password').click();
  const input = await until(() => card.querySelector('#unlock-password'), 'password field');
  input.value = 'unused-here';
  card.querySelector('#unlock-primary').click();
  await until(() => nav.target, 'dashboard navigation after authenticated maintenance failure');
  assert.equal(nav.target, '/');
  assert.ok(SERVER.posts.some(post => post.route === 'password' && post.signature));
  const report = SERVER.posts.find(post => post.route === 'report');
  assert.ok(report.failed.some(item => item.step === 'vault-wake'));
  assert.deepEqual(report.ready, []);
  assert.equal(win.AutonomyUnlock._internals.state().error, null);
  dom.window.close();
});

test('passkey login on a slotless (post-migration) device: PRF requested, access granted, pending slot stashed', async () => {
  await buildFixture();
  // UNLOCK_JS overrides the target source — used to prove this harness turns
  // red against the gate regression that shipped (see the fix commit)
  const { win } = await bootUnlock(process.env.UNLOCK_JS || path.join(JS_DIR, 'unlock.js'));
  const card = win.document.getElementById('unlock-card');
  const button = await until(
    () => card.querySelector('#unlock-primary'),
    'unlock button rendered',
  );
  assert.match(button.textContent, /Face|passkey/i, 'the primary unlock is the passkey ceremony');
  button.click();
  await until(() => SERVER.posts.length >= 1, 'access login POST');

  // 1. the login gesture requested the PRF evaluation
  assert.equal(SERVER.getRequests.length, 1, 'one WebAuthn assertion');
  assert.equal(SERVER.getRequests[0].prfRequested, true, 'PRF requested in the login get()');

  // 2. the access login succeeded (server saw the assertion)
  assert.ok(SERVER.posts[0].credential, 'assertion posted');

  // 3. detection ran DESPITE the passkey holding no root authority, and the
  //    stash carries the correctly derived recipient for THIS device's PRF
  const raw = await until(
    () => win.sessionStorage.getItem('autonomy.factor.pending-slot'),
    'pending-slot stash written',
  );
  const pending = JSON.parse(raw);
  assert.equal(pending.factor_id, 'pk.mac');
  assert.equal(pending.credential_id, SERVER.credId);
  const asrt = await authenticator.getAssertion({
    rpId: RP, origin: ORIGIN, challenge: 'verify', credentialId: SERVER.credId,
    prf: prfEvalExtension().prf,
  });
  const prf = new Uint8Array(prfOutputFromResults(asrt.clientExtensionResults));
  const expected = (await deriveEncapsulationKeypair(prf, FACTOR_RECIPIENT_PURPOSE)).publicKeyHex;
  assert.equal(pending.recipient_public_key, expected,
    'stash holds the v3 recipient derived from this device\'s PRF');
  assert.equal(pending.label, 'New device');
});

test('a login that detects a pending enrollment lands on the shell home, never the last session', async () => {
  SERVER.posts.length = 0; SERVER.getRequests.length = 0;
  await buildFixture();
  const { win, nav } = await bootUnlock(process.env.UNLOCK_JS || path.join(JS_DIR, 'unlock.js'),
    { search: '?next=/session/auto-1234' });
  const card = win.document.getElementById('unlock-card');
  const button = await until(() => card.querySelector('#unlock-primary'), 'unlock button rendered');
  button.click();
  await until(() => win.sessionStorage.getItem('autonomy.factor.pending-slot'), 'pending-slot stash');
  await until(() => nav.target !== null, 'post-login navigation');
  // the first-device dialog lives in the shell's profile drawer — an immersive
  // session surface has no profile control, so the greeting could never show
  assert.equal(nav.target, '/', 'redirect suppressed in favor of the shell home');
});


for (const failure of [null, 'vault', 'runtime', 'organization', 'vault-post']) {
test(`unlock with a recovery code: opens root, posts unlock, lands on credentials (${failure || 'healthy'})`, async () => {
  SERVER.posts.length = 0;
  await buildFixture();
  SERVER.preparationFailure = failure;
  if (failure === 'vault-post') SERVER.submissionFailure = 'vault';
  // add a recovery slot to the fixture armor
  const code = generateRecoveryCode();
  const recipient = await recoveryRecipientPublicKey(code);
  const { recoveryPub } = await deriveRecoveryFactors(code);
  SERVER.armor = await addRecoverySlot(SERVER.armor, {
    rootSeed: SERVER.rootSeed, recoveryRecipientPub: recipient, recoveryPub,
    createdAt: '2026-08-01T00:00:00Z',
  });
  const { win, nav } = await bootUnlock(process.env.UNLOCK_JS || path.join(JS_DIR, 'unlock.js'));
  const card = win.document.getElementById('unlock-card');
  await until(() => card.querySelector('#unlock-primary'), 'unlock button');

  // Trouble → Use a recovery code → recovery input
  card.querySelector('#unlock-trouble-toggle').click();
  const useRec = await until(() => card.querySelector('#unlock-use-recovery'), 'use-recovery link');
  useRec.click();
  const input = await until(() => card.querySelector('#unlock-recovery-input'), 'recovery input');
  input.value = await encodeRecoveryCode(code);
  card.querySelector('#unlock-recovery-submit').click();

  // the root-signed unlock posts, and the land-on-credentials flag is set
  await until(() => SERVER.posts.some((p) => p.route === 'password'), 'unlock posted');
  const posted = SERVER.posts.find((p) => p.route === 'password');
  assert.ok(posted.signature && /^[0-9a-f]{128}$/.test(posted.signature), 'a root signature was posted');
  await until(() => win.sessionStorage.getItem('autonomy.factor.open-credentials') === '1', 'open-credentials flag set');
  const report = await until(() => SERVER.posts.find(post => post.route === 'report'), 'maintenance report');
  if (failure) assert.equal(report.failed.length, 1);
  await until(() => nav.target, 'dashboard navigation');
  assert.equal(nav.target, '/');
});
}


// auto-0qnj0 (63 live rows, Oct 4 to Nov 20): every unlock-page sign-in
// prepared the sign-on, and reconciled each organization's secured layer,
// before its sign-in POST set the session cookie, so every secured-layer
// request answered 401 and the step failed at every sign-in. Phase 2 has no
// transport now: the secured layer is reconciled after the sign-in, and the
// step reports success. All three unlock paths, in one run.
test('every unlock path reconciles the secured layer after its sign-in, and reports no failure', async () => {
  for (const way of ['password', 'recovery', 'passkey']) {
    await buildFixture();
    SERVER.organizations = [securedOrganization()];
    let code = null;
    if (way === 'recovery') {
      code = generateRecoveryCode();
      const { recoveryPub } = await deriveRecoveryFactors(code);
      SERVER.armor = await addRecoverySlot(SERVER.armor, {
        rootSeed: SERVER.rootSeed, recoveryRecipientPub: await recoveryRecipientPublicKey(code),
        recoveryPub, createdAt: '2026-08-01T00:00:00Z',
      });
    }
    if (way === 'passkey') await makePasskeyRootAuthorizing();
    const { win, trace, dom } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { traceRoot: true });
    try {
      const card = win.document.getElementById('unlock-card');
      await until(() => win.AutonomyUnlock._internals.state().factorPolicy, `${way}: factor policy loaded`);
      if (way === 'password') await win.AutonomyUnlock._internals.unlockWithPassword('unused-here');
      if (way === 'passkey') await win.AutonomyUnlock._internals.unlockWithPasskey();
      if (way === 'recovery') {
        await until(() => card.querySelector('#unlock-primary'), 'unlock button');
        card.querySelector('#unlock-trouble-toggle').click();
        (await until(() => card.querySelector('#unlock-use-recovery'), 'use-recovery link')).click();
        (await until(() => card.querySelector('#unlock-recovery-input'), 'recovery input')).value =
          await encodeRecoveryCode(code);
        card.querySelector('#unlock-recovery-submit').click();
      }
      const signIn = { password: 'POST /api/identity/unlock/password',
        recovery: 'POST /api/identity/unlock/password', passkey: 'POST /api/identity/unlock/passkey' }[way];
      const layer = 'GET /api/vault/secured-layer?org=acme';
      await until(() => trace.events.includes(layer), `${way}: the secured layer is read`);
      assert.ok(trace.events.indexOf(layer) > trace.events.indexOf(signIn),
        `${way}: read after the sign-in: ${trace.events.join(', ')}`);
      const report = await until(() => SERVER.posts.find(post => post.route === 'report'), `${way}: report`);
      assert.deepEqual(report.failed.filter(f => f.step === 'secured-layer'), [], way);
      assert.deepEqual(SERVER.posts.filter(p => p.route === 'ceremony-error' && p.ceremony === 'secured-layer'), [], way);
    } finally { dom.window.close(); }
  }
});

// auto-1fwa2: a fleet completion that cannot complete threw inside
// prepareSignon, before the credential POST, so the operator was not signed in
// at all and saw the raw text. The sign-in now proceeds and reports the fleet
// step.
test('a fleet completion that cannot complete does not stop the password sign-in; the report names fleet', async () => {
  await buildFixture();
  SERVER.preparationFailure = 'completion-mismatch';
  const { win, dom } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { traceRoot: true });
  await until(() => win.AutonomyUnlock._internals.state().factorPolicy, 'factor policy loaded');
  await win.AutonomyUnlock._internals.unlockWithPassword('unused-here');
  assert.ok(SERVER.posts.some(post => post.route === 'password' && post.signature), 'signed in');
  const report = SERVER.posts.find(post => post.route === 'report');
  assert.ok(report, 'the sign-in report was posted');
  assert.deepEqual(report.failed.filter(item => item.step === 'fleet').map(item => item.error),
    ['opened personal root does not match this Fleet request']);
  assert.equal(report.fleet_arming.attempted, false);
  dom.window.close();
});

// auto-epaph: a vault or storage-key preparation throw stopped the sign-in
// before the credential POST. The sign-in now proceeds and reports the step.
for (const [failure, step, error] of [
  ['vault-anchor-malformed', 'vault-wake', 'X25519 encapsulation public key must be lowercase hexadecimal'],
  ['delegate-context-malformed', 'organization-delegate', 'genesisId must be 64 lowercase hex chars'],
]) {
  test(`a ${step} preparation that throws does not stop the password sign-in; the report names it`, async () => {
    await buildFixture();
    SERVER.preparationFailure = failure;
    const { win, dom } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { traceRoot: true });
    await until(() => win.AutonomyUnlock._internals.state().factorPolicy, 'factor policy loaded');
    await win.AutonomyUnlock._internals.unlockWithPassword('unused-here');
    assert.ok(SERVER.posts.some(post => post.route === 'password' && post.signature), 'signed in');
    const report = SERVER.posts.find(post => post.route === 'report');
    assert.ok(report, 'the sign-in report was posted');
    assert.ok(report.failed.some(item => item.step === step && item.error === error), JSON.stringify(report.failed));
    dom.window.close();
  });
}

// ── the locked vault (sign-ins survive a restart; the vault's keys don't) ──

test('a locked vault says so, offers only a sign-in that opens the keys, and Not now', async () => {
  await buildFixture();
  SERVER.vaultLocked = true;
  const { dom, win, nav } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { search: '?next=%2Fbeads%3Fid%3D7' });
  try {
    const card = win.document.querySelector('#unlock-card');
    await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
    assert.equal(card.querySelector('[data-testid="unlock-title"]').textContent, 'Your vault is locked');
    assert.equal(card.querySelector('[data-testid="unlock-sub"]').textContent, 'Sign in to open it again.');
    assert.ok(card.querySelector('[data-testid="unlock-vault-padlock"]'));
    // This fixture's passkey opens the dashboard only, so it can't open the
    // vault: the password is offered, not Face ID.
    assert.equal(win.AutonomyUnlock._internals.state().mode, 'password');
    assert.ok(card.querySelector('#unlock-password'));
    assert.equal(card.querySelector('#unlock-back-passkey'), null);
    card.querySelector('#unlock-not-now').click();
    assert.equal(nav.target, '/beads?id=7');
  } finally { dom.window.close(); }
});

test('a passkey made at another address is never offered: the password stands there', async () => {
  for (const locked of [true, false]) {
    await buildFixture();
    await makePasskeyRootAuthorizing();
    SERVER.vaultLocked = locked;
    SERVER.madeAt = 'home.maya-chen.serve.example.net';
    const { dom, win } = await bootUnlock(path.join(JS_DIR, 'unlock.js'));
    try {
      const card = win.document.querySelector('#unlock-card');
      await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
      assert.equal(win.AutonomyUnlock._internals.state().mode, 'password');
      assert.ok(card.querySelector('#unlock-password'), 'the field, at once');
      assert.equal(card.querySelector('#unlock-primary').textContent, 'Unlock');
      assert.equal(card.querySelector('#unlock-back-passkey'), null);
    } finally { dom.window.close(); }
  }
});

test('the passkey is called what this device calls it', async () => {
  for (const [userAgent, word] of [
    ['Mozilla/5.0 (Windows NT 10.0; Win64; x64) Edg/143.0', 'Windows Hello'], ['Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)', 'Touch ID'],
    ['Mozilla/5.0 (iPhone; CPU iPhone OS 19_0 like Mac OS X)', 'Face ID'], ['Mozilla/5.0 (X11; Linux x86_64)', 'your passkey']]) {
    await buildFixture();
    await makePasskeyRootAuthorizing();
    const { dom, win } = await bootUnlock(path.join(JS_DIR, 'unlock.js'), { userAgent });
    try {
      const card = win.document.querySelector('#unlock-card');
      await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
      assert.equal(card.querySelector('#unlock-primary').textContent, 'Unlock with ' + word);
      assert.equal(card.querySelector('[data-testid="unlock-sub"]').textContent, 'Use ' + word + ' to open your dashboard.');
      if (word !== 'Face ID') { card.querySelector('#unlock-trouble-toggle').click(); card.querySelector('#unlock-tech-toggle').click(); assert.doesNotMatch(card.textContent, /Face/); }
    } finally { dom.window.close(); }
  }
});

test('an unlock from the locked state tells the shell, so it never loops back', async () => {
  await buildFixture();
  SERVER.vaultLocked = true;
  const { dom, win, nav } = await bootUnlock(path.join(JS_DIR, 'unlock.js'));
  try {
    const card = win.document.querySelector('#unlock-card');
    await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
    card.querySelector('#unlock-password').value = 'unused-here';
    card.querySelector('#unlock-primary').click();
    await until(() => nav.target, 'unlocked');
    assert.ok(Number(win.sessionStorage.getItem('autonomy.vault.just-unlocked')) > 0);
  } finally { dom.window.close(); }
});

test('an open vault keeps the ordinary unlock card', async () => {
  await buildFixture();
  const { dom, win } = await bootUnlock(path.join(JS_DIR, 'unlock.js'));
  try {
    const card = win.document.querySelector('#unlock-card');
    await until(() => card.querySelector('#unlock-primary'), 'unlock ready');
    assert.equal(card.querySelector('[data-testid="unlock-title"]').textContent, 'Unlock dashboard');
    assert.equal(card.querySelector('#unlock-not-now'), null);
  } finally { dom.window.close(); }
});
