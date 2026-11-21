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

import { buildPersonaKemCredential, deriveKemSeed } from './founding.js';
import { hlcAfter } from './group-event.js';
import { buildEvent, derivePersona, signEvent } from './ledger-event.js';
import { rootPubOf } from './persona-write.js';
import { bytesToHex, canonicalJson, importEd25519RootSigningKey } from './primitives.js';
import { classSealKeyPurpose, openContentKey, openWrap, wrapPurpose } from './policy-class-open.js';
import { openRootAnchorEnvelope, orgPersonaAnchorId, resolveOrgPersonaAnchor } from './root-anchor.js';
import { deriveEncapsulationKeypair, sealToEncapsulationKey } from './sealing.js';
import { signSettingsRecord } from './settings-envelope.js';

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

/**
 * Everything the ceremonies below need from the unlocked root, for the
 * organization `genesisId`, computed with no transport (auto-0qnj0): the
 * sign-on derives it in phase 2, while the root is open and nothing may go
 * over the network, and runs the ceremony in phase 3, signed in. `anchors`
 * are my ORG persona anchors (the vault inventory's).
 *
 * {persona: {publicHex, signingKey}, anchorSeedHex: my stored anchor's seed or
 * null, kemSeed: my KEM seed (counter 0), resolved: resolveOrgPersonaAnchor's
 * {anchor, created, recipientPublicKey}}. `forgetOrgPersonaKeys` zeroes it.
 */
export async function orgPersonaKeys(seed, genesisId, anchors) {
  const keys = await personaKeys(seed, genesisId);
  await resolveAnchor(keys, seed, anchors || []);
  return keys;
}

async function personaKeys(seed, genesisId) {
  const persona = await derivePersona(seed, genesisId);
  return { genesisId, persona: { publicHex: persona.publicHex, signingKey: persona.signingKey },
    anchorSeedHex: null, kemSeed: await deriveKemSeed(seed, 0), resolved: null };
}

async function resolveAnchor(keys, seed, anchors) {
  keys.resolved = await resolveOrgPersonaAnchor({ seed,
    signingKey: await importEd25519RootSigningKey(new Uint8Array(seed)),
    rootPub: await rootPubOf(seed) }, { genesisId: keys.genesisId, existing: anchors });
  if (!keys.resolved.created) {
    const anchorSeed = await openRootAnchorEnvelope(keys.resolved.anchor, seed);
    try { keys.anchorSeedHex = bytesToHex(anchorSeed); } finally { anchorSeed.fill(0); }
  }
}

export function forgetOrgPersonaKeys(keys) {
  if (!keys) return;
  keys.kemSeed?.fill?.(0);
  keys.kemSeed = null;
  keys.persona.signingKey = null;
  keys.anchorSeedHex = null;
  keys.anchorOf = null;
}

// A signed-in ceremony holds the seed: it reads my anchors, and resolves my
// anchor, only when a step needs them (as before auto-0qnj0).
async function keysFor(fetchImpl, seed, genesisId, anchors) {
  const keys = await personaKeys(seed, genesisId);
  keys.anchorOf = async () => {
    const known = anchors || (await json(fetchImpl, '/api/identity/vault-anchors')).org_persona_anchors;
    await resolveAnchor(keys, seed, known || []);
  };
  return keys;
}

async function anchored(keys) {
  if (!keys.resolved) await keys.anchorOf();
  return keys;
}

/** My persona and ORG persona anchor seed in the organization `genesisId`,
 * from the unlocked root `seed`; null before my anchor exists. */
export async function openMyOrgPersona(seed, genesisId, { anchors = null, fetchImpl = fetch } = {}) {
  const keys = await keysFor(fetchImpl, seed, genesisId, anchors);
  try { return await me(keys); } finally { forgetOrgPersonaKeys(keys); }
}

// Null before my anchor exists. An anchor created in this unlock is mine once
// publishRecipient has stored it; no generation can be wrapped to it yet, so
// its seed is never needed (extendGeneration opens only my existing wraps).
async function me(keys) {
  await anchored(keys);
  if (keys.resolved.created && !keys.anchorStored) return null;
  return { persona: keys.persona.publicHex, anchorSeedHex: keys.anchorSeedHex };
}

/** Store `row`, signed by my persona: the existing prepare/commit write. */
async function store(fetchImpl, keys, org, row) {
  const url = '/api/vault/secured-layer/' + encodeURIComponent(org) + '/generation';
  const prepared = await json(fetchImpl, url, { record: row });
  if (prepared.sign.signing_key !== keys.persona.publicHex) {
    throw new Error('This unlock is not the persona this write must be signed by.');
  }
  const signature = await signSettingsRecord(prepared.sign, keys.persona.signingKey);
  return json(fetchImpl, url, { setting_id: prepared.setting_id, signature });
}

/**
 * Publish my ORG persona class recipient in the organization `genesisId`
 * when my credential carries none (auto-biqme, graph://52d41773-fb9 §5.4):
 * a version-1 credential, from before the recipient existed. The superseding
 * version-2 credential keeps my KEM key (seed counter 0), so every grant made
 * to the old one still opens; it adds the recipient of my ORG persona anchor,
 * which is stored first when I have none (`keys.resolved`, created offline).
 * Signed by my persona as a `member.credential` ledger event. Returns my keys
 * with the stored anchor now counted as mine.
 */
async function publishRecipient(fetchImpl, keys, org, genesisId) {
  const { resolved } = await anchored(keys);
  // The anchor is stored before the credential publishes its recipient, so no
  // published recipient lacks the envelope its seed is sealed in.
  if (resolved.created) {
    await json(fetchImpl, '/api/identity/vault-anchors', { anchor: resolved.anchor });
    keys.anchorStored = true;
  }
  const url = '/api/vault/secured-layer/' + encodeURIComponent(org) + '/recipient';
  const context = await json(fetchImpl, url, {});
  if (context.genesis_id !== genesisId) throw new Error('The organization ledger changed under this unlock.');
  const hlc = hlcAfter(context.hlc_floor);
  const kemSeed = new Uint8Array(keys.kemSeed);
  let credential;
  try {
    ({ credential } = await buildPersonaKemCredential({ persona: keys.persona, genesisId, kemSeed,
      authorityHeads: context.parents, createdHlc: hlc,
      orgPersonaClassRecipient: resolved.recipientPublicKey }));
  } finally {
    kemSeed.fill(0);
  }
  const event = await signEvent(buildEvent({ authorKey: keys.persona.publicHex, parents: context.parents, hlc,
    payload: { type: 'member.credential', persona: keys.persona.publicHex, kem_credential: credential } }),
  keys.persona.signingKey);
  await json(fetchImpl, url, { event: canonicalJson(event) });
}

/** The secured-layer state after publishing my recipient when my credential
 * carries none. */
async function withMyRecipient(fetchImpl, keys, org, current) {
  const self = current.audiences.find(a => a.audience_id === current.genesis_id)
    ?.members.find(m => m.persona === keys.persona.publicHex);
  if (!self || self.recipient) return current;
  await publishRecipient(fetchImpl, keys, org, current.genesis_id);
  return state(fetchImpl, org);
}

function withRecipients(audience) {
  return audience.members.filter(m => m.recipient);
}

// A private group's generations cite the group's own heads, which carry its
// private events; every other audience's cite the organization's.
async function mintFor(fetchImpl, keys, org, current, audience) {
  // A generation wrapping nobody is valid nowhere (auto-biqme): never write one.
  if (!withRecipients(audience).length) {
    throw new Error('Nobody in this audience can receive its secured key yet.');
  }
  const row = await mintGeneration({
    classId: audience.audience_id, frontier: audience.heads || current.heads,
    recipients: withRecipients(audience),
  });
  await store(fetchImpl, keys, org, row);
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
  const keys = await keysFor(fetchImpl, seed, current.genesis_id, null);
  try { return await mintFor(fetchImpl, keys, org, current, audience); }
  finally { forgetOrgPersonaKeys(keys); }
}

/** Generation 1 of `audienceId` when it has none: the first secured
 * deposit's unlock mints it in the browser (rows 12, 28). */
export async function ensureGeneration({ seed, org, audienceId, fetchImpl = fetch }) {
  let current = await state(fetchImpl, org);
  const keys = await keysFor(fetchImpl, seed, current.genesis_id, null);
  try {
    current = await withMyRecipient(fetchImpl, keys, org, current);
    const audience = current.audiences.find(a => a.audience_id === audienceId);
    if (audience.generations.length) {
      const newest = audience.generations[audience.generations.length - 1];
      return { gen_id: newest.gen_id, generation: audience.generations.length };
    }
    // A generation is valid only from a member of its audience (§5.7): a
    // group admin who is not one of its members cannot mint its first key, so
    // nothing is written that every replica would refuse.
    if (!audience.members.some(m => m.persona === keys.persona.publicHex)) {
      throw new Error('You are not a member of this group, so you cannot create its secured key. '
        + 'Ask one of its members to make the first secured deposit, or ask an admin to add you.');
    }
    return await mintFor(fetchImpl, keys, org, current, audience);
  } finally {
    forgetOrgPersonaKeys(keys);
  }
}

/**
 * At an unlock (admission, group add, sign-in; rows 14-18): first publish my
 * recipient if my credential carries none (auto-biqme). Then for every
 * audience I belong to: mint its first generation when it has no valid one
 * (a generation wrapping nobody never counted); extend each generation I can
 * open that lacks a current member with a published recipient (§5.5: a
 * newcomer gets full history; nothing is dropped); then, if the newest
 * generation wrapped someone who has left, mint a new one (§5.6).
 */
export async function reconcileAudiences({ seed, org, anchors = null, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  const keys = await keysFor(fetchImpl, seed, current.genesis_id, anchors);
  try { await reconcileWithKeys({ keys, org, current, fetchImpl }); }
  finally { forgetOrgPersonaKeys(keys); }
}

/**
 * The same reconciliation with `keys` derived beforehand (orgPersonaKeys):
 * the sign-on's phase 3, signed in, after the root has closed (auto-0qnj0).
 * The caller zeroes `keys`.
 */
export async function reconcileAudiencesWithKeys({ keys, org, fetchImpl = fetch }) {
  const current = await state(fetchImpl, org);
  if (current.genesis_id !== keys.genesisId) {
    throw new Error('The organization ledger changed under this unlock.');
  }
  await reconcileWithKeys({ keys, org, current, fetchImpl });
}

async function reconcileWithKeys({ keys, org, current, fetchImpl }) {
  current = await withMyRecipient(fetchImpl, keys, org, current);
  const mine = await me(keys);
  if (!mine) return;
  for (const audience of current.audiences) {
    const members = new Set(audience.members.map(m => m.persona));
    if (!members.has(mine.persona)) continue;
    const recipients = withRecipients(audience);
    if (!audience.generations.length) {
      if (recipients.some(r => r.persona === mine.persona)) {
        await mintFor(fetchImpl, keys, org, current, audience);
      }
      continue;
    }
    for (const generation of audience.generations) {
      const wrapped = new Set(generation.wraps.map(w => w.factor_id));
      if (!wrapped.has(mine.persona) || recipients.every(r => wrapped.has(r.persona))) continue;
      if (!mine.anchorSeedHex) throw new Error('my anchor seed is not available to open this generation');
      await store(fetchImpl, keys, org,
        await extendGeneration(generation, mine, recipients, audience.heads || current.heads));
    }
    const newest = audience.generations[audience.generations.length - 1];
    if (newest.wraps.some(w => !members.has(w.factor_id))) {
      await mintFor(fetchImpl, keys, org, current, audience);
    }
  }
}
