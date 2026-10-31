/* ORG persona class recipient: JavaScript against the Python vectors.
 *
 * Reads org-persona-recipient-vector.json (generate_org_persona_recipient_vectors.py)
 * or the path given, asserts byte-identical derivations and credential, and
 * prints a JS-created anchor envelope for the Python wrapper to verify.
 * Run: node org-persona-recipient.test.mjs [vector.json]
 */
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import process from 'node:process';

import { buildPersonaKemCredential } from '../founding.js';
import { derivePersona } from '../ledger-event.js';
import { importEd25519RootSigningKey } from '../primitives.js';
import {
  ORGANIZATION_PERSONA_RECIPIENT,
  anchorRecipientKind,
  createRootAnchorEnvelope,
  deriveOrgPersonaClassRecipient,
  openRootAnchorEnvelope,
  orgPersonaAnchorId,
  resolveOrgPersonaAnchor,
} from '../root-anchor.js';

const fromHex = (value) => Uint8Array.from(Buffer.from(value, 'hex'));
const toHex = (value) => Buffer.from(value).toString('hex');

const vectorPath = process.argv[2]
  || new URL('./org-persona-recipient-vector.json', import.meta.url);
const vector = JSON.parse(await readFile(vectorPath, 'utf8'));

assert.equal(vector.purpose, `autonomy/vault-policy-recipient/v1|${ORGANIZATION_PERSONA_RECIPIENT}`);

// 1. Recipient derivation is byte-identical to tools/vault/recipients.py.
for (const item of vector.recipients) {
  const pair = await deriveOrgPersonaClassRecipient(fromHex(item.anchor_seed_hex));
  assert.equal(pair.privateKeyHex, item.private_key_hex);
  assert.equal(pair.publicKeyHex, item.public_key_hex);
}

// 2. The anchor id names the kind; personal anchors keep theirs.
assert.equal(orgPersonaAnchorId(vector.genesis_id, 0), `${vector.genesis_id}:0`);
assert.equal(anchorRecipientKind(`${vector.genesis_id}:7`), ORGANIZATION_PERSONA_RECIPIENT);
assert.equal(anchorRecipientKind('personal-root-default'), 'personal-root-anchor');
assert.throws(() => orgPersonaAnchorId('ab', 0), /genesis id/);
assert.throws(() => orgPersonaAnchorId(vector.genesis_id, -1), /counter/);

// 3. The Python-created envelope opens here to its seed and recipient.
const rootSeed = fromHex(vector.root_seed_hex);
const opened = await openRootAnchorEnvelope(vector.anchor, rootSeed);
assert.equal(toHex(opened), vector.recipients[0].anchor_seed_hex);
opened.fill(0);

// 4. A version-2 credential is byte-identical to credentials.build.
const persona = await derivePersona(rootSeed, vector.genesis_id);
const built = await buildPersonaKemCredential({
  persona,
  genesisId: vector.genesis_id,
  kemSeed: fromHex(vector.credential_inputs.kem_seed_hex),
  authorityHeads: vector.credential_inputs.authority_heads,
  createdHlc: vector.credential_inputs.created_hlc,
  orgPersonaClassRecipient: vector.recipients[0].public_key_hex,
});
assert.deepEqual(built.credential, vector.credential);
assert.equal(built.kemPrivateKey, vector.kem_private_key_hex);
assert.equal(built.credential.version, 2);
assert.notEqual(built.credential.kem_public_key, built.credential.org_persona_class_recipient);

// Without a recipient the builder still emits version 1, nine fields.
const legacy = await buildPersonaKemCredential({
  persona,
  genesisId: vector.genesis_id,
  kemSeed: fromHex(vector.credential_inputs.kem_seed_hex),
  authorityHeads: vector.credential_inputs.authority_heads,
  createdHlc: vector.credential_inputs.created_hlc,
});
assert.equal(legacy.credential.version, 1);
assert.equal(Object.keys(legacy.credential).length, 9);
assert.equal('org_persona_class_recipient' in legacy.credential, false);

// The persona KEM key can never be published as the class recipient.
await assert.rejects(buildPersonaKemCredential({
  persona,
  genesisId: vector.genesis_id,
  kemSeed: fromHex(vector.credential_inputs.kem_seed_hex),
  authorityHeads: vector.credential_inputs.authority_heads,
  createdHlc: vector.credential_inputs.created_hlc,
  orgPersonaClassRecipient: vector.credential.kem_public_key,
}), /must not be the persona KEM key/);

// 5. resolveOrgPersonaAnchor reuses a stored envelope only when it opens, and
//    otherwise mints a fresh random anchor; it returns no private material.
const openedRoot = {
  seed: rootSeed,
  signingKey: await importEd25519RootSigningKey(rootSeed),
  rootPub: vector.root_pub,
};
const reused = await resolveOrgPersonaAnchor(openedRoot, {
  genesisId: vector.genesis_id, existing: [vector.anchor],
});
assert.equal(reused.created, false);
assert.deepEqual(reused.anchor, vector.anchor);
assert.equal(reused.recipientPublicKey, vector.recipients[0].public_key_hex);
assert.deepEqual(Object.keys(reused).sort(), ['anchor', 'created', 'recipientPublicKey']);

const fresh = await resolveOrgPersonaAnchor(openedRoot, {
  genesisId: vector.genesis_id, existing: [], createdAt: '2026-10-31T09:00:00Z',
});
assert.equal(fresh.created, true);
assert.equal(fresh.anchor.anchor_id, `${vector.genesis_id}:0`);
assert.equal(fresh.anchor.public_key, fresh.recipientPublicKey);
assert.notEqual(fresh.recipientPublicKey, vector.recipients[0].public_key_hex);

// A stored envelope another root signed is not this member's: refused when
// it claims this root, ignored (fresh anchor) when it names another root.
const forged = { ...vector.anchor, public_key: vector.recipients[1].public_key_hex };
await assert.rejects(resolveOrgPersonaAnchor(openedRoot, {
  genesisId: vector.genesis_id, existing: [forged],
}), /not signed/);

// 6. A JS-created envelope, for Python to verify and open.
const jsAnchor = await createRootAnchorEnvelope(openedRoot, {
  anchorId: orgPersonaAnchorId(vector.genesis_id, 1),
  displayName: 'Organization persona class anchor',
  createdAt: '2026-10-31T10:00:00Z',
  anchorSeed: fromHex(vector.recipients[2].anchor_seed_hex),
});
assert.equal(jsAnchor.public_key, vector.recipients[2].public_key_hex);

process.stdout.write(JSON.stringify({ js_anchor: jsAnchor, fresh_anchor: fresh.anchor }));
