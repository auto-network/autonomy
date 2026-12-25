/** Three-phase sign-in: fetch first, compute locally, submit after root cleanup. */
import { hexToBytes } from './primitives.js';
import { openWithEncapsulationPrivateKey } from './sealing.js';
import { deriveAuditedRecipient, prepareVault, submitVault } from './vault-unlock.js';
import { prepareStorageDelegate } from './org-storage-delegate.js';
import { completeFleetEnrollment, fleetRuntimePost } from './fleet-enrollment.js';
import { reportStepOutcome } from './step-report.js';
import { PERSONAL_PERSONA_ROUTE, personalPersonaBinding } from './persona-write.js';

const PURPOSE = 'autonomy/identity/sign-in-preparation/v1';
//: The reason an organization step is reported when the vault handoff it
//: depends on failed (auto-2cs2b); step-report.js phrases it.
const VAULT_WAKE_FAILED = 'vault-wake-failed';
//: The steps that reach auto.network's registry. First-run onboarding
//: prepares none of them (auto-4xz33): registering is the person's choice,
//: made where it is explained (registry-offer.js), never a step of creating
//: an identity.
export const REGISTRY_STEPS = new Set(['binding', 'serve-cert', 'checkpoint']);
//: An organization the installer created but has not founded yet: nothing
//: to maintain, which a local sign-on reports as not attempted.
const ORG_NOT_FOUNDED = 'org-not-founded';
//: An organization that is not on the registry: for a person who did not opt
//: in to registering, the expected state, never a failure (auto-m2op1).
const UNREGISTERED_ORG_ERRORS = new Set([ORG_NOT_FOUNDED, 'org-not-registered']);

// `org` scopes the organization maintenance to one slug (the join page
// finishing the organization it just installed); personal inputs are unchanged.
export async function fetchPreparation(fetchImpl = fetch, { org = null } = {}) {
  const route = '/api/identity/unlock/preparation'
    + (org ? '?org=' + encodeURIComponent(org) : '');
  const response = await fetchImpl(route, { cache: 'no-store' });
  const body = await response.json();
  if (response.status === 409 && body.error === 'recipient_missing') {
    throw new Error('Sign-in is blocked because this dashboard is missing part of your identity’s encryption setup.');
  }
  if (!response.ok) throw new Error(body.error || 'sign-in preparation unavailable');
  return body;
}

export async function openPreparation(rootSeed, encrypted) {
  const audited = await deriveAuditedRecipient(rootSeed);
  const raw = await openWithEncapsulationPrivateKey(hexToBytes(encrypted.sealed),
    audited.privateKeyHex, PURPOSE);
  let inputs;
  try { inputs = JSON.parse(new TextDecoder().decode(raw)); }
  finally { raw.fill(0); }
  return { audited, inputs };
}

// `registry: false` prepares a local sign-on: no registry step is prepared
// (no personal registration, no serving credential, no binding renewal or
// checkpoint), and an organization the installer has not founded yet is not
// attempted rather than failed. First-run onboarding uses it (auto-4xz33).
//
// Without the option, the person's recorded registration choice decides
// (auto-m2op1, inputs.registration from signon_preparation): a person who did
// not opt in gets no personal registration, serving credential or personal
// relay work, and an organization not on the registry is not a failure. An
// organization they belong to keeps its own registry maintenance: its
// registration is the organization's, not this choice.
export function registryMode(inputs, registry) {
  if (registry !== undefined) {
    return { personal: Boolean(registry), organizations: Boolean(registry) };
  }
  const recorded = inputs.registration;
  const personal = !recorded || recorded.registry !== false;
  return { personal, organizations: true, unregisteredOrgsQuiet: !personal };
}

export async function prepareSignon(rootSeed, encrypted, signon, { registry } = {}) {
  const { audited, inputs } = await openPreparation(rootSeed, encrypted);
  const mode = registryMode(inputs, registry);
  // These failures describe unavailable maintenance inputs, not failed
  // authentication. Keep them local until phase 3 can report them safely.
  const failures = [];
  const organizations = inputs.organizations.filter(org => {
    if (!org.error) return true;
    if (!mode.organizations && org.error === ORG_NOT_FOUNDED) return false;
    if (mode.unregisteredOrgsQuiet && UNREGISTERED_ORG_ERRORS.has(org.error)) return false;
    failures.push({ step: 'organization-preparation', org: org.slug, error: org.error });
    return false;
  });
  let vault = null;
  const securedLayer = [];
  if (inputs.vault.error) {
    failures.push({ step: 'vault-wake', error: inputs.vault.error });
  } else {
    // A vault or storage-key preparation that throws is its step's failure,
    // never a thrown preparation: every caller prepares before it posts the
    // credential, so a throw here signed nobody in (auto-epaph).
    try {
      vault = await prepareVault(rootSeed, inputs.vault, audited, organizations);
    } catch (error) {
      vault = null;
      failures.push({ step: 'vault-wake', error: (error && error.message) || String(error) });
      // No vault handoff, so no organization's storage or decryption key is
      // activated: each is reported naming the dependency (as auto-2cs2b).
      for (const org of organizations) {
        failures.push({ step: 'organization-delegate', org: org.slug, error: VAULT_WAKE_FAILED });
        failures.push({ step: 'organization-recovery', org: org.slug, error: VAULT_WAKE_FAILED });
      }
    }
  }
  if (vault) {
    failures.push(...vault.failures);
    vault.keys.organization_delegates = [];
    for (const org of organizations) {
      try {
        vault.keys.organization_delegates.push(await prepareStorageDelegate(rootSeed, org.storage_delegate));
      } catch (error) {
        failures.push({ step: 'organization-delegate', org: org.slug,
          error: (error && error.message) || String(error) });
      }
    }
    // The next unlock of any audience member extends newcomers into the
    // secured layer and cycles it after a removal (auto-189ri, §5.5, §5.6).
    // Phase 2 has no transport: only what needs the root is derived here
    // (each org's persona key, anchor and KEM seed); the ceremony itself runs
    // in phase 3, signed in, as a post (auto-0qnj0: run here, before the
    // sign-in set its cookie, every request answered 401).
    const layer = await import('./secured-layer.js');
    const anchors = inputs.vault.inventory?.org_persona_anchors || [];
    for (const org of organizations) {
      if (!org.genesis_id) continue;
      try {
        securedLayer.push({ org: org.slug, keys: await layer.orgPersonaKeys(rootSeed, org.genesis_id, anchors) });
      } catch (error) {
        failures.push({ step: 'secured-layer', org: org.slug,
          error: (error && error.message) || String(error) });
      }
    }
  }
  let fleetError = inputs.completion?.error || inputs.runtime.error;
  if (fleetError) failures.push({ step: 'fleet', error: fleetError });
  // A fleet input that cannot complete is the sign-in's fleet step failure,
  // never a thrown preparation: every caller prepares before it posts the
  // credential, so a throw here signed nobody in (auto-1fwa2).
  const fleetFailed = (error) => {
    fleetError = (error && error.message) || String(error);
    failures.push({ step: 'fleet', error: fleetError });
  };
  const personalServeError = mode.personal ? inputs.personal_serve?.error : null;
  if (personalServeError) failures.push({ step: 'serve-cert', error: personalServeError });
  const posts = [];
  let runtime = inputs.runtime;
  if (!fleetError && inputs.completion) {
    const c = inputs.completion;
    // Verify completion before preparing the same personal setup as sign-in.
    // Submission completes enrollment before registration and activation.
    try {
      posts.push({ step: 'fleet', url: '/api/fleet/enrollment/local-completion', body: await completeFleetEnrollment({
        personalRootSeed: new Uint8Array(rootSeed), requestId: c.request_id,
        request: c.request, channelBinding: c.channel_binding, approval: c.approval,
        rosterEntry: c.roster_entry,
      }) });
    } catch (error) {
      fleetFailed(error);
    }
  }
  if (!fleetError && inputs.completion) {
    const c = inputs.completion;
    runtime = {
      enabled: true, personal_root_pub: c.request.personal_root_pub,
      machine_id: c.request.machine_id, machine_pub: c.roster_entry.machine_pub,
      personal_org_uuid: c.personal_org_uuid, org_uuid: null, serves: true,
      serving_orgs: [], sync_orgs: [],
    };
  }
  const maintenance = (await signon._internals.prepareRootMaintenance(rootSeed,
    organizations, fleetError || personalServeError || !mode.personal ? null : runtime, inputs.personal_serve))
    .filter(post => !REGISTRY_STEPS.has(post.step)
      || (post.org ? mode.organizations : mode.personal));
  posts.push(...maintenance);
  if (securedLayer.length) {
    const { reconcileAudiencesWithKeys } = await import('./secured-layer.js');
    for (const { org, keys } of securedLayer) {
      posts.push({ step: 'secured-layer', org, keys,
        run: fetchImpl => reconcileAudiencesWithKeys({ keys, org, fetchImpl }) });
    }
  }
  // The root names persona_personal at every unlock, so the personal store
  // can verify a persona-signed row (auto-r2lpw.16/.15); the route stores a
  // binding only when it differs from the one held.
  posts.push({ step: 'personal-persona', url: PERSONAL_PERSONA_ROUTE,
    body: await personalPersonaBinding(rootSeed) });
  if (!fleetError && runtime.enabled) {
    // Whether THIS submission actually carries the personal registration: a
    // prepared binding post for the personal scope, not an inference from
    // runtime fields (preparing the registration can fail and still leave
    // the fields looking as if it were about to register).
    // The personal registration post carries no organization slug; an
    // organization's binding renewal names one (network-signon.mjs).
    const bindingRegistered = maintenance.some(post => post && post.step === 'binding'
      && !post.error && post.url && !post.org);
    try {
      posts.push(await fleetRuntimePost(rootSeed,
        runtimeActivation(runtime, { completion: inputs.completion, bindingRegistered })));
    } catch (error) {
      fleetFailed(error);
    }
  }
  return { vault, posts, failures,
    // The organizations whose sign-in inputs were read: their
    // organization-preparation step succeeded (auto-vy0wl).
    preparedOrganizations: organizations.map(org => org.slug),
    ready: vault ? organizations.filter(org => !org.serve_cert.required
      && !failures.some(f => f.org === org.slug)).map(org => org.slug) : [],
    fleetEnabled: !fleetError && Boolean(inputs.completion || inputs.runtime.enabled) };
}

// The runtime to activate. The mint delivers the machine key and the
// reachability cert only under a registered personal org uuid; without them
// the serving connector exits UNARMED at every launch (compose simulation and
// Windows run 5, 2026-09-27). A first completion registers the uuid in the
// preceding handoff, and a fresh identity's first sign-on registers it in THIS
// submission (prepareRootMaintenance posts the binding before the runtime),
// so both activate under it. An ordinary sign-in retains its binding and
// activates as it is; a submission that prepared no personal binding post
// (the serve step failed, or preparing the registration threw) claims no
// registration it does not make.
export function runtimeActivation(runtime, { completion = null, bindingRegistered = false } = {}) {
  return (completion || bindingRegistered) && runtime.personal_org_uuid
    ? { ...runtime, org_uuid: runtime.personal_org_uuid } : runtime;
}

/** One request with an end of its own: a request on a line that a restart
 *  cut can otherwise hang for longer than anybody waits. */
export async function fetchWithin(fetchImpl, url, options = {}, ms = 5000) {
  const controller = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = setTimeout(() => { if (controller) controller.abort(); }, ms);
  try {
    return await Promise.race([
      fetchImpl(url, { ...options, ...(controller ? { signal: controller.signal } : {}) }),
      new Promise((_, reject) => setTimeout(() => reject(new Error('timed out')), ms + 50)),
    ]);
  } finally {
    clearTimeout(timer);
  }
}

async function restoreState(fetchImpl) {
  const response = await fetchWithin(fetchImpl, '/api/fleet/restore', { cache: 'no-store', credentials: 'same-origin' });
  if (!response || !response.ok) throw new Error('restore state unavailable');
  return response.json();
}

/**
 * Restart the serving connectors and wait until the server says that round
 * is over for EVERY organization. The page's own line may run through one of
 * those connectors: the restart's answer can be lost, and the line can come
 * back while others are still to restart, so the page asks the server's
 * count, not its own line. The sign-on is sent only after 'done' (fresh
 * connectors are armed by it). Returns {outcome, failed}: 'done' when the
 * round ran through and restarted any (the ones that didn't are in failed,
 * and the others are armed all the same); 'failed' when none restarted or
 * the round broke; 'lost' = the server never heard of it;
 * 'timeout' = it didn't finish in time or couldn't be asked.
 */
export async function restoreAndWait(fetchImpl = fetch, { timeoutMs = 120000, everyMs = 1000, lostAfterMs = 10000, sleep } = {}) {
  const pause = sleep || (ms => new Promise(resolve => setTimeout(resolve, ms)));
  const before = await restoreState(fetchImpl);
  // The round to wait for ends with the next count, whether this press
  // starts it or one already running (a second press starts none).
  const target = before.generation + 1;
  try {
    await fetchWithin(fetchImpl, '/api/fleet/restore', { method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: '{}' });
  } catch (e) { /* its answer may be lost with the line; the count says */ }
  const started = Date.now();
  let heard = false;
  for (;;) {
    let state = null;
    try { state = await restoreState(fetchImpl); } catch (e) { /* the line is still away */ }
    if (state) {
      if (state.running || state.generation >= target) heard = true;
      if (!state.running && state.generation >= target) {
        const last = state.last || {};
        return { outcome: last.ok === false ? 'failed' : 'done', failed: Array.isArray(last.failed) ? last.failed : [] };
      }
      if (!heard && Date.now() - started >= lostAfterMs) return { outcome: 'lost', failed: [] };
    }
    if (Date.now() - started >= timeoutMs) return { outcome: 'timeout', failed: [] };
    await pause(everyMs);
  }
}

/** The organizations a done round couldn't restart, by name; the server's
 *  reason (an internal code) goes to the console, not into the sentence. */
export function restoreLeftOut(failed, nameOf = slug => slug) {
  return (failed || []).map(f => {
    if (f.error && typeof console !== 'undefined' && console.warn) console.warn('[restore]', f.scope, f.error);
    return `${f.scope === 'personal' ? 'Personal' : nameOf(f.scope)} couldn\u2019t be restarted.`;
  }).join(' ');
}

/** The words for a restore that didn't end in 'done'. */
export function restoreProblem(outcome) {
  if (outcome === 'lost') return 'The restart didn\u2019t reach the dashboard. Try again.';
  if (outcome === 'failed') return 'The restart didn\u2019t work. Try again; if it fails again, restart the dashboard.';
  return 'The dashboard didn\u2019t answer after restarting. Reload the page, then try again.';
}

export async function submitSignon(prepared, fetchImpl = fetch) {
  const report = { repaired: [], ready: prepared.ready || [], bindings: [], failed: [...(prepared.failures || [])] };
  const fleetFailure = report.failed.find(item => item.step === 'fleet');
  if (fleetFailure) report.fleet_arming = { attempted: false, outcome: fleetFailure.error };
  else if (!prepared.fleetEnabled) report.fleet_arming = { attempted: false, outcome: 'fleet-not-enabled' };
  try {
    for (const failure of report.failed) {
      reportStepOutcome(failure.step, { status: 'failed', reason: failure.error },
        { fetchImpl, org: failure.org });
    }
    // A step that only ever reported failures left its entry in place after
    // the cause was gone (auto-vy0wl): an organization whose inputs were read
    // is a success, and clears it.
    for (const org of prepared.preparedOrganizations || []) {
      reportStepOutcome('organization-preparation', { status: 'ran' }, { fetchImpl, org });
    }
    try {
      if (prepared.vault) {
        const vault = await submitVault(prepared.vault, fetchImpl);
        reportStepOutcome('vault-wake', { ready: true }, { fetchImpl });
        report.organization_recovery = vault.organization_recovery || {};
        for (const [org, outcome] of Object.entries(report.organization_recovery)) {
          reportStepOutcome('organization-recovery', { ok: outcome.ok, reason: outcome.error }, { fetchImpl, org });
          if (!outcome.ok) {
            report.failed.push({ org, step: 'organization-recovery', error: outcome.error });
            report.ready = report.ready.filter(ready => ready !== org);
          }
        }
        for (const [org, outcome] of Object.entries(vault.organization_delegates || {})) {
          reportStepOutcome('organization-delegate', { ok: outcome.ok, reason: outcome.error }, { fetchImpl, org });
          if (!outcome.ok) {
            report.failed.push({ org, step: 'organization-delegate', error: outcome.error });
            report.ready = report.ready.filter(ready => ready !== org);
          }
        }
      }
    } catch (error) {
      reportStepOutcome('vault-wake', { ready: false, reason: error.message }, { fetchImpl });
      report.failed.push({ org: 'personal', step: 'vault-wake', error: error.message });
      report.ready = [];
      // Each organization's storage-key and decryption-key outcome arrives
      // only in a successful vault handoff. Without one, every organization
      // the handoff carried has its dependent step reported, naming the
      // dependency (auto-2cs2b); one already reported in phase 2 keeps that.
      const keys = prepared.vault.keys || {};
      const dependents = [
        ...(keys.organization_delegates || []).map(item => ['organization-delegate', item && item.organization]),
        ...(keys.organization_kem_keys || []).map(item => ['organization-recovery', item && item.organization]),
      ];
      for (const [step, org] of dependents) {
        if (!org || report.failed.some(f => f.step === step && f.org === org)) continue;
        reportStepOutcome(step, { status: 'failed', reason: VAULT_WAKE_FAILED }, { fetchImpl, org });
        report.failed.push({ org, step, error: VAULT_WAKE_FAILED });
      }
    }
    // A first join posts its enrollment completion, then the runtime it
    // completes; both are step `fleet`, in one report slot. When the
    // completion is refused, the runtime post can only fail for want of it
    // ("no active Fleet roster identity") and would replace the real cause
    // (auto-zhx1o): it is not sent.
    let fleetCompletionRefused = false;
    for (const post of prepared.posts) {
      if (fleetCompletionRefused && post.url === '/api/fleet/runtime') continue;
      try {
        if (post.error) throw new Error(post.error);
        if (post.run) {
          // A ceremony of its own requests, made signed in (secured-layer,
          // auto-0qnj0); it throws on refusal.
          await post.run(fetchImpl);
          reportStepOutcome(post.step, { status: 'ran' }, { fetchImpl, org: post.org });
          continue;
        }
        const headers = { 'Content-Type': 'application/json' };
        if (post.org) headers['X-Graph-Org'] = post.org;
        const response = await fetchImpl(post.url, {
          method: 'POST', headers, body: JSON.stringify(post.body),
        });
        const body = await response.json();
        if (!response.ok || body.ok === false) {
          // A typed refusal is the step's reason: it names the cause the
          // step report groups by (auto-2msul). The text stays the message.
          const refused = new Error(body.error || 'sign-in handoff failed');
          refused.refusal = typeof body.refusal === 'string' ? body.refusal : null;
          refused.expiredAt = typeof body.expired_at === 'string' ? body.expired_at : null;
          refused.reached = typeof body.reached === 'boolean' ? body.reached : null;
          throw refused;
        }
        reportStepOutcome(post.step, { status: 'ran' }, { fetchImpl, org: post.org });
        if (post.step === 'serve-cert') report.repaired.push(post.org || 'personal');
        if (post.step === 'binding') report.bindings.push({ org: post.org || 'personal', action: 'renewed' });
        if (post.step === 'fleet') report.fleet_arming = { attempted: true, outcome: 'armed' };
      } catch (error) {
        const reason = error.refusal || error.message;
        reportStepOutcome(post.step, { status: 'failed', reason,
          ...(error.expiredAt ? { expired_at: error.expiredAt } : {}) }, { fetchImpl, org: post.org });
        report.failed.push({ org: post.org || 'personal', step: post.step, error: error.message,
          ...(error.refusal ? { reason: error.refusal } : {}),
          ...(typeof error.reached === 'boolean' ? { reached: error.reached } : {}) });
        if (post.step === 'fleet') {
          report.fleet_arming = { attempted: true, outcome: 'mint-failed', error: error.message };
          if (post.url === '/api/fleet/enrollment/local-completion') fleetCompletionRefused = true;
        }
        // Authentication already succeeded. Report maintenance failures and
        // keep processing independent work without blocking dashboard entry.
      }
    }
    return report;
  } finally {
    if (prepared.vault) prepared.vault.keys = null;
    if (prepared.posts.some(post => post.keys)) {
      const { forgetOrgPersonaKeys } = await import('./secured-layer.js');
      for (const post of prepared.posts) forgetOrgPersonaKeys(post.keys);
    }
    prepared.posts = [];
    if (typeof window !== 'undefined') window.__autonomyServeRepair = report;
    try {
      await fetchImpl('/api/network/unlock-report', { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(report) });
    } catch (_) { /* diagnostics must not change the sign-in outcome */ }
  }
}
