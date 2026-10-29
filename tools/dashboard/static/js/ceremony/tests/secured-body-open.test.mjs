/* openSecuredBody opens bodies sealed by the Python object_header.seal_body.
 *
 * Fixed vectors: content key bytes 0..31, nonce bytes 100..111, plaintext
 * canonical_json({"private_key": "fake-only"}); personal header fields are the
 * tools/vault/personal_object.py constants for (autonomy.test.secured-body,
 * default, setting-0001), organization fields come from a test genesis. Live
 * vectors from the real sealers: tools/dashboard/tests/test_secured_body_open_crossimpl.py.
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { openSecuredBody } from '../secured-body-open.js';
import { bytesToHex } from '../primitives.js';

const CONTENT_KEY = '000102030405060708090a0b0c0d0e0f101112131415161718191a1b1c1d1e1f';
const PLAINTEXT = '7b22707269766174655f6b6579223a2266616b652d6f6e6c79227d';
const NONCE = '6465666768696a6b6c6d6e6f';

const PERSONAL = {
  body_suite_id: 'chacha20-poly1305',
  nonce: NONCE,
  ciphertext: '4f33cbb8f1d317269e817e1a8babe2b116a7f951b23f85c1bf1d8bdec91c3585b9ef2955add9ad56b2dfd1',
  version: 1,
  genesis_id: 'cb32d511817d3026316ac4a1b2a7fcc68cb3166609d6eefb11932661fee1c00f',
  domain_id: '509e675d8c6e210e6d0c9db25b45bbd6de69ac546d459716fdf68a832fd61d39',
  object_id: 'aea5466d61090a5dfb5d1837cb80907ce06de7de371b52225626b9ccb19d84dd',
  revision_id: '320943fb7200048318345c7c74ac48e6194bd8dc788e44c9f1ab82556e6ec0ff',
  storage_state_id: 'cbd99ecfad35b1f50895d32d334aa9456264e3464c49e27d873a636bb9bc0d40',
};

const ORGANIZATION = {
  body_suite_id: 'chacha20-poly1305',
  nonce: NONCE,
  ciphertext: '4f33cbb8f1d317269e817e1a8babe2b116a7f951b23f85c1bf1d8b4454985db66c4f1f06e6a8a0d1078a45',
  version: 1,
  genesis_id: '66c5c57c4231073052825137c8a042afccb4017e25bcb200fd3f2e13387ac1fd',
  domain_id: '448e44a3c3310db953b1c2b3b51beb890910847ca0b18757a6cdc69ee695d4f0',
  object_id: '8634f7ff14cf22b9c4ba4943c7667225a451e6e7ea1b9888975171f02861e72d',
  revision_id: '99a568ac71c85a9f5a4ce0cf3b92cade63ba823d769ddbe703c22b3f8828dce6',
  storage_state_id: '1bb46604cae6165b280a37ad2afb6bd9f22210510679cf6578a7840fcaba6d1b',
};

const ORGANIZATION_GCM_SIV = {
  ...ORGANIZATION,
  body_suite_id: 'aes-256-gcm-siv',
  ciphertext: 'aed63f5a769aaba7a66228f2f177a84d26003a22e04a3493478e84c595fd5643d66eea37eeb3779c368efe',
};

const DOES_NOT_OPEN = /secured body does not open with this content key/;

test('a personal envelope body opens', async () => {
  assert.equal(bytesToHex(await openSecuredBody(PERSONAL, CONTENT_KEY)), PLAINTEXT);
});

test('an organization header body opens', async () => {
  assert.equal(bytesToHex(await openSecuredBody(ORGANIZATION, CONTENT_KEY)), PLAINTEXT);
});

test('any other suite is refused before decrypting', async () => {
  await assert.rejects(
    openSecuredBody(ORGANIZATION_GCM_SIV, CONTENT_KEY),
    /unsupported secured body suite: aes-256-gcm-siv/,
  );
  await assert.rejects(
    openSecuredBody({ ...PERSONAL, body_suite_id: 'chunked-aead-v1' }, CONTENT_KEY),
    /unsupported secured body suite/,
  );
});

test('every AAD field is bound', async () => {
  for (const field of ['genesis_id', 'domain_id', 'object_id', 'revision_id', 'storage_state_id']) {
    await assert.rejects(
      openSecuredBody({ ...PERSONAL, [field]: ORGANIZATION[field] }, CONTENT_KEY),
      DOES_NOT_OPEN, field,
    );
  }
});

test('a wrong key, a tampered body or a malformed header fails closed', async () => {
  await assert.rejects(openSecuredBody(PERSONAL, '11'.repeat(32)), DOES_NOT_OPEN);
  const flipped = (PERSONAL.ciphertext[0] === '4' ? '5' : '4') + PERSONAL.ciphertext.slice(1);
  await assert.rejects(openSecuredBody({ ...PERSONAL, ciphertext: flipped }, CONTENT_KEY), DOES_NOT_OPEN);
  await assert.rejects(openSecuredBody({ ...PERSONAL, version: 2 }, CONTENT_KEY), /version/);
  await assert.rejects(openSecuredBody({ ...PERSONAL, nonce: '00' }, CONTENT_KEY), /nonce/);
  await assert.rejects(openSecuredBody({ ...PERSONAL, object_id: 'AB'.repeat(32) }, CONTENT_KEY), /object_id/);
  await assert.rejects(openSecuredBody(PERSONAL, '00'.repeat(16)), /content key/);
});
