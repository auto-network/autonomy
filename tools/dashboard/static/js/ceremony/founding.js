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
  org, orgId, rootSigningKey, rootPub, transport, recoveryPolicy = 'none', nowS,
}) {
  if (!rootSigningKey) throw new Error('the organization root is no longer in memory');
  const payload = { org_uuid: orgId, root_pub: rootPub, recovery_policy: recoveryPolicy };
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

/**
 * Found an organization shell using the existing root-unlock and founding
 * ceremonies.
 *
 * This is the shared browser orchestration for the already-existing sequence:
 * unlock the personal root, mint and seal the organization root locally,
 * store only the sealed key, then submit the signed founding batch.  Callers
 * decide only whether their shell still needs founding.
 */
async function foundExistingOrganizationShell({
  org,
  orgId,
  storageDelegatePolicy,
  openRoot,
  transport,
  now,
}) {
  if (typeof openRoot !== 'function') {
    throw new Error('openRoot must be the shared personal-root ceremony');
  }
  if (!transport || typeof transport.fetch !== 'function') {
    throw new Error('transport adapter is missing method fetch');
  }

  const phases = await import('./signon-phases.js');
  const vault = await import('./vault-unlock.js');
  const { prepareStorageDelegate } = await import('./org-storage-delegate.js');
  const fetchImpl = transport.fetch.bind(transport);
  const encrypted = await phases.fetchPreparation(fetchImpl);
  const opened = await openRoot({
    title: 'Set up organization authority',
    detail: 'Unlock your personal root to create this organization\'s signing authority.',
  });
  if (!opened) throw new Error('Organization setup was cancelled.');

  let generated, batch, preparedVault;
  let kemSeed;
  try {
    const { audited, inputs } = await phases.openPreparation(opened.seed, encrypted);
    if (inputs.vault.error) throw new Error(inputs.vault.error);
    generated = await generateSealedOrgRoot({
      personalRootSeed: opened.seed,
    });
    const timestamp = now == null ? Date.now() : now;
    kemSeed = await deriveKemSeed(opened.seed, 0);
    batch = await buildFoundingBatch({ orgId, rootPub: generated.rootPub,
      rootSigningKey: generated.rootSigningKey, personalRootSeed: opened.seed,
      kemSeed, now: timestamp, personalRootPub: inputs.vault.root_pub });
    // The new ledger exists locally as this signed batch. Its genesis and
    // final head are already known: no root-open server lookup is needed.
    preparedVault = await vault.prepareVault(opened.seed, inputs.vault, audited);
    preparedVault.keys.organization_kem_keys = [{ organization: org,
      genesis_id: batch.genesisId, kem_key_id: batch.kemCredential.kem_key_id,
      persona_kem_private_key: batch.kemPrivateKey }];
    // Same v1 content domain and exact two scopes as ledger/projections.py
    // and storagekit/delegate.py; policy durations come from the server.
    const domain = await sha256Hex('autonomy/storage-domain/v1'
      + batch.genesisId + 'organization-content');
    preparedVault.keys.organization_delegates = [await prepareStorageDelegate(
      opened.seed, { ...storageDelegatePolicy, organization: org,
        genesis_id: batch.genesisId, parents: [batch.eventIds[3]],
        // The founder holds the owner role's `*`, so it is a checkpointer:
        // its delegate also carries the checkpoint scope and can publish the
        // checkpoint at every admission (OrgAdmission.tla P2).
        scope: ['membership:checkpoint', 'storage:capability:grant:' + domain, 'storage:state:advance:' + domain],
        delegate_metadata: {} }, Math.max(Date.now(), batch.events.at(-1).hlc[0] + 1))];
  } catch (error) {
    opened.seed?.fill?.(0);
    opened.signingKey = null;
    if (generated) generated.rootSigningKey = null;
    throw error;
  } finally {
    if (kemSeed) kemSeed.fill(0);
    if (batch) batch.kemPrivateKey = null;
  }

  // The personal seed and the organization root stay in memory until the
  // organization is registered and set up (auto-2vseu): registration is
  // signed by the organization root; the founding checkpoint and the serve
  // certificate by the phases the seed drives. Both are zeroed below.
  try {
    const sealedResponse = await transport.fetch(
      '/api/network/org-key/sealed',
      {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ org, ...generated.sealedOrgKey }),
      },
    );
    const sealedResult = await responseBody(sealedResponse);
    if (!sealedResponse.ok) {
      throw new Error(
        `sealed organization key endpoint failed with ${sealedResponse.status}: `
        + `${typeof sealedResult === 'string' ? sealedResult : JSON.stringify(sealedResult)}`,
      );
    }

    // The anchor is stored before the claim publishes its recipient, so no
    // published recipient lacks the envelope its seed is sealed in.
    const anchorResponse = await transport.fetch('/api/identity/vault-anchors', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ anchor: batch.orgPersonaAnchor }),
    });
    if (!anchorResponse.ok) {
      const anchorResult = await responseBody(anchorResponse);
      throw new Error(
        `organization persona anchor endpoint failed with ${anchorResponse.status}: `
        + `${typeof anchorResult === 'string' ? anchorResult : JSON.stringify(anchorResult)}`,
      );
    }

    const founded = await submitFoundingBatch({ org, transport, batch });
    const handoff = await vault.submitVault(preparedVault, fetchImpl);
    for (const outcome of [handoff.organization_recovery?.[org],
      handoff.organization_delegates?.[org]]) {
      if (!outcome?.ok) throw new Error(outcome?.error || 'Organization vault setup did not complete.');
    }
    // Founded. Registration and set-up may still fail (registry unreachable,
    // certificate refused); the organization exists either way, so those
    // outcomes are reported, never thrown.
    let binding = null;
    let setup;
    try {
      const timestamp = now == null ? Date.now() : now;
      ({ binding } = await registerFoundedOrganization({
        org, orgId, rootSigningKey: generated.rootSigningKey, rootPub: generated.rootPub,
        transport, nowS: Math.floor(timestamp / 1000),
      }));
      generated.rootSigningKey = null;
      setup = await finishFoundedOrganization({ org, personalRootSeed: opened.seed, transport });
    } catch (error) {
      setup = { ready: false, failed: [{ org, step: binding ? 'organization-setup' : 'registration',
        error: (error && error.message) || String(error) }], report: null };
    }
    return {
      ...founded,
      rootPub: generated.rootPub,
      sealedOrgKey: generated.sealedOrgKey,
      sealedServer: sealedResult,
      binding,
      setup,
    };
  } finally {
    preparedVault.keys = null;
    opened.seed?.fill?.(0);
    opened.signingKey = null;
    generated.rootSigningKey = null;
  }
}

/**
 * Create an organization: the one path every caller takes (onboarding, the
 * Welcome page, and the Central org_create approval).
 *
 * The server creates the organization's store and stable id
 * (POST /api/orgs, which takes no secret), then the founding runs here in
 * the operator's browser exactly as foundExistingOrganizationShell does it.
 * ``orgId`` is the id the store must carry when the caller already holds one
 * (an org_create approval froze it at request time; ``approvalId`` names
 * that approval, which the server checks was granted here); absent, the
 * server mints it.
 * Throws with ``status`` set when the server refuses the store (409: the
 * name is taken).
 */
async function createOrganization({
  slug, type = 'shared', identity, orgId, approvalId, openRoot, transport, now,
}) {
  if (!transport || typeof transport.fetch !== 'function') {
    throw new Error('transport adapter is missing method fetch');
  }
  const request = { slug, type };
  if (identity) request.identity = identity;
  if (orgId) { request.org_id = orgId; request.approval_id = approvalId; }
  const response = await transport.fetch('/api/orgs', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(request),
  });
  const shell = await responseJson(response);
  if (!response.ok) {
    const error = new Error(shell.error || `organization store refused with ${response.status}`);
    error.status = response.status;
    throw error;
  }
  if (orgId && shell.org?.id !== orgId) {
    throw new Error('the organization store does not carry the requested id');
  }
  let founded = null;
  if (shell.founded === false) {
    founded = await foundExistingOrganizationShell({
      org: slug,
      orgId: shell.org.id,
      storageDelegatePolicy: shell.storage_delegate_policy,
      openRoot,
      transport,
      now,
    });
  }
  return { org: shell.org, founded, setup: founded?.setup || null };
}

export {
  createOrganization,
  buildFoundingBatch,
  buildPersonaKemCredential,
  deriveKemSeed,
  finishFoundedOrganization,
  foundExistingOrganizationShell,
  foundOrganization,
  generateSealedOrgRoot,
  ORG_ROOT_ARMOR_PURPOSE,
  registerFoundedOrganization,
  registerFoundedOrganizationLater,
  signRootRequest,
};
