/** Vault warm-up and missing public KEM setup; never mint ledger authority. */

import { deriveEncapsulationKeypair, importEd25519RootSigningKey } from './primitives.js';
import { deriveKemSeed, buildPersonaKemCredential } from './founding.js';
import { derivePersona } from './ledger-event.js';
import {
  createRootAnchorEnvelope, mintRootGeneration, mintRootReachableClass,
  resolveOrgPersonaAnchor, rootGenerationSigned,
} from './root-anchor.js';
import { reportStepOutcome } from './step-report.js';

const PERSONAL_ROOT_ANCHOR_ID = 'personal-root-default';
const PERSONAL_ROOT_CLASS_NAME = 'Personal root vault';
// Mirrors tools.vault.personal_object.DELEGATE_AUDITED_DERIVE_PURPOSE.
const DELEGATE_AUDITED_DERIVE_PURPOSE =
  'autonomy/vault/delegate-audited-recipient/v1';

export function deriveAuditedRecipient(rootSeed) {
  return deriveEncapsulationKeypair(rootSeed, DELEGATE_AUDITED_DERIVE_PURPOSE);
}

/** Phase 2: construct the existing handoff using only pre-fetched inputs. */
export async function prepareVault(rootSeed, prepared, audited, organizations = []) {
  const result = { keys: { generation_keys: {},
    delegate_audited_private_key: audited.privateKeyHex,
    delegate_audited_public_key: audited.publicKeyHex } };
  result.keys.organization_kem_keys = [];
  result.org_persona_anchors = [];
  result.failures = [];
  if (organizations.length) {
    const kemSeed = await deriveKemSeed(rootSeed, 0);
    try {
      for (const org of organizations) {
        try {
          const recovery = org.encryption_recovery;
          if (!recovery || recovery.error) throw new Error('organization-encryption-unavailable');
          if (recovery.counter !== 0 || recovery.genesis_id !== org.genesis_id) {
            throw new Error('organization-encryption-context-mismatch');
          }
          const pair = await deriveEncapsulationKeypair(kemSeed,
            'autonomy/persona-kem/v1/' + recovery.genesis_id);
          let credential = recovery.credentials.find(c => c.kem_public_key === pair.publicKeyHex);
          let publication = null;
          if (!credential && recovery.provisioning) {
            const persona = await derivePersona(rootSeed, recovery.genesis_id);
            if (recovery.provisioning.personas.includes(persona.publicHex)) {
              // A first credential carries the ORG persona class recipient
              // (version 2); a new anchor is stored before it is published.
              const resolved = await resolveOrgPersonaAnchor({ seed: rootSeed,
                signingKey: await importEd25519RootSigningKey(rootSeed),
                rootPub: prepared.root_pub }, { genesisId: recovery.genesis_id,
                existing: prepared.inventory?.org_persona_anchors || [] });
              ({ credential: publication } = await buildPersonaKemCredential({
                persona, genesisId: recovery.genesis_id, kemSeed,
                authorityHeads: recovery.provisioning.authority_heads,
                createdHlc: recovery.provisioning.created_hlc,
                orgPersonaClassRecipient: resolved.recipientPublicKey,
              }));
              credential = publication;
              if (resolved.created) result.org_persona_anchors.push(resolved.anchor);
            }
          }
          if (!credential) throw new Error('organization-encryption-key-mismatch');
          result.keys.organization_kem_keys.push({ organization: org.slug,
            genesis_id: recovery.genesis_id, kem_key_id: credential.kem_key_id,
            persona_kem_private_key: pair.privateKeyHex,
            ...(publication ? { kem_credential: publication } : {}) });
        } catch (error) {
          result.failures.push({ org: org.slug, step: 'organization-recovery', error: error.message });
        }
      }
    } finally { kemSeed.fill(0); }
  }
  const inventory = prepared.inventory;
  const existing = rootReachableClass(inventory);
  // The root is open here and nowhere later: the class generation that every
  // personal secured seal targets is minted and root-signed now (auto-hz14e).
  if (!existing || !await rootGenerationSigned(existing, prepared.root_pub)) {
    const openedRoot = { seed: rootSeed, rootPub: prepared.root_pub,
      signingKey: await importEd25519RootSigningKey(rootSeed) };
    let anchor = existing
      ? inventory.anchors.find(a => a.anchor_id === existing.governance.anchor_id)
      : inventory.anchors.find(a => a.anchor_id === PERSONAL_ROOT_ANCHOR_ID)
        || inventory.anchors[0];
    if (!anchor) {
      anchor = await createRootAnchorEnvelope(openedRoot, { anchorId: PERSONAL_ROOT_ANCHOR_ID,
        displayName: 'Personal root vault access', createdAt: new Date().toISOString() });
      result.anchor = anchor;
    }
    result.class_anchor_id = anchor.anchor_id;
    if (existing) {
      // A legacy unsigned class is never signed after the fact: append a fresh
      // root-minted generation; old generations keep opening existing secrets.
      result.root_generation = { class_id: existing.class_id,
        generation: await mintRootGeneration(openedRoot, existing, anchor) };
    } else {
      result.root_class = await mintRootReachableClass(openedRoot, anchor,
        { displayName: PERSONAL_ROOT_CLASS_NAME });
    }
  }
  return result;
}

/** Phase 3: no root key is needed by any of these writes. */
export async function submitVault(prepared, fetchImpl = fetch) {
  async function post(url, payload) {
    const response = await fetchImpl(url, { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(payload) });
    const result = await body(response);
    if (!response.ok || result.ok === false) throw new Error(result.error || 'vault handoff failed');
    return result;
  }
  if (prepared.anchor) await post('/api/identity/vault-anchors', { anchor: prepared.anchor });
  // Before the handoff publishes any credential naming their recipients.
  for (const anchor of prepared.org_persona_anchors || []) {
    await post('/api/identity/vault-anchors', { anchor });
  }
  const classes = prepared.class_anchor_id && '/api/identity/vault-anchors/'
    + encodeURIComponent(prepared.class_anchor_id) + '/classes';
  if (prepared.root_class) await post(classes, { policy_class: prepared.root_class });
  if (prepared.root_generation) await post(classes + '/'
    + encodeURIComponent(prepared.root_generation.class_id) + '/generations',
  { generation: prepared.root_generation.generation });
  return await post('/api/identity/unlock/vault-keys', prepared.keys);
}

/** Scope personal vault bootstrap requests explicitly. */
function personalHeaders() {
  return { 'Content-Type': 'application/json', 'X-Graph-Org': 'personal' };
}

async function body(response) {
  try { return await response.json(); } catch { return {}; }
}

function rootReachableClass(inventory, anchorId = null) {
  return (inventory?.classes || []).find((record) => (
    record?.governance?.form === 'root-reachable'
    && (!anchorId || record.governance.anchor_id === anchorId)
  )) || null;
}

async function rootAnchorInventory(fetchImpl) {
  const response = await fetchImpl('/api/identity/vault-anchors', {
    headers: { Accept: 'application/json' },
    credentials: 'same-origin',
  });
  return { response, inventory: await body(response) };
}

/**
 * Ensure the one stable personal-root recipient exists as part of the login
 * that has ALREADY opened the root. This is bootstrap, not a second ceremony:
 * no setting name or value participates, and repeated/concurrent logins reuse
 * the same anchor and class.
 */
export async function ensurePersonalRootVault({
  personalRootSeed, fetchImpl = fetch, now = Date.now(),
}) {
  let { response, inventory } = await rootAnchorInventory(fetchImpl);
  if (!response.ok) {
    return { ready: false, created: false, reason: `anchor-inventory-${response.status}` };
  }
  const existing = rootReachableClass(inventory);
  let anchor = (inventory.anchors || []).find((item) => item?.anchor_id === (
    existing ? existing.governance.anchor_id : PERSONAL_ROOT_ANCHOR_ID
  )) || (existing ? null : (inventory.anchors || [])[0]) || null;
  if (existing && anchor && await rootGenerationSigned(existing, anchor.root_pub)) {
    return { ready: true, created: false, reason: null };
  }

  if (!anchor) {
    const personalResponse = await fetchImpl('/api/identity/personal', {
      headers: { Accept: 'application/json' },
      credentials: 'same-origin',
    });
    const personal = await body(personalResponse);
    if (!personalResponse.ok) {
      return { ready: false, created: false, reason: `personal-root-${personalResponse.status}` };
    }
    if (typeof personal.root_pub !== 'string' || !/^[0-9a-f]{64}$/.test(personal.root_pub)) {
      return { ready: false, created: false, reason: 'personal-root-public-key' };
    }

    const signingKey = await importEd25519RootSigningKey(personalRootSeed);
    const candidate = await createRootAnchorEnvelope({
      seed: personalRootSeed,
      signingKey,
      rootPub: personal.root_pub,
    }, {
      anchorId: PERSONAL_ROOT_ANCHOR_ID,
      displayName: 'Personal root vault access',
      createdAt: new Date(now).toISOString(),
    });
    const enrolled = await fetchImpl('/api/identity/vault-anchors', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      credentials: 'same-origin',
      body: JSON.stringify({ anchor: candidate }),
    });
    if (enrolled.ok) {
      anchor = (await body(enrolled)).anchor;
    } else {
      // Another login tab may have won the insert race. Re-read and reuse its
      // signed record; never overwrite a stable anchor with our candidate.
      ({ response, inventory } = await rootAnchorInventory(fetchImpl));
      if (!response.ok) {
        return { ready: false, created: false, reason: `anchor-race-${response.status}` };
      }
      anchor = (inventory.anchors || []).find(
        (item) => item?.anchor_id === PERSONAL_ROOT_ANCHOR_ID,
      ) || null;
      if (!anchor) {
        return { ready: false, created: false, reason: `anchor-enroll-${enrolled.status}` };
      }
    }
  }

  const openedRoot = { signingKey: await importEd25519RootSigningKey(personalRootSeed) };
  const classes = `/api/identity/vault-anchors/${encodeURIComponent(anchor.anchor_id)}/classes`;
  const postJson = (url, payload) => fetchImpl(url, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    body: JSON.stringify(payload),
  });
  if (existing) {
    // Legacy unsigned class: append a root-signed generation (auto-hz14e).
    const appended = await postJson(
      `${classes}/${encodeURIComponent(existing.class_id)}/generations`,
      { generation: await mintRootGeneration(openedRoot, existing, anchor) },
    );
    if (!appended.ok) {
      return { ready: false, created: false, reason: `root-generation-${appended.status}` };
    }
    return { ready: true, created: true, reason: null };
  }
  const minted = await postJson(classes, { policy_class: await mintRootReachableClass(
    openedRoot, anchor, { displayName: PERSONAL_ROOT_CLASS_NAME, createdAt: new Date(now).toISOString() },
  ) });
  if (!minted.ok) {
    ({ response, inventory } = await rootAnchorInventory(fetchImpl));
    if (!response.ok || !rootReachableClass(inventory, anchor.anchor_id)) {
      return { ready: false, created: false, reason: `root-class-${minted.status}` };
    }
  }
  return { ready: true, created: true, reason: null };
}

/**
 * Bring the vault up for this unlock. Call it AFTER the session exists.
 *
 * Returns `{ ready, reason }`. It never throws for an expected cold-start
 * condition: a vault that failed to wake must leave the dashboard usable and
 * say so, not break the sign-in that just succeeded. "Say so" is enforced
 * centrally here: every outcome passes through reportStepOutcome (the one
 * surfacing mechanism, shared with the root-step runner), so no caller can
 * silently drop a failure again.
 */
export async function wakeVault(options) {
  const result = await _wakeVaultInner(options);
  reportStepOutcome('vault-wake', result, { fetchImpl: options.fetchImpl || fetch });
  return result;
}

async function _wakeVaultInner({
  personalRootSeed, generationKeys = {}, fetchImpl = fetch, now = Date.now(),
}) {
  const personalVault = await ensurePersonalRootVault({
    personalRootSeed, fetchImpl, now,
  });
  if (!personalVault.ready) return personalVault;

  // A purpose-separated X25519 recipient lets audited personal Settings be
  // written while cold and read unattended while this process remains warm.
  // The browser is the only place holding the personal root: derive here,
  // publish only the public half, and hand the private half to the same
  // authenticated memory-key route as the other unlock material.
  const auditedDelegate = await deriveEncapsulationKeypair(
    personalRootSeed, DELEGATE_AUDITED_DERIVE_PURPOSE,
  );

  const up = await fetchImpl('/api/identity/unlock/vault-keys', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    credentials: 'same-origin',
    body: JSON.stringify({
      generation_keys: generationKeys,
      delegate_audited_private_key: auditedDelegate.privateKeyHex,
      delegate_audited_public_key: auditedDelegate.publicKeyHex,
    }),
  });
  if (!up.ok) return { ready: false, reason: `vault-keys-${up.status}` };

  return { ready: true, reason: null };
}
