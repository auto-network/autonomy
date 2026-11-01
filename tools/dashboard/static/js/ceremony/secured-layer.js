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

import { bytesToHex } from './primitives.js';
import { classSealKeyPurpose, openWrap, wrapPurpose } from './policy-class-open.js';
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
