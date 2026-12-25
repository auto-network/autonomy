// An organization is founded on the person's machine and registered later by
// choice (auto-za800; operator, 2026-12-03). createOrganization runs against a
// recording fake dashboard: that nothing of it reaches the registry without a
// yes, what the registration act sends, and how the dialog's retry resumes.
//
//   node --test tools/dashboard/tests/founding_local.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';

import {
  createOrganization, FoundingIncomplete, registerFoundedOrganizationLater, ORG_RECOVERY_KEY_PURPOSE, RecoveryCodeRequired,
} from '../static/js/ceremony/founding.js';
import { addRecoverySlot, mintPasswordArmor, recoveryRecipientPublicKey } from '../static/js/ceremony/root-factor-policy.js';
import { deriveRecoveryFactors, generateRecoveryCode } from '../static/js/ceremony/recovery.js';
import { deriveEncapsulationKeypair, openWithEncapsulationPrivateKey } from '../static/js/ceremony/sealing.js';
import { eventId } from '../static/js/ceremony/ledger-event.js';
import { bytesToHex, hexToBytes, importEd25519RootSigningKey } from '../static/js/ceremony/primitives.js';
import { sealToEncapsulationKey } from '../static/js/ceremony/sealing.js';
import { deriveAuditedRecipient } from '../static/js/ceremony/vault-unlock.js';

const ROOT_SEED_HEX = '11'.repeat(32);
const ORG_ID = '00000000-0000-4000-8000-0000000000b2';

function reply(status, value) {
  const text = JSON.stringify(value);
  return { status, ok: status >= 200 && status < 300,
    async json() { return JSON.parse(text); }, async text() { return text; } };
}

async function rootPub(seedHex = ROOT_SEED_HEX) {
  const key = await crypto.subtle.importKey('pkcs8', new Uint8Array([
    0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06, 0x03, 0x2b, 0x65, 0x70, 0x04, 0x22, 0x04, 0x20,
    ...hexToBytes(seedHex)]), { name: 'Ed25519' }, true, ['sign']);
  const jwk = await crypto.subtle.exportKey('jwk', key);
  return bytesToHex(Uint8Array.from(Buffer.from(jwk.x, 'base64url')));
}

// The founder's personal armor, with a recovery slot unless told otherwise
// (auto-60mc9: founding seals the org recovery key to that code).
const RECOVERY_CODE = generateRecoveryCode();
async function personalArmor({ withRecovery = true, seedHex = ROOT_SEED_HEX } = {}) {
  const rootSeed = hexToBytes(seedHex);
  const pub = await rootPub(seedHex);
  let armor = await mintPasswordArmor({ rootSeed: new Uint8Array(rootSeed), rootPub: pub,
    password: 'founder-password', iterations: 10000 });
  if (withRecovery) {
    const { recoveryPub } = await deriveRecoveryFactors(new Uint8Array(RECOVERY_CODE));
    armor = await addRecoverySlot(armor, { rootSeed: new Uint8Array(rootSeed),
      recoveryRecipientPub: await recoveryRecipientPublicKey(new Uint8Array(RECOVERY_CODE)),
      recoveryPub });
  }
  return armor;
}

// A fake dashboard. `overrides[route]` replaces one answer (a function of
// the attempt number for that route).
async function dashboard(overrides = {}, armorOptions = {}) {
  const pub = await rootPub();
  const armor = await personalArmor(armorOptions);
  const audited = await deriveAuditedRecipient(hexToBytes(ROOT_SEED_HEX));
  const preparation = { vault: { root_pub: pub,
    inventory: { anchors: [], classes: [], org_persona_anchors: [] } }, organizations: [] };
  const sealed = await sealToEncapsulationKey(new TextEncoder().encode(JSON.stringify(preparation)),
    audited.publicKeyHex, 'autonomy/identity/sign-in-preparation/v1');
  const calls = [];
  const attempts = {};
  const ledger = { sealed: null, ids: [], roles: [] };
  const fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    const route = `${method} ${String(url).split('?')[0]}`;
    calls.push({ route, body: options.body ? JSON.parse(options.body) : null });
    attempts[route] = (attempts[route] || 0) + 1;
    if (overrides[route]) {
      const answer = await overrides[route](attempts[route], options);
      if (answer) return answer;
    }
    if (route === 'GET /api/identity/unlock/preparation') {
      return reply(200, { sealed: Buffer.from(sealed).toString('hex') });
    }
    if (route === 'GET /api/orgs') return reply(200, { orgs: [{ slug: 'taken' }] });
    if (route === 'GET /api/identity/personal') return reply(200, { armored_private_key: armor, root_pub: pub });
    if (route === 'POST /api/network/org-recovery-key') return reply(200, { ok: true });
    if (route === 'POST /api/orgs') {
      const body = JSON.parse(options.body);
      return reply(201, { org: { id: body.org_id, slug: body.slug }, founded: false,
        storage_delegate_policy: { ttl_ms: 3_600_000, remint_below_ms: 0 } });
    }
    if (route === 'POST /api/network/org-key/sealed') {
      ledger.sealed = JSON.parse(options.body);
      return reply(200, { ok: true });
    }
    // What the member-role step's defineRole reads and posts (auto-te5go).
    if (route === 'GET /api/network/org-key') return reply(200, ledger.sealed);
    if (route === 'GET /api/network/ledger/heads') {
      return reply(200, { genesis_id: ledger.ids[0], heads: [ledger.ids[ledger.ids.length - 1]],
        org_id: ledger.genesis?.payload.org, recovery_pub: ledger.genesis?.payload.recovery?.recovery_pub || null });
    }
    if (route === 'POST /api/network/ledger/role-define') {
      const event = JSON.parse(JSON.parse(options.body).event);
      if (ledger.roles.includes(event.payload.name)) {
        return reply(409, { ok: false, error: 'version', expected_version: 2 });
      }
      ledger.roles.push(event.payload.name);
      return reply(200, { ok: true, event_id: await eventId(event) });
    }
    if (route === 'POST /api/identity/vault-anchors') {
      return reply(201, { anchor: JSON.parse(options.body).anchor });
    }
    if (route === 'POST /api/network/ledger/found') {
      const events = JSON.parse(options.body).events.map((wire) => JSON.parse(wire));
      const ids = [];
      for (const event of events) ids.push(await eventId(event));
      ledger.ids = ids;
      ledger.genesis = events[0];
      return reply(200, { ok: true, genesis_id: ids[0], event_ids: ids,
        persona_recorded: true, roster_recorded: true });
    }
    if (method === 'POST' && String(url).endsWith('/classes')) return reply(201, { policy_class: {} });
    if (route === 'POST /api/identity/unlock/vault-keys') {
      const org = 'acme';
      return reply(200, { organization_recovery: { [org]: { ok: true } },
        organization_delegates: { [org]: { ok: true } } });
    }
    if (route === 'POST /api/network/register') {
      return reply(200, { ok: true, binding: { org_uuid: JSON.parse(options.body).envelope.payload.org_uuid } });
    }
    return reply(503, { error: 'not served by this fake' });
  };
  const opened = async () => {
    const seed = hexToBytes(ROOT_SEED_HEX);
    return { seed, signingKey: await importEd25519RootSigningKey(seed), rootPub: pub };
  };
  return { calls, transport: { fetch }, openRoot: opened };
}

function create(d, extra = {}) {
  return createOrganization({ slug: 'acme', orgId: ORG_ID, openRoot: d.openRoot,
    transport: d.transport, now: 1_800_000_000_000, ...extra });
}

// The vault hand-off posts its own anchors before the keys.
const LOCAL = ['POST /api/orgs', 'POST /api/network/org-key/sealed', 'POST /api/identity/vault-anchors',
  'POST /api/network/ledger/found', 'POST /api/identity/vault-anchors', 'POST /api/identity/unlock/vault-keys',
  'POST /api/network/org-recovery-key', 'POST /api/network/ledger/role-define'];
// Every route the dashboard answers by asking the registry.
const REGISTRY = ['POST /api/network/register', 'POST /api/network/renew', 'POST /api/network/serve-cert',
  'POST /api/network/membership-checkpoint', 'POST /api/network/membership-checkpoint/adopt'];

function sequence(calls) {
  const wanted = new Set(['GET /api/orgs', ...REGISTRY, ...LOCAL]);
  return calls.map((c) => c.route).filter((r) => wanted.has(r));
}

test('an organization is founded with nothing sent to the registry', async () => {
  const d = await dashboard();
  const created = await create(d);
  assert.equal(created.org.id, ORG_ID);
  assert.deepEqual(sequence(d.calls), ['GET /api/orgs', ...LOCAL]);
  assert.equal(created.founded.binding, null);
  assert.equal(created.setup.registered, false);
  // Its first member is in the founding batch, not in anything published.
  const { events } = d.calls.find((c) => c.route === 'POST /api/network/ledger/found').body;
  assert.equal(events.length, 4);
  assert.equal(JSON.parse(events[0]).payload.org, ORG_ID);
});

test('for someone who said yes before, registering follows in the same unlock', async () => {
  const d = await dashboard();
  const created = await create(d, { register: true });
  assert.deepEqual(sequence(d.calls), ['GET /api/orgs', ...LOCAL, 'POST /api/network/register']);
  assert.equal(created.founded.binding.org_uuid, ORG_ID);
  assert.equal(created.setup.registered, true);
});

test('the page learns when only the registration is left', async () => {
  const d = await dashboard();
  let founded = null;
  await create(d, { register: true, onRegistering: () => { founded = sequence(d.calls); } });
  assert.deepEqual(founded, ['GET /api/orgs', ...LOCAL], 'said once the organization is there, before asking the registry');
  const alone = await dashboard();
  await create(alone, { onRegistering: () => assert.fail('nothing is registered') });
});

test('a registration that fails takes nothing back', async () => {
  const d = await dashboard({ 'POST /api/network/register': () =>
    reply(502, { ok: false, error: 'could not reach the registry' }) });
  const created = await create(d, { register: true });
  assert.equal(created.org.id, ORG_ID);
  assert.equal(created.setup.ready, false);
  assert.deepEqual(created.setup.failed.map((f) => [f.org, f.step]), [['acme', 'registration']]);
  assert.match(created.setup.failed[0].error, /could not reach/);
  assert.deepEqual(sequence(d.calls).filter((r) => LOCAL.includes(r)), LOCAL);
});

test('registered later, it carries the id and the recovery key of its founding', async () => {
  const d = await dashboard();
  await create(d);
  const before = d.calls.length;
  const { binding } = await registerFoundedOrganizationLater({ org: 'acme',
    openRoot: d.openRoot, transport: d.transport });
  assert.equal(binding.org_uuid, ORG_ID);
  const genesis = JSON.parse(d.calls.find((c) => c.route === 'POST /api/network/ledger/found').body.events[0]);
  const { envelope } = d.calls.slice(before).find((c) => c.route === 'POST /api/network/register').body;
  assert.deepEqual(envelope.payload, { org_uuid: ORG_ID, root_pub: genesis.payload.root_pub,
    recovery_policy: 'recovery-key', recovery_pub: genesis.payload.recovery.recovery_pub });
  assert.equal(envelope.signer, genesis.payload.root_pub);
  assert.deepEqual(d.calls.slice(before).filter((c) => LOCAL.includes(c.route)), [], 'nothing is founded again');
});

// What stands between the browser and the dashboard answers in its own form.
const fromTheWay = (status) => ({ status, ok: false, async json() { return JSON.parse('<html>'); } });
const NO_ANSWER = 'This dashboard didn\u2019t answer just now. Try again in a moment.';
const ELSEWHERE = /^Created on another of your computers/;

for (const [route, answer, said] of [
  ['GET /api/network/org-key', fromTheWay(502), NO_ANSWER],
  ['GET /api/network/org-key', reply(500, { error: 'could not read the org key setting: x' }), NO_ANSWER],
  ['GET /api/network/org-key', reply(401, { error: 'authentication required' }), 'You\u2019re signed out. Sign in, then try again.'],
  ['GET /api/network/org-key', reply(404, { error: 'no key here' }), ELSEWHERE],
  ['GET /api/network/org-key', reply(200, {}), ELSEWHERE],
  ['GET /api/network/ledger/heads', fromTheWay(504), NO_ANSWER],
  ['GET /api/network/ledger/heads', reply(404, { ok: false, error: 'not founded' }), 'this organization has no founding record'],
  ['POST /api/network/register', fromTheWay(502), NO_ANSWER],
  ['POST /api/network/register', reply(502, { ok: false, error: 'could not reach the registry' }), 'could not reach the registry'],
]) {
  test(`registered later, ${route} answers ${answer.status}: ${said}`, async () => {
    let once = false;
    const d = await dashboard({ [route]: () => (once ? answer : null) });
    await create(d);
    once = true;
    const again = () => registerFoundedOrganizationLater({ org: 'acme', openRoot: d.openRoot, transport: d.transport });
    await assert.rejects(again(), (e) => { if (said instanceof RegExp) assert.match(e.message, said); else assert.equal(e.message, said); return true; });
    once = false;
    assert.equal((await again()).binding.org_uuid, ORG_ID, 'and the next try works');
  });
}

test('a caller naming another organization id is refused before anything is sent', async () => {
  const d = await dashboard();
  await create(d);
  await assert.rejects(registerFoundedOrganizationLater({ org: 'acme', openRoot: d.openRoot,
    transport: d.transport, orgId: '00000000-0000-4000-8000-00000000dead' }), /another organization/);
  assert.ok(!d.calls.some((c) => c.route === 'POST /api/network/register'));
});

test('a taken name is refused before anything is unlocked', async () => {
  const d = await dashboard();
  await assert.rejects(create(d, { slug: 'taken' }), (error) => error.status === 409);
  assert.ok(!d.calls.some((c) => c.route === 'GET /api/identity/unlock/preparation'));
});

test('without an approved id the browser mints one, the same in the genesis and the store', async () => {
  const d = await dashboard();
  const created = await createOrganization({ slug: 'acme', openRoot: d.openRoot,
    transport: d.transport, now: 1_800_000_000_000 });
  const seeded = JSON.parse(d.calls.find((c) => c.route === 'POST /api/network/ledger/found').body.events[0]).payload.org;
  assert.match(seeded, /^[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.equal(d.calls.find((c) => c.route === 'POST /api/orgs').body.org_id, seeded);
  assert.equal(created.org.id, seeded);
});

test('the persona record failing is a named step, and the retry resumes there', async () => {
  const d = await dashboard({ 'POST /api/network/ledger/found': async (n, options) => {
    if (n !== 1) return null;
    const events = JSON.parse(options.body).events.map((wire) => JSON.parse(wire));
    const ids = [];
    for (const event of events) ids.push(await eventId(event));
    return reply(200, { ok: true, genesis_id: ids[0], event_ids: ids, persona_recorded: false,
      roster_recorded: true, warning: 'founded, but the owner persona was not recorded: disk full' });
  } });
  let incomplete;
  await assert.rejects(create(d), (error) => { incomplete = error; return error instanceof FoundingIncomplete; });
  assert.equal(incomplete.step, 'persona-record');
  assert.match(incomplete.message, /disk full/);
  assert.deepEqual(incomplete.progress.succeeded,
    ['store', 'vault-prepare', 'sealed-key', 'anchor']);
  const before = d.calls.length;
  await create(d, { resume: incomplete.founding });
  const resumed = sequence(d.calls.slice(before));
  // The ledger again (the same batch), then the rest; nothing done is redone.
  assert.deepEqual(resumed, ['POST /api/network/ledger/found', 'POST /api/identity/vault-anchors',
    'POST /api/identity/unlock/vault-keys',
    'POST /api/network/org-recovery-key', 'POST /api/network/ledger/role-define']);
});

test('a discarded founding is not resumed', async () => {
  const d = await dashboard({ 'POST /api/network/org-key/sealed': (n) => n === 1
    ? reply(500, { error: 'disk' }) : null });
  let incomplete;
  await assert.rejects(create(d), (error) => { incomplete = error; return error instanceof FoundingIncomplete; });
  assert.equal(incomplete.step, 'sealed-key');
  const { discardFounding } = await import('../static/js/ceremony/founding.js');
  discardFounding(incomplete.founding);
  assert.ok(incomplete.founding.opened.seed.every((b) => b === 0), 'the seed is zeroed');
});


// ── auto-60mc9: founding declares a recovery key ─────────────────────────

test('founding declares a fresh recovery key in the genesis and the registration, sealed to the recovery code', async () => {
  const d = await dashboard();
  await create(d, { register: true });
  const registration = d.calls.find((c) => c.route === 'POST /api/network/register').body.envelope;
  const recoveryPub = registration.payload.recovery_pub;
  assert.equal(registration.payload.recovery_policy, 'recovery-key');
  assert.match(recoveryPub, /^[0-9a-f]{64}$/);
  const { events } = d.calls.find((c) => c.route === 'POST /api/network/ledger/found').body;
  const genesis = JSON.parse(events[0]);
  assert.deepEqual(genesis.payload.recovery, { policy: 'recovery-key', recovery_pub: recoveryPub });
  assert.notEqual(recoveryPub, genesis.payload.root_pub);
  // The stored blob opens with the printed code, and only to the declared key.
  const stored = d.calls.find((c) => c.route === 'POST /api/network/org-recovery-key').body;
  assert.equal(stored.recovery_pub, recoveryPub);
  assert.equal(stored.genesis_id, await eventId(genesis));
  const { kekRecoverySeed } = await deriveRecoveryFactors(new Uint8Array(RECOVERY_CODE));
  const recipient = await deriveEncapsulationKeypair(kekRecoverySeed, 'autonomy/recovery-armor/v1');
  assert.equal(stored.recipient_public_key, recipient.publicKeyHex);
  const opened = await openWithEncapsulationPrivateKey(hexToBytes(stored.sealed_recovery_key),
    recipient.privateKeyHex, ORG_RECOVERY_KEY_PURPOSE);
  assert.equal(await rootPub(bytesToHex(opened)), recoveryPub);
});

test('a founder with no recovery code is asked for one before anything is unlocked or sent', async () => {
  const d = await dashboard({}, { withRecovery: false });
  await assert.rejects(create(d), (error) => error instanceof RecoveryCodeRequired
    && error.code === 'recovery-code-required' && /Recovery code/.test(error.message)
    // Nothing can use an organization's recovery key yet (auto-necpu): no promise.
    && !/back|stolen/.test(error.message));
  assert.ok(!d.calls.some((c) => c.route === 'GET /api/identity/unlock/preparation'), 'no unlock');
  assert.ok(!d.calls.some((c) => REGISTRY.includes(c.route) || LOCAL.includes(c.route)));
});

test('an armor that is not the unlocked identity cannot choose where the recovery key is sealed', async () => {
  const d = await dashboard({}, { seedHex: '22'.repeat(32) });
  await assert.rejects(create(d), /does not belong to the identity just unlocked/);
  assert.ok(!d.calls.some((c) => REGISTRY.includes(c.route) || LOCAL.includes(c.route)));
});


test('founding defines the member role, with what a member needs to write organization data', async () => {
  const { memberBaselineScopes } = await import('../static/js/ceremony/org-role.js');
  const d = await dashboard();
  await create(d);
  const defines = d.calls.filter((c) => c.route === 'POST /api/network/ledger/role-define');
  assert.equal(defines.length, 1);
  const event = JSON.parse(defines[0].body.event);
  const founded = d.calls.find((c) => c.route === 'POST /api/network/ledger/found').body.events
    .map((wire) => JSON.parse(wire));
  const genesisId = await eventId(founded[0]);
  assert.equal(founded.length, 4, 'the founding batch itself stays four events');
  assert.equal(event.author_key, founded[0].payload.root_pub, 'signed by the organization root');
  assert.deepEqual(event.payload, { type: 'role.define', name: 'member',
    scope_set: (await memberBaselineScopes(genesisId)).sort(), claim_requires: 'admin-ack', version: 1,
    approver_threshold: { kind: 'static', count: 1 } });
  // Later than the founding batch and the founder's delegate even though
  // this founding's clock (now) is ahead of the machine's: the ledger
  // refuses an event that is not later than its parents.
  assert.ok(event.hlc[0] >= founded[3].hlc[0] + 2, 'the role event is stamped above the batch');
  // It comes last, after the organization is whole.
  assert.equal(sequence(d.calls).at(-1), 'POST /api/network/ledger/role-define');
});

test('a resumed founding that already defined the member role does not fail on it', async () => {
  const d = await dashboard();
  await create(d);
  // The step run again is answered "already defined, the next version is 2",
  // which the step reads as done.
  const { defineRole } = await import('../static/js/ceremony/org-role.js');
  await assert.rejects(defineRole({ fetchImpl: d.transport.fetch, org: 'acme',
    personalRootSeed: (await d.openRoot()).seed, name: 'member', version: 1 }),
    (error) => error.expectedVersion === 2);
});
