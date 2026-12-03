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

function boot({ failed = [], submitThrows = null, passkeys = true, recovery = null } = {}) {
  const dom = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url: 'http://localhost/welcome' });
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
  w.AutonomyNetworkSession = { _internals: { bytesToHex: b => Buffer.from(b).toString('hex') } };
  w.fetch = async (url, options = {}) => {
    if (url === '/api/identity/status') return reply(200, { personal_identity: null });
    if (url === '/api/orgs') return reply(200, { orgs: [{ org: { slug: 'grokbot' },
      identity_resolved: { slug: 'grokbot', name: 'grokbot', initial: 'G', color: '#333' } }] });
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
    './ceremony/root-factor-policy.js': { openArmorWithPassword: async () => ({ seed: new Uint8Array(32), signingKey: {} }) },
    './onboarding-secrets.js': { loadOrgSecrets: async () => [] },
    './ceremony/recovery-enrol.js': recovery || undefined,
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

test('the passkey part, opened on the final address, can be skipped for the password alone', async () => {
  const { w } = boot();
  let skipped = 0;
  w.addEventListener('autonomy:passkey-skipped', () => { skipped += 1; });
  await w.AutonomyOnboarding.open({ step: 2 });
  const doc = w.document;
  assert.match(doc.querySelector('[data-testid="onboarding-count"]').textContent, /Step 2 of 4/);
  assert.equal(doc.querySelector('#onboarding-primary').textContent, 'Create passkey');
  doc.querySelector('#onboarding-skip-passkey').click();
  await settle();
  assert.equal(doc.querySelector('#network-onboarding'), null);
  assert.equal(skipped, 1);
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

test('the overlay carries the Welcome page count and has no organization step', async () => {
  const { w } = boot();
  await w.AutonomyOnboarding.open();
  const doc = w.document;
  assert.match(doc.querySelector('[data-testid="onboarding-count"]').textContent, /Step 1 of 4/);
  assert.equal(doc.querySelector('[data-testid="onboarding-step-orgs"]'), null);
  assert.doesNotMatch(doc.body.textContent, /of 3|Organizations|already on this machine/);
  assert.equal(doc.querySelector('#onboarding-primary').textContent, 'Continue');
  assert.equal(doc.querySelector('#onboarding-skip-passkey'), null);
  // Opened from the Welcome page, the way out of the name step is Back to it.
  assert.equal(doc.querySelector('#onboarding-close').textContent, 'Back');
  // A caller asking for the retired organization step gets the passkey part.
  await w.AutonomyOnboarding.open({ step: 3 });
  assert.equal(doc.querySelector('#network-onboarding').getAttribute('data-step'), '2');
});

// The recovery code (auto-60mc9) is shown before the identity is created and
// sealed into the armor in the same write, so founding never refuses.
test('the recovery code is shown, must be saved, and is sealed into the stored armor', async () => {
  const seen = { armored: null };
  const code = new Uint8Array([1, 2, 3, 4]);
  const { w, calls } = boot({ recovery: {
    newRecoveryCode: async () => ({ code, printable: 'TIDE-HARBOUR-41-LANTERN' }),
    armorWithRecoveryCode: async (armor, opts) => { seen.armored = [armor, Array.from(opts.recoveryCode)]; return 'ARMOR+RECOVERY'; },
  } });
  await w.AutonomyOnboarding.open();
  const q = s => w.document.querySelector(s);
  q('#onboarding-name').value = 'Grok';
  q('#onboarding-password').value = 'correct-horse-battery';
  q('#onboarding-password2').value = 'correct-horse-battery';
  q('#onboarding-primary').click();
  await settle();
  assert.equal(q('[data-testid="onboarding-recovery-code"]').textContent, 'TIDE-HARBOUR-41-LANTERN');
  assert.ok(q('#onboarding-fields').classList.contains('hidden'));
  assert.equal(q('#onboarding-primary').disabled, true);   // not until it is saved
  assert.equal(calls.posts.length, 0);                      // nothing created yet
  const saved = q('#onboarding-recovery-saved');
  saved.checked = true;
  saved.dispatchEvent(new w.Event('change'));
  q('#onboarding-primary').click();
  for (let i = 0; i < 20 && q('#network-onboarding'); i++) await settle();
  assert.deepEqual(seen.armored, ['ARMOR', [1, 2, 3, 4]]);
  assert.equal(calls.bodies[0].armored_private_key, 'ARMOR+RECOVERY');
  assert.deepEqual(Array.from(code), [0, 0, 0, 0]);         // zeroed once sealed
});

test('Back from the recovery code returns to the fields and drops the code', async () => {
  const code = new Uint8Array([9, 9]);
  const { w } = boot({ recovery: { newRecoveryCode: async () => ({ code, printable: 'X' }) } });
  await w.AutonomyOnboarding.open();
  const q = s => w.document.querySelector(s);
  q('#onboarding-name').value = 'Grok';
  q('#onboarding-password').value = 'correct-horse-battery';
  q('#onboarding-password2').value = 'correct-horse-battery';
  q('#onboarding-primary').click();
  await settle();
  q('#onboarding-close').click();
  assert.ok(q('#network-onboarding'));
  assert.ok(!q('#onboarding-fields').classList.contains('hidden'));
  assert.deepEqual(Array.from(code), [0, 0]);
});
