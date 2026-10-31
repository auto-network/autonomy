import assert from 'node:assert/strict';
import { createHash, webcrypto } from 'node:crypto';
import { readFile } from 'node:fs/promises';

import {
  derivePersona,
  derivePersonalPersona,
  importDerivedPersonaKey,
  personalGenesisId,
  personalPersonaBindingInput,
} from '../ledger-event.js';
import { bytesToHex, hexToBytes } from '../primitives.js';

// Python (tools/network/idkit/persona.py) wrote these vectors; every value
// below must be reproduced byte for byte (auto-r2lpw.16).
const fixturePath = process.argv[2]
  || new URL('./personal-persona-vector.json', import.meta.url);
const fixture = JSON.parse(await readFile(fixturePath, 'utf8'));

assert.ok(fixture.roots.length >= 3, 'at least three roots');
const genesisIds = new Set();
for (const vector of fixture.roots) {
  const label = vector.root_pub.slice(0, 8);
  const seed = hexToBytes(vector.root_seed_hex);

  // The genesis id: the browser function, and the formula itself computed
  // independently over the domain bytes and the raw root_pub bytes.
  const genesisId = await personalGenesisId(vector.root_pub);
  assert.equal(genesisId, vector.personal_genesis_id, `${label}: genesis id`);
  const independent = createHash('sha256')
    .update(hexToBytes(fixture.personal_scope_domain_hex))
    .update(hexToBytes(vector.root_pub))
    .digest('hex');
  assert.equal(independent, vector.personal_genesis_id, `${label}: sha256(domain || root_pub)`);
  genesisIds.add(genesisId);

  const root = await importDerivedPersonaKey(new Uint8Array(seed));
  assert.equal(root.publicHex, vector.root_pub, `${label}: root_pub from the seed`);

  const persona = await derivePersonalPersona(seed);
  assert.equal(persona.publicHex, vector.persona_pub, `${label}: persona_personal`);
  assert.deepEqual(seed, hexToBytes(vector.root_seed_hex), `${label}: caller's seed untouched`);
  const viaGenesis = await derivePersona(seed, genesisId);
  assert.equal(viaGenesis.publicHex, vector.persona_pub, `${label}: derivePersona over the genesis id`);
  assert.notEqual(persona.publicHex, vector.root_pub, `${label}: the persona is not the root`);

  const input = await personalPersonaBindingInput(vector.root_pub, vector.persona_pub);
  assert.equal(bytesToHex(input), vector.binding_input_hex, `${label}: binding input`);
  const signature = new Uint8Array(
    await webcrypto.subtle.sign({ name: 'Ed25519' }, root.signingKey, input),
  );
  assert.equal(bytesToHex(signature), vector.binding_sig_hex, `${label}: root signature (deterministic)`);
  assert.equal(
    await webcrypto.subtle.verify(
      { name: 'Ed25519' }, root.verificationKey, hexToBytes(vector.binding_sig_hex), input,
    ),
    true,
    `${label}: Python's binding verifies in Node`,
  );
  // The binding names one persona: another persona's input differs.
  const otherPersona = fixture.roots.find((r) => r.persona_pub !== vector.persona_pub).persona_pub;
  assert.notEqual(
    bytesToHex(await personalPersonaBindingInput(vector.root_pub, otherPersona)),
    vector.binding_input_hex,
    `${label}: binding input depends on persona_pub`,
  );
}
assert.equal(genesisIds.size, fixture.roots.length, 'one genesis id per root');

// The binding input is exactly the decided statement, written out by hand
// here (sorted keys, no whitespace, no prefix) for one fixed root, so a
// construction both builders share but the decision does not still fails.
{
  const vector = fixture.roots[0];
  const decided = `{"genesis_id":"${vector.personal_genesis_id}",`
    + '"kind":"autonomy/personal-persona/v1",'
    + `"persona_pub":"${vector.persona_pub}","root_pub":"${vector.root_pub}","v":1}`;
  assert.equal(fixture.binding_kind, 'autonomy/personal-persona/v1', 'binding kind');
  assert.equal(
    new TextDecoder().decode(hexToBytes(vector.binding_input_hex)),
    decided,
    'binding input is exactly canonical_json of the decided statement',
  );
}

const flipped = fixture.flipped_root_pub;
assert.equal(await personalGenesisId(flipped.root_pub), flipped.personal_genesis_id, 'flipped: genesis id');
assert.notEqual(flipped.personal_genesis_id, fixture.roots[0].personal_genesis_id, 'one bit of root_pub changes it');

for (const refused of fixture.refused_root_pubs) {
  await assert.rejects(personalGenesisId(refused), /rootPub/, `refused: ${JSON.stringify(refused)}`);
}
await assert.rejects(derivePersonalPersona(new Uint8Array(31)), /32 raw bytes/);

console.log(`personal-persona: ${fixture.roots.length} roots match Python`);
