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
 * Storage holds a JSON object of {step, org, reason, messages}, keyed by
 * step (and org, when the step is per-org), so several failures coexist and
 * each clears on its own next success. Reporting is best-effort throughout: diagnostics must never be
 * the reason a ceremony fails.
 */

//: sessionStorage key holding {entry: {step, org, reason, messages}}: one
//: entry per failed step (and org), each cleared by that step's next
//: success; messages are catalog {code, params} (failureMessages).
//: groupStepFailures reads it to report one notice per CAUSE (auto-2msul).
//: An older value (a {message} sentence, or the sentence string alone) stays
//: readable: its step and reason are recovered and its messages rebuilt.
//: The shell reads this key literally (it loads as a classic script and
//: cannot import) — keep the two in step if it changes.
export const STEP_FAILURES_STORAGE_KEY = 'autonomy.unlock.step-failures';

//: Every sentence this module's failures put on screen is an entry of the
//: operator-message catalog (static/operator-messages.json), named here by a
//: literal code: a failure is stored as {code, params} messages and the shell
//: renders the catalog's text. No reason text, a server's refusal words or an
//: exception included, reaches the screen; it goes to the client-error log.
//: tools/dashboard/tests/test_operator_messages.py proves every code below
//: has an entry. Keep codes literal: the test reads them from this file.

//: One notice per cause (auto-2msul; operator, 2026-11-20: one common error
//: across organizations must be reported once, properly). Keyed by the typed
//: reason a step reports. The line renders "title: org, org — effects"
//: (effectsOne for a single organization); the shape is the profile mock's
//: (auto-334wu rev 27).
export const CAUSES = {
  'membership-seed-missing': {
    severity: 'error',
    title: 'cause.membership-seed-missing.title',
    effects: 'cause.membership-seed-missing.effects',
    effectsOne: 'cause.membership-seed-missing.effects_one',
    remedy: 'cause.membership-seed-missing.remedy',
    tag: 'serve-cert/membership-seed-missing',
    remedies: ['publish-seed', 'forget'],
  },
  // auto-ddlex: the registry answers 410 for an expired binding. Each
  // organization carries its own expiry (orgs[].expired_at).
  'registry-binding-expired': {
    severity: 'error',
    title: 'cause.registry-binding-expired.title',
    effects: 'cause.registry-binding-expired.effects',
    remedy: 'cause.registry-binding-expired.remedy',
    tag: 'serve-cert/registry-binding-expired',
    remedies: ['leave'],
  },
  'registry-checkpoint-behind': {
    severity: 'error',
    title: 'cause.registry-checkpoint-behind.title',
    effects: 'cause.registry-checkpoint-behind.effects',
    remedy: 'cause.registry-checkpoint-behind.remedy',
    tag: 'tunnel/registry-checkpoint-behind',
    remedies: ['sign-on'],
  },
};

//: What each step was trying to do, in the operator's terms.
const STEP_CODES = {
  'vault-wake': 'step.vault-wake',
  'checkpoint': 'step.checkpoint',
  'serve-cert': 'step.serve-cert',
  'binding': 'step.binding',
  'rekey': 'step.rekey',
  'organization-preparation': 'step.organization-preparation',
  'organization-delegate': 'step.organization-delegate',
  'organization-recovery': 'step.organization-recovery',
  'fleet': 'step.fleet',
};

//: What it costs the operator until the step succeeds.
const CONSEQUENCE_CODES = {
  'vault-wake': 'consequence.vault-wake',
  'checkpoint': 'consequence.checkpoint',
  'serve-cert': 'consequence.serve-cert',
  'binding': 'consequence.binding',
  'rekey': 'consequence.rekey',
  'organization-preparation': 'consequence.organization-preparation',
  'organization-delegate': 'consequence.organization-delegate',
  'organization-recovery': 'consequence.organization-recovery',
  'fleet': 'consequence.fleet',
};

//: Reason slug -> its cause sentence: an exact typed cause first, then the
//: slug prefixes, longest-meaningful first ('personal-root-public-key' must
//: win over 'personal-root').
const CAUSE_REASON_CODES = {
  'membership-seed-missing': 'reason.membership-seed-missing',
  'registry-binding-expired': 'reason.registry-binding-expired',
  'registry-checkpoint-behind': 'reason.registry-checkpoint-behind',
};
const REASON_CODES = [
  ['organization-preparation', 'reason.organization-preparation'],
  // An organization sign-in cannot prepare, named by what is missing
  // (signon_preparation.organization_plans, auto-7nsl8).
  ['org-not-founded', 'reason.org-not-founded'],
  ['org-not-registered', 'reason.org-not-registered'],
  ['org-persona-missing', 'reason.org-persona-missing'],
  // An organization step that depends on the vault handoff, which failed
  // (signon-phases.js submitSignon, auto-2cs2b).
  ['vault-wake-failed', 'reason.vault-wake-failed'],
  ['runtime-status', 'reason.runtime-status'],
  ['fleet-completion', 'reason.fleet-completion'],
  ['serving-status', 'reason.serving-status'],
  ['anchor-inventory', 'reason.anchor-inventory'],
  ['personal-root-public-key', 'reason.personal-root-public-key'],
  ['personal-root', 'reason.personal-root'],
  ['anchor-race', 'reason.anchor-race'],
  ['anchor-enroll', 'reason.anchor-enroll'],
  ['root-class', 'reason.root-class'],
  ['heads', 'reason.heads'],
  ['vault-keys', 'reason.vault-keys'],
];

/** The cause-sentence code for a reason: a typed cause, a known slug
 *  prefix, else the one "not recognized" entry — never the reason's words. */
export function reasonCode(reason) {
  const slug = String(reason || '');
  if (CAUSE_REASON_CODES[slug]) return CAUSE_REASON_CODES[slug];
  const match = REASON_CODES.find(([prefix]) => slug.startsWith(prefix));
  return match ? match[1] : 'reason.unrecognized';
}

/**
 * The catalog messages for one failed step: what failed, why, and what it
 * costs until it succeeds. The organization is not in the sentence; a
 * surface names it beside the messages.
 */
export function failureMessages(step, reason) {
  return [
    { code: STEP_CODES[step] || 'step.unknown', params: {} },
    { code: reasonCode(reason), params: {} },
    { code: CONSEQUENCE_CODES[step] || 'consequence.unknown', params: {} },
  ];
}

/** The entry key a step's message is stored under. Per-org steps get one each. */
export function stepEntryKey(step, org) {
  return org ? `${step}@${org}` : String(step);
}

/**
 * The client-error log's line for a failed step: the step, the org and the
 * reason exactly as reported, for whoever debugs it. Never shown to the
 * operator, who sees failureMessages().
 */
export function describeStepFailure(step, reason, org) {
  const slug = String(reason || 'unknown');
  return `${step}${org ? `@${org}` : ''}: ${slug}`;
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

//: The `[step/reason]` tag an older stored sentence ends with.
const MESSAGE_TAG = /\[([^/\]]+)\/([^\]]+)\]\s*$/;

/**
 * One stored value as {step, org, reason, messages}. An older value carries
 * a sentence instead of messages (an object's `message`, or the string
 * alone): its step and reason come from the sentence's `[step/reason]` tag
 * and its org from the entry key (`step@org`), and its messages are rebuilt
 * from those; the sentence itself is never shown.
 */
export function storedFailure(entry, value) {
  const at = entry.indexOf('@');
  const keyStep = at < 0 ? entry : entry.slice(0, at);
  const keyOrg = at < 0 ? null : entry.slice(at + 1);
  if (value && typeof value === 'object') {
    const tag = !value.reason && typeof value.message === 'string'
      ? MESSAGE_TAG.exec(value.message) : null;
    const step = value.step || (tag ? tag[1] : keyStep);
    const reason = value.reason || (tag ? tag[2] : null);
    return { step, org: value.org || null, reason,
      messages: Array.isArray(value.messages) ? value.messages : failureMessages(step, reason),
      ...(value.expired_at ? { expired_at: value.expired_at } : {}) };
  }
  if (typeof value !== 'string' || !value) return null;
  const tag = MESSAGE_TAG.exec(value);
  const step = tag ? tag[1] : keyStep;
  const reason = tag ? tag[2] : null;
  return { step, org: keyOrg, reason, messages: failureMessages(step, reason) };
}

/**
 * The stored step failures as notices, one per CAUSE (auto-2msul): every
 * entry whose reason is a known cause (CAUSES) joins that cause's one
 * notice, which lists each organization once. An entry with an unknown
 * reason stays its own notice, as today:
 * `{cause: null, step, org, reason, messages}`. A notice's title, effects
 * and remedy are catalog codes.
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
/** A reason as words: a thrown error or an answer object arrives here too,
 *  and String() of it read '[object Object]'. */
export function reasonWords(reason) {
  if (typeof reason === 'string') return reason || 'unknown';
  if (reason && typeof reason === 'object') {
    const words = reason.error || reason.reason || reason.message || reason.code;
    if (typeof words === 'string' && words) return words;
  }
  return 'unknown';
}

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
    const reason = reasonWords(result && result.reason);
    const message = describeStepFailure(step, reason, org);
    if (typeof console !== 'undefined' && console.error) {
      console.error('unlock step failed:', message);
    }
    if (storage) {
      const failures = loadFailures(storage);
      failures[entry] = { step, org: org || null, reason: String(reason),
        messages: failureMessages(step, reason),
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
