/*
 * Onboarding's recovery code: create one and put it in the identity, so
 * founding an organization never refuses for want of one (auto-60mc9; the
 * macOS onboarding run of 2026-12-03 dead-ended there).
 *
 * Two entry points, the same slot as the credentials screen writes
 * (factor-management.js _enrolRecovery, design graph://fd418706-97e):
 *
 *   newRecoveryCode()                     -> { code, printable }
 *   armorWithRecoveryCode(armor, {...})   -> armor carrying the slot
 *       while the identity is being created and the root seed is in hand:
 *       no second unlock and no extra server write — post the returned armor
 *       to /api/identity/personal instead of the bare one.
 *   enrolRecoveryCode({...})              -> { generation }
 *       after the identity exists (the seed is gone): opens the root with the
 *       password, then commits one set_recovery operation through the same
 *       factor-policy preview/commit routes the credentials screen uses.
 *
 * The code is shown to the person once (printable) and never stored by the
 * dashboard; only its public halves and the root sealed to it are kept.
 */
import {
  addRecoverySlot,
  buildFactorPolicyArmor,
  openArmorWithPassword,
  recoveryRecipientPublicKey,
  recoverySlot,
  signFactorPolicyTransition,
} from './root-factor-policy.js';
import {
  deriveRecoveryFactors,
  encodeRecoveryCode,
  generateRecoveryCode,
} from './recovery.js';

function nowIso() {
  return new Date().toISOString().replace(/\.\d{3}Z$/, 'Z');
}

/** A fresh recovery code and its printable form (show it once). */
export async function newRecoveryCode() {
  const code = generateRecoveryCode();
  return { code, printable: await encodeRecoveryCode(code) };
}

/**
 * The armor with a recovery slot for *recoveryCode*, re-signed by the root.
 * Use while creating the identity: *rootSeed* is the seed the armor was
 * minted from (the caller zeroes it afterwards, as it already does).
 */
export async function armorWithRecoveryCode(armorText, { rootSeed, recoveryCode, createdAt = nowIso() }) {
  const recoveryRecipientPub = await recoveryRecipientPublicKey(recoveryCode);
  const { recoveryPub } = await deriveRecoveryFactors(recoveryCode);
  return addRecoverySlot(armorText, { rootSeed, recoveryRecipientPub, recoveryPub, createdAt });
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

/**
 * Add *recoveryCode* to an identity that already exists, opened with
 * *password*. Refuses when the identity already carries a recovery code
 * (replacing one needs the old code: the credentials screen's path).
 */
export async function enrolRecoveryCode({ password, recoveryCode, fetchImpl = globalThis.fetch, createdAt = nowIso() }) {
  const personal = await getJson(fetchImpl, '/api/identity/personal');
  const view = await getJson(fetchImpl, '/api/identity/factor-policy');
  if (view.recovery) throw new Error('this identity already has a recovery code');
  const opened = await openArmorWithPassword(personal.armored_private_key, password);
  try {
    const recoveryRecipientPub = await recoveryRecipientPublicKey(recoveryCode);
    const { recoveryPub } = await deriveRecoveryFactors(recoveryCode);
    const slot = await recoverySlot({ rootSeed: opened.seed, recoveryRecipientPub, recoveryPub, createdAt });
    const operations = [{ op: 'set_recovery', recovery: slot }];
    const preview = await postJson(fetchImpl, '/api/identity/factor-policy/preview', {
      base_generation: view.generation, operations,
    });
    if (!preview.ok) throw new Error(preview.error || 'the recovery code was refused');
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
    if (!committed.ok) throw new Error(committed.error || 'the recovery code was not saved');
    return { generation: preview.generation };
  } finally {
    opened.seed.fill(0);
  }
}
