/* First-run onboarding never stops at step 1 (auto-4xz33): once the identity
 * is stored, the overlay always advances to the passkey step, prepares the
 * sign-on locally (no registry), shows unfinished local setup as a calm
 * notice with the detail behind a disclosure, and offers to continue without
 * a passkey to the organization step.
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

function boot({ failed = [], submitThrows = null, passkeys = true } = {}) {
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
  for (let i = 0; i < 20 && q('#network-onboarding').getAttribute('data-step') === '1'; i++) await settle();
}

test('identity creation advances to the passkey step with the sign-on prepared locally', async () => {
  const { w, calls } = boot();
  await createIdentity(w);
  const overlay = w.document.querySelector('#network-onboarding');
  assert.equal(overlay.getAttribute('data-step'), '2');
  assert.equal(JSON.stringify(calls.prepareOptions), JSON.stringify([{ registry: false }]));
  assert.equal(w.document.querySelector('[data-testid="onboarding-setup-notice"]'), null);
  assert.equal(calls.posts.length, 1);
});

test('unfinished local setup is a calm notice, not an error, and never re-creates the identity', async () => {
  const { w, calls } = boot({ failed: [{ step: 'vault-wake', error: 'recovery-unavailable' }] });
  await createIdentity(w);
  const doc = w.document;
  assert.equal(doc.querySelector('#network-onboarding').getAttribute('data-step'), '2');
  const notice = doc.querySelector('[data-testid="onboarding-setup-notice"]');
  assert.ok(notice);
  const visible = notice.textContent.replace(doc.querySelector('[data-testid="onboarding-setup-detail"]').textContent, '');
  assert.ok(!/recovery-unavailable|vault-wake/.test(visible), 'codes stay under Technical detail');
  assert.match(doc.querySelector('[data-testid="onboarding-setup-detail"]').textContent, /vault-wake: recovery-unavailable/);
  assert.ok(doc.querySelector('#onboarding-error').classList.contains('hidden'));
  assert.equal(calls.posts.length, 1);
});

test('a setup step that throws still advances: the identity is already stored', async () => {
  const { w } = boot({ submitThrows: 'network down' });
  await createIdentity(w);
  assert.equal(w.document.querySelector('#network-onboarding').getAttribute('data-step'), '2');
  assert.match(w.document.querySelector('[data-testid="onboarding-setup-detail"]').textContent, /network down/);
});

test('continuing without a passkey reaches the organization step', async () => {
  const { w } = boot();
  await createIdentity(w);
  w.document.querySelector('#onboarding-skip-passkey').click();
  await settle();
  const overlay = w.document.querySelector('#network-onboarding');
  assert.equal(overlay.getAttribute('data-step'), '3');
  assert.ok(w.document.querySelector('[data-testid="onboarding-step-orgs"]'));
});

test('a browser that cannot create passkeys says so and continues to the organization step', async () => {
  const { w } = boot({ passkeys: false });
  await createIdentity(w);
  const doc = w.document;
  assert.ok(doc.querySelector('[data-testid="onboarding-no-passkey"]'));
  doc.querySelector('#onboarding-primary').click();
  await settle();
  assert.equal(doc.querySelector('#network-onboarding').getAttribute('data-step'), '3');
});
