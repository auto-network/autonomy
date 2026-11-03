/*
 * Secret-group events signed in the member's browser (auto-bwfsh,
 * graph://52d41773-fb9 §7.2 flow 9).
 *
 * Inside one root unlock the persona signs two things: the
 * storagekit.groups record (its domain prefix + canonical JSON, as
 * founding.js signs the KEM credential), and the ledger event that carries
 * it (signEvent, as the role ceremony does). Python verifies the record
 * with groups.py and the event as every ledger event. The seed and the
 * persona key never leave this module.
 *
 * Every group is private (graph://912cc9da-fb3 §2a, D1): its record is
 * signed `visibility: 'private'` and its event cites the parents the sign
 * step handed out: the organization's heads and the group's own.
 */

import { bytesToHex, canonicalJson, domainBytes } from './primitives.js';
import { buildEvent, derivePersona, signEvent } from './ledger-event.js';

const CHARTER_DOMAIN = 'autonomy.group.charter.v1\n';
const EVENT_DOMAIN = 'autonomy.group.event.v1\n';
const GROUP_VERSION = 1;
const EVENT_TYPES = { charter: 'group.charter', add: 'group.add', remove: 'group.remove' };

/** The unsigned groups.py record for a frozen request, authored by `author`. */
export function groupRecord(frozen, author, hlc) {
  if (frozen.op === 'charter') {
    return {
      version: GROUP_VERSION,
      name: frozen.name,
      description: frozen.description,
      visibility: 'private',
      admission: 'admin-set',
      admins: [...frozen.admins],
      initial_members: [...frozen.members],
      author,
      created_hlc: [...hlc],
    };
  }
  if (frozen.op !== 'add' && frozen.op !== 'remove') throw new Error('unknown group op ' + frozen.op);
  return {
    version: GROUP_VERSION,
    charter_id: frozen.group_id,
    op: frozen.op,
    subject: frozen.subject,
    author,
    hlc: [...hlc],
  };
}

/** `record` with its persona signature over prefix + canonical JSON. */
export async function signGroupRecord(record, op, signingKey) {
  const domain = op === 'charter' ? CHARTER_DOMAIN : EVENT_DOMAIN;
  const signature = await globalThis.crypto.subtle.sign(
    'Ed25519', signingKey, domainBytes(domain, canonicalJson(record)));
  return { ...record, signature: bytesToHex(new Uint8Array(signature)) };
}

/** The parents the event cites: those the sign step handed out. */
function parentsFor(frozen) {
  if (!Array.isArray(frozen.parents)) throw new Error('The sign step handed out no parents.');
  return [...frozen.parents];
}

/** An HLC past `floor` (the newest parent's, from the sign step) and no
 * earlier than this clock: a ledger event must exceed every parent's HLC. */
export function hlcAfter(floor, now = Date.now()) {
  if (!Array.isArray(floor) || now > floor[0]) return [now, 0];
  return [floor[0], floor[1] + 1];
}

/**
 * Sign the frozen group event at the current heads and hand the ledger event
 * to `post` (the deposit route). `frozen` is the deposit's `sign_group`
 * answer; `seed` the unlocked root.
 */
export async function signedGroupDeposit(frozen, seed, { post }) {
  const persona = await derivePersona(seed, frozen.genesis_id);
  const hlc = hlcAfter(frozen.hlc_floor);
  const signed = await signGroupRecord(groupRecord(frozen, persona.publicHex, hlc),
    frozen.op, persona.signingKey);
  const payload = { type: EVENT_TYPES[frozen.op], record: signed };
  const event = await signEvent(buildEvent({
    authorKey: persona.publicHex, parents: parentsFor(frozen), hlc, payload,
  }), persona.signingKey);
  return post({ event: canonicalJson(event) });
}
