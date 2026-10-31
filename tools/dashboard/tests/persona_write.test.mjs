/* The browser half of a persona-signed write (auto-r2lpw.15): one root
 * unlock, the persona the record names signs it, only the signature is
 * sent, and no request carries the root seed or the persona's private key. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { webcrypto } from 'node:crypto';
import { depositWithSignature } from '../static/js/components/vault-seal-approval.js';
import { signPersonaRecord } from '../static/js/ceremony/persona-write.js';
import { derivePersona, derivePersonalPersona, importDerivedPersonaKey, personalGenesisId,
  personalPersonaBindingInput } from '../static/js/ceremony/ledger-event.js';
import { buildSettingsRecord, verifySettingsRecord } from '../static/js/ceremony/settings-envelope.js';
import { bytesToHex, hexToBytes } from '../static/js/ceremony/primitives.js';

const ORG_GENESIS = 'ab'.repeat(32);
const URL_ = '/api/vault/deposit/central-vault-seal-1';

/* The private material that must never be sent: the root seed and the
 * persona seeds HKDF derives from it (derivePersona's own construction). */
async function personaSeedHex(seed, genesisId) {
  const material = await webcrypto.subtle.importKey('raw', seed, 'HKDF', false, ['deriveBits']);
  return bytesToHex(new Uint8Array(await webcrypto.subtle.deriveBits({ name: 'HKDF', hash: 'SHA-256',
    salt: new TextEncoder().encode('autonomy.identity.persona.v1'),
    info: new TextEncoder().encode(genesisId) }, material, 256)));
}

async function fixture({ personal = false } = {}) {
  const seed = webcrypto.getRandomValues(new Uint8Array(32));
  const rootPub = (await importDerivedPersonaKey(new Uint8Array(seed))).publicHex;
  const genesis = personal ? await personalGenesisId(rootPub) : ORG_GENESIS;
  const persona = personal ? await derivePersonalPersona(new Uint8Array(seed))
    : await derivePersona(new Uint8Array(seed), genesis);
  const record = buildSettingsRecord({ org: genesis, set_id: 'autonomy.vault.secured', key: 's',
    schema_revision: 1, publication_state: 'raw', deprecated: false, successor_id: null,
    payload: 'sealed-locator', signed_at: 1_700_000_000_000, signing_key: persona.publicHex, witness: null });
  const secrets = [bytesToHex(seed), await personaSeedHex(seed, genesis)];
  return { seed, rootPub, record, secrets };
}

function stubFetch(handler) {
  const sent = [];
  globalThis.fetch = async (url, init = {}) => {
    const body = init.body ? JSON.parse(init.body) : undefined;
    sent.push({ url, body, raw: init.body || '' });
    const [status, value] = await handler(url, body);
    return { ok: status < 400, status, json: async () => value };
  };
  return sent;
}

function opener(seed) {
  const state = { count: 0 };
  state.open = async () => { state.count += 1; return { seed: new Uint8Array(seed) }; };
  return state;
}

test('one unlock signs the prepared record and only the signature is sent', async () => {
  const { seed, record, secrets } = await fixture();
  let stored = null;
  const sent = stubFetch(async (url, body) => {
    if (body.value) return [202, { sign: record }];
    await verifySettingsRecord(record, body.signature);   // throws on a bad signature
    stored = body.signature;
    return [201, { setting_id: 'row-1' }];
  });
  const root = opener(seed);
  const receipt = await depositWithSignature(URL_, { value: 'the secret' }, root.open);
  assert.equal(receipt.setting_id, 'row-1');
  assert.equal(root.count, 1);
  assert.deepEqual(sent.map(s => Object.keys(s.body)), [['value'], ['signature']]);
  assert.match(stored, /^[0-9a-f]{128}$/);
  for (const s of sent) for (const secret of secrets) assert.ok(!s.raw.includes(secret), 'private key material sent');
});

test('a write that needs no signature never opens the root', async () => {
  stubFetch(async () => [201, { setting_id: 'row-2' }]);
  const root = opener(new Uint8Array(32));
  assert.equal((await depositWithSignature(URL_, { value: 'x' }, root.open)).setting_id, 'row-2');
  assert.equal(root.count, 0);
});

test('an unbound personal store is bound inside the same unlock, then signed', async () => {
  const { seed, rootPub, record, secrets } = await fixture({ personal: true });
  let bound = false;
  const sent = stubFetch(async (url, body) => {
    if (url === '/api/identity/personal-persona') {
      const key = await webcrypto.subtle.importKey('raw', hexToBytes(rootPub), { name: 'Ed25519' }, false, ['verify']);
      assert.ok(await webcrypto.subtle.verify('Ed25519', key, hexToBytes(body.persona_binding_sig),
        await personalPersonaBindingInput(rootPub, body.persona_pub)));
      assert.equal(body.persona_pub, record.signing_key);
      bound = true;
      return [200, { ok: true }];
    }
    if (body.value && !bound) return [409, { error: 'refused', reason: 'signer_unknown' }];
    if (body.value) return [202, { sign: record }];
    await verifySettingsRecord(record, body.signature);
    return [201, { setting_id: 'row-3' }];
  });
  const root = opener(seed);
  assert.equal((await depositWithSignature(URL_, { value: 'x' }, root.open)).setting_id, 'row-3');
  assert.equal(root.count, 1);
  for (const s of sent) for (const secret of secrets) assert.ok(!s.raw.includes(secret), 'private key material sent');
});

test('a record naming another persona is not signed', async () => {
  const { seed, record } = await fixture();
  const other = await fixture();
  await assert.rejects(signPersonaRecord(seed, other.record), /not the persona/);
  const sent = stubFetch(async (url, body) => body.value ? [202, { sign: other.record }] : [500, {}]);
  await assert.rejects(depositWithSignature(URL_, { value: 'x' }, opener(seed).open), /not the persona/);
  assert.equal(sent.length, 1);   // no signature was sent
  void record;
});

test('a cancelled unlock sends nothing more', async () => {
  const { record } = await fixture();
  const sent = stubFetch(async () => [202, { sign: record }]);
  await assert.rejects(depositWithSignature(URL_, { value: 'x' }, async () => null), /cancelled/);
  assert.equal(sent.length, 1);
});
