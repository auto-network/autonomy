/* Open a secured vault body in the browser, after openContentKey.
 *
 * Byte-parity port of tools/network/storagekit/object_header.py::open_body for
 * the one suite secured bodies are sealed with (chacha20-poly1305): the AEAD is
 * the one the vendored HPKE module already ships, and the associated data is
 * BODY_AAD_DOMAIN + canonical JSON of the header fields the Python sealer binds
 * (_body_aad). Any other suite is refused; nothing here falls back.
 *
 * Use this only where the browser itself consumes the value (commit signing).
 * A release into a session still hands the server the content key.
 *
 * `body` is the `body` member of the secured-open bundle
 * (tools/graph/settings_ops.py::secured_open_bundle):
 *   { body_suite_id, nonce (hex), ciphertext (hex),
 *     version, genesis_id, domain_id, object_id, revision_id, storage_state_id }
 */
import { Chacha20Poly1305 } from '../../vendor/hpke-x25519-chacha20poly1305-1.8.0.mjs';
import { canonicalJson, domainBytes, hexToBytes } from './primitives.js';

if (!globalThis.crypto?.subtle) {
  // Node 18 does not expose WebCrypto globally unless launched with a flag.
  // The guarded dynamic import is never evaluated by a browser.
  const { webcrypto } = await import('node:crypto');
  globalThis.crypto = webcrypto;
}

const BODY_AAD_DOMAIN = 'autonomy.storage.object-body.aad.v1\n';
const OBJECT_HEADER_VERSION = 1;
const SECURED_BODY_SUITE = 'chacha20-poly1305';
const CEK_LEN = 32;
const NONCE_LEN = 12;
const ID_FIELDS = ['genesis_id', 'domain_id', 'object_id', 'revision_id', 'storage_state_id'];

function bodyAad(body) {
  return domainBytes(BODY_AAD_DOMAIN, canonicalJson({
    version: OBJECT_HEADER_VERSION,
    genesis_id: body.genesis_id,
    domain_id: body.domain_id,
    object_id: body.object_id,
    revision_id: body.revision_id,
    storage_state_id: body.storage_state_id,
    body_suite_id: body.body_suite_id,
  }));
}

/**
 * Decrypt the sealed body with this revision's content key (lowercase hex, as
 * openContentKey returns it). Returns the plaintext bytes; the caller owns
 * them and should zero them when done. Throws on any other suite, a malformed
 * header field, a wrong key or an altered body/context.
 */
async function openSecuredBody(body, contentKeyHex) {
  if (!body || typeof body !== 'object') throw new Error('no sealed body to open');
  if (body.body_suite_id !== SECURED_BODY_SUITE) {
    throw new Error(`unsupported secured body suite: ${body.body_suite_id}`);
  }
  if (body.version !== OBJECT_HEADER_VERSION) {
    throw new Error(`unsupported body header version: ${body.version}`);
  }
  for (const name of ID_FIELDS) {
    if (typeof body[name] !== 'string' || !/^[0-9a-f]{64}$/.test(body[name])) {
      throw new Error(`body ${name} must be 64 lowercase hex`);
    }
  }
  const nonce = hexToBytes(body.nonce);
  if (nonce.length !== NONCE_LEN) throw new Error(`body nonce must be ${NONCE_LEN} bytes`);
  const ciphertext = hexToBytes(body.ciphertext);
  const key = hexToBytes(contentKeyHex);
  try {
    if (key.length !== CEK_LEN) throw new Error(`content key must be ${CEK_LEN} bytes`);
    const aead = new Chacha20Poly1305().createEncryptionContext(key);
    try {
      return new Uint8Array(await aead.open(nonce, ciphertext, bodyAad(body)));
    } catch {
      throw new Error('secured body does not open with this content key');
    } finally {
      if (aead._key?.fill) aead._key.fill(0);
    }
  } finally {
    key.fill(0);
  }
}

export { openSecuredBody };
