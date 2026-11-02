// auto-189ri commit 3: the secured-layer ceremonies (secured-layer.js) run
// in the member's browser inside a root unlock. A first deposit mints
// generation 1; an unlock extends newcomers into every generation and cycles
// after a removal; and no class key, root seed, anchor seed or recipient
// private key appears in any request to the dashboard (rows 12-20, 28, S10).
import test from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const layer = await import('../static/js/ceremony/secured-layer.js');
const { createRootAnchorEnvelope, deriveOrgPersonaClassRecipient, orgPersonaAnchorId } =
  await import('../static/js/ceremony/root-anchor.js');
const { derivePersona, importDerivedPersonaKey } = await import('../static/js/ceremony/ledger-event.js');
const { importEd25519RootSigningKey, bytesToHex } = await import('../static/js/ceremony/primitives.js');
const { openWrap } = await import('../static/js/ceremony/policy-class-open.js');

const GENESIS = 'a'.repeat(64);
const ORG = 'acme';

async function member(n) {
  const anchorSeed = new Uint8Array(32).fill(n);
  return { persona: n.toString(16).padStart(64, '0'), anchorSeed,
    recipient: (await deriveOrgPersonaClassRecipient(anchorSeed)).publicKeyHex };
}

async function rootOf(byte) {
  const seed = new Uint8Array(32).fill(byte);
  const rootPub = (await importDerivedPersonaKey(new Uint8Array(seed))).publicHex;
  const signingKey = await importEd25519RootSigningKey(new Uint8Array(seed));
  const persona = (await derivePersona(new Uint8Array(seed), GENESIS)).publicHex;
  const anchorSeed = new Uint8Array(32).fill(byte + 100);
  const anchor = await createRootAnchorEnvelope({ seed: new Uint8Array(seed), signingKey, rootPub },
    { anchorId: orgPersonaAnchorId(GENESIS, 0), anchorSeed: new Uint8Array(anchorSeed) });
  const recipient = (await deriveOrgPersonaClassRecipient(anchorSeed)).publicKeyHex;
  return { seed, persona, anchor, anchorSeed, recipient };
}

/** A dashboard stub: serves `state`, the anchors, and the two-step write;
 * records every request body. */
function dashboard(state, anchors, persona) {
  const bodies = [];
  const stored = [];
  const reads = [];
  const fetchImpl = async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : undefined;
    if (options.body) bodies.push(options.body);
    else reads.push(url);
    let value;
    if (url.startsWith('/api/vault/secured-layer?')) value = state;
    else if (url === '/api/identity/vault-anchors') value = { org_persona_anchors: anchors };
    else if (body && body.record) {
      stored.push(body.record);
      value = { setting_id: 's' + stored.length, sign: {
        org: GENESIS, set_id: 'autonomy.org.vault.class-generation',
        key: `${body.record.class_id}:${body.record.gen_id}`, schema_revision: 1,
        publication_state: 'raw', deprecated: false, successor_id: null,
        payload: body.record, signed_at: 1, signing_key: persona, witness: null } };
    } else value = { setting_id: body.setting_id };
    return { ok: true, status: 200, json: async () => value };
  };
  return { fetchImpl, bodies, stored, reads };
}

function recordRandom() {
  const seen = [];
  const real = globalThis.crypto.getRandomValues.bind(globalThis.crypto);
  globalThis.crypto.getRandomValues = (array) => { const out = real(array); seen.push(bytesToHex(new Uint8Array(out))); return out; };
  return { seen, restore: () => { globalThis.crypto.getRandomValues = real; } };
}

test('a first deposit mints generation 1 for the members, and no secret is in any request', async () => {
  const me = await rootOf(1);
  const other = await member(7);
  const state = { genesis_id: GENESIS, heads: ['h1'], audiences: [{ audience_id: GENESIS,
    members: [{ persona: me.persona, recipient: me.recipient },
      { persona: other.persona, recipient: other.recipient },
      { persona: 'f'.repeat(64), recipient: null }], generations: [] }] };
  const d = dashboard(state, [me.anchor], me.persona);
  const random = recordRandom();
  let result;
  try {
    result = await layer.ensureGeneration({ seed: me.seed, org: ORG, audienceId: GENESIS, fetchImpl: d.fetchImpl });
  } finally { random.restore(); }
  assert.equal(result.generation, 1);
  assert.deepEqual(d.reads, ['/api/vault/secured-layer?org=acme']);   // one state read
  const [row] = d.stored;
  assert.deepEqual(row.wraps.map(w => w.factor_id).sort(), [me.persona, other.persona].sort());
  assert.deepEqual(row.frontier, ['h1']);
  // S10: nothing that opens the class reaches the dashboard.
  const secrets = [bytesToHex(me.seed), bytesToHex(me.anchorSeed), bytesToHex(other.anchorSeed),
    (await deriveOrgPersonaClassRecipient(me.anchorSeed)).privateKeyHex,
    (await deriveOrgPersonaClassRecipient(other.anchorSeed)).privateKeyHex,
    ...random.seen.filter(hex => hex.length === 64)];          // the 32-byte class key
  for (const body of d.bodies) for (const s of secrets) assert.ok(!body.includes(s));
});

test('an unlock wraps a newcomer into every generation with the same class key', async () => {
  const me = await rootOf(2);
  const newcomer = await member(9);
  const one = await layer.mintGeneration({ classId: GENESIS, frontier: ['h0'],
    recipients: [{ persona: me.persona, recipient: me.recipient }] });
  const two = await layer.mintGeneration({ classId: GENESIS, frontier: ['h0'],
    recipients: [{ persona: me.persona, recipient: me.recipient }] });
  const state = { genesis_id: GENESIS, heads: ['h2'], audiences: [{ audience_id: GENESIS,
    members: [{ persona: me.persona, recipient: me.recipient },
      { persona: newcomer.persona, recipient: newcomer.recipient }], generations: [one, two] }] };
  const d = dashboard(state, [me.anchor], me.persona);
  await layer.reconcileAudiences({ seed: me.seed, org: ORG, fetchImpl: d.fetchImpl });
  assert.deepEqual(d.stored.map(r => r.gen_id), [one.gen_id, two.gen_id]);
  for (const [before, after] of [[one, d.stored[0]], [two, d.stored[1]]]) {
    const theirs = after.wraps.find(w => w.factor_id === newcomer.persona);
    const mine = before.wraps.find(w => w.factor_id === me.persona);
    const keyTheirs = await openWrap(theirs, bytesToHex(newcomer.anchorSeed), GENESIS, before.gen_id, 'organization');
    const keyMine = await openWrap(mine, bytesToHex(me.anchorSeed), GENESIS, before.gen_id, 'organization');
    assert.equal(bytesToHex(keyTheirs), bytesToHex(keyMine));
    assert.equal(after.minted_at, before.minted_at);
  }
});

test('an unlock cycles a generation that still wraps a member who left', async () => {
  const me = await rootOf(3);
  const departed = await member(11);
  const old = await layer.mintGeneration({ classId: GENESIS, frontier: ['h0'], recipients: [
    { persona: me.persona, recipient: me.recipient },
    { persona: departed.persona, recipient: departed.recipient }] });
  const state = { genesis_id: GENESIS, heads: ['h3'], audiences: [{ audience_id: GENESIS,
    members: [{ persona: me.persona, recipient: me.recipient }], generations: [old] }] };
  const d = dashboard(state, [me.anchor], me.persona);
  await layer.reconcileAudiences({ seed: me.seed, org: ORG, fetchImpl: d.fetchImpl });
  // Removal is future-only (§5.6): the old generation is not rewritten, and
  // only a fresh key, for new writes, excludes them.
  assert.equal(d.stored.length, 1);
  const [cycled] = d.stored;
  assert.notEqual(cycled.gen_id, old.gen_id);
  assert.deepEqual(cycled.wraps.map(w => w.factor_id), [me.persona]);
});

test('an unlock leaves alone an audience I am not in', async () => {
  const me = await rootOf(4);
  const other = await member(12);
  const theirs = await layer.mintGeneration({ classId: 'b'.repeat(64), frontier: ['h0'],
    recipients: [{ persona: other.persona, recipient: other.recipient }] });
  const state = { genesis_id: GENESIS, heads: ['h4'], audiences: [{ audience_id: 'b'.repeat(64),
    members: [{ persona: other.persona, recipient: other.recipient }], generations: [theirs] }] };
  const d = dashboard(state, [me.anchor], me.persona);
  await layer.reconcileAudiences({ seed: me.seed, org: ORG, fetchImpl: d.fetchImpl });
  assert.deepEqual(d.stored, []);
});

test('a deposit to an audience that already has a generation mints nothing', async () => {
  const me = await rootOf(5);
  const one = await layer.mintGeneration({ classId: GENESIS, frontier: ['h0'],
    recipients: [{ persona: me.persona, recipient: me.recipient }] });
  const state = { genesis_id: GENESIS, heads: ['h5'], audiences: [{ audience_id: GENESIS,
    members: [{ persona: me.persona, recipient: me.recipient }], generations: [one] }] };
  const d = dashboard(state, [me.anchor], me.persona);
  const result = await layer.ensureGeneration({ seed: me.seed, org: ORG, audienceId: GENESIS,
    fetchImpl: d.fetchImpl });
  assert.deepEqual(result, { gen_id: one.gen_id, generation: 1 });
  assert.deepEqual(d.stored, []);
});

test('a newcomer gets the key of a generation that wrapped a member who left (full history)', async () => {
  const me = await rootOf(6);
  const departed = await member(13);
  const newcomer = await member(14);
  const old = await layer.mintGeneration({ classId: GENESIS, frontier: ['h0'], recipients: [
    { persona: me.persona, recipient: me.recipient },
    { persona: departed.persona, recipient: departed.recipient }] });
  const state = { genesis_id: GENESIS, heads: ['h6'], audiences: [{ audience_id: GENESIS,
    members: [{ persona: me.persona, recipient: me.recipient },
      { persona: newcomer.persona, recipient: newcomer.recipient }], generations: [old] }] };
  const d = dashboard(state, [me.anchor], me.persona);
  await layer.reconcileAudiences({ seed: me.seed, org: ORG, fetchImpl: d.fetchImpl });
  const rewrapped = d.stored.find(r => r.gen_id === old.gen_id);
  // The newcomer added; the departed member's wrap kept as it was (§5.6).
  assert.deepEqual(rewrapped.wraps.map(w => w.factor_id).sort(),
    [me.persona, departed.persona, newcomer.persona].sort());
  assert.deepEqual(rewrapped.wraps.find(w => w.factor_id === departed.persona),
    old.wraps.find(w => w.factor_id === departed.persona));
  assert.deepEqual(rewrapped.frontier, ['h6']);
  const theirs = rewrapped.wraps.find(w => w.factor_id === newcomer.persona);
  const mine = old.wraps.find(w => w.factor_id === me.persona);
  assert.equal(
    bytesToHex(await openWrap(theirs, bytesToHex(newcomer.anchorSeed), GENESIS, old.gen_id, 'organization')),
    bytesToHex(await openWrap(mine, bytesToHex(me.anchorSeed), GENESIS, old.gen_id, 'organization')));
  // My own wrap is kept unchanged.
  assert.deepEqual(rewrapped.wraps.find(w => w.factor_id === me.persona), mine);
});

test('a first deposit by a group admin who is not a member mints nothing and says why', async () => {
  // Found on the live harness (2026-11-01): a charter of admin A, member B.
  // A generation is valid only from a member of its audience, so A's
  // browser refuses before writing a row every replica would reject.
  const me = await rootOf(3);
  const other = await member(8);
  const group = 'b'.repeat(64);
  const state = { genesis_id: GENESIS, heads: ['h1'], audiences: [{ audience_id: group,
    members: [{ persona: other.persona, recipient: other.recipient }], generations: [] }] };
  const d = dashboard(state, [me.anchor], me.persona);
  await assert.rejects(
    layer.ensureGeneration({ seed: me.seed, org: ORG, audienceId: group, fetchImpl: d.fetchImpl }),
    /not a member of this group/);
  assert.deepEqual(d.stored, []);
  assert.deepEqual(d.bodies, []);
});
