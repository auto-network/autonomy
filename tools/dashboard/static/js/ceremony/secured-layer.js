/*
 * An organization audience's secured layer, minted and extended in the
 * member's browser (auto-189ri, graph://52d41773-fb9 §5.2, §7.1).
 *
 * A generation is a fresh 32-byte class key wrapped once to each audience
 * member's ORG persona class recipient, with a public sealing key derived
 * from the class key. The purposes and the wrap open are policy-class-open.js's,
 * byte-compatible with tools/vault/policy_class.py's `organization` policy.
 * The class key never leaves the browser: a row carries only public keys and
 * wraps (rows 20 and 28).
 */

import { derivePersona } from './ledger-event.js';
import { signPersonaRecord } from './persona-write.js';
import { bytesToHex } from './primitives.js';
import { classSealKeyPurpose, openWrap, wrapPurpose } from './policy-class-open.js';
import { openRootAnchorEnvelope, orgPersonaAnchorId } from './root-anchor.js';
import { deriveEncapsulationKeypair, sealToEncapsulationKey } from './sealing.js';

const POLICY = 'organization';
const ROLE = 'single';
const RECIPIENT_KIND = 'organization-persona';
const CLASS_KEY_BYTES = 32;

async function wrapTo(classKey, classId, genId, { persona, recipient }) {
  const wire = await sealToEncapsulationKey(
    classKey, recipient, wrapPurpose(classId, genId, POLICY, ROLE));
  return {
    factor_id: persona, factor_type: RECIPIENT_KIND, role: ROLE,
    public_key: recipient, wrapped: bytesToHex(wire),
  };
}

/**
 * A new generation of `classId` (the audience) wrapped to `recipients`
 * ([{persona, recipient}]) and citing `frontier`: the row to store.
 * Minting generation 1 and cycling after a removal are both this.
 */
export async function mintGeneration({ classId, frontier, recipients }) {
  const classKey = globalThis.crypto.getRandomValues(new Uint8Array(CLASS_KEY_BYTES));
  const genId = bytesToHex(globalThis.crypto.getRandomValues(new Uint8Array(12)));
  try {
    const wraps = [];
    for (const r of recipients) wraps.push(await wrapTo(classKey, classId, genId, r));
    const sealing = await deriveEncapsulationKeypair(classKey, await classSealKeyPurpose(classId, genId));
    return {
      class_id: classId, gen_id: genId, frontier: [...frontier],
      minted_at: new Date().toISOString(), sealing_public_key: sealing.publicKeyHex, wraps,
    };
  } finally {
    classKey.fill(0);
  }
}

/**
 * Generation `row` rewrapped to exactly `recipients` ([{persona, recipient}],
 * the audience's current members), citing `frontier`: the same class key,
 * opened with my wrap (`me` is {persona, anchorSeedHex}, my ORG persona
 * anchor seed). A member still present keeps their wrap, a newcomer gets
 * one, so they read everything this generation sealed (§5.5), and a member
 * who left is dropped: they already hold this generation's key, so dropping
 * the wrap only makes the row valid for exactly the current members (§5.7).
 */
export async function extendGeneration(row, me, recipients, frontier) {
  const mine = row.wraps.find(w => w.factor_id === me.persona);
  if (!mine) throw new Error('this generation is not wrapped to you');
  const classKey = await openWrap(mine, me.anchorSeedHex, row.class_id, row.gen_id, POLICY);
  try {
    const kept = new Map(row.wraps.map(w => [w.factor_id, w]));
    const wraps = [];
    for (const r of recipients) {
      const existing = kept.get(r.persona);
      wraps.push(existing && existing.public_key === r.recipient
        ? existing : await wrapTo(classKey, row.class_id, row.gen_id, r));
    }
    return { ...row, frontier: [...frontier], wraps };
  } finally {
    classKey.fill(0);
  }
}


// ── the ceremonies (rows 12-19): each runs inside a root unlock ──────────

async function json(fetchImpl, url, body) {
  const response = await fetchImpl(url, body === undefined ? {} : {
    method: 'POST', headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin', body: JSON.stringify(body),
  });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error || 'The secured layer request failed.');
  return value;
}

function state(fetchImpl, org) {
  return json(fetchImpl, '/api/vault/secured-layer?org=' + encodeURIComponent(org));
}

/** My persona and ORG persona anchor seed in the organization `genesisId`,
 * from the unlocked root `seed`; null before my anchor exists. */
export async function openMyOrgPersona(seed, genesisId, { anchors = null, fetchImpl = fetch } = {}) {
  return me(fetchImpl, seed, genesisId, anchors);
}

async function me(fetchImpl, seed, genesisId, anchors) {
  const known = anchors || (await json(fetchImpl, '/api/identity/vault-anchors')).org_persona_anchors;
  const anchor = (known || []).find(a => a.anchor_id === orgPersonaAnchorId(genesisId, 0));
  if (!anchor) return null;
  const anchorSeed = await openRootAnchorEnvelope(anchor, seed);
  try {
    return { persona: (await derivePersona(seed, genesisId)).publicHex,
      anchorSeedHex: bytesToHex(anchorSeed) };
  } finally {
    anchorSeed.fill(0);
  }
}

/** Store `row`, signed by my persona: the existing prepare/commit write. */
async function store(fetchImpl, seed, org, row) {
  const url = '/api/vault/secured-layer/' + encodeURIComponent(org) + '/generation';
  const prepared = await json(fetchImpl, url, { record: row });
  const signature = await signPersonaRecord(seed, prepared.sign);
  return json(fetchImpl, url, { setting_id: prepared.setting_id, signature });
}

function withRecipients(audience) {
  return audience.members.filter(m => m.recipient);
}

async function mintFor(fetchImpl, seed, org, current, audience) {
  const row = await mintGeneration({
    classId: audience.audience_id, frontier: current.heads, recipients: withRecipients(audience),
  });
  await store(fetchImpl, seed, org, row);
  return { gen_id: row.gen_id, generation: audience.generations.length + 1 };
}

/**
 * A new generation of `audienceId` wrapped to its current members, after a
 * removal (§5.6) -- lane 3's remove-member ceremony calls it once per
 * affected audience. Returns {gen_id, generation}.
 */
export async function cycleAudience({ seed, org, audienceId, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  return mintFor(fetchImpl, seed, org, current,
    current.audiences.find(a => a.audience_id === audienceId));
}

/** Generation 1 of `audienceId` when it has none: the first secured
 * deposit's unlock mints it in the browser (rows 12, 28). */
export async function ensureGeneration({ seed, org, audienceId, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  const audience = current.audiences.find(a => a.audience_id === audienceId);
  if (audience.generations.length) {
    const newest = audience.generations[audience.generations.length - 1];
    return { gen_id: newest.gen_id, generation: audience.generations.length };
  }
  // A generation is valid only from a member of its audience (§5.7): a
  // group admin who is not one of its members cannot mint its first key, so
  // nothing is written that every replica would refuse.
  const mine = (await derivePersona(seed, current.genesis_id)).publicHex;
  if (!audience.members.some(m => m.persona === mine)) {
    throw new Error('You are not a member of this group, so you cannot create its secured key. '
      + 'Ask one of its members to make the first secured deposit, or ask an admin to add you.');
  }
  return mintFor(fetchImpl, seed, org, current, audience);
}

/**
 * At an unlock (admission, group add, sign-in; rows 14-18): for every
 * audience I belong to, rewrap each generation I can open whose wraps are
 * not exactly the current members with a published recipient (§5.5: a
 * newcomer gets full history; a departed member's wrap is dropped); then, if
 * the newest generation wrapped someone who has left, mint a new one (§5.6).
 */
export async function reconcileAudiences({ seed, org, anchors = null, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  const mine = await me(fetchImpl, seed, current.genesis_id, anchors);
  if (!mine) return;
  for (const audience of current.audiences) {
    const members = new Set(audience.members.map(m => m.persona));
    if (!members.has(mine.persona) || !audience.generations.length) continue;
    const recipients = withRecipients(audience);
    const wanted = recipients.map(r => r.persona).sort().join();
    for (const generation of audience.generations) {
      const wrapped = generation.wraps.map(w => w.factor_id);
      if (!wrapped.includes(mine.persona) || [...wrapped].sort().join() === wanted) continue;
      await store(fetchImpl, seed, org,
        await extendGeneration(generation, mine, recipients, current.heads));
    }
    const newest = audience.generations[audience.generations.length - 1];
    if (newest.wraps.some(w => !members.has(w.factor_id))) {
      await mintFor(fetchImpl, seed, org, current, audience);
    }
  }
}
