/* The acceptance-ceremony seam's orchestration and its I1 guarantees, proven
 * with injected fakes: the passphrase opens the armor and is never returned or
 * sent, the root seed and kem seed are zeroed on every path (including a thrown
 * mint), and only the signed public claim + the invitee's own kem key come
 * back. The real crypto is covered by ceremony/claim.js's own tests.
 * Run: node ceremony.test.mjs
 */
import assert from 'node:assert/strict';

import { makeCeremony, makeRootCeremony, makeRootIdentityCeremony } from '../ceremony.js';
import { hexToBytes } from '../../ceremony/primitives.js';

const INVITE = 'e'.repeat(64);
const BEARER = 'bearer-token-xyz';
const PERSONA = 'f'.repeat(64);
const CLAIMKEY = 'c'.repeat(64);
const INPUTS = { org: 'o', inviteRef: INVITE, bearer: BEARER };
const CONTEXT = { orgSlug: 'o', genesisId: 'b'.repeat(64) };
const ROOT_PUB = 'a'.repeat(64);
const RECIPIENT = 'd'.repeat(64);

function fakes(over = {}) {
  const openedSeed = new Uint8Array(32).fill(7);
  const kemSeed = new Uint8Array(32).fill(9);
  const seen = {};
  const base = {
    fetchPersonal: async () => {
      seen.fetched = true;
      return { armored_private_key: 'ARMOR', root_pub: ROOT_PUB };
    },
    ensureOrgPersonaAnchor: async (args) => {
      seen.anchorArgs = args;
      // The anchor is resolved while the root is open, before the mint.
      assert.equal(args.seed.some((b) => b !== 0), true);
      assert.equal(seen.mintArgs, undefined);
      return RECIPIENT;
    },
    decryptArmor: async (armor, passphrase) => {
      seen.armor = armor;
      seen.passphrase = passphrase;
      return { seed: openedSeed };
    },
    deriveKemSeed: async (seed, counter) => {
      assert.equal(seed, openedSeed);
      assert.equal(counter, 0);
      return kemSeed;
    },
    mintMemberClaim: async (args) => {
      seen.mintArgs = args;
      return {
        event: { kind: 'member.claim' },
        wire: '{"kind":"member.claim"}',
        claimKey: CLAIMKEY,
        personaPub: PERSONA,
        kemCredential: { c: 1 },
        kemPrivateKey: { k: 1 },
      };
    },
  };
  return { deps: { ...base, ...over }, openedSeed, kemSeed, seen };
}

// 1. Happy path: fetch -> decrypt(passphrase) -> mint(seed, invite, bearer,
//    kemSeed) -> return signed claim + kem key; passphrase never comes back.
{
  const { deps, openedSeed, kemSeed, seen } = fakes();
  const runCeremony = makeCeremony(deps);
  const out = await runCeremony({ context: CONTEXT, inputs: INPUTS, passphrase: 'open sesame' });

  assert.equal(seen.fetched, true);
  assert.equal(seen.armor, 'ARMOR');
  assert.equal(seen.passphrase, 'open sesame');
  assert.equal(seen.mintArgs.inviteRef, INVITE);
  assert.equal(seen.mintArgs.token, BEARER);
  assert.equal(seen.mintArgs.personalRootSeed, openedSeed);
  assert.equal(seen.mintArgs.kemSeed, kemSeed);
  assert.equal(seen.mintArgs.context, CONTEXT);
  // The joiner's first credential names their ORG persona class recipient.
  assert.equal(seen.anchorArgs.seed, openedSeed);
  assert.equal(seen.anchorArgs.rootPub, ROOT_PUB);
  assert.equal(seen.anchorArgs.genesisId, CONTEXT.genesisId);
  assert.equal(seen.mintArgs.orgPersonaClassRecipient, RECIPIENT);

  assert.deepEqual(out.event, { kind: 'member.claim' });
  assert.equal(out.personaPub, PERSONA);
  assert.equal(out.claimKey, CLAIMKEY);
  assert.deepEqual(out.kemPrivateKey, { k: 1 });
  // no passphrase, seed, or armor anywhere in the result
  assert.equal(JSON.stringify(out).includes('open sesame'), false);
  assert.equal('seed' in out, false);
  // both seeds zeroed after the ceremony
  assert.equal(openedSeed.every((b) => b === 0), true, 'root seed must be zeroed');
  assert.equal(kemSeed.every((b) => b === 0), true, 'kem seed must be zeroed');
}

// 2. A bearer-less (key-bound) invite passes token: null, not "".
{
  const { deps, seen } = fakes();
  const runCeremony = makeCeremony(deps);
  await runCeremony({ context: CONTEXT, inputs: { inviteRef: INVITE }, passphrase: 'p' });
  assert.equal(seen.mintArgs.token, null);
}

// 3. No personal identity on the device -> refuse before touching a passphrase.
{
  const { deps } = fakes({ fetchPersonal: async () => ({}) });
  const runCeremony = makeCeremony(deps);
  await assert.rejects(
    runCeremony({ context: CONTEXT, inputs: INPUTS, passphrase: 'p' }),
    /no personal identity/,
  );
}

// 4. An empty passphrase is refused up front.
{
  const { deps } = fakes();
  const runCeremony = makeCeremony(deps);
  await assert.rejects(
    runCeremony({ context: CONTEXT, inputs: INPUTS, passphrase: '' }),
    /passphrase is required/,
  );
}

// 5. A thrown mint STILL zeroes the root seed (no seed left in memory on error).
{
  const { deps, openedSeed, kemSeed } = fakes({
    mintMemberClaim: async () => {
      throw new Error('mint blew up');
    },
  });
  const runCeremony = makeCeremony(deps);
  await assert.rejects(
    runCeremony({ context: CONTEXT, inputs: INPUTS, passphrase: 'p' }),
    /mint blew up/,
  );
  assert.equal(openedSeed.every((b) => b === 0), true, 'root seed zeroed on error');
  assert.equal(kemSeed.every((b) => b === 0), true, 'kem seed zeroed on error');
}

// 6. A faulting derivation (after the armor is opened) still zeroes
//    the root seed — the acquisitions live inside the try (review finding a).
{
  const { deps, openedSeed } = fakes({
    deriveKemSeed: async () => {
      throw new Error('derivation failed');
    },
  });
  const runCeremony = makeCeremony(deps);
  await assert.rejects(
    runCeremony({ context: CONTEXT, inputs: INPUTS, passphrase: 'p' }),
    /derivation failed/,
  );
  assert.equal(openedSeed.every((b) => b === 0), true, 'root seed zeroed when derivation faults');
}

// The shared root control preserves cleanup on derivation and mint failures.
for (const step of ['deriveKemSeed', 'mintMemberClaim']) {
  const { deps, openedSeed, kemSeed } = fakes({
    [step]: async () => { throw new Error('step failed'); },
  });
  const run = makeRootCeremony({ ...deps, openRoot: async () => ({ seed: openedSeed }) });
  await assert.rejects(run({ context: CONTEXT, inputs: INPUTS }), /step failed/);
  assert.ok(openedSeed.every(b => b === 0));
  if (step === 'mintMemberClaim') assert.ok(kemSeed.every(b => b === 0));
}
{
  const run = makeRootCeremony({ openRoot: async () => null,
    deriveKemSeed: () => { throw new Error('must not derive after cancellation'); } });
  assert.equal(await run({ context: CONTEXT, inputs: INPUTS }), null);
}

// N6: the identity ceremony returns the persona's bootstrap proof, a real
// Ed25519 signature that verifies against personaPub over the statement the
// server checks (claim_service.bootstrap_statement; the expected bytes below
// are the server's own output for these inputs).
{
  const genesisId = 'a'.repeat(64);
  const inviteRef = 'b'.repeat(64);
  const run = makeRootIdentityCeremony({
    openRoot: async () => ({ seed: new Uint8Array(32).fill(7) }),
    deriveKemSeed: async () => new Uint8Array(32),
    deriveEncapsulationKeypair: async () => ({ privateKeyHex: '', publicKeyHex: '' }),
  });
  const out = await run({ genesisId, inviteRef });
  const statement = 'autonomy.org-join.bootstrap.v1\n{"genesis_id":"' + genesisId
    + '","invite_ref":"' + inviteRef + '","persona_pub":"' + out.personaPub + '"}';
  const key = await globalThis.crypto.subtle.importKey(
    'raw', hexToBytes(out.personaPub), 'Ed25519', false, ['verify']);
  assert.equal(await globalThis.crypto.subtle.verify(
    'Ed25519', key, hexToBytes(out.bootstrapProof), new TextEncoder().encode(statement),
  ), true, 'bootstrap proof verifies against the persona over the server statement');
}

console.log('ceremony: all assertions passed');
