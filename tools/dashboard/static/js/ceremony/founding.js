/*
 * Client-side organization-ledger founding.
 *
 * The organization root signs the constitutional events in the client. The
 * server receives canonical, pre-signed wire events and contributes no
 * authority. Default founding omits a KEM credential; callers that opt into
 * one receive the private X25519 key for their external device store.
 */

import {
  bytesToHex,
  canonicalJson,
  domainBytes,
  importEd25519RootSigningKey,
} from './primitives.js';
import {
  buildEvent,
  derivePersona,
  eventId,
  signEvent,
} from './ledger-event.js';
import {
  deriveEncapsulationKeypair,
  openSealedArmor,
  sealToEncapsulationKey,
} from './sealing.js';
import { resolveOrgPersonaAnchor } from './root-anchor.js';
import { parseFactorPolicyArmor } from './root-factor-policy.js';
import { importDerivedPersonaKey } from './ledger-event.js';

// Registry requests are root-direct: the organization root signs
// {v, method, path, ts, signer, payload} under this domain (the same bytes
// network-signon.mjs and network-identity.js sign for renew, reclaim and
// the identity wizard's registration).
const REQUEST_DOMAIN = 'autonomy.network.registry.request.v1\n';
const REGISTRATION_PATH = '/v1/orgs';

async function signRootRequest(signingKey, rootPubHex, method, path, payload, nowS) {
  const ts = nowS == null ? Math.floor(Date.now() / 1000) : nowS;
  const signingInput = domainBytes(REQUEST_DOMAIN, canonicalJson({
    v: 1, method, path, ts, signer: rootPubHex, payload,
  }));
  const sig = bytesToHex(await crypto.subtle.sign('Ed25519', signingKey, signingInput));
  return { v: 1, signer: rootPubHex, ts, payload, sig };
}

async function responseJson(response) {
  try { return await response.json(); } catch { return {}; }
}

/**
 * Register a founded organization at the registry inside the founding's own
 * opening: the envelope is signed by the organization root the ceremony holds
 * in memory, with the uuid the genesis batch bound (auto-2vseu). Returns the
 * binding the dashboard stored. Throws on refusal; the caller decides how the
 * founded-but-unregistered state is shown.
 */
async function registerFoundedOrganization({
  org, orgId, rootSigningKey, rootPub, transport, recoveryPolicy = 'none', recoveryPub = null, nowS,
}) {
  if (!rootSigningKey) throw new Error('the organization root is no longer in memory');
  const payload = { org_uuid: orgId, root_pub: rootPub, recovery_policy: recoveryPolicy };
  if (recoveryPub) payload.recovery_pub = recoveryPub;
  const envelope = await signRootRequest(rootSigningKey, rootPub, 'POST', REGISTRATION_PATH, payload, nowS);
  const response = await transport.fetch('/api/network/register', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-Graph-Org': org },
    body: JSON.stringify({ org, envelope }),
  });
  const result = await responseJson(response);
  if (!response.ok || result.ok === false) {
    throw new Error(result.error || `registration failed with ${response.status}`);
  }
  const binding = result.binding || null;
  if (binding && binding.org_uuid && binding.org_uuid !== orgId) {
    throw new Error(`registry bound ${binding.org_uuid}, the ledger genesis binds ${orgId}`);
  }
  return { binding };
}

/**
 * Finish a founded organization's set-up in the same opening: the sign-on
 * phases scoped to that organization mint its founding checkpoint (seq 0,
 * signed with the stored sealed organization root the held seed unseals),
 * its persona serve certificate and confirm the storage delegate, exactly as
 * the next sign-on would. Returns {ready, failed, report}; failed carries
 * only this organization's steps.
 */
async function finishFoundedOrganization({
  org, personalRootSeed, transport, session = globalThis.AutonomyNetworkSession, phases,
}) {
  const mod = phases || await import('./signon-phases.js');
  const fetchImpl = transport.fetch.bind(transport);
  const encrypted = await mod.fetchPreparation(fetchImpl, { org });
  // The seed itself goes to the phases; the caller's finally zeroes it.
  const prepared = await mod.prepareSignon(personalRootSeed, encrypted, session);
  const report = await mod.submitSignon(prepared, fetchImpl);
  const failed = (report.failed || []).filter(f => f.org === org);
  // A just-registered organization always needs its first serve certificate,
  // so the phases report it under `repaired` (minted now), not `ready`
  // (nothing to do); both mean the organization is set up.
  const settled = (report.ready || []).includes(org) || (report.repaired || []).includes(org);
  return { ready: failed.length === 0 && settled, failed, report };
}

/**
 * Register and finish a founded organization later, from a fresh root
 * opening (the success screen's "Register now"): the organization root is
 * unsealed from the sealed key the dashboard holds, used for the
 * registration envelope, then dropped.
 */
async function registerFoundedOrganizationLater({ org, orgId, openRoot, transport, session }) {
  const opened = await openRoot({
    title: 'Register this organization on auto.network',
    detail: 'Unlock your personal root to sign the registration.',
  });
  if (!opened) throw new Error('Registration was cancelled.');
  let rootSeed = null;
  let rootSigningKey = null;
  try {
    const response = await transport.fetch('/api/network/org-key?org=' + encodeURIComponent(org), {
      headers: { 'X-Graph-Org': org, Accept: 'application/json' },
    });
    const orgKey = await responseJson(response);
    if (!response.ok || !orgKey.sealed_root_key) throw new Error('this organization has no sealed signing key');
    rootSeed = await openSealedArmor(orgKey, opened.seed);
    rootSigningKey = await importEd25519RootSigningKey(rootSeed);
    const { binding } = await registerFoundedOrganization({
      org, orgId, rootSigningKey, rootPub: orgKey.root_pub, transport,
    });
    rootSigningKey = null;
    const setup = await finishFoundedOrganization({ org, personalRootSeed: opened.seed, transport, session });
    return { binding, setup };
  } finally {
    rootSeed?.fill?.(0);
    rootSigningKey = null;
    opened.seed?.fill?.(0);
    opened.signingKey = null;
  }
}

// The one purpose an organization root seal is ever minted for; the server
// refuses any other value, and the seal's own info binds it, so material
// sealed for something else can never open as an org root.
const ORG_ROOT_ARMOR_PURPOSE = 'autonomy/org-root-armor/v1';
// pkcs8 wrapper an exported Ed25519 private key arrives in; the raw 32-byte
// seed -- the thing that is sealed -- is the tail.
const ED25519_PKCS8_SEED_OFFSET = 16;

const CREDENTIAL_DOMAIN = 'autonomy.storage.persona-kem-credential.v1\n';
const KEM_DERIVE_INFO_PREFIX = 'autonomy.idkit.encap-key.v1\n';
const KEM_PURPOSE_PREFIX = 'autonomy/persona-kem/v1/';
const KEM_SEED_INFO_PREFIX = 'autonomy/persona-storage-kem-seed/v1/';
const X25519_PKCS8_PREFIX = [
  0x30, 0x2e, 0x02, 0x01, 0x00, 0x30, 0x05, 0x06,
  0x03, 0x2b, 0x65, 0x6e, 0x04, 0x22, 0x04, 0x20,
];

let webCrypto = globalThis.crypto;
if (
  !webCrypto
  && typeof process !== 'undefined'
  && process.versions?.node
) {
  ({ webcrypto: webCrypto } = await import('node:crypto'));
}
if (!webCrypto?.subtle) {
  throw new Error('organization founding requires WebCrypto');
}

const textEncoder = new TextEncoder();

function requireLowerHex(value, length, name) {
  const pattern = new RegExp(`^[0-9a-f]{${length}}$`);
  if (typeof value !== 'string' || !pattern.test(value)) {
    throw new Error(`${name} must be ${length} lowercase hex chars`);
  }
  return value;
}

function normalizeHlc(hlc) {
  if (
    !Array.isArray(hlc)
    || hlc.length !== 2
    || !hlc.every(
      (value) => Number.isSafeInteger(value) && value >= 0,
    )
  ) {
    throw new Error('createdHlc must be two non-negative safe integers');
  }
  return [hlc[0], hlc[1]];
}

function normalizeHeads(heads) {
  if (!Array.isArray(heads)) {
    throw new Error('authorityHeads must be an array');
  }
  return Array.from(new Set(heads.map(
    (head) => requireLowerHex(head, 64, 'authority head'),
  ))).sort();
}

function base64UrlToBytes(value) {
  let base64 = value.replace(/-/g, '+').replace(/_/g, '/');
  while (base64.length % 4) base64 += '=';
  const binary = atob(base64);
  const output = new Uint8Array(binary.length);
  for (let index = 0; index < binary.length; index += 1) {
    output[index] = binary.charCodeAt(index);
  }
  return output;
}

async function sha256Hex(value) {
  return bytesToHex(await webCrypto.subtle.digest(
    'SHA-256',
    textEncoder.encode(value),
  ));
}

// Mirror of tools/network/storagekit/credentials.derive_kem_seed: HKDF-SHA256
// over the personal root seed. The seed is org-independent; counter 0 is the
// initial publication (warm-up and the browser sign-in). Byte-identical to the
// Python, so a credential built here opens under the same recovery path
// warm_client's does -- guarded by test_vault_unlock_crossimpl.
async function deriveKemSeed(rootSeed, counter = 0) {
  const ikm = new Uint8Array(rootSeed);
  if (ikm.length < 32) {
    throw new Error('rootSeed must contain at least 32 bytes');
  }
  let material;
  try {
    material = await webCrypto.subtle.importKey(
      'raw', ikm, 'HKDF', false, ['deriveBits'],
    );
  } finally {
    ikm.fill(0);
  }
  return new Uint8Array(await webCrypto.subtle.deriveBits(
    {
      name: 'HKDF',
      hash: 'SHA-256',
      // cryptography HKDF(salt=None) uses an all-zero digest-sized salt.
      salt: new Uint8Array(32),
      info: textEncoder.encode(KEM_SEED_INFO_PREFIX + String(counter)),
    },
    material,
    256,
  ));
}

async function deriveX25519EncapsulationKey(kemSeed, genesisId) {
  const seed = new Uint8Array(kemSeed);
  if (seed.length < 32) {
    throw new Error('kemSeed must contain at least 32 bytes');
  }
  const purpose = KEM_PURPOSE_PREFIX + genesisId;
  let material;
  try {
    material = await webCrypto.subtle.importKey(
      'raw',
      seed,
      'HKDF',
      false,
      ['deriveBits'],
    );
  } finally {
    seed.fill(0);
  }
  const privateBytes = new Uint8Array(await webCrypto.subtle.deriveBits(
    {
      name: 'HKDF',
      hash: 'SHA-256',
      // cryptography HKDF(salt=None) uses an all-zero digest-sized salt.
      salt: new Uint8Array(32),
      info: textEncoder.encode(KEM_DERIVE_INFO_PREFIX + purpose),
    },
    material,
    256,
  ));
  const pkcs8 = new Uint8Array(
    X25519_PKCS8_PREFIX.length + privateBytes.length,
  );
  pkcs8.set(X25519_PKCS8_PREFIX, 0);
  pkcs8.set(privateBytes, X25519_PKCS8_PREFIX.length);
  let jwk;
  try {
    const privateKey = await webCrypto.subtle.importKey(
      'pkcs8',
      pkcs8,
      { name: 'X25519' },
      true,
      ['deriveBits'],
    );
    jwk = await webCrypto.subtle.exportKey('jwk', privateKey);
    return {
      privateHex: bytesToHex(privateBytes),
      publicHex: bytesToHex(base64UrlToBytes(jwk.x)),
    };
  } finally {
    privateBytes.fill(0);
    pkcs8.fill(0);
    if (jwk) {
      delete jwk.d;
      delete jwk.x;
    }
  }
}

// orgPersonaClassRecipient (the member's ORG persona class recipient public
// key) makes the credential version 2, mirroring credentials.build; without
// it the credential is version 1.
async function buildPersonaKemCredential({
  persona,
  genesisId,
  kemSeed,
  authorityHeads,
  createdHlc,
  orgPersonaClassRecipient = null,
}) {
  if (
    !persona
    || typeof persona.publicHex !== 'string'
    || !persona.signingKey
  ) {
    throw new Error('persona must carry publicHex and signingKey');
  }
  requireLowerHex(genesisId, 64, 'genesisId');
  requireLowerHex(persona.publicHex, 64, 'persona public key');
  const encapsulation = await deriveX25519EncapsulationKey(
    kemSeed,
    genesisId,
  );
  const binding = {
    version: 1,
    suite_id: 1,
    genesis_id: genesisId,
    persona: persona.publicHex,
    kem_public_key: encapsulation.publicHex,
    authority_heads: normalizeHeads(authorityHeads),
    created_hlc: normalizeHlc(createdHlc),
  };
  if (orgPersonaClassRecipient !== null) {
    requireLowerHex(orgPersonaClassRecipient, 64, 'orgPersonaClassRecipient');
    if (orgPersonaClassRecipient === encapsulation.publicHex) {
      throw new Error('orgPersonaClassRecipient must not be the persona KEM key');
    }
    binding.version = 2;
    binding.org_persona_class_recipient = orgPersonaClassRecipient;
  }
  const kemKeyId = await sha256Hex(canonicalJson(binding));
  const signed = {
    ...binding,
    kem_key_id: kemKeyId,
  };
  const signature = await webCrypto.subtle.sign(
    'Ed25519',
    persona.signingKey,
    domainBytes(CREDENTIAL_DOMAIN, canonicalJson(signed)),
  );
  return {
    credential: {
      ...signed,
      signature: bytesToHex(signature),
    },
    kemPrivateKey: encapsulation.privateHex,
  };
}

async function buildFoundingBatch({
  orgId,
  rootPub,
  rootSigningKey,
  personalRootSeed,
  now,
  kemSeed = null,
  personalRootPub = null,
  recoveryPub = null,
}) {
  if (typeof orgId !== 'string' || !orgId) {
    throw new Error('orgId must be the stable local organization id');
  }
  requireLowerHex(rootPub, 64, 'rootPub');
  if (!Number.isSafeInteger(now) || now < 0) {
    throw new Error('now must be a non-negative integer timestamp');
  }

  const genesis = await signEvent(buildEvent({
    authorKey: rootPub,
    parents: [],
    hlc: [now, 0],
    payload: {
      type: 'genesis',
      org: orgId,
      root_pub: rootPub,
      // The organization's declared recovery factor (auto-60mc9): every
      // later root rotation needs its co-signature (fold _h_key_rotate).
      ...(recoveryPub ? { recovery: { policy: 'recovery-key', recovery_pub: recoveryPub } } : {}),
    },
  }), rootSigningKey);
  const genesisId = await eventId(genesis);
  const persona = await derivePersona(personalRootSeed, genesisId);

  const roleDefine = await signEvent(buildEvent({
    authorKey: rootPub,
    parents: [genesisId],
    hlc: [now, 1],
    payload: {
      type: 'role.define',
      name: 'owner',
      scope_set: ['*'],
      claim_requires: 'self',
      version: 1,
    },
  }), rootSigningKey);
  const roleDefineId = await eventId(roleDefine);

  const invitation = await signEvent(buildEvent({
    authorKey: rootPub,
    parents: [roleDefineId],
    hlc: [now, 2],
    payload: {
      type: 'invite',
      granted_role: 'owner',
      expiry: now,
      sponsor: rootPub,
      invite_pub: persona.publicHex,
    },
  }), rootSigningKey);
  const invitationId = await eventId(invitation);

  let kemCredential = null;
  let kemPrivateKey = null;
  let orgPersonaAnchor = null;
  if (kemSeed !== null && kemSeed !== undefined) {
    // With the personal root's public key the founder's first credential
    // carries a fresh ORG persona class recipient (version 2); the caller
    // stores orgPersonaAnchor before submitting the batch.
    let orgPersonaClassRecipient = null;
    if (personalRootPub !== null) {
      const resolved = await resolveOrgPersonaAnchor({
        seed: personalRootSeed,
        signingKey: await importEd25519RootSigningKey(personalRootSeed),
        rootPub: requireLowerHex(personalRootPub, 64, 'personalRootPub'),
      }, { genesisId, createdAt: new Date(now).toISOString() });
      orgPersonaAnchor = resolved.anchor;
      orgPersonaClassRecipient = resolved.recipientPublicKey;
    }
    const built = await buildPersonaKemCredential({
      persona,
      genesisId,
      kemSeed,
      authorityHeads: [genesisId],
      createdHlc: [now, 0],
      orgPersonaClassRecipient,
    });
    kemCredential = built.credential;
    kemPrivateKey = built.kemPrivateKey;
  }

  const claimPayload = {
    type: 'member.claim',
    invite_ref: invitationId,
    persona_pub: persona.publicHex,
    profile: {},
    approvals: [],
  };
  if (kemCredential !== null) {
    claimPayload.kem_credential = kemCredential;
  }
  const claim = await signEvent(buildEvent({
    authorKey: persona.publicHex,
    parents: [invitationId],
    hlc: [now, 3],
    payload: claimPayload,
  }), persona.signingKey);
  const claimId = await eventId(claim);
  const events = [genesis, roleDefine, invitation, claim];

  return {
    genesisId,
    founderPersonaPub: persona.publicHex,
    eventIds: [
      genesisId,
      roleDefineId,
      invitationId,
      claimId,
    ],
    events,
    wires: events.map((event) => canonicalJson(event)),
    kemCredential,
    kemPrivateKey,
    orgPersonaAnchor,
  };
}

/**
 * Generate an organization root here and seal it to the owner, locally.
 *
 * The root is minted in the browser and never leaves it in the clear: what
 * comes back is the public half, a signing key for the founding batch, and
 * the sealed payload the server stores verbatim. The personal root seed is
 * used only to derive the recipient key -- it is neither sent nor retained.
 *
 * The generated key is extractable because the seed IS the thing being
 * sealed; it exists as bytes for exactly as long as that takes, then is
 * zeroed on every path.
 */
async function generateSealedOrgRoot({ personalRootSeed }) {
  if (!(personalRootSeed instanceof Uint8Array) || personalRootSeed.length !== 32) {
    throw new Error('personalRootSeed must be the 32-byte personal root seed');
  }
  const pair = await webCrypto.subtle.generateKey(
    { name: 'Ed25519' }, true, ['sign', 'verify'],
  );
  const rootPub = bytesToHex(
    new Uint8Array(await webCrypto.subtle.exportKey('raw', pair.publicKey)),
  );
  const pkcs8 = new Uint8Array(
    await webCrypto.subtle.exportKey('pkcs8', pair.privateKey),
  );
  const seed = pkcs8.slice(ED25519_PKCS8_SEED_OFFSET);
  try {
    if (seed.length !== 32) {
      throw new Error('exported Ed25519 private key was not a 32-byte seed');
    }
    const recipient = await deriveEncapsulationKeypair(
      personalRootSeed, ORG_ROOT_ARMOR_PURPOSE,
    );
    const sealed = await sealToEncapsulationKey(
      seed, recipient.publicKeyHex, ORG_ROOT_ARMOR_PURPOSE,
    );
    return {
      rootPub,
      rootSigningKey: pair.privateKey,
      sealedOrgKey: {
        root_pub: rootPub,
        sealed_root_key: bytesToHex(sealed),
        owner_kem_pub: recipient.publicKeyHex,
        seal_purpose: ORG_ROOT_ARMOR_PURPOSE,
      },
    };
  } finally {
    seed.fill(0);
    pkcs8.fill(0);
  }
}

async function responseBody(response) {
  const text = await response.text();
  if (!text) return null;
  try {
    return JSON.parse(text);
  } catch {
    return text;
  }
}

async function foundOrganization({
  org,
  transport,
  ...foundingInputs
}) {
  if (typeof org !== 'string' || !org) {
    throw new Error('org must be the local organization slug');
  }
  if (!transport || typeof transport.fetch !== 'function') {
    throw new Error('transport adapter is missing method fetch');
  }
  const batch = await buildFoundingBatch(foundingInputs);
  return submitFoundingBatch({ org, transport, batch });
}

async function submitFoundingBatch({ org, transport, batch }) {
  const response = await transport.fetch(
    '/api/network/ledger/found',
    {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        org,
        events: batch.wires,
      }),
    },
  );
  const result = await responseBody(response);
  if (!response.ok) {
    throw new Error(
      `founding endpoint failed with ${response.status}: `
      + `${typeof result === 'string' ? result : JSON.stringify(result)}`,
    );
  }
  if (
    !result
    || result.ok !== true
    || result.genesis_id !== batch.genesisId
    || JSON.stringify(result.event_ids) !== JSON.stringify(batch.eventIds)
  ) {
    throw new Error('founding endpoint returned inconsistent event ids');
  }
  return {
    ...batch,
    server: result,
  };
}

// The membership checkpoint domain, byte-identical to
// membership_commitment.CHECKPOINT_DOMAIN (and network-signon.mjs).
const CHECKPOINT_DOMAIN = 'autonomy.network.membership.checkpoint.v1\n';

async function postJson(transport, route, body, headers = {}) {
  const response = await transport.fetch(route, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', ...headers },
    body: JSON.stringify(body),
  });
  const result = await responseBody(response);
  if (!response.ok || (result && result.ok === false)) {
    const detail = typeof result === 'string' ? result : (result?.error || JSON.stringify(result));
    const error = new Error(`${route} failed with ${response.status}: ${detail}`);
    error.status = response.status;
    error.step = result?.step;
    throw error;
  }
  return result;
}

/**
 * A founding that did not finish after the organization was registered
 * (auto-awyxd). It carries the in-memory founding so the SAME dialog can
 * retry: pass ``error.founding`` back as ``resume``. ``progress`` says what
 * succeeded and what did not. Call ``error.founding.discard()`` when the
 * dialog closes without retrying; the binding then lapses at the registry on
 * its own date.
 */
class FoundingIncomplete extends Error {
  constructor(founding, step, cause) {
    super(`${step}: ${(cause && cause.message) || String(cause)}`);
    this.name = 'FoundingIncomplete';
    this.founding = founding;
    this.step = step;
    this.progress = { succeeded: [...founding.done], failed: { step, error: this.message } };
  }
}

// What a founding holds between attempts. Nothing in it is stored anywhere.
function discardFounding(state) {
  state.opened?.seed?.fill?.(0);
  if (state.opened) state.opened.signingKey = null;
  if (state.generated) state.generated.rootSigningKey = null;
  if (state.batch) state.batch.kemPrivateKey = null;
  if (state.preparedVault) state.preparedVault.keys = null;
  state.discarded = true;
}

// The purpose an organization recovery key is sealed under (auto-60mc9).
// Distinct from every other seal, so material sealed for anything else can
// never open as an organization's recovery key.
const ORG_RECOVERY_KEY_PURPOSE = 'autonomy/org-recovery-key/v1';

/** Founding needs the founder's recovery code first (auto-60mc9). */
class RecoveryCodeRequired extends Error {
  constructor() {
    super('Create a recovery code before founding an organization: open your '
      + 'identity menu, choose Manage credentials, then Recovery code. The code '
      + 'is what lets you take the organization back if its key is ever stolen.');
    this.name = 'RecoveryCodeRequired';
    this.code = 'recovery-code-required';
  }
}

// The founder's recovery-code recipient, read from their personal armor's
// recovery slot (graph://fd418706-97e). Public: the code itself is never
// needed, and stays offline. Read before the unlock, so a founder with no
// code is told before being asked for anything.
async function founderRecoveryRecipient(transport) {
  const response = await transport.fetch('/api/identity/personal', { headers: { Accept: 'application/json' } });
  const personal = await responseJson(response);
  if (!response.ok || typeof personal.armored_private_key !== 'string') {
    throw new Error('the personal identity could not be read');
  }
  const envelope = await parseFactorPolicyArmor(personal.armored_private_key);
  if (!envelope.recovery) throw new RecoveryCodeRequired();
  return { personalRootPub: envelope.root_pub, recipient: envelope.recovery.recipient_public_key };
}

// A fresh recovery key for one organization: unlinkable to every other
// organization, sealed to the recovery code's recipient so only the printed
// code opens it, and the plaintext dropped (graph://fb8f04e0-caa §1).
async function mintOrgRecoveryKey(recipientHex) {
  const pair = await webCrypto.subtle.generateKey({ name: 'Ed25519' }, true, ['sign', 'verify']);
  const recoveryPub = bytesToHex(new Uint8Array(await webCrypto.subtle.exportKey('raw', pair.publicKey)));
  const pkcs8 = new Uint8Array(await webCrypto.subtle.exportKey('pkcs8', pair.privateKey));
  const seed = pkcs8.slice(ED25519_PKCS8_SEED_OFFSET);
  try {
    if (seed.length !== 32) throw new Error('exported Ed25519 private key was not a 32-byte seed');
    const sealed = await sealToEncapsulationKey(seed, recipientHex, ORG_RECOVERY_KEY_PURPOSE);
    return { recoveryPub, sealedHex: bytesToHex(sealed) };
  } finally {
    seed.fill(0);
    pkcs8.fill(0);
  }
}

// D3: the common local failure, checked before anything reaches the
// registry. Read-only.
async function refuseTakenName(slug, transport) {
  let listing = null;
  try {
    const response = await transport.fetch('/api/orgs', { headers: { Accept: 'application/json' } });
    if (response.ok) listing = await responseBody(response);
  } catch { listing = null; }
  const orgs = (listing && listing.orgs) || [];
  if (orgs.some((org) => org && org.slug === slug)) {
    const error = new Error('That name is already in use here.');
    error.status = 409;
    throw error;
  }
}

// Step 1, in memory only: unlock, mint the organization root, sign the
// founding batch.
async function prepareFounding({ slug, type, identity, orgId, approvalId, openRoot, transport, now }) {
  if (typeof openRoot !== 'function') {
    throw new Error('openRoot must be the shared personal-root ceremony');
  }
  const recovery = await founderRecoveryRecipient(transport);
  const phases = await import('./signon-phases.js');
  const fetchImpl = transport.fetch.bind(transport);
  const encrypted = await phases.fetchPreparation(fetchImpl);
  const opened = await openRoot({
    title: 'Set up organization authority',
    detail: 'Unlock your personal root to create this organization\'s signing authority.',
  });
  if (!opened) throw new Error('Organization setup was cancelled.');
  const state = { slug, type, identity, orgId, approvalId, now, opened, done: new Set() };
  let kemSeed;
  try {
    const { audited, inputs } = await phases.openPreparation(opened.seed, encrypted);
    if (inputs.vault.error) throw new Error(inputs.vault.error);
    state.audited = audited;
    state.inputs = inputs;
    // The armor's recovery slot is signed by the root that armor holds; only
    // the root just unlocked may name where this organization's recovery key
    // is sealed, or a substituted armor would seal it to someone else's code.
    const unlocked = await importDerivedPersonaKey(new Uint8Array(opened.seed));
    if (unlocked.publicHex !== recovery.personalRootPub) {
      throw new Error('the recovery code on file does not belong to the identity just unlocked');
    }
    state.recoveryKey = await mintOrgRecoveryKey(recovery.recipient);
    state.recoveryKey.recipient = recovery.recipient;
    state.generated = await generateSealedOrgRoot({ personalRootSeed: opened.seed });
    kemSeed = await deriveKemSeed(opened.seed, 0);
    state.batch = await buildFoundingBatch({ orgId, rootPub: state.generated.rootPub,
      rootSigningKey: state.generated.rootSigningKey, personalRootSeed: opened.seed,
      kemSeed, now: now == null ? Date.now() : now, personalRootPub: inputs.vault.root_pub,
      recoveryPub: state.recoveryKey.recoveryPub });
  } catch (error) {
    discardFounding(state);
    throw error;
  } finally {
    if (kemSeed) kemSeed.fill(0);
  }
  return state;
}

// Step 2, the registry, with nothing stored here: register, then publish the
// seed (seq 0) signed by the in-memory root. Safe to repeat.
async function registerAndSeed(state, transport) {
  const { generated, batch, orgId } = state;
  const { record } = await postJson(transport, '/api/network/founding/seed-record',
    { org_uuid: orgId, events: batch.wires });
  record.signer = generated.rootPub;
  record.sig = bytesToHex(new Uint8Array(await webCrypto.subtle.sign('Ed25519',
    generated.rootSigningKey, domainBytes(CHECKPOINT_DOMAIN, canonicalJson(record)))));
  const registration = await signRootRequest(generated.rootSigningKey, generated.rootPub,
    'POST', REGISTRATION_PATH,
    { org_uuid: orgId, root_pub: generated.rootPub, recovery_policy: 'recovery-key',
      recovery_pub: state.recoveryKey.recoveryPub });
  const result = await postJson(transport, '/api/network/founding/registry',
    { registration, seed: record });
  if (result.binding?.org_uuid !== orgId) {
    throw new Error(`registry bound ${result.binding?.org_uuid}, the ledger genesis binds ${orgId}`);
  }
  return result;
}

// Step 3, local. Each step runs once; a retry resumes at the first one not
// done. The order is the old founding's order, after the registry.
const LOCAL_STEPS = [
  ['store', async (state, transport) => {
    const request = { slug: state.slug, type: state.type, org_id: state.orgId };
    if (state.identity) request.identity = state.identity;
    if (state.approvalId) request.approval_id = state.approvalId;
    const shell = await postJson(transport, '/api/orgs', request);
    if (shell.org?.id !== state.orgId) {
      throw new Error('the organization store does not carry the founding id');
    }
    state.shell = shell;
  }],
  // The vault hand-off is prepared where the old founding prepared it,
  // right after the store (its storage delegate takes the store's policy),
  // and handed over after the ledger.
  ['vault-prepare', async (state) => {
    const vault = await import('./vault-unlock.js');
    const { prepareStorageDelegate } = await import('./org-storage-delegate.js');
    const { batch, slug, opened } = state;
    const preparedVault = await vault.prepareVault(opened.seed, state.inputs.vault, state.audited);
    preparedVault.keys.organization_kem_keys = [{ organization: slug,
      genesis_id: batch.genesisId, kem_key_id: batch.kemCredential.kem_key_id,
      persona_kem_private_key: batch.kemPrivateKey }];
    // Same v1 content domain and exact two scopes as ledger/projections.py
    // and storagekit/delegate.py; policy durations come from the server.
    const domain = await sha256Hex('autonomy/storage-domain/v1'
      + batch.genesisId + 'organization-content');
    preparedVault.keys.organization_delegates = [await prepareStorageDelegate(
      opened.seed, { ...state.shell.storage_delegate_policy, organization: slug,
        genesis_id: batch.genesisId, parents: [batch.eventIds[3]],
        // The founder holds the owner role's `*`, so it is a checkpointer:
        // its delegate also carries the checkpoint scope and can publish the
        // checkpoint at every admission (OrgAdmission.tla P2).
        scope: ['membership:checkpoint', 'storage:capability:grant:' + domain, 'storage:state:advance:' + domain],
        delegate_metadata: {} }, Math.max(Date.now(), batch.events.at(-1).hlc[0] + 1))];
    state.preparedVault = preparedVault;
  }],
  ['sealed-key', async (state, transport) => {
    state.sealedServer = await postJson(transport, '/api/network/org-key/sealed',
      { org: state.slug, ...state.generated.sealedOrgKey });
  }],
  // The anchor is stored before the claim publishes its recipient, so no
  // published recipient lacks the envelope its seed is sealed in.
  ['anchor', async (state, transport) => {
    await postJson(transport, '/api/identity/vault-anchors', { anchor: state.batch.orgPersonaAnchor });
  }],
  ['ledger', async (state, transport) => {
    const founded = await submitFoundingBatch({ org: state.slug, transport, batch: state.batch });
    state.founded = founded;
    // A resumed founding re-sends the same batch; these two records run again.
    if (founded.server.roster_recorded === false) {
      throw Object.assign(new Error(founded.server.warning || 'not added to the fleet org roster'),
        { step: 'fleet-roster' });
    }
    if (founded.server.persona_recorded === false) {
      throw Object.assign(new Error(founded.server.warning || 'the owner persona was not recorded'),
        { step: 'persona-record' });
    }
  }],
  ['vault', async (state, transport) => {
    const vault = await import('./vault-unlock.js');
    const { slug } = state;
    const handoff = await vault.submitVault(state.preparedVault, transport.fetch.bind(transport));
    for (const outcome of [handoff.organization_recovery?.[slug],
      handoff.organization_delegates?.[slug]]) {
      if (!outcome?.ok) throw new Error(outcome?.error || 'Organization vault setup did not complete.');
    }
    state.preparedVault.keys = null;
    state.batch.kemPrivateKey = null;
  }],
  // The binding row: the same registration, which the registry answers as
  // the same root's own binding, so the dashboard persists it.
  ['binding', async (state, transport) => {
    const { binding } = await registerFoundedOrganization({ org: state.slug, orgId: state.orgId,
      rootSigningKey: state.generated.rootSigningKey, rootPub: state.generated.rootPub, transport,
      recoveryPolicy: 'recovery-key', recoveryPub: state.recoveryKey.recoveryPub });
    state.binding = binding;
  }],
  // The sealed recovery key, kept in the operator's personal store so any of
  // their machines can recover the organization (auto-60mc9). Ciphertext only.
  ['recovery-key', async (state, transport) => {
    await postJson(transport, '/api/network/org-recovery-key', {
      org: state.slug, genesis_id: state.batch.genesisId,
      recovery_pub: state.recoveryKey.recoveryPub,
      recipient_public_key: state.recoveryKey.recipient,
      sealed_recovery_key: state.recoveryKey.sealedHex,
    }, { 'X-Graph-Org': state.slug });
  }],
  // The registry answers its membership state only to the organization's own
  // keys (auto-qy39h), and this machine holds no serving delegate yet, so the
  // root in memory signs the read the dashboard forwards.
  ['checkpoint', async (state, transport) => {
    const read = await signRootRequest(state.generated.rootSigningKey, state.generated.rootPub,
      'POST', `/v1/orgs/${state.orgId}/membership/query`, {});
    await postJson(transport, '/api/network/membership-checkpoint/adopt', { org: state.slug, read },
      { 'X-Graph-Org': state.slug });
  }],
  // The member role is created with the organization (auto-te5go; operator
  // 2026-11-24: "that role should just be created"), so the first invitation
  // already defaults to it instead of to owner. It is an ordinary role
  // definition signed by the organization root after the founding batch,
  // which stays the four events the registry and the ledger route check.
  // defineRole gives it what every member needs to write organization data.
  ['member-role', async (state, transport) => {
    const { defineRole } = await import('./org-role.js');
    try {
      await defineRole({ fetchImpl: transport.fetch.bind(transport), org: state.slug,
        personalRootSeed: state.opened.seed, name: 'member', scopeSet: [],
        claimRequires: 'admin-ack', approverThreshold: 1, version: 1,
        // Above the founding batch and the founder's storage delegate (which
        // is minted one past the batch), whatever this machine's clock says.
        hlcFloor: state.batch.events.at(-1).hlc[0] + 2 });
    } catch (error) {
      // A resumed founding whose first try already defined it.
      if (error.expectedVersion != null && error.expectedVersion > 1) return;
      throw error;
    }
  }],
];

/**
 * Create an organization: the one path every caller takes (onboarding, the
 * Welcome page, and the Central org_create approval).
 *
 * Atomic founding (auto-awyxd, option 1, ruled 2026-11-21):
 *
 * 1. In memory: unlock, mint the organization root, sign the batch.
 * 2. The registry first: register, then publish the seed. Nothing is
 *    stored here. A failure before registration discards everything and
 *    throws; nothing exists anywhere.
 * 3. Then this machine: store, vault preparation, sealed root, anchor,
 *    ledger (with the fleet roster and the founder persona record), vault
 *    hand-off, binding row, adopted seed. A failure after registration throws {@link FoundingIncomplete},
 *    which keeps the founding in memory: pass ``error.founding`` back as
 *    ``resume`` and the same dialog's retry resumes at the failed step (the
 *    registration is re-sent idempotently and the seed read back).
 * 4. The serving certificate and storage delegate confirmation, through the
 *    sign-on phases. Reported in ``setup``, never thrown: every sign-on
 *    retries them.
 *
 * Accepted cost, hypothetical: a founding abandoned after step 2 (the
 * dialog closed or the page reloaded) loses the root that registered its id.
 * The registry keeps that id for the lost root and never gives it to another
 * one, so the id cannot be founded again; its binding lapses on its own date.
 * If it was abandoned inside step 3, the partial local organization also
 * stays, and its name reads as taken. Neither is repaired elsewhere.
 *
 * ``orgId`` is the id an org_create approval froze (``approvalId`` names
 * it, and the store route checks it was granted here); absent, the browser
 * mints one (D1). Throws with ``status`` 409 when the name is taken, before
 * anything is sent to the registry.
 */
async function createOrganization({
  slug, type = 'shared', identity, orgId, approvalId, openRoot, transport, now, resume,
}) {
  if (!transport || typeof transport.fetch !== 'function') {
    throw new Error('transport adapter is missing method fetch');
  }
  let state = resume && !resume.discarded ? resume : null;
  if (!state) {
    await refuseTakenName(slug, transport);
    state = await prepareFounding({ slug, type, identity,
      orgId: orgId || webCrypto.randomUUID(), approvalId, openRoot, transport, now });
  }
  if (!state.done.has('registry')) {
    try {
      state.registry = await registerAndSeed(state, transport);
      state.done.add('registry');
    } catch (error) {
      // Refused at registration: nothing exists anywhere. Registered but the
      // seed failed: the root stays for the retry.
      if (error.step === 'seed') throw new FoundingIncomplete(state, 'seed', error);
      discardFounding(state);
      throw error;
    }
  }
  for (const [name, run] of LOCAL_STEPS) {
    if (state.done.has(name)) continue;
    try {
      await run(state, transport);
    } catch (error) {
      throw new FoundingIncomplete(state, error.step || name, error);
    }
    state.done.add(name);
  }
  let setup;
  try {
    setup = await finishFoundedOrganization({ org: slug, personalRootSeed: state.opened.seed, transport });
  } catch (error) {
    setup = { ready: false, failed: [{ org: slug, step: 'organization-setup',
      error: (error && error.message) || String(error) }], report: null };
  }
  const founded = {
    ...state.founded,
    rootPub: state.generated.rootPub,
    sealedOrgKey: state.generated.sealedOrgKey,
    sealedServer: state.sealedServer,
    binding: state.binding,
    setup,
  };
  discardFounding(state);
  return { org: state.shell.org, founded, setup };
}

export {
  createOrganization,
  buildFoundingBatch,
  buildPersonaKemCredential,
  deriveKemSeed,
  discardFounding,
  finishFoundedOrganization,
  FoundingIncomplete,
  ORG_RECOVERY_KEY_PURPOSE,
  RecoveryCodeRequired,
  foundOrganization,
  generateSealedOrgRoot,
  ORG_ROOT_ARMOR_PURPOSE,
  registerFoundedOrganization,
  registerFoundedOrganizationLater,
  signRootRequest,
};
