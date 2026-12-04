/* Harness for passkey-root-factor.js: mints the onboarding password armor,
 * computes the operations that make a just-enrolled passkey a root factor, and
 * prints {armor, operations}; the Python test runs them through the server's
 * own projection (project_operations) and checks the result.
 * Run via tools/dashboard/tests/test_passkey_root_factor.py.
 */
import { webcrypto } from 'node:crypto';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const { mintPasswordArmor, parseFactorPolicyArmor, FACTOR_RECIPIENT_PURPOSE } = await import('../root-factor-policy.js');
const { deriveEncapsulationKeypair } = await import('../sealing.js');
const { rootFactorOperations } = await import('../passkey-root-factor.js');

let data = '';
for await (const chunk of process.stdin) data += chunk;
const req = JSON.parse(data);
const hex = (h) => Uint8Array.from(h.match(/.{2}/g).map((b) => parseInt(b, 16)));
const armor = await mintPasswordArmor({ rootSeed: hex(req.rootSeedHex), rootPub: req.rootPub,
  password: 'onboarding-pass', iterations: 10000 });
const fakePrf = globalThis.crypto.getRandomValues(new Uint8Array(32));
const recipient = (await deriveEncapsulationKeypair(fakePrf, FACTOR_RECIPIENT_PURPOSE)).publicKeyHex;
const envelope = await parseFactorPolicyArmor(armor);
const operations = rootFactorOperations(envelope, {
  credential_id: req.credentialId, factor_recipient_public_key: recipient, label: 'This Mac',
}, { factorId: 'pk.abc123', createdAt: '2026-12-04T00:00:00Z' });
let refused = null;
try { rootFactorOperations(envelope, { credential_id: req.credentialId, factor_recipient_public_key: null }); }
catch (e) { refused = e.message; }
process.stdout.write(JSON.stringify({ armor, operations, recipient, refused }));
