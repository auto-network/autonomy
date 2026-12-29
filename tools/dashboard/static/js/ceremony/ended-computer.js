/*
 * Tell a person's organizations that a computer of theirs is out
 * (autonomy.org.ended-computer). With their root open, the browser derives
 * the key that computer shows in each organization and signs one row for each
 * with the person's persona there. Signed before the removal, which ends the
 * opening; stored after it.
 */
import { servingMachinePub } from './fleet-enrollment.js';
import { signPersonaRecord } from './persona-write.js';

const ROUTE = '/api/fleet/machines/ended';

async function post(fetchImpl, body) {
  const response = await fetchImpl(ROUTE, { method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
  const said = await response.json().catch(() => ({}));
  if (!response.ok || said.ok === false) throw new Error(said.error || 'HTTP ' + response.status);
  return said;
}

/** What `machineId`'s removal has to say in each organization, signed:
 * `{signed, failed: {scope: why}}`. Never throws: the removal goes on, and
 * what failed is named. */
export async function signEndedComputer(rootSeed, machineId, fetchImpl) {
  const signed = [];
  let failed = {};
  try {
    const { organizations } = await post(fetchImpl, {});
    const keys = {};
    for (const org of organizations) {
      keys[org.scope] = await servingMachinePub(rootSeed, org.genesis_id, machineId);
    }
    if (!organizations.length) return { signed, failed };
    const asked = await post(fetchImpl, { machine_id: machineId, keys });
    failed = { ...asked.failed };
    for (const item of asked.sign) {
      try {
        if (item.record.key !== keys[item.scope]) throw new Error('another key was to be signed');
        signed.push({ scope: item.scope, setting_id: item.setting_id,
          signature: await signPersonaRecord(rootSeed, item.record) });
      } catch (error) { failed[item.scope] = (error && error.message) || String(error); }
    }
  } catch (error) {
    failed['*'] = (error && error.message) || String(error);
  }
  return { signed, failed };
}

/** Store what was signed: the organizations that couldn't be told, `{scope: why}`. */
export async function storeEndedComputer(prepared, fetchImpl) {
  const failed = { ...prepared.failed };
  if (!prepared.signed.length) return failed;
  try {
    const said = await post(fetchImpl,
      { signed: prepared.signed.map(({ setting_id, signature }) => ({ setting_id, signature })) });
    return { ...failed, ...said.failed };
  } catch (error) {
    for (const { scope } of prepared.signed) failed[scope] = (error && error.message) || String(error);
    return failed;
  }
}
