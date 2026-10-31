// Real claim creation and independent later-sign-in derivation; no crypto fakes.
import assert from 'node:assert/strict';
import { createPrivateKey, createPublicKey } from 'node:crypto';
import {
  defaultEnsureOrgPersonaAnchor, makeCeremony, makeRootCeremony, makeRootIdentityCeremony,
} from '../ceremony.js';
import { deriveKemSeed } from '../../ceremony/founding.js';
import { deriveEncapsulationKeypair } from '../../ceremony/primitives.js';

const root = new Uint8Array(32).fill(37); // Disposable test identity only.
const genesis = 'ab'.repeat(32);
const inputs = { inviteRef: 'cd'.repeat(32) };
const context = { genesisId: genesis, orgSlug: 'test-org', heads: [genesis],
  maxHlc: [1, 0], transport: { fetch: () => { throw new Error('network during root work'); } } };
// The personal root's Ed25519 public key, as the dashboard reports it.
const rootPub = createPublicKey(createPrivateKey({ key: Buffer.concat([
  Buffer.from('302e020100300506032b657004220420', 'hex'), Buffer.from(root)]),
format: 'der', type: 'pkcs8' })).export({ format: 'der', type: 'spki' }).subarray(12).toString('hex');
// The joiner's own dashboard: an in-memory ORG persona anchor store.
const storedAnchors = [];
const dashboard = async (url, options = {}) => {
  if (options.method === 'POST') storedAnchors.push(JSON.parse(options.body).anchor);
  return { ok: true, status: 200, json: async () => ({ org_persona_anchors: [...storedAnchors] }) };
};
const ensureOrgPersonaAnchor = (args) => defaultEnsureOrgPersonaAnchor({ ...args, fetchImpl: dashboard });
const opened = [];
const open = async () => { const seed = new Uint8Array(root); opened.push(seed); return { seed, rootPub }; };
const run = process.argv[2] === 'root'
  ? makeRootCeremony({ openRoot: open, ensureOrgPersonaAnchor })
  : makeCeremony({ fetchPersonal: async () => ({ armored_private_key: 'fixture', root_pub: rootPub }),
    decryptArmor: open, ensureOrgPersonaAnchor });
const args = { context, inputs, passphrase: 'test-only' };
const first = await run(args);
const laterSeed = await deriveKemSeed(root, 0);
const later = await deriveEncapsulationKeypair(laterSeed, 'autonomy/persona-kem/v1/' + genesis);
laterSeed.fill(0);
assert.equal(first.kemCredential.kem_public_key, later.publicKeyHex,
  'invitation credential must match independent root-based sign-in derivation');
assert.equal(first.kemPrivateKey, later.privateKeyHex);
// A second ceremony (the invitee accepting again) preserves the key identity.
const again = await run(args);
assert.equal(again.kemCredential.kem_public_key, first.kemCredential.kem_public_key);
assert.equal(again.kemPrivateKey, first.kemPrivateKey);
// ...and its ORG persona class recipient: the stored anchor is reused.
assert.equal(first.kemCredential.version, 2);
assert.equal(storedAnchors.length, 1);
assert.equal(first.kemCredential.org_persona_class_recipient, storedAnchors[0].public_key);
assert.equal(again.kemCredential.org_persona_class_recipient, storedAnchors[0].public_key);
assert.ok(opened.every(seed => seed.every(byte => byte === 0)));
// The identity-only ceremony (a member finishing a join whose page was closed)
// lands on the SAME persona, claim key and KEM key without minting a claim.
const identity = await makeRootIdentityCeremony({ openRoot: open })({ genesisId: genesis, inviteRef: inputs.inviteRef });
assert.equal(identity.personaPub, first.personaPub, 'identity ceremony must re-derive the claimed persona');
assert.equal(identity.claimKey, first.claimKey);
assert.equal(identity.kemPrivateKey, first.kemPrivateKey);
assert.equal(identity.kemCredential.kem_public_key, first.kemCredential.kem_public_key);
assert.equal(identity.event, undefined, 'identity ceremony signs nothing');
assert.ok(opened.every(seed => seed.every(byte => byte === 0)));
root.fill(0);
// Private TEST material is captured on a pipe for Python's real grant-open test.
process.stdout.write(JSON.stringify({ credential: first.kemCredential, private: later.privateKeyHex }));
