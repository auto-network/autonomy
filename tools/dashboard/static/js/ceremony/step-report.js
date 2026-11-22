/*
 * Operator-visible outcomes for root-warm unlock steps.
 *
 * ONE surfacing mechanism for every step an unlock runs under the open root
 * — the vault wake, and the per-org steps of the root-step runner in
 * network-signon.mjs (rekey, serve-cert, binding, checkpoint). A step that
 * fails silently is the 2026-09-06 class of incident twice over: a vault
 * that never came up behind a completed sign-in (auto-uhdxm), and a
 * membership seed-mint that never ran because it sat on a code path the
 * unlock never took (auto-ujrh7). In both, the operator's evidence was a
 * screen that looked fine.
 *
 * A failure lands in three places, because they answer different questions:
 *
 *   console.error            — the developer looking right now,
 *   POST /api/identity/ceremony-error — the durable capped log
 *                              (autonomy.identity.client-error) for anyone
 *                              reading afterward,
 *   sessionStorage           — the SHELL (identity-indicator.js) renders it
 *                              in the identity panel, which survives the
 *                              unlock page's post-sign-in navigation. This
 *                              is the one an operator actually sees without
 *                              opening DevTools.
 *
 * Storage holds a JSON object of {step, org, reason, message}, keyed by
 * step (and org, when the step is per-org), so several failures coexist and
 * each clears on its own next success. Reporting is best-effort throughout: diagnostics must never be
 * the reason a ceremony fails.
 */

//: sessionStorage key holding {entry: {step, org, reason, message}}: one
//: entry per failed step (and org), each cleared by that step's next
//: success. groupStepFailures reads it to report one notice per CAUSE
//: (auto-2msul). A value stored before auto-2msul is the message string
//: alone; it stays readable. The shell reads this key literally (it loads as
//: a classic script and cannot import) — keep the two in step if it changes.
export const STEP_FAILURES_STORAGE_KEY = 'autonomy.unlock.step-failures';

//: One notice per cause (auto-2msul; operator, 2026-11-20: one common error
//: across organizations must be reported once, properly). Keyed by the typed
//: reason a step reports. Copy approved by the coordinator; the shape is the
//: profile mock's (auto-334wu rev 27): the line renders
//: "title: org, org — effects" (effectsOne for a single organization).
export const CAUSES = {
  'membership-seed-missing': {
    severity: 'error',
    title: 'No published membership (seed checkpoint)',
    effects: 'serving certificates can’t renew; links stop when they expire.',
    effectsOne: 'serving certificate can’t renew; links stop when it expires.',
    remedy: 'Publish the seed as founder, or Forget the organization.',
    tag: 'serve-cert/membership-seed-missing',
    remedies: ['publish-seed', 'forget'],
  },
  // auto-ddlex: the registry answers 410 for an expired binding, which only
  // the founder's root renews. Each organization carries its own expiry
  // (orgs[].expired_at); the line renders
  // "Registration expired on <date>: <orgs> — effects".
  'registry-binding-expired': {
    severity: 'error',
    title: 'Registration expired',
    effects: 'only the founder can renew it; links stop when the certificate expires.',
    remedy: 'Ask the founder to renew, or leave the organization.',
    tag: 'serve-cert/registry-binding-expired',
    remedies: ['leave'],
  },
  'registry-checkpoint-behind': {
    severity: 'error',
    title: 'Organization link down',
    effects: 'the relay refused this node’s membership proof (registry checkpoint behind).',
    remedy: 'Sign on to publish the checkpoint.',
    tag: 'tunnel/registry-checkpoint-behind',
    remedies: ['sign-on'],
  },
};

//: What each step was trying to do, in the operator's terms.
const STEP_LABELS = {
  'vault-wake': 'the vault did not come up',
  'checkpoint': 'the membership checkpoint was not recorded',
  'serve-cert': 'the serving certificate was not renewed',
  'binding': 'the registry binding was not renewed',
  'rekey': 'the organization key was not rotated',
  'organization-preparation': 'the organization could not be prepared for unlock',
  'organization-delegate': 'the organization’s storage key could not be activated',
  'organization-recovery': 'the organization’s decryption key could not be activated',
  'fleet': 'fleet sign-in work did not complete',
};

//: What it costs the operator until the step succeeds.
const STEP_CONSEQUENCES = {
  'vault-wake': 'Stored secrets stay locked until an unlock completes this step.',
  'checkpoint': 'This organization stays invisible to the registry until this succeeds.',
  'serve-cert': 'Serving keeps running on the existing certificate until it expires.',
  'binding': 'The registry binding keeps counting down to expiry.',
  'rekey': 'The organization key stays on its current generation.',
  'organization-preparation': 'This organization’s storage key and sign-in maintenance were not prepared.',
  'organization-delegate': 'This organization’s vaulted secrets may remain unavailable; other organizations and the personal vault are unaffected.',
  'organization-recovery': 'This organization’s received secrets may remain locked; personal and other organization keys are unaffected.',
  'fleet': 'Fleet access was not renewed by this sign-in.',
};

//: Reason-slug prefix -> phrase. Longest-meaningful first: 'personal-root-public-key'
//: must win over 'personal-root'.
const REASON_PHRASES = [
  ['organization-preparation', 'the organization’s sign-in inputs could not be read'],
  // An organization sign-in cannot prepare, named by what is missing
  // (signon_preparation.organization_plans, auto-7nsl8).
  ['org-not-founded', 'this dashboard holds no founded ledger for the organization'],
  ['org-not-registered', 'this dashboard holds no network registration for the organization'],
  ['org-persona-missing', 'this dashboard has no recorded identity for you in the organization'],
  // An organization step that depends on the vault handoff, which failed
  // (signon-phases.js submitSignon, auto-2cs2b).
  ['vault-wake-failed', 'your stored secrets did not come up at this sign-in, so this step could not complete or be confirmed'],
  ['runtime-status', 'the fleet runtime context could not be read'],
  ['fleet-completion', 'the fleet enrollment context could not be read'],
  ['serving-status', 'the serving credential status could not be read'],
  ['anchor-inventory', 'the vault anchor inventory could not be read'],
  ['personal-root-public-key', 'the personal identity record has no root public key'],
  ['personal-root', 'the personal identity record could not be read'],
  ['anchor-race', 'the vault anchor inventory changed mid-ceremony'],
  ['anchor-enroll', 'the root anchor could not be enrolled'],
  ['root-class', 'the root policy class could not be created'],
  ['heads', 'the ledger heads could not be read'],
  ['vault-keys', 'the dashboard refused the vault key material'],
];

//: A slug (`heads-409`, `organization-preparation-unavailable`), as opposed
//: to the free text a server refusal or an exception carries.
const SLUG = /^[a-z0-9][a-z0-9.-]*$/;

function reasonPhrase(slug) {
  const match = REASON_PHRASES.find(([prefix]) => slug.startsWith(prefix));
  if (match) return match[1];
  // Most reasons are the refusal's own words, not a slug (auto-bl6el): say
  // them rather than "an unexpected step failed", which every such failure
  // read before.
  if (!SLUG.test(slug)) return slug.trim().replace(/[.\s]+$/, '');
  return 'an unexpected step failed';
}

/** The entry key a step's message is stored under. Per-org steps get one each. */
export function stepEntryKey(step, org) {
  return org ? `${step}@${org}` : String(step);
}

/**
 * One operator-legible sentence for a failed step.
 *
 * Ends with a bracketed `[step/reason]` so the machine-readable slug is
 * always recoverable from a screenshot — the operator reports the sentence,
 * and whoever debugs it gets the exact gate for free.
 */
export function describeStepFailure(step, reason, org) {
  const slug = String(reason || 'unknown');
  const label = STEP_LABELS[step] || `the ${step} step did not complete`;
  const scope = org ? ` (${org})` : '';
  const status = /-(\d{3})$/.exec(slug);
  const consequence = STEP_CONSEQUENCES[step]
    || 'Sign in again once the cause is fixed.';
  return label.charAt(0).toUpperCase() + label.slice(1) + scope + ': '
    + reasonPhrase(slug) + (status ? ` (HTTP ${status[1]})` : '') + '. '
    + consequence + ' [' + step + '/' + slug + ']';
}

function loadFailures(storage) {
  try {
    const raw = storage.getItem(STEP_FAILURES_STORAGE_KEY);
    const parsed = raw ? JSON.parse(raw) : null;
    return (parsed && typeof parsed === 'object') ? parsed : {};
  } catch (e) {
    return {};
  }
}

//: The `[step/reason]` tag every message ends with (describeStepFailure).
const MESSAGE_TAG = /\[([^/\]]+)\/([^\]]+)\]\s*$/;

/**
 * One stored value as {step, org, reason, message}. A legacy value is the
 * message string alone: its step and reason come from the message's
 * `[step/reason]` tag and its org from the entry key (`step@org`).
 */
function storedFailure(entry, value) {
  if (value && typeof value === 'object') {
    return { step: value.step, org: value.org || null, reason: value.reason,
      message: value.message, ...(value.expired_at ? { expired_at: value.expired_at } : {}) };
  }
  if (typeof value !== 'string' || !value) return null;
  const at = entry.indexOf('@');
  const tag = MESSAGE_TAG.exec(value);
  return {
    step: tag ? tag[1] : (at < 0 ? entry : entry.slice(0, at)),
    org: at < 0 ? null : entry.slice(at + 1),
    reason: tag ? tag[2] : null,
    message: value,
  };
}

/**
 * The stored step failures as notices, one per CAUSE (auto-2msul): every
 * entry whose reason is a known cause (CAUSES) joins that cause's one
 * notice, which lists each organization once. An entry with an unknown
 * reason stays its own notice, as today:
 * `{cause: null, step, org, reason, message}`.
 *
 * @param {object} failures the STEP_FAILURES_STORAGE_KEY map, structured or
 *   legacy string values.
 * @returns {Array} notices, known causes first, in a stable order.
 */
export function groupStepFailures(failures) {
  const known = new Map();
  const unknown = [];
  for (const entry of Object.keys(failures || {}).sort()) {
    const item = storedFailure(entry, failures[entry]);
    if (!item) continue;
    const cause = CAUSES[item.reason];
    if (!cause) {
      unknown.push({ cause: null, ...item });
      continue;
    }
    let notice = known.get(item.reason);
    if (!notice) {
      const { remedies, ...copy } = cause;
      notice = { cause: item.reason, ...copy, orgs: [] };
      known.set(item.reason, notice);
    }
    const slug = item.org || 'personal';
    if (!notice.orgs.some(org => org.slug === slug)) {
      notice.orgs.push({ slug, name: slug, remedies: [...cause.remedies],
        ...(item.expired_at ? { expired_at: item.expired_at } : {}) });
    }
  }
  return [...known.values(), ...unknown];
}

function saveFailures(storage, failures) {
  if (Object.keys(failures).length) {
    storage.setItem(STEP_FAILURES_STORAGE_KEY, JSON.stringify(failures));
  } else {
    storage.removeItem(STEP_FAILURES_STORAGE_KEY);
  }
}

/**
 * Classify a step result. Accepts the shapes the callers already produce:
 * `{ready}` (wakeVault), `{ok}`, and `{status: 'ran'|'skipped'|'failed'}`
 * (the root-step runner), so no caller has to reshape its result to be
 * reportable.
 *
 * A SKIPPED step is neither: it did not run, so it neither proves the
 * problem gone nor adds a new one, and its previous message stands.
 */
export function classifyStepResult(result) {
  if (!result || typeof result !== 'object') return 'failed';
  if (result.status === 'skipped') return 'skipped';
  if (result.status === 'failed') return 'failed';
  if (result.ok === false || result.ready === false) return 'failed';
  if (result.ok === true || result.ready === true || result.status === 'ran') {
    return 'succeeded';
  }
  return 'skipped';
}

/**
 * Make one step's outcome visible. Call it for EVERY outcome, not only
 * failures: a success is what clears the previous failure's message.
 *
 * @param {string} step   'vault-wake' | 'checkpoint' | 'serve-cert' | …
 * @param {object} result `{ready}` / `{ok, reason}` / `{status, reason}`
 * @param {object} [options] `{fetchImpl, org}` — org names the per-org step.
 * @returns {string} the classification ('succeeded' | 'skipped' | 'failed').
 */
export function reportStepOutcome(step, result, options = {}) {
  const { fetchImpl = fetch, org = null } = options;
  const verdict = classifyStepResult(result);
  const storage = (typeof sessionStorage !== 'undefined') ? sessionStorage : null;
  const entry = stepEntryKey(step, org);
  try {
    if (verdict === 'skipped') return verdict;
    if (verdict === 'succeeded') {
      if (storage) {
        const failures = loadFailures(storage);
        if (entry in failures) {
          delete failures[entry];
          saveFailures(storage, failures);
        }
      }
      return verdict;
    }
    const reason = (result && result.reason) || 'unknown';
    const message = describeStepFailure(step, reason, org);
    if (typeof console !== 'undefined' && console.error) {
      console.error('unlock step failed:', message);
    }
    if (storage) {
      const failures = loadFailures(storage);
      failures[entry] = { step, org: org || null, reason: String(reason), message,
        ...(result && result.expired_at ? { expired_at: String(result.expired_at) } : {}) };
      saveFailures(storage, failures);
    }
    Promise.resolve(fetchImpl('/api/identity/ceremony-error', {
      method: 'POST',
      credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        ceremony: step,
        action: String(reason),
        name: 'UnlockStepFailure',
        message,
        stack: '',
        context: org ? { org } : {},
      }),
    })).catch(() => {});
  } catch (e) { /* diagnostics must never break the ceremony */ }
  return verdict;
}
