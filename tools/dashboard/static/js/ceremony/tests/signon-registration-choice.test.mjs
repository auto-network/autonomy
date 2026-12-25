// The person's registration choice decides a sign-in's personal registry work
// (auto-m2op1). signon_preparation seals `registration: {registry, choice}`;
// a caller that passes no `registry` option follows it. Declined: no personal
// registration, serving credential or personal relay runtime, and an
// organization not on the registry is not a failure, while an organization
// the person belongs to keeps its own renewal. Opted in, or no choice with a
// personal binding (the server reports registry: true): as today.
//
//   node --test tools/dashboard/static/js/ceremony/tests/signon-registration-choice.test.mjs
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { prepareSignon, registryMode, submitSignon } from '../signon-phases.js';
import { deriveAuditedRecipient } from '../vault-unlock.js';
import { sealToEncapsulationKey } from '../sealing.js';

const PURPOSE = 'autonomy/identity/sign-in-preparation/v1';
const hex = bytes => Array.from(bytes, b => b.toString(16).padStart(2, '0')).join('');

function inputs(registration) {
  const body = {
    vault: { error: 'recovery-unavailable' },
    runtime: { enabled: false },
    completion: null,
    personal_serve: { status: 'missing', required: true },
    organizations: [{ slug: 'grokbot', error: 'org-not-founded' },
                    { slug: 'drafts', error: 'org-not-registered' }],
  };
  if (registration !== undefined) body.registration = registration;
  return body;
}

async function sealedFor(seed, body) {
  const audited = await deriveAuditedRecipient(seed);
  const raw = new TextEncoder().encode(JSON.stringify(body));
  return { sealed: hex(await sealToEncapsulationKey(raw, audited.publicKeyHex, PURPOSE)) };
}

// The root maintenance a sign-in prepares when handed a runtime: the personal
// registration and serving credential, and a registered organization's renewal.
function signon(seen) {
  return { _internals: { prepareRootMaintenance: async (seed, orgs, runtime) => {
    seen.push(runtime);
    return [{ step: 'binding', url: '/api/network/register', body: { org: null } },
            { step: 'serve-cert', url: '/api/network/serve-cert', body: { org: null } },
            { step: 'binding', url: '/api/network/renew', org: 'acme' },
            { step: 'checkpoint', url: '/api/network/membership-checkpoint', org: 'acme' }];
  } } };
}

async function prepare(registration, options) {
  const seed = crypto.getRandomValues(new Uint8Array(32));
  const seen = [];
  const prepared = await prepareSignon(seed, await sealedFor(seed, inputs(registration)), signon(seen), options);
  return { prepared, seen };
}

const personalRegistry = post => ['binding', 'serve-cert', 'checkpoint'].includes(post.step) && !post.org;

test('declined: no personal registration and no registry failure; organizations keep their renewal', async () => {
  const { prepared, seen } = await prepare({ registry: false, choice: 'declined' });
  assert.deepEqual(seen, [null], 'no runtime: no personal registration is prepared');
  assert.ok(!prepared.posts.some(personalRegistry), 'no personal binding or serving credential post');
  assert.ok(prepared.posts.some(post => post.step === 'binding' && post.org === 'acme'),
    'a registered organization still renews: its registration is the organization’s');
  assert.ok(prepared.posts.some(post => post.step === 'checkpoint' && post.org === 'acme'));
  assert.ok(!prepared.failures.some(f => f.step === 'organization-preparation'),
    'an organization not on the registry is not a failure');
  assert.ok(!prepared.failures.some(f => f.step === 'serve-cert' || f.step === 'binding'));
  assert.ok(prepared.posts.some(post => post.step === 'personal-persona'), 'local setup still runs');
});

test('no choice and no binding: the server reports registry false, and nothing personal registers', async () => {
  const { prepared, seen } = await prepare({ registry: false, choice: null });
  assert.deepEqual(seen, [null]);
  assert.ok(!prepared.posts.some(personalRegistry));
});

test('opted in: the personal registration and serving credential are prepared', async () => {
  const { prepared, seen } = await prepare({ registry: true, choice: 'opted_in' });
  assert.notEqual(seen[0], null, 'the runtime is handed to the maintenance');
  assert.ok(prepared.posts.some(post => post.step === 'binding' && !post.org));
  assert.ok(prepared.posts.some(post => post.step === 'serve-cert' && !post.org));
  assert.ok(prepared.failures.some(f => f.step === 'organization-preparation' && f.error === 'org-not-founded'),
    'a registered person is told an organization is not founded, as today');
});

test('bound with no recorded choice counts as opted in', async () => {
  const { prepared, seen } = await prepare({ registry: true, choice: null });
  assert.notEqual(seen[0], null);
  assert.ok(prepared.posts.some(post => post.step === 'binding' && !post.org));
});

test('an explicit option wins over the record', async () => {
  const local = await prepare({ registry: true, choice: 'opted_in' }, { registry: false });
  assert.deepEqual(local.seen, [null]);
  assert.ok(!local.prepared.posts.some(post => ['binding', 'serve-cert', 'checkpoint'].includes(post.step)),
    'the local onboarding sign-on prepares no registry step at all');
  const chosen = await prepare({ registry: false, choice: 'declined' }, { registry: true });
  assert.ok(chosen.prepared.posts.some(post => post.step === 'binding' && !post.org));
});

test('registryMode: a preparation without the field keeps today’s sign-in', () => {
  assert.deepEqual(registryMode({}, undefined), { personal: true, organizations: true, unregisteredOrgsQuiet: false });
  assert.deepEqual(registryMode({ registration: { registry: false } }, undefined),
    { personal: false, organizations: true, unregisteredOrgsQuiet: true });
  assert.deepEqual(registryMode({ registration: { registry: false } }, true), { personal: true, organizations: true });
});

test('a refused registration carries what the network answered, and one that did not says nothing of it', async () => {
  for (const [answer, carries] of [
    [{ ok: false, error: 'closed', refusal: 'no-new-organizations', reached: true }, { reason: 'no-new-organizations', reached: true }],
    [{ ok: false, error: 'away', reached: false }, { reached: false }], [{ ok: false, error: 'odd' }, {}]]) {
    const report = await submitSignon({ posts: [{ step: 'binding', url: '/api/network/register', body: { org: null } }] },
      async (url) => (url === '/api/network/register' ? new Response(JSON.stringify(answer), { status: 502 }) : new Response('{}')));
    assert.deepEqual(report.failed, [{ org: 'personal', step: 'binding', error: answer.error, ...carries }]);
  }
});
