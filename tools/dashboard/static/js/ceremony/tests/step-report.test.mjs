// The shared unlock-step surfacing mechanism (ceremony/step-report.js).
//
// Its whole reason to exist is that a silently-failed step is invisible: the
// vault that never woke (auto-uhdxm) and the seed-mint that never ran
// (auto-ujrh7) both presented as a completed sign-in. These tests pin the
// properties the root-step runner depends on: several steps and several orgs
// coexist, each clears on its OWN success, a skipped step changes nothing,
// and reporting can never throw into the ceremony.
import assert from 'node:assert/strict';
import test from 'node:test';

import {
  CAUSES,
  STEP_FAILURES_STORAGE_KEY,
  classifyStepResult,
  groupStepFailures,
  describeStepFailure,
  failureMessages,
  reasonCode,
  reportStepOutcome,
  stepEntryKey,
} from '../step-report.js';

function fakeSessionStorage() {
  const items = new Map();
  return {
    getItem(k) { return items.has(k) ? items.get(k) : null; },
    setItem(k, v) { items.set(k, String(v)); },
    removeItem(k) { items.delete(k); },
    has(k) { return items.has(k); },
  };
}

function withStubbedShell(run) {
  const storage = fakeSessionStorage();
  const posts = [];
  const origError = console.error;
  globalThis.sessionStorage = storage;
  console.error = () => {};
  const fetchImpl = async (url, options = {}) => {
    posts.push([url, JSON.parse(options.body)]);
    return { ok: true, status: 200, async json() { return {}; } };
  };
  try {
    return run({ storage, posts, fetchImpl });
  } finally {
    console.error = origError;
    delete globalThis.sessionStorage;
  }
}

function stored(storage) {
  const raw = storage.getItem(STEP_FAILURES_STORAGE_KEY);
  return raw ? JSON.parse(raw) : {};
}

test('classifyStepResult accepts every shape the callers already produce', () => {
  assert.equal(classifyStepResult({ ready: true }), 'succeeded');
  assert.equal(classifyStepResult({ ready: false, reason: 'heads-500' }), 'failed');
  assert.equal(classifyStepResult({ ok: true }), 'succeeded');
  assert.equal(classifyStepResult({ ok: false }), 'failed');
  assert.equal(classifyStepResult({ status: 'ran' }), 'succeeded');
  assert.equal(classifyStepResult({ status: 'failed' }), 'failed');
  assert.equal(classifyStepResult({ status: 'skipped' }), 'skipped');
  assert.equal(classifyStepResult(null), 'failed');
});

test('per-org failures coexist and each clears on its own success', () => {
  withStubbedShell(({ storage, fetchImpl }) => {
    reportStepOutcome('checkpoint', { status: 'failed', reason: 'heads-409' },
      { fetchImpl, org: 'autonomy' });
    reportStepOutcome('checkpoint', { status: 'failed', reason: 'heads-500' },
      { fetchImpl, org: 'anchore' });
    reportStepOutcome('vault-wake', { ready: false, reason: 'vault-keys-503' },
      { fetchImpl });

    assert.deepEqual(Object.keys(stored(storage)).sort(),
      ['checkpoint@anchore', 'checkpoint@autonomy', 'vault-wake']);

    // One org's success must not clear the other org's failure.
    reportStepOutcome('checkpoint', { status: 'ran' }, { fetchImpl, org: 'autonomy' });
    assert.deepEqual(Object.keys(stored(storage)).sort(),
      ['checkpoint@anchore', 'vault-wake']);

    reportStepOutcome('checkpoint', { status: 'ran' }, { fetchImpl, org: 'anchore' });
    reportStepOutcome('vault-wake', { ready: true }, { fetchImpl });
    assert.deepEqual(stored(storage), {});
    // Nothing left behind: the key itself is gone, not an empty object.
    assert.equal(storage.getItem(STEP_FAILURES_STORAGE_KEY), null);
  });
});

test('a skipped step neither records nor clears', () => {
  withStubbedShell(({ storage, posts, fetchImpl }) => {
    reportStepOutcome('binding', { status: 'failed', reason: 'heads-502' },
      { fetchImpl, org: 'autonomy' });
    const before = stored(storage);
    const postCount = posts.length;

    assert.equal(
      reportStepOutcome('binding', { status: 'skipped' }, { fetchImpl, org: 'autonomy' }),
      'skipped',
    );
    assert.deepEqual(stored(storage), before, 'a skipped run must not clear the failure');
    assert.equal(posts.length, postCount, 'a skipped run must not report');
  });
});

test('a failure reports to the capped client-error log with its step and org', () => {
  withStubbedShell(({ posts, fetchImpl }) => {
    reportStepOutcome('checkpoint', { status: 'failed', reason: 'seq0-403' },
      { fetchImpl, org: 'autonomy' });
    const [url, body] = posts.at(-1);
    assert.equal(url, '/api/identity/ceremony-error');
    assert.equal(body.ceremony, 'checkpoint');
    assert.equal(body.action, 'seq0-403');
    assert.deepEqual(body.context, { org: 'autonomy' });
    assert.equal(body.message, 'checkpoint@autonomy: seq0-403');
  });
});

test('every step says what failed, why and the cost, as three catalog codes', () => {
  assert.deepEqual(failureMessages('checkpoint', 'heads-500').map(m => m.code),
    ['step.checkpoint', 'reason.heads', 'consequence.checkpoint']);
  assert.deepEqual(failureMessages('a-step-nobody-has-written-yet', 'heads-500').map(m => m.code),
    ['step.unknown', 'reason.heads', 'consequence.unknown']);
  for (const step of ['vault-wake', 'checkpoint', 'serve-cert', 'binding', 'rekey', 'fleet',
    'organization-preparation', 'organization-delegate', 'organization-recovery']) {
    const [what, , cost] = failureMessages(step, 'x').map(m => m.code);
    assert.equal(what, `step.${step}`);
    assert.equal(cost, `consequence.${step}`);
  }
});

test('reporting never throws into the ceremony', () => {
  const origError = console.error;
  console.error = () => {};
  try {
    // No sessionStorage, and a transport that rejects.
    const exploding = async () => { throw new Error('offline'); };
    assert.equal(
      reportStepOutcome('checkpoint', { status: 'failed', reason: 'x' },
        { fetchImpl: exploding, org: 'autonomy' }),
      'failed',
    );
  } finally {
    console.error = origError;
  }
});

test('stepEntryKey distinguishes per-org steps from global ones', () => {
  assert.equal(stepEntryKey('vault-wake'), 'vault-wake');
  assert.equal(stepEntryKey('checkpoint', 'autonomy'), 'checkpoint@autonomy');
});


// auto-2msul: two defunct organizations each failed serve-cert for one cause
// (no published seed checkpoint), and the profile stacked a line per step per
// organization. A cause that several organizations share gets one notice, by
// the operator's rule. Each failure is stored once, structured, and grouped by
// the cause its typed reason names.

test('a failure is one structured entry in the one store', () => {
  withStubbedShell(({ storage, fetchImpl }) => {
    const writes = [];
    const setItem = storage.setItem;
    storage.setItem = (k, v) => { writes.push(k); setItem(k, v); };
    reportStepOutcome('serve-cert', { status: 'failed', reason: 'membership-seed-missing' },
      { fetchImpl, org: 'boatlore' });
    assert.deepEqual(writes, [STEP_FAILURES_STORAGE_KEY]);
    assert.deepEqual(stored(storage)['serve-cert@boatlore'], {
      step: 'serve-cert', org: 'boatlore', reason: 'membership-seed-missing',
      messages: failureMessages('serve-cert', 'membership-seed-missing'),
    });
    reportStepOutcome('serve-cert', { status: 'ran' }, { fetchImpl, org: 'boatlore' });
    assert.equal(storage.getItem(STEP_FAILURES_STORAGE_KEY), null);
  });
});

test('two organizations failing for one cause are one notice naming both', () => {
  withStubbedShell(({ storage, fetchImpl }) => {
    for (const org of ['boatlore', 'acme-peer']) {
      reportStepOutcome('serve-cert', { status: 'failed', reason: 'membership-seed-missing' },
        { fetchImpl, org });
    }
    const notices = groupStepFailures(stored(storage));
    assert.equal(notices.length, 1);
    const [notice] = notices;
    assert.equal(notice.cause, 'membership-seed-missing');
    assert.equal(notice.title, CAUSES['membership-seed-missing'].title);
    assert.equal(notice.tag, 'serve-cert/membership-seed-missing');
    assert.deepEqual(notice.orgs.map(org => org.slug).sort(), ['acme-peer', 'boatlore']);
    assert.deepEqual(notice.orgs[0].remedies, ['publish-seed', 'forget']);
  });
});

test('different causes are separate notices; an unknown reason stays its own; a success clears its entry', () => {
  withStubbedShell(({ storage, fetchImpl }) => {
    reportStepOutcome('serve-cert', { status: 'failed', reason: 'membership-seed-missing' },
      { fetchImpl, org: 'boatlore' });
    reportStepOutcome('tunnel', { status: 'failed', reason: 'registry-checkpoint-behind' },
      { fetchImpl, org: 'autonomy' });
    reportStepOutcome('checkpoint', { status: 'failed', reason: 'heads-409' },
      { fetchImpl, org: 'anchore' });
    let notices = groupStepFailures(stored(storage));
    assert.deepEqual(notices.map(n => n.cause),
      ['membership-seed-missing', 'registry-checkpoint-behind', null]);
    assert.deepEqual(notices[2], { cause: null, step: 'checkpoint', org: 'anchore',
      reason: 'heads-409', messages: failureMessages('checkpoint', 'heads-409') });

    reportStepOutcome('serve-cert', { status: 'ran' }, { fetchImpl, org: 'boatlore' });
    notices = groupStepFailures(stored(storage));
    assert.deepEqual(notices.map(n => n.cause), ['registry-checkpoint-behind', null]);
  });
});

test('an older stored sentence groups by its [step/reason] tag and is never kept', () => {
  // Stored before auto-2msul: the sentence alone, under step@org; between
  // auto-2msul and the catalog: {step, org, reason, message}.
  const legacy = {
    'serve-cert@boatlore': 'The serving certificate was not renewed (boatlore): x. [serve-cert/membership-seed-missing]',
    'checkpoint@anchore': 'The membership checkpoint was not recorded (anchore): y. [checkpoint/heads-409]',
    'vault-wake': 'The vault did not come up: z. [vault-wake/vault-keys-503]',
  };
  const structured = { 'serve-cert@acme-peer': { step: 'serve-cert',
    org: 'acme-peer', reason: 'membership-seed-missing', message: 'm' } };
  const notices = groupStepFailures({ ...legacy, ...structured });
  assert.deepEqual(notices.map(n => n.cause), ['membership-seed-missing', null, null]);
  assert.deepEqual(notices[0].orgs.map(org => org.slug), ['acme-peer', 'boatlore']);
  assert.deepEqual(notices[1], { cause: null, step: 'checkpoint', org: 'anchore',
    reason: 'heads-409', messages: failureMessages('checkpoint', 'heads-409') });
  assert.deepEqual(notices[2], { cause: null, step: 'vault-wake', org: null,
    reason: 'vault-keys-503', messages: failureMessages('vault-wake', 'vault-keys-503') });
});

// auto-ddlex: boatlore's and acme-peer's registry bindings expired
// on different days; only their founders can renew them. One notice names
// both, and each organization carries its own expiry for the line
// "Registration expired on <date>: <orgs> — effects".
test('an expired registration is one notice, each organization with its own expiry', () => {
  withStubbedShell(({ storage, fetchImpl }) => {
    reportStepOutcome('serve-cert', { status: 'failed', reason: 'registry-binding-expired',
      expired_at: '2026-10-25T00:00:00Z' }, { fetchImpl, org: 'boatlore' });
    reportStepOutcome('serve-cert', { status: 'failed', reason: 'registry-binding-expired',
      expired_at: '2026-10-30T00:00:00Z' }, { fetchImpl, org: 'acme-peer' });
    reportStepOutcome('serve-cert', { status: 'failed', reason: 'membership-seed-missing' },
      { fetchImpl, org: 'ember' });
    const notices = groupStepFailures(stored(storage));
    // Notices follow the sorted entries: acme-peer's entry comes first.
    assert.deepEqual(notices.map(n => n.cause), ['registry-binding-expired', 'membership-seed-missing']);
    const expired = notices[0];
    assert.equal(expired.tag, 'serve-cert/registry-binding-expired');
    assert.equal(expired.remedy, CAUSES['registry-binding-expired'].remedy);
    assert.deepEqual(expired.orgs.map(o => [o.slug, o.expired_at, o.remedies]), [
      ['acme-peer', '2026-10-30T00:00:00Z', ['leave']],
      ['boatlore', '2026-10-25T00:00:00Z', ['leave']],
    ]);
    assert.equal('expired_at' in notices[1].orgs[0], false);
  });
});

// A refusal's own words (auto-bl6el) are not catalog text: on screen they
// are the one "not recognized" entry, and the words go to the client-error
// log, where the debugger reads them. A slug still maps to its sentence.
test('a refusal in words never reaches the screen; a slug still maps to its cause', () => {
  assert.equal(reasonCode('org binding has expired.'), 'reason.unrecognized');
  assert.equal(reasonCode('never-seen-slug'), 'reason.unrecognized');
  assert.equal(reasonCode('heads-409'), 'reason.heads');
  assert.equal(reasonCode('registry-binding-expired'), 'reason.registry-binding-expired');
  assert.equal(describeStepFailure('binding', 'org binding has expired.', 'boatlore'),
    'binding@boatlore: org binding has expired.');
});

// auto-7nsl8: an organization sign-in cannot prepare is reported with what is
// missing; the profile says that, not "an unexpected step failed" or the
// read-failure phrase every organization-preparation reason shared.
test('an organization sign-in cannot prepare names what is missing', () => {
  assert.equal(reasonCode('org-not-founded'), 'reason.org-not-founded');
  assert.equal(reasonCode('org-not-registered'), 'reason.org-not-registered');
  assert.equal(reasonCode('org-persona-missing'), 'reason.org-persona-missing');
  assert.equal(reasonCode('organization-preparation-unavailable'), 'reason.organization-preparation');
});
