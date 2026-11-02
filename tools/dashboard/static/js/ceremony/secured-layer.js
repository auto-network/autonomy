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
import { classSealKeyPurpose, openContentKey, openWrap, wrapPurpose } from './policy-class-open.js';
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
 * Generation `row` extended to `recipients` ([{persona, recipient}], the
 * audience's current members), citing `frontier`: the same class key,
 * opened with my wrap (`me` is {persona, anchorSeedHex}, my ORG persona
 * anchor seed). A newcomer gets a wrap, so they read everything this
 * generation sealed (§5.5), and every existing wrap is kept, including a
 * departed member's: removal is future-only (§5.6), and only a new
 * generation excludes them.
 */
export async function extendGeneration(row, me, recipients, frontier) {
  const mine = row.wraps.find(w => w.factor_id === me.persona);
  if (!mine) throw new Error('this generation is not wrapped to you');
  const classKey = await openWrap(mine, me.anchorSeedHex, row.class_id, row.gen_id, POLICY);
  try {
    const current = new Map(recipients.map(r => [r.persona, r]));
    const wraps = [];
    for (const w of row.wraps) {
      const r = current.get(w.factor_id);
      current.delete(w.factor_id);
      wraps.push(!r || w.public_key === r.recipient
        ? w : await wrapTo(classKey, row.class_id, row.gen_id, r));
    }
    for (const r of current.values()) wraps.push(await wrapTo(classKey, row.class_id, row.gen_id, r));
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

// A private group's generations cite the group's own heads, which carry its
// private events; every other audience's cite the organization's.
async function mintFor(fetchImpl, seed, org, current, audience) {
  const row = await mintGeneration({
    classId: audience.audience_id, frontier: audience.heads || current.heads,
    recipients: withRecipients(audience),
  });
  await store(fetchImpl, seed, org, row);
  return { gen_id: row.gen_id, generation: audience.generations.length + 1 };
}

/**
 * A new generation of `audienceId` wrapped to its current members, after a
 * removal (§5.6) -- lane 3's remove-member ceremony calls it once per
 * affected audience. Returns {gen_id, generation}, or null when the audience
 * has no secured layer to cycle.
 */
export async function cycleAudience({ seed, org, audienceId, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  const audience = current.audiences.find(a => a.audience_id === audienceId);
  if (!audience || !audience.generations.length) return null;
  return mintFor(fetchImpl, seed, org, current, audience);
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
 * audience I belong to, extend each generation I can open that lacks a
 * current member with a published recipient (§5.5: a newcomer gets full
 * history; nothing is dropped); then, if the newest generation wrapped
 * someone who has left, mint a new one (§5.6).
 */
export async function reconcileAudiences({ seed, org, anchors = null, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  const mine = await me(fetchImpl, seed, current.genesis_id, anchors);
  if (!mine) return;
  for (const audience of current.audiences) {
    const members = new Set(audience.members.map(m => m.persona));
    if (!members.has(mine.persona) || !audience.generations.length) continue;
    const recipients = withRecipients(audience);
    for (const generation of audience.generations) {
      const wrapped = new Set(generation.wraps.map(w => w.factor_id));
      if (!wrapped.has(mine.persona) || recipients.every(r => wrapped.has(r.persona))) continue;
      await store(fetchImpl, seed, org,
        await extendGeneration(generation, mine, recipients, audience.heads || current.heads));
    }
    const newest = audience.generations[audience.generations.length - 1];
    if (newest.wraps.some(w => !members.has(w.factor_id))) {
      await mintFor(fetchImpl, seed, org, current, audience);
    }
  }
}

/**
 * Adopt by reseal, for SECURED rows of my private groups (graph://912cc9da-fb3
 * §2c, auto-99oc2): each live row this dashboard accepted before its signer
 * left the group is opened with my ORG persona anchor and resealed by the
 * dashboard under the group's current secured layer, signed by my persona.
 * Run after any cycle in the same unlock, so the reseal uses the new
 * generation. A row whose generation never wrapped me is left for a member
 * it did. Returns how many rows were adopted.
 */
export async function adoptSecuredRows({ seed, org, anchors = null, fetchImpl = fetch }) {
  const url = '/api/vault/private-adopt/' + encodeURIComponent(org);
  const listed = await json(fetchImpl, url, {});
  if (!listed.rows.length) return 0;
  const mine = await me(fetchImpl, seed, listed.genesis_id, anchors);
  if (!mine) return 0;
  let adopted = 0;
  for (const row of listed.rows) {
    let contentKey;
    try {
      contentKey = await openContentKey(row.bundle, { [mine.persona]: mine.anchorSeedHex });
    } catch {
      continue;
    }
    const prepared = await json(fetchImpl, url, { row_key: row.row_key, content_key: contentKey });
    const signature = await signPersonaRecord(seed, prepared.sign);
    await json(fetchImpl, url, { setting_id: prepared.setting_id, signature });
    adopted += 1;
  }
  return adopted;
}
