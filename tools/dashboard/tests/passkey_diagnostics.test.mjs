// Passkey diagnostics: one passkey's sign-in re-derives the enrollment keys
// and names the root factor whose recipient matches. Read-only.
import test from 'node:test';
import assert from 'node:assert/strict';
import * as primitives from '../static/js/ceremony/primitives.js';
import { deriveProvisioningKey } from '../static/js/ceremony/enrollment.js';
import { FACTOR_RECIPIENT_PURPOSE } from '../static/js/ceremony/root-factor-policy.js';
import { diagnose, matchingFactors } from '../static/js/passkey-diagnostics.js';

const PRF = new Uint8Array(32).map((_, i) => i + 1);

function fakeCredentials(prfBytes, { calls }) {
  return {
    async get(options) {
      calls.push(options);
      const authData = new Uint8Array(37);
      authData[32] = 0x08 | 0x10 | 0x05;           // BE, BS, UP, UV
      return {
        rawId: options.publicKey.allowCredentials[0].id,
        response: { authenticatorData: authData.buffer },
        getClientExtensionResults: () => (prfBytes
          ? { prf: { results: { first: prfBytes.slice().buffer } } } : {}),
      };
    },
  };
}

test('derives both enrollment keys from the passkey PRF and finds the matching factor', async () => {
  const calls = [];
  const provisioning = (await deriveProvisioningKey(PRF.slice())).publicKeyHex;
  const recipient = (await primitives.deriveEncapsulationKeypair(PRF.slice(), FACTOR_RECIPIENT_PURPOSE)).publicKeyHex;
  const passkey = { credential_id: 'AAEC', provisioning_public_key: provisioning };
  const result = await diagnose(passkey, 'sjc-2.example.ts.net', fakeCredentials(PRF, { calls }));

  assert.equal(calls.length, 1);
  assert.equal(calls[0].publicKey.rpId, 'sjc-2.example.ts.net');
  assert.equal(calls[0].publicKey.allowCredentials.length, 1, 'only the one passkey is offered');
  assert.equal(result.asserted_credential_id, 'AAEC');
  assert.equal(result.prf_returned, true);
  assert.equal(result.provisioning_public_key, provisioning);
  assert.equal(result.recipient_public_key, recipient);
  assert.equal(result.backed_up, true);

  const factors = [
    { factor_id: 'pk.a', label: 'iPhone', recipients: [{ recipient_public_key: recipient }] },
    { factor_id: 'pk.b', label: 'Desktop', recipients: [{ recipient_public_key: 'ff'.repeat(32) }] },
  ];
  assert.deepEqual(matchingFactors(factors, recipient).map((f) => f.label), ['iPhone']);
});

test('reports a sign-in that returns no PRF output without deriving keys', async () => {
  const result = await diagnose({ credential_id: 'AAEC' }, 'h.example.ts.net',
    fakeCredentials(null, { calls: [] }));
  assert.equal(result.prf_returned, false);
  assert.equal(result.provisioning_public_key, null);
  assert.equal(result.recipient_public_key, null);
});

test('a passkey with its own PRF input is diagnosed on that input', async () => {
  const calls = [];
  await diagnose({ credential_id: 'AAEC', prf_input: '5a'.repeat(32) }, 'h.example.ts.net',
    fakeCredentials(PRF, { calls }));
  const ext = calls[0].publicKey.extensions;
  assert.equal(Buffer.from(ext.prf.eval.first).toString('hex'), '5a'.repeat(32));
  assert.equal(ext.prf.evalByCredential, undefined);
});
