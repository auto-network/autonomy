/*
 * Persona-signed Settings writes (auto-r2lpw.15; graph://52d41773-fb9 §5.7,
 * graph://21a0da9e-1c2 D8).
 *
 * The dashboard prepares the row (the sealed payload) and the unsigned
 * addressed record; inside a root unlock the browser derives the persona the
 * record names and signs it. The persona key is a non-extractable WebCrypto
 * key here and never leaves the browser: only the signature is sent.
 */
import { bytesToHex, importEd25519RootSigningKey } from './primitives.js';
import {
  derivePersona,
  derivePersonalPersona,
  importDerivedPersonaKey,
  personalGenesisId,
  personalPersonaBindingInput,
} from './ledger-event.js';
import { signSettingsRecord } from './settings-envelope.js';

/** The personal root's public key, from the unlocked root `seed`. */
export async function rootPubOf(rootSeed) {
  const seed = new Uint8Array(rootSeed);
  try { return (await importDerivedPersonaKey(seed)).publicHex; } finally { seed.fill(0); }
}

/** Sign `record` with the persona it names: persona_personal when the record
 * is addressed to this root's personal genesis id, else the root's persona
 * in the organization whose genesis id it carries. */
export async function signPersonaRecord(rootSeed, record) {
  const personal = record.org === await personalGenesisId(await rootPubOf(rootSeed));
  const persona = personal
    ? await derivePersonalPersona(rootSeed)
    : await derivePersona(rootSeed, record.org);
  if (persona.publicHex !== record.signing_key) {
    throw new Error('This unlock is not the persona this write must be signed by.');
  }
  return signSettingsRecord(record, persona.signingKey);
}

/** The root's binding of persona_personal: what the personal identity row
 * carries so a verifier holding only root_pub learns the persona's key. */
export async function personalPersonaBinding(rootSeed) {
  const rootPub = await rootPubOf(rootSeed);
  const persona = await derivePersonalPersona(rootSeed);
  const rootKey = await importEd25519RootSigningKey(new Uint8Array(rootSeed));
  const signature = await globalThis.crypto.subtle.sign('Ed25519', rootKey,
    await personalPersonaBindingInput(rootPub, persona.publicHex));
  return { persona_pub: persona.publicHex, persona_binding_sig: bytesToHex(signature) };
}

export const PERSONAL_PERSONA_ROUTE = '/api/identity/personal-persona';
