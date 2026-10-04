/* Passkey diagnostics — read-only.
 *
 * For each passkey record whose rp_id is the site this page is open on, one
 * button asks the authenticator to sign in with THAT credential only, with the
 * same PRF input enrollment used for it (its own prf_input, or the legacy one). From the PRF output it derives, in the
 * browser, the two public keys enrollment derived at creation:
 *   - the vault provisioning key (VAULT_FACTOR_PURPOSE), stored in the
 *     passkey record's root-signed statement;
 *   - the root-unlock recipient key (FACTOR_RECIPIENT_PURPOSE), stored in the
 *     root armor's factor recipients.
 * It shows both next to the stored values and names the armor factor whose
 * recipient matches. Only public keys leave the page: the result is posted to
 * the ceremony log (ceremony "passkey-diagnostic") so it can be read back from
 * GET /api/identity/ceremony-error. Nothing is written to the identity.
 */
import * as primitives from './ceremony/primitives.js';
import {
  prfExtensionFor, prfOutputFromResults, deriveProvisioningKey,
} from './ceremony/enrollment.js';
import { FACTOR_RECIPIENT_PURPOSE } from './ceremony/root-factor-policy.js';

function b64uToBytes(value) {
  let base64 = value.replace(/-/g, '+').replace(/_/g, '/');
  while (base64.length % 4) base64 += '=';
  const binary = atob(base64);
  return Uint8Array.from(binary, (ch) => ch.charCodeAt(0));
}

function bytesToB64u(bytes) {
  let binary = '';
  new Uint8Array(bytes).forEach((b) => { binary += String.fromCharCode(b); });
  return btoa(binary).replace(/\+/g, '-').replace(/\//g, '_').replace(/=+$/, '');
}

async function getJson(path) {
  const response = await fetch(path, { credentials: 'same-origin', cache: 'no-store' });
  if (!response.ok) throw new Error(`${path} answered ${response.status}`);
  return response.json();
}

function el(tag, attrs = {}, text = '') {
  const node = document.createElement(tag);
  Object.entries(attrs).forEach(([key, value]) => node.setAttribute(key, value));
  if (text) node.textContent = text;
  return node;
}

function short(hex) {
  return hex ? `${hex.slice(0, 16)}…` : '—';
}

/** The armor factor (if any) holding a recipient with this public key. */
export function matchingFactors(factors, recipientPublicKey) {
  return (factors || []).filter((factor) => (factor.recipients || []).some(
    (row) => row.recipient_public_key === recipientPublicKey,
  ));
}

export async function diagnose(passkey, rpId, credentials = navigator.credentials) {
  const assertion = await credentials.get({ publicKey: {
    challenge: crypto.getRandomValues(new Uint8Array(32)),
    rpId,
    allowCredentials: [{ type: 'public-key', id: b64uToBytes(passkey.credential_id) }],
    userVerification: 'required',
    extensions: prfExtensionFor([passkey]),
  } });
  if (!assertion) throw new Error('the sign-in was cancelled');
  const authData = new Uint8Array(assertion.response.authenticatorData);
  const flags = authData[32];
  const result = {
    credential_id: passkey.credential_id,
    asserted_credential_id: bytesToB64u(assertion.rawId),
    rp_id: rpId,
    backup_eligible: !!(flags & 0x08),
    backed_up: !!(flags & 0x10),
    prf_returned: false,
    provisioning_public_key: null,
    recipient_public_key: null,
    stored_provisioning_public_key: passkey.provisioning_public_key || null,
    user_agent: navigator.userAgent,
  };
  const prf = prfOutputFromResults(assertion.getClientExtensionResults());
  if (!prf) return result;
  try {
    result.prf_returned = true;
    result.provisioning_public_key = (await deriveProvisioningKey(prf)).publicKeyHex;
    result.recipient_public_key = (
      await primitives.deriveEncapsulationKeypair(prf, FACTOR_RECIPIENT_PURPOSE)
    ).publicKeyHex;
  } finally {
    prf.fill(0);
  }
  return result;
}

function report(result) {
  // Public keys and flags only; never the PRF output.
  return fetch('/api/identity/ceremony-error', {
    method: 'POST',
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      ceremony: 'passkey-diagnostic',
      action: result.credential_id,
      name: result.prf_returned ? 'prf' : 'no-prf',
      message: JSON.stringify({
        asserted: result.asserted_credential_id,
        provisioning: result.provisioning_public_key,
        stored_provisioning: result.stored_provisioning_public_key,
        recipient: result.recipient_public_key,
        matches: result.matches,
        be: result.backup_eligible,
        bs: result.backed_up,
      }),
      stack: '',
      context: { rp_id: result.rp_id, user_agent: result.user_agent },
    }),
  }).catch(() => {});
}

function renderResult(cell, result) {
  cell.textContent = '';
  const lines = [
    ['Credential that answered', result.asserted_credential_id],
    ['Synced passkey (backed up)', result.backed_up ? 'yes' : 'no'],
    ['PRF output returned', result.prf_returned ? 'yes' : 'NO'],
    ['Vault key now', short(result.provisioning_public_key)],
    ['Vault key stored', short(result.stored_provisioning_public_key)],
    ['Vault key matches stored',
      result.prf_returned
        ? (result.provisioning_public_key === result.stored_provisioning_public_key ? 'YES' : 'NO')
        : '—'],
    ['Root recipient now', short(result.recipient_public_key)],
    ['Root factor with this recipient', result.matches.length
      ? result.matches.map((f) => `${f.label} (${f.factor_id})`).join(', ')
      : 'none'],
  ];
  lines.forEach(([label, value]) => {
    const row = el('div', { class: 'line' });
    row.append(el('span', { class: 'k' }, label), el('span', { class: 'v' }, String(value)));
    cell.append(row);
  });
}

async function main() {
  const root = document.getElementById('diag');
  let status;
  let policy;
  try {
    [status, policy] = await Promise.all([
      getJson('/api/identity/status'),
      getJson('/api/identity/factor-policy'),
    ]);
  } catch (error) {
    root.textContent = `Could not load your identity: ${error.message}. Sign in to this dashboard first.`;
    return;
  }
  const rpId = status.rp_id;
  const factors = policy.factors || [];
  root.append(el('p', {}, `Site: ${rpId}`));
  const here = (status.passkeys || []).filter((p) => p.rp_id === rpId);
  if (!here.length) {
    root.append(el('p', {}, 'No passkey record belongs to this site.'));
    return;
  }
  here.forEach((passkey) => {
    const card = el('div', { class: 'card' });
    card.append(el('h2', {}, `${passkey.label || 'Passkey'} — ${passkey.credential_id.slice(0, 10)}…`));
    card.append(el('div', { class: 'meta' }, `Created ${passkey.created_at}`));
    const button = el('button', { type: 'button' }, 'Sign in with this passkey');
    const out = el('div', { class: 'out' });
    button.addEventListener('click', async () => {
      button.disabled = true;
      out.textContent = 'Waiting for the passkey…';
      try {
        const result = await diagnose(passkey, rpId);
        result.matches = result.recipient_public_key
          ? matchingFactors(factors, result.recipient_public_key).map((f) => ({
            factor_id: f.factor_id, label: f.label,
          }))
          : [];
        renderResult(out, result);
        report(result);
      } catch (error) {
        out.textContent = `Failed: ${error.name || 'Error'}: ${error.message}`;
      } finally {
        button.disabled = false;
      }
    });
    card.append(button, out);
    root.append(card);
  });
}

if (typeof document !== 'undefined' && document.getElementById('diag')) main();
