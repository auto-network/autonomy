// A local sign-on (auto-4xz33): first-run onboarding prepares the sign-on
// phases with { registry: false }. No registry step is prepared (personal
// registration, serving credential, binding renewal, checkpoint), and an
// organization the installer created but has not founded is not attempted,
// so neither appears as a failure. An ordinary sign-in is unchanged.
//
//   node --test tools/dashboard/static/js/ceremony/tests/signon-local.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { prepareSignon, REGISTRY_STEPS } from '../signon-phases.js';
import { deriveAuditedRecipient } from '../vault-unlock.js';
import { sealToEncapsulationKey } from '../sealing.js';

const PURPOSE = 'autonomy/identity/sign-in-preparation/v1';
const hex = bytes => Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');

// What the dashboard seals for a fresh identity on a node first-run with
// --first-org grokbot whose registry is unreachable (field report e52e2643).
const INPUTS = {
  vault: { error: 'recovery-unavailable' },
  runtime: { enabled: false },
  completion: null,
  personal_serve: { error: 'serving-status-unreadable' },
  organizations: [{ slug: 'grokbot', error: 'org-not-founded' }],
};

async function sealedFor(seed) {
  const audited = await deriveAuditedRecipient(seed);
  const raw = new TextEncoder().encode(JSON.stringify(INPUTS));
  return { sealed: hex(await sealToEncapsulationKey(raw, audited.publicKeyHex, PURPOSE)) };
}

// The root maintenance a registry sign-in would prepare: a personal
// registration and serving credential when handed a runtime.
function signon(seen) {
  return { _internals: { prepareRootMaintenance: async (seed, orgs, runtime) => {
    seen.push(runtime);
    return [{ step: 'binding', url: '/api/network/register' },
            { step: 'serve-cert', url: '/api/network/serve-cert' },
            { step: 'checkpoint', url: '/api/network/membership-checkpoint', org: 'acme' }];
  } } };
}

test('a local sign-on prepares no registry step and fails on nothing it did not attempt', async () => {
  const seed = crypto.getRandomValues(new Uint8Array(32));
  const seen = [];
  const prepared = await prepareSignon(seed, await sealedFor(seed), signon(seen), { registry: false });
  assert.deepEqual(seen, [null], 'no runtime: no personal registration is prepared');
  assert.ok(prepared.posts.every(post => !REGISTRY_STEPS.has(post.step)),
    'no binding, serving credential or checkpoint post');
  assert.ok(!prepared.failures.some(f => f.step === 'organization-preparation'),
    'the unfounded installer organization is not a failure');
  assert.ok(!prepared.failures.some(f => f.step === 'serve-cert'),
    'the serving credential is not a failure');
  assert.ok(prepared.posts.some(post => post.step === 'personal-persona'),
    'local setup still runs');
});

test('an ordinary sign-in still prepares and reports the registry work', async () => {
  const seed = crypto.getRandomValues(new Uint8Array(32));
  const seen = [];
  const prepared = await prepareSignon(seed, await sealedFor(seed), signon(seen));
  assert.ok(prepared.failures.some(f => f.step === 'organization-preparation' && f.error === 'org-not-founded'));
  assert.ok(prepared.failures.some(f => f.step === 'serve-cert'));
  assert.ok(prepared.posts.some(post => post.step === 'binding'));
});
