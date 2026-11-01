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
 * Generation `row` extended to `newcomers` ([{persona, recipient}]), citing
 * `frontier`: the same class key, opened with my wrap (`me` is {persona,
 * anchorSeedHex}, my ORG persona anchor seed) and wrapped to each newcomer,
 * so they read everything this generation sealed.
 */
export async function extendGeneration(row, me, newcomers, frontier) {
  const mine = row.wraps.find(w => w.factor_id === me.persona);
  if (!mine) throw new Error('this generation is not wrapped to you');
  const classKey = await openWrap(mine, me.anchorSeedHex, row.class_id, row.gen_id, POLICY);
  try {
    const wraps = [...row.wraps];
    for (const n of newcomers) wraps.push(await wrapTo(classKey, row.class_id, row.gen_id, n));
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

/**
 * A new generation of `audienceId` wrapped to its current members, after a
 * removal (§5.6) -- lane 3's remove-member ceremony calls it once per
 * affected audience. Returns {gen_id, generation}.
 */
export async function cycleAudience({ seed, org, audienceId, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  const audience = current.audiences.find(a => a.audience_id === audienceId);
  const row = await mintGeneration({
    classId: audienceId, frontier: current.heads, recipients: withRecipients(audience),
  });
  await store(fetchImpl, seed, org, row);
  return { gen_id: row.gen_id, generation: audience.generations.length + 1 };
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
  return cycleAudience({ seed, org, audienceId, fetchImpl });
}

/**
 * At an unlock (admission, group add, sign-in; rows 14-18): for every
 * audience I belong to, wrap each member with a published recipient but no
 * wrap into every generation (§5.5: full history); if the newest generation
 * still wraps someone who has left, mint a new one for the members (§5.6).
 */
export async function reconcileAudiences({ seed, org, anchors = null, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  const mine = await me(fetchImpl, seed, current.genesis_id, anchors);
  if (!mine) return;
  for (const audience of current.audiences) {
    const members = new Set(audience.members.map(m => m.persona));
    if (!members.has(mine.persona) || !audience.generations.length) continue;
    const newest = audience.generations[audience.generations.length - 1];
    if (newest.wraps.some(w => !members.has(w.factor_id))) {
      await cycleAudience({ seed, org, audienceId: audience.audience_id, fetchImpl });
      continue;
    }
    for (const generation of audience.generations) {
      const wrapped = new Set(generation.wraps.map(w => w.factor_id));
      if (!wrapped.has(mine.persona)) continue;           // I can open only my own wrap
      const newcomers = withRecipients(audience).filter(m => !wrapped.has(m.persona));
      // A generation is valid only for exactly the current members (§5.7),
      // so one that still wraps a departed member cannot be extended.
      if (!newcomers.length || generation.wraps.some(w => !members.has(w.factor_id))) continue;
      await store(fetchImpl, seed, org,
        await extendGeneration(generation, mine, newcomers, current.heads));
    }
  }
}
