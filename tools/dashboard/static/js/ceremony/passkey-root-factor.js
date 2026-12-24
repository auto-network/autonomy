/*
 * Make a just-enrolled passkey a ROOT factor of the personal identity
 * (operator, 2026-12-03: "collect a password or a passkey or both; each one
 * should reach the root"). On the macOS onboarding run the passkey from
 * Secure your account only signed in; founding an organization still asked for
 * the password ("Set up organization authority" offered no passkey).
 *
 *   grantPasskeyRootFactor({ password, enrolled })
 *     enrolled = the value enrollPasskey() returns (credential_id,
 *     factor_recipient_public_key, label). Opens the root with the password
 *     the step already asked for, then commits, through the same factor-policy
 *     preview/commit the credentials screen uses: one enroll_passkey (the
 *     factor, with the recipient its PRF derives, access on) and the root
 *     policy granting it (OR beside the password: either one reaches the root,
 *     never both required).
 *
 * A passkey without PRF has no recipient and cannot be a root factor. It is
 * entered for signing in only, the same entry Credentials writes: access on,
 * no recipient, the root policy untouched. Without an entry it would open
 * nothing at all.
 */
import {
  buildFactorPolicyArmor,
  canonicalExpression,
  openArmorWithPassword,
  parseFactorPolicyArmor,
  policyWithFactorGranted,
  signFactorPolicyTransition,
} from './root-factor-policy.js';

function nowIso() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
}

function randHex(n) {
  const bytes = globalThis.crypto.getRandomValues(new Uint8Array(n));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, '0')).join('');
}

async function getJson(fetchImpl, path) {
  const r = await fetchImpl(path, { credentials: 'same-origin', headers: { Accept: 'application/json' } });
  const body = await r.json().catch(() => ({}));
  if (!r.ok || (body && body.error)) throw new Error((body && body.error) || `${path} answered ${r.status}`);
  return body;
}

async function postJson(fetchImpl, path, payload) {
  const r = await fetchImpl(path, {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
    body: JSON.stringify(payload),
  });
  return r.json().catch(() => ({ ok: false, error: 'unreadable server response' }));
}

/** The operations that enter *enrolled* in *envelope*, as a root factor when it can hold the key: pure. */
export function rootFactorOperations(envelope, enrolled, { factorId = 'pk.' + randHex(6), createdAt = nowIso() } = {}) {
  if (!enrolled || !enrolled.credential_id) throw new Error('no enrolled passkey to grant');
  if ((envelope.factors || []).some((f) => f.type === 'passkey' && f.credential_id === enrolled.credential_id)) {
    throw new Error('this passkey is already a factor of your identity');
  }
  const factor = {
    factor_id: factorId,
    type: 'passkey',
    credential_id: enrolled.credential_id,
    recipients: !enrolled.factor_recipient_public_key ? [] : [{
      recipient_public_key: enrolled.factor_recipient_public_key,
      label: enrolled.label || 'This device',
      created_at: createdAt,
    }],
  };
  if (!factor.recipients.length) return [{ op: 'enroll_passkey', factor, access: true }];
  const typeOf = (fid) => (fid === factorId ? 'passkey'
    : ((envelope.factors || []).find((f) => f.factor_id === fid) || {}).type || null);
  const granted = policyWithFactorGranted(envelope.policy, factorId, typeOf);
  const ops = [{ op: 'enroll_passkey', factor, access: true }];
  if (JSON.stringify(granted) !== JSON.stringify(canonicalExpression(envelope.policy))) {
    ops.push({ op: 'set_root_policy', policy: granted });
  }
  return ops;
}

export async function grantPasskeyRootFactor({ password, enrolled, fetchImpl = globalThis.fetch }) {
  const personal = await getJson(fetchImpl, '/api/identity/personal');
  const view = await getJson(fetchImpl, '/api/identity/factor-policy');
  const envelope = await parseFactorPolicyArmor(personal.armored_private_key);
  const operations = rootFactorOperations(envelope, enrolled);
  const opened = await openArmorWithPassword(personal.armored_private_key, password);
  try {
    const preview = await postJson(fetchImpl, '/api/identity/factor-policy/preview', {
      base_generation: view.generation, operations,
    });
    if (!preview.ok) throw new Error(preview.error || 'the passkey could not be added to your identity');
    const candidate = await buildFactorPolicyArmor({
      rootSeed: opened.seed, rootPub: view.root_pub, generation: preview.generation,
      factors: preview.factors, access: preview.access, policy: preview.root_policy,
      recovery: preview.recovery || undefined,
    });
    const signature = await signFactorPolicyTransition({
      signingKey: opened.signingKey, baseGeneration: view.generation, operations, candidateArmor: candidate,
    });
    const committed = await postJson(fetchImpl, '/api/identity/factor-policy/commit', {
      base_generation: view.generation, operations, candidate_armor: candidate, root_signature: signature,
    });
    if (!committed.ok) throw new Error(committed.error || 'the passkey was not added to your identity');
    return { generation: preview.generation, factor_id: operations[0].factor.factor_id,
      holds: operations[0].factor.recipients.length > 0 };
  } finally {
    opened.seed.fill(0);
  }
}
