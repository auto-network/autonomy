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
      visibility: 'public',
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

/**
 * Sign the frozen group event and hand the ledger event to `post`
 * (the deposit route), re-signing on a 409 when the ledger advanced.
 * `frozen` is the deposit's `sign_group` answer; `seed` the unlocked root.
 */
export async function signedGroupDeposit(frozen, seed, { post, fetchImpl = fetch, attempts = 3 }) {
  const persona = await derivePersona(seed, frozen.genesis_id);
  const hlc = [Date.now(), 0];
  const signed = await signGroupRecord(groupRecord(frozen, persona.publicHex, hlc),
    frozen.op, persona.signingKey);
  const payload = { type: EVENT_TYPES[frozen.op], record: signed };
  for (let attempt = 0; attempt < attempts; attempt += 1) {
    const response = await fetchImpl(
      '/api/network/ledger/heads?org=' + encodeURIComponent(frozen.org),
      { headers: { Accept: 'application/json' } });
    const heads = await response.json();
    if (!response.ok) throw new Error(heads.error || 'The ledger heads could not be read.');
    const event = await signEvent(buildEvent({
      authorKey: persona.publicHex, parents: heads.heads, hlc, payload,
    }), persona.signingKey);
    try {
      return await post({ event: canonicalJson(event) });
    } catch (error) {
      if (error.status === 409 && attempt < attempts - 1) continue;
      throw error;
    }
  }
  throw new Error('the authority ledger kept advancing; try again');
}
