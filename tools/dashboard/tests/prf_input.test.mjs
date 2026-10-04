// Per-passkey PRF inputs: each new passkey evaluates PRF on its own random,
// unpublished input, signed into its enrollment statement; passkeys enrolled
// before keep the legacy input. Covers the extension builder every PRF call
// site uses, the fresh-input generator, and the whole enrollPasskey ceremony
// against the virtual authenticator.
//
//   node --test tools/dashboard/tests/prf_input.test.mjs
import test from 'node:test';
import assert from 'node:assert/strict';
import { VirtualAuthenticator } from '../static/js/ceremony/authenticator-node.js';
import { bytesToHex, importEd25519RootSigningKey } from '../static/js/ceremony/primitives.js';
import {
  VAULT_FACTOR_PRF_SALT, prfExtensionFor, prfInputFor, newPrfInput,
  prfOutputFromResults, deriveProvisioningKey, enrollPasskey,
} from '../static/js/ceremony/enrollment.js';

const RP = 'localhost';
const ORIGIN = 'https://localhost:8080';
const INPUT_A = '5a'.repeat(32);
const INPUT_B = '6b'.repeat(32);

function hexBytes(hex) {
  return Uint8Array.from(hex.match(/../g), (h) => parseInt(h, 16));
}
function toBuf(b64u) {
  return Uint8Array.from(Buffer.from(b64u, 'base64url')).buffer;
}
function bytesToB64u(bytes) {
  return Buffer.from(new Uint8Array(bytes)).toString('base64url');
}

// ── prfExtensionFor ────────────────────────────────────────────────────────

test('one legacy passkey asks for the legacy input', () => {
  const ext = prfExtensionFor([{ credential_id: 'AAEC' }]);
  assert.deepEqual(ext, { prf: { eval: { first: VAULT_FACTOR_PRF_SALT } } });
});

test('one passkey with its own input asks for exactly that input', () => {
  const ext = prfExtensionFor([{ credential_id: 'AAEC', prf_input: INPUT_A }]);
  assert.deepEqual(Object.keys(ext.prf), ['eval']);
  assert.deepEqual(ext.prf.eval.first, hexBytes(INPUT_A));
});

test('a single record need not be wrapped in an array', () => {
  const ext = prfExtensionFor({ credential_id: 'AAEC', prf_input: INPUT_A });
  assert.deepEqual(ext.prf.eval.first, hexBytes(INPUT_A));
});

test('several passkeys: legacy eval plus evalByCredential for those with inputs', () => {
  const ext = prfExtensionFor([
    { credential_id: 'AAEC', prf_input: INPUT_A },
    { credential_id: 'BBEC' },
    { credential_id: 'CCEC', prf_input: INPUT_B },
    { credential_id: 'DDEC', prf_input: null },
  ]);
  assert.deepEqual(ext.prf.eval.first, VAULT_FACTOR_PRF_SALT);
  assert.deepEqual(Object.keys(ext.prf.evalByCredential).sort(), ['AAEC', 'CCEC']);
  assert.deepEqual(ext.prf.evalByCredential.AAEC.first, hexBytes(INPUT_A));
  assert.deepEqual(ext.prf.evalByCredential.CCEC.first, hexBytes(INPUT_B));
});

test('several legacy passkeys: no evalByCredential at all', () => {
  const ext = prfExtensionFor([{ credential_id: 'AAEC' }, { credential_id: 'BBEC' }]);
  assert.deepEqual(ext, { prf: { eval: { first: VAULT_FACTOR_PRF_SALT } } });
});

test('a malformed prf_input is refused, never silently replaced by the legacy input', () => {
  for (const bad of ['zz'.repeat(32), 'AB'.repeat(32), 'ab'.repeat(31), 7]) {
    assert.throws(() => prfExtensionFor([{ credential_id: 'AAEC', prf_input: bad }]),
      /prf_input/);
  }
  assert.throws(() => prfInputFor({ prf_input: 'nope' }), /prf_input/);
});

test('newPrfInput: 32 fresh random bytes and their hex', () => {
  const a = newPrfInput();
  const b = newPrfInput();
  assert.equal(a.bytes.length, 32);
  assert.equal(a.hex, bytesToHex(a.bytes));
  assert.match(a.hex, /^[0-9a-f]{64}$/);
  assert.notEqual(a.hex, b.hex);
});

// ── against the virtual authenticator ──────────────────────────────────────

async function prfVia(auth, credentialId, extensions) {
  const sim = await auth.getAssertion({
    rpId: RP, origin: ORIGIN, challenge: 'c', credentialId, prf: extensions.prf,
  });
  return prfOutputFromResults(sim.clientExtensionResults);
}

test('evalByCredential selects each passkey\'s own input; eval covers the legacy one', async () => {
  const auth = new VirtualAuthenticator();
  const legacy = await auth.createCredential({ rpId: RP, origin: ORIGIN, challenge: 'c0', prf: true });
  const own = await auth.createCredential({ rpId: RP, origin: ORIGIN, challenge: 'c1', prf: true });
  const records = [
    { credential_id: legacy.rawId },
    { credential_id: own.rawId, prf_input: INPUT_A },
  ];
  const mixed = prfExtensionFor(records);
  const ownAlone = await prfVia(auth, own.rawId, prfExtensionFor([records[1]]));
  const legacyAlone = await prfVia(auth, legacy.rawId, prfExtensionFor([records[0]]));
  assert.deepEqual(await prfVia(auth, own.rawId, mixed), ownAlone);
  assert.deepEqual(await prfVia(auth, legacy.rawId, mixed), legacyAlone);
  const ownOnLegacy = await prfVia(auth, own.rawId, prfExtensionFor([{ credential_id: own.rawId }]));
  assert.notDeepEqual(ownAlone, ownOnLegacy, 'the input actually changes the output');
});

test('enrollPasskey: a new passkey gets its own input, signed and re-derivable', async () => {
  const auth = new VirtualAuthenticator();
  const kp = await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify']);
  const seed = new Uint8Array(await crypto.subtle.exportKey('pkcs8', kp.privateKey)).slice(-32);
  const rootPub = bytesToHex(new Uint8Array(await crypto.subtle.exportKey('raw', kp.publicKey)));
  const signingKey = await importEd25519RootSigningKey(seed);

  const createExtensions = [];
  const getExtensions = [];
  const browser = (sim) => ({
    id: sim.id,
    rawId: toBuf(sim.rawId),
    type: sim.type,
    getClientExtensionResults: () => {
      // Report support only, so enrollment exercises its get() follow-up.
      const out = JSON.parse(JSON.stringify(sim.clientExtensionResults || {}));
      if (out.prf && out.prf.results) {
        out.prf.results.first = toBuf(out.prf.results.first);
      }
      return out;
    },
    response: {
      clientDataJSON: toBuf(sim.response.clientDataJSON),
      ...(sim.response.attestationObject
        ? { attestationObject: toBuf(sim.response.attestationObject) } : {}),
      ...(sim.response.getAuthenticatorData
        ? { getAuthenticatorData: () => sim.response.getAuthenticatorData().buffer } : {}),
      getTransports: () => ['internal'],
    },
  });
  const credentials = {
    async create({ publicKey }) {
      createExtensions.push(publicKey.extensions);
      return browser(await auth.createCredential({
        rpId: RP, origin: ORIGIN, challenge: bytesToB64u(publicKey.challenge),
        prf: publicKey.extensions.prf, evalAtCreate: false,
      }));
    },
    async get({ publicKey }) {
      getExtensions.push(publicKey.extensions);
      return browser(await auth.getAssertion({
        rpId: RP, origin: ORIGIN, challenge: bytesToB64u(publicKey.challenge),
        credentialId: bytesToB64u(publicKey.allowCredentials[0].id),
        prf: publicKey.extensions.prf,
      }));
    },
  };
  const posts = [];
  const fetchImpl = async (path, init) => {
    const body = JSON.parse(init.body);
    posts.push({ path, body });
    if (path.endsWith('/register-options')) {
      return { json: async () => ({
        ok: true, rp_id: RP, origin: ORIGIN, nonce: 'ab'.repeat(32),
        options: {
          challenge: bytesToB64u(new Uint8Array(32).fill(3)),
          user: { id: bytesToB64u(new Uint8Array(16).fill(4)) },
          excludeCredentials: [],
        },
      }) };
    }
    return { json: async () => ({ ok: true }) };
  };

  await enrollPasskey({
    root: { signingKey, publicHex: rootPub }, credentials, fetchImpl, label: 'Laptop',
  });

  const register = posts.find((p) => p.path.endsWith('/passkey/register')).body;
  const { statement } = register;
  assert.match(statement.prf_input, /^[0-9a-f]{64}$/);
  assert.equal(register.prf_input, statement.prf_input);
  const input = hexBytes(statement.prf_input);
  assert.notDeepEqual(input, VAULT_FACTOR_PRF_SALT);
  assert.deepEqual(new Uint8Array(createExtensions[0].prf.eval.first), input,
    'create() asked for the new input');
  assert.deepEqual(new Uint8Array(getExtensions[0].prf.eval.first), input,
    'the follow-up get() asked for the same input');

  // A later get() built from the stored record reproduces the signed key.
  const record = { credential_id: statement.credential_id, prf_input: statement.prf_input };
  const later = await prfVia(auth, statement.credential_id, prfExtensionFor([record]));
  assert.equal((await deriveProvisioningKey(later)).publicKeyHex,
    statement.provisioning_public_key);
});
