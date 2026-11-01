/** Local-only organization delegate preparation; retained in personal audited Settings. */
import { bytesToHex, canonicalJson, domainBytes } from './primitives.js';
import { derivePersona, buildEvent, signEvent, eventId } from './ledger-event.js';

export async function prepareStorageDelegate(rootSeed, context, now = Date.now()) {
  const metadata = context.delegate_metadata || {};
  // A checkpointer whose grant predates the checkpoint scope re-mints now
  // (context.remint_required), so admissions can publish their checkpoint.
  if (metadata.key_exists && metadata.expires_at - now >= context.remint_below_ms
      && !context.remint_required) {
    return { action: 'reuse', organization: context.organization,
      key_reference: metadata.key_reference };
  }
  const persona = await derivePersona(rootSeed, context.genesis_id);
  let key;
  let pkcs8;
  try {
    const pair = await crypto.subtle.generateKey({ name: 'Ed25519' }, true, ['sign', 'verify']);
    key = pair.privateKey;
    pkcs8 = new Uint8Array(await crypto.subtle.exportKey('pkcs8', key));
    const childPub = bytesToHex(await crypto.subtle.exportKey('raw', pair.publicKey));
    const nonce = bytesToHex(crypto.getRandomValues(new Uint8Array(32)));
    const terms = { child_pub: childPub, scope: context.scope,
      can_redelegate: false, ttl: context.ttl_ms, grant_nonce: nonce };
    const proof = bytesToHex(await crypto.subtle.sign('Ed25519', key,
      domainBytes('autonomy.ledger.delegate-consent.v2\n', canonicalJson({
        genesis_id: context.genesis_id, issuer_key: persona.publicHex, ...terms,
      }))));
    const event = await signEvent(buildEvent({
      authorKey: persona.publicHex, parents: context.parents,
      hlc: [now, 0], payload: { type: 'delegate', ...terms, proof },
    }), persona.signingKey);
    return { action: 'new', organization: context.organization,
      private_key: bytesToHex(pkcs8.slice(16, 48)), event: canonicalJson(event) };
  } finally {
    if (pkcs8) pkcs8.fill(0);
    key = null;
    persona.signingKey = null;
  }
}

// A fleet kick retires this organization's storage delegate (N4): its
// private key sat in the personal audited vault the kicked machine holds.
// The persona revokes the delegate's key, then a fresh delegate is minted
// whose grant cites the revoke. Null when no delegate is recorded.
export async function rotateStorageDelegate(rootSeed, context, now = Date.now()) {
  const current = (context.delegate_metadata || {}).public_key;
  if (!current) return null;
  const persona = await derivePersona(rootSeed, context.genesis_id);
  let revoke;
  try {
    revoke = await signEvent(buildEvent({
      authorKey: persona.publicHex, parents: context.parents,
      hlc: [now, 0], payload: { type: 'revoke', target_key: current },
    }), persona.signingKey);
  } finally {
    persona.signingKey = null;
  }
  const delegate = await prepareStorageDelegate(rootSeed, {
    ...context, parents: [await eventId(revoke)], remint_required: true,
  }, now + 1);
  return { organization: context.organization, revoke: canonicalJson(revoke), delegate };
}
