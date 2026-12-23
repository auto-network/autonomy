/* The one place a password becomes PBKDF2 key material.
 *
 * An accented letter can be one character or a letter plus a combining mark
 * (NFC versus NFD); they look the same and would give different keys, so a
 * password typed on one device, or pasted, could fail on another. Sealing
 * therefore always uses the NFC form. Opening tries the password as typed
 * first (every password sealed before this keeps working exactly as it
 * did), then its NFC form if that differs. Both tries happen here in the
 * browser: one wrong password is still one attempt.
 */

const textEncoder = new TextEncoder();

function webCrypto() { return globalThis.crypto; }

function material(text) {
  return webCrypto().subtle.importKey('raw', textEncoder.encode(text), 'PBKDF2', false, ['deriveKey']);
}

/** Key material for SEALING: always the NFC form. */
export function sealingMaterial(password) {
  return material(String(password).normalize('NFC'));
}

/** The forms to try when OPENING, as typed first. */
export function openingForms(password) {
  const typed = String(password);
  const nfc = typed.normalize('NFC');
  return nfc === typed ? [typed] : [typed, nfc];
}

/**
 * Open with *password*: calls *attempt(keyMaterial)* for each form until one
 * resolves, and rethrows the last failure when none does.
 */
export async function openWithPassword(password, attempt) {
  let last;
  for (const form of openingForms(password)) {
    try { return await attempt(await material(form)); } catch (e) { last = e; }
  }
  throw last;
}
