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
    assert.ok(body.message.includes('[checkpoint/seq0-403]'), body.message);
  });
});

test('every step gets a sentence naming what failed, the cost, and the slug', () => {
  for (const step of ['vault-wake', 'checkpoint', 'serve-cert', 'binding', 'rekey',
    'a-step-nobody-has-written-yet']) {
    const message = describeStepFailure(step, 'heads-500', 'autonomy');
    assert.ok(/^[A-Z]/.test(message), message);
    assert.ok(message.includes('(autonomy)'), message);
    assert.ok(message.includes('(HTTP 500)'), message);
    assert.ok(message.includes(`[${step}/heads-500]`), message);
    assert.ok(message.length > 40, message);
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


// auto-2msul (operator, 2026-11-20): two defunct organizations each failed
// serve-cert for one cause (no published seed checkpoint), and the profile
// stacked a line per step per organization. "One common error ... should be
// reported once, properly." Each failure is stored once, structured, and
// grouped by the cause its typed reason names.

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
      message: describeStepFailure('serve-cert', 'membership-seed-missing', 'boatlore'),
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
      reason: 'heads-409', message: describeStepFailure('checkpoint', 'heads-409', 'anchore') });

    reportStepOutcome('serve-cert', { status: 'ran' }, { fetchImpl, org: 'boatlore' });
    notices = groupStepFailures(stored(storage));
    assert.deepEqual(notices.map(n => n.cause), ['registry-checkpoint-behind', null]);
  });
});

test('a legacy message string groups by its [step/reason] tag', () => {
  // Stored before auto-2msul: the sentence alone, under step@org.
  const legacy = {
    'serve-cert@boatlore': describeStepFailure('serve-cert', 'membership-seed-missing', 'boatlore'),
    'checkpoint@anchore': describeStepFailure('checkpoint', 'heads-409', 'anchore'),
    'vault-wake': describeStepFailure('vault-wake', 'vault-keys-503'),
  };
  const structured = { 'serve-cert@acme-peer': { step: 'serve-cert',
    org: 'acme-peer', reason: 'membership-seed-missing', message: 'm' } };
  const notices = groupStepFailures({ ...legacy, ...structured });
  assert.deepEqual(notices.map(n => n.cause), ['membership-seed-missing', null, null]);
  assert.deepEqual(notices[0].orgs.map(org => org.slug), ['acme-peer', 'boatlore']);
  assert.deepEqual(notices[1], { cause: null, step: 'checkpoint', org: 'anchore',
    reason: 'heads-409', message: legacy['checkpoint@anchore'] });
  assert.deepEqual(notices[2], { cause: null, step: 'vault-wake', org: null,
    reason: 'vault-keys-503', message: legacy['vault-wake'] });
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

// auto-bl6el: the post loop reports a refusal's own words as the reason, but
// the phrases match slug prefixes, so nearly every failure read "an
// unexpected step failed". Free text is said as it is; a slug still maps to
// its phrase, and an unknown slug stays generic.
test('a refusal in words is said in those words, and a slug still maps to its phrase', () => {
  const words = describeStepFailure('binding', 'org binding has expired.', 'boatlore');
  assert.ok(words.includes(': org binding has expired. '), words);
  assert.ok(!words.includes('an unexpected step failed'), words);
  assert.ok(words.endsWith('[binding/org binding has expired.]'), words);
  assert.ok(describeStepFailure('checkpoint', 'heads-409', 'acme').includes('the ledger heads could not be read (HTTP 409)'));
  assert.ok(describeStepFailure('checkpoint', 'never-seen-slug', 'acme').includes('an unexpected step failed'));
});

// auto-7nsl8: an organization sign-in cannot prepare is reported with what is
// missing; the profile says that, not "an unexpected step failed" or the
// read-failure phrase every organization-preparation reason shared.
test('an organization sign-in cannot prepare names what is missing', () => {
  const said = reason => describeStepFailure('organization-preparation', reason, 'acme');
  assert.equal(said('org-not-founded'), 'The organization could not be prepared for unlock (acme): '
    + 'this dashboard holds no founded ledger for the organization. '
    + 'This organization’s storage key and sign-in maintenance were not prepared. '
    + '[organization-preparation/org-not-founded]');
  assert.match(said('org-not-registered'), /: this dashboard holds no network registration for the organization\. /);
  assert.match(said('org-persona-missing'), /: this dashboard has no recorded identity for you in the organization\. /);
  assert.match(said('organization-preparation-unavailable'), /: the organization’s sign-in inputs could not be read\. /);
});
