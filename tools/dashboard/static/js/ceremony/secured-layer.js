/*
 * An organization audience's secured layer, minted, opened and extended in
 * the member's browser (auto-189ri, graph://52d41773-fb9 §5.2, §7.1).
 *
 * A generation is a fresh 32-byte class key wrapped once to each audience
 * member's ORG persona class recipient, with a public sealing key derived
 * from the class key. Byte-compatible with tools/vault/policy_class.py's
 * `organization` policy (_mint_generation, _seal_wrap, _open_wrap): the same
 * purposes, the same sealing suite. The class key and the recipient private
 * key never leave this module; a row carries only public keys and wraps.
 */

import { bytesToHex, canonicalJson, hexToBytes } from './primitives.js';
import {
  deriveEncapsulationKeypair,
  openWithEncapsulationPrivateKey,
  sealToEncapsulationKey,
} from './sealing.js';

const POLICY = 'organization';
const ROLE = 'single';
const RECIPIENT_KIND = 'organization-persona';
const CLASS_KEY_BYTES = 32;

function wrapPurpose(classId, genId) {
  return `autonomy/vault-policy-class/v1|${classId}|${genId}|${POLICY}|${ROLE}`;
}

async function sealKeyPurpose(classId, genId) {
  const digest = await globalThis.crypto.subtle.digest(
    'SHA-256', new TextEncoder().encode(canonicalJson({ class_id: classId, gen_id: genId })));
  return `autonomy/vault-policy-class/sealing-key/v1|${bytesToHex(new Uint8Array(digest))}`;
}

async function wrapTo(classKey, classId, genId, { persona, recipient }) {
  const wire = await sealToEncapsulationKey(classKey, recipient, wrapPurpose(classId, genId));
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
    const sealing = await deriveEncapsulationKeypair(classKey, await sealKeyPurpose(classId, genId));
    return {
      class_id: classId, gen_id: genId, frontier: [...frontier],
      sealing_public_key: sealing.publicKeyHex, wraps,
    };
  } finally {
    classKey.fill(0);
  }
}

/** The class key of generation `row`, opened with my own wrap. */
export async function openGenerationKey(row, { persona, recipientPrivateHex }) {
  const wrap = row.wraps.find(w => w.factor_id === persona);
  if (!wrap) throw new Error('this generation is not wrapped to you');
  return openWithEncapsulationPrivateKey(
    hexToBytes(wrap.wrapped), recipientPrivateHex, wrapPurpose(row.class_id, row.gen_id));
}

/**
 * Generation `row` extended to `newcomers` ([{persona, recipient}]), citing
 * `frontier`: the same class key, opened with my wrap and wrapped to each
 * newcomer, so they read everything this generation sealed.
 */
export async function extendGeneration(row, me, newcomers, frontier) {
  const classKey = await openGenerationKey(row, me);
  try {
    const wraps = [...row.wraps];
    for (const n of newcomers) wraps.push(await wrapTo(classKey, row.class_id, row.gen_id, n));
    return { ...row, frontier: [...frontier], wraps };
  } finally {
    classKey.fill(0);
  }
}
