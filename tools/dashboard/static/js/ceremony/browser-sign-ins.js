/*
 * The shared browser's stored sign-ins get today's access in one unlock: the
 * dashboard seals each again, the person signs every record here, and only
 * the signatures are sent (vault_routes.browser_sign_ins).
 */
import { PERSONAL_PERSONA_ROUTE, personalPersonaBinding, signPersonaRecord } from './persona-write.js';

const ROUTE = '/api/vault/browser-sign-ins';

async function post(fetchImpl, url, body) {
  const response = await fetchImpl(url, { method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const answer = await response.json().catch(() => null);
  if (!response.ok || !answer) throw Object.assign(new Error('not updated'), { reason: answer && answer.reason });
  return answer;
}

/** {done, left}, or null when the person closed the unlock. *agreed*: how many
 * they were told; no more is signed, and nothing of another kind. */
export async function updateSignIns({ openRoot, title, detail, agreed, fetchImpl = globalThis.fetch.bind(globalThis) }) {
  const opened = await openRoot({ title, detail });
  if (!opened) return null;
  try {
    let change;
    try { change = await post(fetchImpl, ROUTE, {}); }
    catch (e) {
      // The dashboard knows no key of the person's own yet: made known, once.
      if (e.reason !== 'signer_unknown') throw e;
      await post(fetchImpl, PERSONAL_PERSONA_ROUTE, await personalPersonaBinding(opened.seed));
      change = await post(fetchImpl, ROUTE, {});
    }
    if (change.sign.length > agreed || change.sign.some((r) => r.set_id !== 'autonomy.vault.audited')) throw new Error('not what was agreed to');
    const signatures = [];
    for (const record of change.sign) signatures.push(await signPersonaRecord(opened.seed, record));
    return await post(fetchImpl, ROUTE, { id: change.id, signatures });
  } finally {
    if (opened.seed) opened.seed.fill(0);
    opened.signingKey = null;
  }
}
