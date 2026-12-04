/* First-run onboarding never stops at step 1 (auto-4xz33): once the identity
 * is stored, the overlay always advances to the passkey step, prepares the
 * sign-on locally (no registry), shows unfinished local setup as a calm
 * notice with the detail behind a disclosure, and offers to continue without
 * a passkey. The overlay is step 1 of the Welcome page's four (auto-ft7nt):
 * after the passkey, or without one, it closes and the Welcome page carries
 * on with the address, the organization and the assistant.
 *
 *   node --test tools/dashboard/tests/network_onboarding_local.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const here = path.dirname(fileURLToPath(import.meta.url));
const { JSDOM } = createRequire(import.meta.url)('jsdom');
const SOURCE = fs.readFileSync(path.join(here, '../static/js/network-onboarding.js'), 'utf8');

function reply(status, body) {
  return { ok: status < 400, status, json: async () => body };
}

function boot({ failed = [], submitThrows = null, passkeys = true, recovery = null, armorHasRecovery = true, rootFactor = null, url = 'http://localhost/welcome' } = {}) {
  const dom = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url });
  const w = dom.window;
  const calls = { posts: [], prepareOptions: [] };
  w.__AUTONOMY_WELCOME_SHELL__ = true;   // no ambient auto-open
  if (!w.crypto || !w.crypto.getRandomValues) w.crypto = globalThis.crypto;
  if (passkeys) { w.PublicKeyCredential = function () {}; w.navigator.credentials = {}; }
  w.AutonomyNetworkIdentity = { _internals: {
    generateEd25519: async () => ({ seed: new Uint8Array(32), pubHex: 'ab'.repeat(32) }),
    armorSeed: async () => 'ARMOR',
    importSigningKey: async () => ({}),
  } };
  calls.enrolled = [];
  w.AutonomyNetworkSession = { _internals: {
    bytesToHex: b => Buffer.from(b).toString('hex'),
    enrollPasskey: async (opts) => { calls.enrolled.push(opts.label); return { ok: true, credential_id: 'cred-1', factor_recipient_public_key: 'fe' }; },
  } };
  w.fetch = async (url, options = {}) => {
    if (url === '/api/identity/status') return reply(200, { personal_identity: null });
    if (url === '/api/orgs') return reply(200, { orgs: [{ org: { slug: 'grokbot' },
      identity_resolved: { slug: 'grokbot', name: 'grokbot', initial: 'G', color: '#333' } }] });
    if (url === '/api/identity/personal' && options.method !== 'POST') return reply(200, { armored_private_key: 'ARMOR' });
    if (url === '/api/identity/personal' && options.method === 'POST') {
      calls.posts.push(url);
      calls.bodies = (calls.bodies || []).concat([JSON.parse(options.body)]);
      return calls.posts.length > 1
        ? reply(409, { error: 'a personal identity already exists' })
        : reply(200, { ok: true });
    }
    return reply(404, { error: 'not stubbed: ' + url });
  };
  w.eval(SOURCE);
  const deps = w.AutonomyOnboarding._internals.deps;
  deps.load = async (p) => ({
    './ceremony/vault-unlock.js': { deriveAuditedRecipient: async () => ({ publicKeyHex: 'cd'.repeat(32) }) },
    './ceremony/fleet-enrollment.js': { mintLocalFleetRosterEntry: async () => ({}) },
    './ceremony/root-factor-policy.js': {
      openArmorWithPassword: async () => ({ seed: new Uint8Array(32), signingKey: {} }),
      parseFactorPolicyArmor: async () => (armorHasRecovery ? { recovery: { recipient_public_key: 'ef' } } : {}),
    },
    './onboarding-secrets.js': { loadOrgSecrets: async () => [] },
    './ceremony/recovery-enrol.js': recovery || undefined,
    './ceremony/passkey-root-factor.js': rootFactor || undefined,
    './ceremony/signon-phases.js': {
      fetchPreparation: async () => ({ sealed: '00' }),
      prepareSignon: async (seed, enc, session, opts) => { calls.prepareOptions.push(opts); return {}; },
      submitSignon: async () => { if (submitThrows) throw new Error(submitThrows); return { failed }; },
    },
  })[p];
  return { w, calls };
}

const settle = () => new Promise(resolve => setTimeout(resolve, 20));

async function createIdentity(w) {
  await w.AutonomyOnboarding.open();
  const q = s => w.document.querySelector(s);
  q('#onboarding-name').value = 'Grok';
  q('#onboarding-password').value = 'correct-horse-battery';
  q('#onboarding-password2').value = 'correct-horse-battery';
  q('#onboarding-primary').click();
  const step = () => (q('#network-onboarding') || { getAttribute: () => null }).getAttribute('data-step');
  for (let i = 0; i < 20 && step() === '1'; i++) await settle();
}

// The passkey waits for the final address (operator, 2026-12-03): the
// first run asks for the name and password, then hands back to the Welcome
// page, which offers the passkey once the address is chosen.
test('identity creation prepares the sign-on locally and hands back to the Welcome page', async () => {
  const { w, calls } = boot();
  await createIdentity(w);
  assert.equal(w.document.querySelector('#network-onboarding'), null);
  assert.equal(JSON.stringify(calls.prepareOptions), JSON.stringify([{ registry: false }]));
  assert.equal(calls.posts.length, 1);
});

test('unfinished local setup is a calm notice, not an error, and never re-creates the identity', async () => {
  const { w, calls } = boot({ failed: [{ step: 'vault-wake', error: 'recovery-unavailable' }] });
  await createIdentity(w);
  const doc = w.document;
  assert.equal(doc.querySelector('#network-onboarding').getAttribute('data-step'), 'ready');
  const notice = doc.querySelector('[data-testid="onboarding-setup-notice"]');
  assert.ok(notice);
  const visible = notice.textContent.replace(doc.querySelector('[data-testid="onboarding-setup-detail"]').textContent, '');
  assert.ok(!/recovery-unavailable|vault-wake/.test(visible), 'codes stay under Technical detail');
  assert.match(doc.querySelector('[data-testid="onboarding-setup-detail"]').textContent, /vault-wake: recovery-unavailable/);
  assert.ok(doc.querySelector('#onboarding-error').classList.contains('hidden'));
  assert.equal(calls.posts.length, 1);
  doc.querySelector('#onboarding-primary').click();
  await settle();
  assert.equal(doc.querySelector('#network-onboarding'), null);
});

test('a setup step that throws still advances: the identity is already stored', async () => {
  const { w } = boot({ submitThrows: 'network down' });
  await createIdentity(w);
  assert.equal(w.document.querySelector('#network-onboarding').getAttribute('data-step'), 'ready');
  assert.match(w.document.querySelector('[data-testid="onboarding-setup-detail"]').textContent, /network down/);
});

// Secure your account (Welcome step 3, on the final address): the password
// once, the recovery code when the identity has none, then a passkey.
test('Secure your account shows the recovery code, requires saving it, and enrols it', async () => {
  const code = new Uint8Array([1, 2, 3, 4]);
  const enrolled = [];
  const { w } = boot({ armorHasRecovery: false, recovery: {
    newRecoveryCode: async () => ({ code, printable: 'TIDE-HARBOUR-41-LANTERN' }),
    enrolRecoveryCode: async (opts) => { enrolled.push([opts.password, Array.from(opts.recoveryCode)]); return { generation: 1 }; },
  } });
  let skipped = 0;
  w.addEventListener('autonomy:passkey-skipped', () => { skipped += 1; });
  await w.AutonomyOnboarding.open({ step: 2 });
  const q = s => w.document.querySelector(s);
  assert.match(q('[data-testid="onboarding-count"]').textContent, /Step 3 of 5/);
  assert.equal(q('#network-onboarding h1').textContent, 'Secure your account');
  assert.equal(q('[data-testid="onboarding-recovery-code"]').textContent, 'TIDE-HARBOUR-41-LANTERN');
  assert.equal(q('#onboarding-primary').textContent, 'Create passkey');
  assert.equal(q('#onboarding-primary').disabled, true);          // not until it is saved
  q('#onboarding-skip-passkey').click();
  await settle();
  assert.equal(enrolled.length, 0);                                // skipping does not skip saving
  q('#onboarding-addkey-password').value = 'correct-horse-battery';
  const saved = q('#onboarding-recovery-saved');
  saved.checked = true;
  saved.dispatchEvent(new w.Event('change'));
  assert.equal(q('#onboarding-primary').disabled, false);
  q('#onboarding-skip-passkey').click();
  for (let i = 0; i < 20 && q('#network-onboarding'); i++) await settle();
  assert.deepEqual(enrolled, [['correct-horse-battery', [1, 2, 3, 4]]]);
  assert.deepEqual(Array.from(code), [0, 0, 0, 0]);               // zeroed once enrolled
  assert.equal(skipped, 1);
  assert.equal(q('#network-onboarding'), null);
});

test('an identity that already has a recovery code is asked only for the passkey', async () => {
  const { w } = boot({ armorHasRecovery: true, recovery: { newRecoveryCode: async () => { throw new Error('not asked'); } } });
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(w.document.querySelector('[data-testid="onboarding-recovery"]'), null);
  assert.equal(w.document.querySelector('#onboarding-primary').disabled, false);
});

test('a browser that cannot create passkeys says so and continues', async () => {
  const { w } = boot({ passkeys: false });
  await w.AutonomyOnboarding.open({ step: 2 });
  const doc = w.document;
  assert.ok(doc.querySelector('[data-testid="onboarding-no-passkey"]'));
  doc.querySelector('#onboarding-primary').click();
  await settle();
  assert.equal(doc.querySelector('#network-onboarding'), null);
});

test('the name step carries the Welcome page count, asks no recovery code and has no organization step', async () => {
  const { w } = boot();
  await w.AutonomyOnboarding.open();
  const doc = w.document;
  assert.match(doc.querySelector('[data-testid="onboarding-count"]').textContent, /Step 1 of 5/);
  assert.equal(doc.querySelector('[data-testid="onboarding-step-orgs"]'), null);
  assert.equal(doc.querySelector('[data-testid="onboarding-recovery"]'), null);
  assert.doesNotMatch(doc.body.textContent, /of 3|Organizations|already on this machine/);
  assert.equal(doc.querySelector('#onboarding-primary').textContent, 'Continue');
  assert.equal(doc.querySelector('#onboarding-skip-passkey'), null);
  // Opened from the Welcome page, the way out of the name step is Back to it.
  assert.equal(doc.querySelector('#onboarding-close').textContent, 'Back');
  // A caller asking for the retired organization step gets Secure your account.
  await w.AutonomyOnboarding.open({ step: 3 });
  assert.equal(doc.querySelector('#network-onboarding').getAttribute('data-step'), '2');
});

// The passkey also opens the identity (operator, 2026-12-04: password OR
// passkey, either alone): granted right after it is created, with the
// password typed on Secure your account.
async function secureWithPasskey(w) {
  await w.AutonomyOnboarding.open({ step: 2 });
  const q = s => w.document.querySelector(s);
  q('#onboarding-addkey-password').value = 'correct-horse-battery';
  q('#onboarding-primary').click();
  for (let i = 0; i < 30 && q('#network-onboarding') && q('#network-onboarding').getAttribute('data-step') === '2'; i++) await settle();
}

test('a new passkey is granted as a root factor with the same password', async () => {
  const grants = [];
  const { w, calls } = boot({ rootFactor: { grantPasskeyRootFactor: async (opts) => { grants.push([opts.password, opts.enrolled.credential_id]); } } });
  await secureWithPasskey(w);
  assert.deepEqual(calls.enrolled, ['This device']);
  assert.deepEqual(grants, [['correct-horse-battery', 'cred-1']]);
  assert.equal(w.document.querySelector('#network-onboarding'), null);
});

test('a passkey that cannot hold the identity stays for sign-in and says so', async () => {
  const { w } = boot({ rootFactor: { grantPasskeyRootFactor: async () => { throw new Error('this passkey can sign in but cannot hold your identity (no PRF)'); } } });
  await secureWithPasskey(w);
  const doc = w.document;
  assert.equal(doc.querySelector('#network-onboarding').getAttribute('data-step'), 'passkey-note');
  assert.match(doc.querySelector('[data-testid="onboarding-passkey-note"]').textContent, /signs you in to this dashboard/);
  assert.match(doc.querySelector('[data-testid="onboarding-passkey-note"] details').textContent, /no PRF/);
  doc.querySelector('#onboarding-primary').click();
  await settle();
  assert.equal(doc.querySelector('#network-onboarding'), null);
});

test('a dashboard without the root-factor module keeps the passkey for sign-in and finishes', async () => {
  const { w, calls } = boot();
  await secureWithPasskey(w);
  assert.deepEqual(calls.enrolled, ['This device']);
  assert.equal(w.document.querySelector('#network-onboarding'), null);
});

// Safari's "Use Strong Password" fills only fields in a real form with a
// username beside them (Mac run 5): the name step is that form, its hidden
// username mirrors the name, and submitting it (Enter) is Continue.
test('the name step is a form with a username field, and Enter continues', async () => {
  const { w, calls } = boot();
  await w.AutonomyOnboarding.open();
  const q = s => w.document.querySelector(s);
  const form = q('#onboarding-you-form');
  assert.ok(form && form.tagName === 'FORM');
  assert.equal(q('#onboarding-username').getAttribute('autocomplete'), 'username');
  assert.equal(q('#onboarding-password').getAttribute('autocomplete'), 'new-password');
  assert.equal(q('#onboarding-password2').getAttribute('autocomplete'), 'new-password');
  q('#onboarding-name').value = 'Grok';
  q('#onboarding-name').dispatchEvent(new w.Event('input'));
  assert.equal(q('#onboarding-username').value, 'Grok');
  q('#onboarding-password').value = 'correct-horse-battery';
  q('#onboarding-password2').value = 'correct-horse-battery';
  form.dispatchEvent(new w.Event('submit', { cancelable: true }));
  for (let i = 0; i < 20 && q('#network-onboarding'); i++) await settle();
  assert.equal(calls.posts.length, 1);
});

// Every password prompt carries the identity's name as its username, and
// Secure your account's password is a real form (Mac run 5, option A); the
// localhost hint appears only away from localhost.
test('Secure your account: the password in a form with the name as username', async () => {
  const { w } = boot();
  await w.AutonomyOnboarding.open({ step: 2 });
  const q = s => w.document.querySelector(s);
  assert.ok(q('#onboarding-secure-form') && q('#onboarding-secure-form').tagName === 'FORM');
  assert.equal(q('[data-testid="onboarding-addkey-username"]').getAttribute('autocomplete'), 'username');
  assert.equal(q('#onboarding-addkey-password').getAttribute('autocomplete'), 'current-password');
  assert.equal(q('[data-testid="onboarding-password-hint"]'), null);   // on localhost
});

test('on the new address, the password hint says where the saved password is', async () => {
  const { w } = boot({ url: 'https://home.maya-e8e5cccd115590e36e55.serve.auto.network/welcome' });
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(w.document.querySelector('[data-testid="onboarding-password-hint"]').textContent,
    'Your password may be saved under localhost. Re-enter it now to save it under your new domain.');
});
