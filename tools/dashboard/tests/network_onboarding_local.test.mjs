/* First-run onboarding never stops at step 1 (auto-4xz33): once the identity
 * is stored, the overlay always advances to the passkey step, prepares the
 * sign-on locally (no registry), shows unfinished local setup as a calm
 * notice with the detail behind a disclosure, and offers to continue without
 * a passkey. The overlay is step 1 of the Welcome page's four (auto-ft7nt):
 * after the passkey, or without one, it closes and the Welcome page carries
 * on with the address, the organization and the assistant.
 *
 *   node --test tools/dashboard/tests/network_onboarding_local.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const here = path.dirname(fileURLToPath(import.meta.url));
const { JSDOM } = createRequire(import.meta.url)('jsdom');
const POLICY = await import('../static/js/ceremony/password-policy.js');
const SOURCE = fs.readFileSync(path.join(here, '../static/js/network-onboarding.js'), 'utf8');

function reply(status, body) {
  return { ok: status < 400, status, json: async () => body };
}

function boot({ failed = [], submitThrows = null, passkeys = true, recovery = null, armorHasRecovery = true, rootFactor = null, url = 'http://localhost/welcome' } = {}) {
  const dom = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url });
  const w = dom.window;
  const calls = { posts: [], prepareOptions: [] };
  w.__AUTONOMY_WELCOME_SHELL__ = true;   // no ambient auto-open
  if (!w.crypto || !w.crypto.getRandomValues) w.crypto = globalThis.crypto;
  if (passkeys) { w.PublicKeyCredential = function () {}; w.navigator.credentials = {}; }
  w.AutonomyNetworkIdentity = { _internals: {
    generateEd25519: async () => ({ seed: new Uint8Array(32), pubHex: 'ab'.repeat(32) }),
    armorSeed: async () => 'ARMOR',
    importSigningKey: async () => ({}),
  } };
  calls.enrolled = [];
  w.AutonomyNetworkSession = { _internals: {
    bytesToHex: b => Buffer.from(b).toString('hex'),
    enrollPasskey: async (opts) => { calls.enrolled.push(opts.label); return { ok: true, credential_id: 'cred-1', factor_recipient_public_key: 'fe' }; },
  } };
  w.fetch = async (url, options = {}) => {
    if (url === '/api/identity/status') return reply(200, { personal_identity: null });
    if (url === '/api/orgs') return reply(200, { orgs: [{ org: { slug: 'grokbot' },
      identity_resolved: { slug: 'grokbot', name: 'grokbot', initial: 'G', color: '#333' } }] });
    if (url === '/api/identity/personal' && options.method !== 'POST') return reply(200, { armored_private_key: 'ARMOR' });
    if (url === '/api/identity/personal' && options.method === 'POST') {
      calls.posts.push(url);
      calls.bodies = (calls.bodies || []).concat([JSON.parse(options.body)]);
      return calls.posts.length > 1
        ? reply(409, { error: 'a personal identity already exists' })
        : reply(200, { ok: true });
    }
    return reply(404, { error: 'not stubbed: ' + url });
  };
  w.eval(SOURCE);
  const deps = w.AutonomyOnboarding._internals.deps;
  deps.load = async (p) => ({
    './ceremony/vault-unlock.js': { deriveAuditedRecipient: async () => ({ publicKeyHex: 'cd'.repeat(32) }) },
    './ceremony/fleet-enrollment.js': { mintLocalFleetRosterEntry: async () => ({}) },
    './ceremony/root-factor-policy.js': {
      openArmorWithPassword: async () => ({ seed: new Uint8Array(32), signingKey: {} }),
      parseFactorPolicyArmor: async () => {
        const has = typeof armorHasRecovery === 'function' ? armorHasRecovery() : armorHasRecovery;
        if (has === 'unreadable') throw new Error('armor unreadable');
        if (has && typeof has === 'object') return { recovery: has };
        return has ? { recovery: { recipient_public_key: 'ef' } } : {};
      },
    },
    './onboarding-secrets.js': { loadOrgSecrets: async () => [] },
    './ceremony/recovery-enrol.js': recovery || undefined,
    './ceremony/passkey-root-factor.js': rootFactor || undefined,
    './ceremony/password-policy.js': POLICY,
    './ceremony/recovery.js': { deriveRecoveryFactors: async (code) => ({ recoveryPub: 'pub-' + Array.from(code).join('.') }) },
    './ceremony/signon-phases.js': {
      fetchPreparation: async () => ({ sealed: '00' }),
      prepareSignon: async (seed, enc, session, opts) => { calls.prepareOptions.push(opts); return {}; },
      submitSignon: async () => { if (submitThrows) throw new Error(submitThrows); return { failed }; },
    },
  })[p];
  return { w, calls };
}

const settle = () => new Promise(resolve => setTimeout(resolve, 20));

async function createIdentity(w) {
  await w.AutonomyOnboarding.open();
  const q = s => w.document.querySelector(s);
  q('#onboarding-name').value = 'Grok';
  q('#onboarding-password').value = 'correct-horse-battery';
  q('#onboarding-password2').value = 'correct-horse-battery';
  q('#onboarding-primary').click();
  const step = () => (q('#network-onboarding') || { getAttribute: () => null }).getAttribute('data-step');
  for (let i = 0; i < 20 && step() === '1'; i++) await settle();
}

// The passkey waits for the final address (operator, 2026-12-03): the
// first run asks for the name and password, then hands back to the Welcome
// page, which offers the passkey once the address is chosen.
test('identity creation prepares the sign-on locally and hands back to the Welcome page', async () => {
  const { w, calls } = boot();
  await createIdentity(w);
  assert.equal(w.document.querySelector('#network-onboarding'), null);
  assert.equal(JSON.stringify(calls.prepareOptions), JSON.stringify([{ registry: false }]));
  assert.equal(calls.posts.length, 1);
});

// Unfinished local setup runs again at the next unlock, so it needs no
// screen of its own (copy rubric graph://37026a57-475): the overlay finishes,
// and the identity is never created twice.
test('unfinished local setup finishes the step and never re-creates the identity', async () => {
  const { w, calls } = boot({ failed: [{ step: 'vault-wake', error: 'recovery-unavailable' }] });
  await createIdentity(w);
  for (let i = 0; i < 20 && w.document.querySelector('#network-onboarding'); i++) await settle();
  assert.equal(w.document.querySelector('#network-onboarding'), null);
  assert.equal(calls.posts.length, 1);
});

test('a setup step that throws still advances: the identity is already stored', async () => {
  const { w, calls } = boot({ submitThrows: 'network down' });
  await createIdentity(w);
  for (let i = 0; i < 20 && w.document.querySelector('#network-onboarding'); i++) await settle();
  assert.equal(w.document.querySelector('#network-onboarding'), null);
  assert.equal(calls.posts.length, 1);
});

// Secure your account (Welcome step 3, on the final address): the password
// once, the recovery code when the identity has none, then a passkey.
test('Secure your account shows the recovery code, requires saving it, and enrols it', async () => {
  const code = new Uint8Array([1, 2, 3, 4]);
  const enrolled = [];
  const { w } = boot({ armorHasRecovery: false, recovery: {
    newRecoveryCode: async () => ({ code, printable: 'TIDE-HARBOUR-41-LANTERN' }),
    enrolRecoveryCode: async (opts) => { enrolled.push([opts.password, Array.from(opts.recoveryCode)]); return { generation: 1 }; },
  } });
  let skipped = 0;
  w.addEventListener('autonomy:passkey-skipped', () => { skipped += 1; });
  await w.AutonomyOnboarding.open({ step: 2 });
  const q = s => w.document.querySelector(s);
  assert.match(q('[data-testid="onboarding-count"]').textContent, /Step 3 of 6/);
  assert.equal(q('#network-onboarding h1').textContent, 'Secure your account');
  assert.equal(q('[data-testid="onboarding-recovery-code"]').textContent, 'TIDE-HARBOUR-41-LANTERN');
  assert.equal(q('#onboarding-primary').textContent, 'Create passkey');
  assert.equal(q('#onboarding-primary').disabled, true);          // not until it is saved
  q('#onboarding-skip-passkey').click();
  await settle();
  assert.equal(enrolled.length, 0);                                // skipping does not skip saving
  q('#onboarding-addkey-password').value = 'correct-horse-battery';
  const saved = q('#onboarding-recovery-saved');
  saved.checked = true;
  saved.dispatchEvent(new w.Event('change'));
  assert.equal(q('#onboarding-primary').disabled, false);
  q('#onboarding-skip-passkey').click();
  for (let i = 0; i < 20 && q('#network-onboarding'); i++) await settle();
  assert.deepEqual(enrolled, [['correct-horse-battery', [1, 2, 3, 4]]]);
  assert.deepEqual(Array.from(code), [0, 0, 0, 0]);               // zeroed once enrolled
  assert.equal(skipped, 1);
  assert.equal(q('#network-onboarding'), null);
});

test('an identity that already has a recovery code is asked only for the passkey', async () => {
  const { w } = boot({ armorHasRecovery: true, recovery: { newRecoveryCode: async () => { throw new Error('not asked'); } } });
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(w.document.querySelector('[data-testid="onboarding-recovery"]'), null);
  assert.equal(w.document.querySelector('#onboarding-primary').disabled, false);
});

test('a browser that cannot create passkeys says so and continues', async () => {
  const { w } = boot({ passkeys: false });
  await w.AutonomyOnboarding.open({ step: 2 });
  const doc = w.document;
  assert.ok(doc.querySelector('[data-testid="onboarding-no-passkey"]'));
  doc.querySelector('#onboarding-primary').click();
  await settle();
  assert.equal(doc.querySelector('#network-onboarding'), null);
});

test('the name step carries the Welcome page count, asks no recovery code and has no organization step', async () => {
  const { w } = boot();
  await w.AutonomyOnboarding.open();
  const doc = w.document;
  assert.match(doc.querySelector('[data-testid="onboarding-count"]').textContent, /Step 1 of 6/);
  assert.equal(doc.querySelector('[data-testid="onboarding-step-orgs"]'), null);
  assert.equal(doc.querySelector('[data-testid="onboarding-recovery"]'), null);
  assert.doesNotMatch(doc.body.textContent, /of 3|Organizations|already on this machine/);
  assert.equal(doc.querySelector('#onboarding-primary').textContent, 'Continue');
  assert.equal(doc.querySelector('#onboarding-skip-passkey'), null);
  // Opened from the Welcome page, the way out of the name step is Back to it.
  assert.equal(doc.querySelector('#onboarding-close').textContent, 'Back');
  // A caller asking for the retired organization step gets Secure your account.
  await w.AutonomyOnboarding.open({ step: 3 });
  assert.equal(doc.querySelector('#network-onboarding').getAttribute('data-step'), '2');
});

// The passkey also opens the identity (operator, 2026-12-04: password OR
// passkey, either alone): granted right after it is created, with the
// password typed on Secure your account.
async function secureWithPasskey(w) {
  await w.AutonomyOnboarding.open({ step: 2 });
  const q = s => w.document.querySelector(s);
  q('#onboarding-addkey-password').value = 'correct-horse-battery';
  q('#onboarding-primary').click();
  for (let i = 0; i < 30 && q('#network-onboarding') && q('#network-onboarding').getAttribute('data-step') === '2'; i++) await settle();
}

test('a new passkey is granted as a root factor with the same password', async () => {
  const grants = [];
  const { w, calls } = boot({ rootFactor: { grantPasskeyRootFactor: async (opts) => { grants.push([opts.password, opts.enrolled.credential_id]); return { holds: true }; } } });
  await secureWithPasskey(w);
  assert.deepEqual(calls.enrolled, ['This device']);
  assert.deepEqual(grants, [['correct-horse-battery', 'cred-1']]);
  assert.equal(w.document.querySelector('#network-onboarding'), null);
});

// Only the signed policy lets a passkey in. One that isn't entered there
// opens nothing, so it is taken back and said; nobody goes on with it.
test('a passkey that could not be entered is taken back, and the step says so', async () => {
  for (const [why, said] of [['Failed to fetch', /couldn.t be added/]]) {
    const { w, calls } = boot({ rootFactor: { grantPasskeyRootFactor: async () => { throw new Error(why); } } });
    const asked = [], real = w.fetch;
    w.fetch = async (url, options) => { if ((options || {}).method === 'DELETE') { asked.push(String(url)); return { ok: true, json: async () => ({ ok: true }) }; } return real(url, options); };
    await secureWithPasskey(w);
    assert.deepEqual(calls.enrolled, ['This device']);
    assert.deepEqual(asked, ['/api/identity/passkey/cred-1']);
    assert.match(w.document.querySelector('#network-onboarding').textContent, said);
  }
});

test('without a password no passkey is made; an old key makes none and removes none', async () => {
  const { w, calls } = boot({ rootFactor: { grantPasskeyRootFactor: async () => ({ holds: true }) } });
  const removed = [], real = w.fetch;
  w.fetch = async (url, options) => { if ((options || {}).method === 'DELETE') removed.push(String(url)); return real(url, options); };
  await w.AutonomyOnboarding.open({ step: 2 });
  await settle();
  const q = (s) => w.document.querySelector(s);
  assert.ok(q('#onboarding-addkey-password'));
  q('#onboarding-primary').click();
  for (let i = 0; i < 10; i++) await settle();
  assert.match(q('#network-onboarding').textContent, /enter your password/i);
  // An armor from before the signed policy: this page can't open it.
  const load = w.AutonomyOnboarding._internals.deps.load;
  w.AutonomyOnboarding._internals.deps.load = async (p) => (/root-factor-policy/.test(p)
    ? { openArmorWithPassword: async () => { throw new Error('factor policy armor is not canonical v3'); } } : load(p));
  q('#onboarding-addkey-password').value = 'correct-horse-battery';
  q('#onboarding-primary').click();
  for (let i = 0; i < 10; i++) await settle();
  assert.match(q('#network-onboarding').textContent, /does not open your identity/);
  assert.deepEqual([calls.enrolled, removed], [[], []]);
});

test('given up while the key is still being opened, the device is never asked', async () => {
  const { w, calls } = boot({ rootFactor: { grantPasskeyRootFactor: async () => ({ holds: true }) } });
  const I = w.AutonomyOnboarding._internals, load = I.deps.load;
  let opens;
  I.deps.load = async (p) => (/root-factor-policy/.test(p)
    ? { openArmorWithPassword: () => new Promise((done) => { opens = () => done({ seed: new Uint8Array(32) }); }) } : load(p));
  const made = w.AutonomyOnboarding.createPasskey('correct-horse-battery');
  for (let i = 0; i < 20 && !opens; i++) await settle();
  w.AutonomyOnboarding.abandonPasskey();
  opens();
  await assert.rejects(made, (e) => e.abandoned === true);
  assert.deepEqual(calls.enrolled, []);
  // And once more, not given up.
  I.deps.load = load;
  assert.deepEqual({ ...(await w.AutonomyOnboarding.createPasskey('correct-horse-battery')) }, { opens: true });
  assert.deepEqual(calls.enrolled, ['This device']);
});

// Safari's "Use Strong Password" fills only fields in a real form with a
// username beside them (Mac run 5): the name step is that form, its hidden
// username mirrors the name, and submitting it (Enter) is Continue.
test('the name step is a form with a username field, and Enter continues', async () => {
  const { w, calls } = boot();
  await w.AutonomyOnboarding.open();
  const q = s => w.document.querySelector(s);
  const form = q('#onboarding-you-form');
  assert.ok(form && form.tagName === 'FORM');
  assert.equal(q('#onboarding-username').getAttribute('autocomplete'), 'username');
  assert.equal(q('#onboarding-password').getAttribute('autocomplete'), 'new-password');
  assert.equal(q('#onboarding-password2').getAttribute('autocomplete'), 'new-password');
  q('#onboarding-name').value = 'Grok';
  q('#onboarding-name').dispatchEvent(new w.Event('input'));
  assert.equal(q('#onboarding-username').value, 'Grok');
  q('#onboarding-password').value = 'correct-horse-battery';
  q('#onboarding-password2').value = 'correct-horse-battery';
  form.dispatchEvent(new w.Event('submit', { cancelable: true }));
  for (let i = 0; i < 20 && q('#network-onboarding'); i++) await settle();
  assert.equal(calls.posts.length, 1);
});

test('Save as PDF hands the code shown to the PDF maker', async () => {
  const { w } = boot({ armorHasRecovery: false, recovery: {
    newRecoveryCode: async () => ({ code: new Uint8Array([1]), printable: 'TIDE-HARBOUR-41-LANTERN' }),
    enrolRecoveryCode: async () => ({ generation: 1 }),
  } });
  const saved = [];
  let preloaded = 0;
  w.AutonomyRecoveryPdf = { preload: async () => { preloaded += 1; }, save: async (printable, generated) => { saved.push([printable, typeof generated]); return 'downloaded'; } };
  await w.AutonomyOnboarding.open({ step: 2 });
  const q = s => w.document.querySelector(s);
  assert.equal(q('#onboarding-recovery-pdf').textContent, 'Save as PDF');
  assert.ok(preloaded >= 1);   // loaded when the code is shown, not at the tap
  q('#onboarding-recovery-pdf').click();
  await settle(); await settle();
  assert.deepEqual(saved, [['TIDE-HARBOUR-41-LANTERN', 'string']]);
  assert.equal(q('#onboarding-recovery-copied').textContent, 'Look in your downloads. Print it or move it to a safe place.');
});

// Every password prompt carries the identity's name as its username, and
// Secure your account's password is a real form (Mac run 5, option A); the
// localhost hint appears only away from localhost.
test('Secure your account: the password in a form with the name as username', async () => {
  const { w } = boot();
  await w.AutonomyOnboarding.open({ step: 2 });
  const q = s => w.document.querySelector(s);
  assert.ok(q('#onboarding-secure-form') && q('#onboarding-secure-form').tagName === 'FORM');
  assert.equal(q('[data-testid="onboarding-addkey-username"]').getAttribute('autocomplete'), 'username');
  assert.equal(q('#onboarding-addkey-password').getAttribute('autocomplete'), 'current-password');
  assert.equal(q('[data-testid="onboarding-password-hint"]'), null);   // on localhost
  // Asked again after step 1: it says why (a code exists already here, so
  // it's for the passkey).
  assert.equal(q('[data-testid="onboarding-password-again"]').textContent,
    'Your password once more, to make the passkey.');
});

test('on the new address, the password hint says where the saved password is', async () => {
  const { w } = boot({ url: 'https://home.maya-e8e5cccd115590e36e55.serve.auto.network/welcome' });
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(w.document.querySelector('[data-testid="onboarding-password-hint"]').textContent,
    'If your browser saved your password, it is under localhost, not under this address. Open your saved passwords (on a Mac, the Passwords app), copy it from the localhost entry and paste it here; your browser then saves it for this address too.');
  assert.equal(w.document.querySelector('[data-testid="onboarding-password-again"]'), null);
});

// Two questions for the password never stand on top of each other: seen on a
// second computer, where the front page asked for one more sign-in.
function ambient(status) {
  const { w } = boot();
  delete w.__AUTONOMY_WELCOME_SHELL__;
  const before = w.fetch;
  w.fetch = async (url, o) => url === '/api/identity/status'
    ? reply(200, { personal_identity: { display_name: 'Maya' }, onboarding_needed: true, ...status }) : before(url, o);
  return { w, stands: () => !!w.document.getElementById('network-onboarding') };
}

test('by itself it opens where no passkey is, and not where a sign-in comes first', async () => {
  const plain = ambient({}), first = ambient({ sign_in_first: true });
  await plain.w.AutonomyOnboarding.maybeOpen();
  await first.w.AutonomyOnboarding.maybeOpen();
  assert.deepEqual([plain.stands(), first.stands()], [true, false]);
  await first.w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(first.stands(), true);             // asked for, it opens all the same
});

test('a sign-in is open: it stays away', async () => {
  const { w, stands } = ambient({});
  w.document.body.innerHTML = '<div data-testid="open-root"></div>';
  await w.AutonomyOnboarding.maybeOpen();
  assert.equal(stands(), false);
});

test('it opened by itself, then a sign-in is asked for: it makes way, also in the middle of opening', async () => {
  const there = ambient({}), coming = ambient({}), asked = ambient({});
  await there.w.AutonomyOnboarding.maybeOpen();
  there.w.AutonomyOnboarding.makeWay();
  const opening = coming.w.AutonomyOnboarding.maybeOpen();
  coming.w.AutonomyOnboarding.makeWay();
  await opening;
  await asked.w.AutonomyOnboarding.open({ step: 2 });
  asked.w.AutonomyOnboarding.makeWay();
  assert.deepEqual([there.stands(), coming.stands(), asked.stands()], [false, false, true]);
});

// ── review of landing B (auto-1222-192551, 2026-12-23) ────────────────────

function recoveryStub(made) {
  return {
    newRecoveryCode: async () => { made.push(1); return { code: new Uint8Array([made.length]), printable: 'CODE-' + made.length }; },
    enrolRecoveryCode: async () => ({ generation: 1 }),
  };
}

test('going Back and coming again shows the same recovery code', async () => {
  const made = [];
  const { w } = boot({ armorHasRecovery: false, recovery: recoveryStub(made) });
  const q = s => w.document.querySelector(s);
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(q('[data-testid="onboarding-recovery-code"]').textContent, 'CODE-1');
  w.AutonomyOnboarding.close();
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(q('[data-testid="onboarding-recovery-code"]').textContent, 'CODE-1');
  assert.equal(made.length, 1);
  assert.equal(q('[data-testid="onboarding-recovery-new"]'), null);
});

test('a new code after one was shown (a reload) says the old one does not work', async () => {
  const made = [];
  const { w } = boot({ armorHasRecovery: false, recovery: recoveryStub(made) });
  w.sessionStorage.setItem('autonomy.onboarding.recoveryShown:' + w.location.host, '1');
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(w.document.querySelector('[data-testid="onboarding-recovery-new"]').textContent,
    'This is a new code. The one you saw before doesn\u2019t work.');
});

test('an unreadable armor is neither "has a code" nor "needs one"', async () => {
  const { w } = boot({ armorHasRecovery: 'unreadable', recovery: { newRecoveryCode: async () => { throw new Error('not asked'); } } });
  assert.equal(await w.AutonomyOnboarding.hasRecoveryCode(), null);
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.equal(w.document.querySelector('[data-testid="onboarding-recovery"]'), null);
});

for (const [what, stored, goesOn] of [
  ['the code shown here (its reply was lost)', { recipient_public_key: 'ef', recovery_pub: 'pub-7' }, true],
  ['a code saved from another device', { recipient_public_key: 'ef', recovery_pub: 'pub-9' }, false],
  ['but the identity can\'t be read now', 'unreadable', 'unknown'],
]) {
  test(`a recovery code already stored: ${what}`, async () => {
    let saved = false;
    const { w } = boot({ armorHasRecovery: () => (saved ? stored : false), recovery: {
      newRecoveryCode: async () => ({ code: new Uint8Array([7]), printable: 'CODE-7' }),
      enrolRecoveryCode: async () => { saved = true; throw new Error('this identity already has a recovery code'); },
    } });
    const q = s => w.document.querySelector(s);
    await w.AutonomyOnboarding.open({ step: 2 });
    q('#onboarding-addkey-password').value = 'correct-horse-battery';
    const box = q('#onboarding-recovery-saved'); box.checked = true; box.dispatchEvent(new w.Event('change'));
    q('#onboarding-skip-passkey').click();
    for (let i = 0; i < 20 && q('#network-onboarding') && !(q('#onboarding-error') || {}).textContent; i++) await settle();
    if (goesOn === 'unknown') {
      assert.equal(q('#onboarding-error').textContent, 'That couldn\u2019t be checked. Try again.');
      assert.equal(q('[data-testid="onboarding-recovery-code"]').textContent, 'CODE-7', 'the code stays');
    } else if (goesOn) {
      assert.equal(q('#network-onboarding'), null);
    } else {
      assert.equal(q('#onboarding-error').textContent,
        'This dashboard already has a recovery code from another device. The one shown here doesn\u2019t work.');
      assert.equal(q('[data-testid="onboarding-recovery-code"]'), null, 'the shown code goes away');
    }
  });
}

test('a number address can make no passkey: the sentence, not a raw error', async () => {
  const { w } = boot({ url: 'https://192.168.1.20:8080/welcome' });
  assert.equal(w.AutonomyOnboarding.canCreatePasskey(), false);
  await w.AutonomyOnboarding.open({ step: 2 });
  assert.ok(w.document.querySelector('[data-testid="onboarding-no-passkey"]'));
  assert.equal(w.document.querySelector('#onboarding-primary').textContent, 'Continue');
});

test('Copy says Copied, or that it could not', async () => {
  const { w } = boot({ armorHasRecovery: false, recovery: recoveryStub([]) });
  const q = s => w.document.querySelector(s);
  await w.AutonomyOnboarding.open({ step: 2 });
  Object.defineProperty(w.navigator, 'clipboard', { configurable: true, value: { writeText: async () => {} } });
  q('#onboarding-recovery-copy').click(); await settle();
  assert.equal(q('[data-testid="onboarding-recovery-copied"]').textContent, 'Copied');
  Object.defineProperty(w.navigator, 'clipboard', { configurable: true, value: { writeText: async () => { throw new Error('denied'); } } });
  q('#onboarding-recovery-copy').click(); await settle();
  assert.equal(q('[data-testid="onboarding-recovery-copied"]').textContent, 'Couldn\u2019t copy, select it instead.');
});

test('the name step asks for a password of at least 12 characters, and says why when refused', async () => {
  const { w, calls } = boot();
  await w.AutonomyOnboarding.open();
  const q = s => w.document.querySelector(s);
  assert.equal(q('[data-testid="onboarding-password-hint-new"]').textContent, POLICY.PASSWORD_HINT);
  q('#onboarding-name').value = 'Grok';
  for (const [pw, message] of [['tide harbou', POLICY.PASSWORD_TOO_SHORT], ['Password1234', POLICY.PASSWORD_TOO_EASY]]) {
    q('#onboarding-password').value = pw; q('#onboarding-password2').value = pw;
    q('#onboarding-primary').click();
    for (let i = 0; i < 20 && !(q('#onboarding-error') || {}).textContent; i++) await settle();
    assert.equal(q('#onboarding-error').textContent, message);
    q('#onboarding-error').textContent = '';
  }
  assert.equal(calls.posts.length, 0, 'nothing is sent');
});

test('a skipped passkey keeps the ambient Secure page closed on later pages', async () => {
  for (const [skipped, opens] of [[true, false], [false, true]]) {
    const { w } = boot();
    w.__AUTONOMY_WELCOME_SHELL__ = false;   // an ordinary page, e.g. the first session
    const inner = w.fetch;
    w.fetch = async (url, options) => (url === '/api/identity/status'
      ? reply(200, { personal_identity: { display_name: 'Maya Chen' }, onboarding_needed: true })
      : inner(url, options));
    if (skipped) w.localStorage.setItem('autonomy.welcome.passkeySkipped:' + w.location.host, '1');
    await w.AutonomyOnboarding.maybeOpen();
    await settle();
    assert.equal(!!w.document.getElementById('network-onboarding'), opens, `skipped=${skipped}`);
  }
});

test('a wrong password at Secure your account is said plainly', async () => {
  const { w } = boot({ armorHasRecovery: false, recovery: {
    newRecoveryCode: async () => ({ code: new Uint8Array([3]), printable: 'CODE-3' }),
    enrolRecoveryCode: async () => { throw new Error('armor does not open with that password'); },
  } });
  const q = s => w.document.querySelector(s);
  await w.AutonomyOnboarding.open({ step: 2 });
  q('#onboarding-addkey-password').value = 'not-the-password';
  const box = q('#onboarding-recovery-saved'); box.checked = true; box.dispatchEvent(new w.Event('change'));
  q('#onboarding-skip-passkey').click();
  for (let i = 0; i < 20 && !(q('#onboarding-error') || {}).textContent; i++) await settle();
  assert.equal(q('#onboarding-error').textContent, 'That isn’t your password. Try again.');
});

test('skipping without ticking the box says what to do', async () => {
  const { w } = boot({ armorHasRecovery: false, recovery: {
    newRecoveryCode: async () => ({ code: new Uint8Array([4]), printable: 'CODE-4' }),
    enrolRecoveryCode: async () => ({ generation: 1 }),
  } });
  await w.AutonomyOnboarding.open({ step: 2 });
  w.document.querySelector('#onboarding-skip-passkey').click();
  await settle();
  assert.equal(w.document.querySelector('#onboarding-error').textContent, 'Save your recovery code first, then tick the box.');
});

// ── a passkey attempt that hangs (round 4, B) ───────────────────────────

function hangingPasskey(w, calls) {
  // The browser never answers; if it does after all, the late answer is
  // registered only if the attempt was not abandoned (enrollment.js checks
  // the signal before its register call).
  w.AutonomyNetworkSession._internals.enrollPasskey = (opts) => new Promise((resolve) => {
    calls.lateAnswer = () => {
      if (opts.signal && opts.signal.aborted) return resolve(null);
      calls.registered = (calls.registered || 0) + 1;
      resolve({ ok: true, credential_id: 'late', factor_recipient_public_key: 'fe' });
    };
  });
}

async function startPasskey(w) {
  const q = s => w.document.querySelector(s);
  await w.AutonomyOnboarding.open({ step: 2 });
  q('#onboarding-addkey-password').value = 'correct-horse-battery';
  q('#onboarding-primary').click();   // Create passkey
  await settle();
}

test('Skip the passkey ends a hanging attempt, and a late answer registers nothing', async () => {
  const { w, calls } = boot();
  let skipped = 0;
  w.addEventListener('autonomy:passkey-skipped', () => { skipped += 1; });
  hangingPasskey(w, calls);
  await startPasskey(w);
  w.document.querySelector('#onboarding-skip-passkey').click();
  for (let i = 0; i < 20 && w.document.querySelector('#network-onboarding'); i++) await settle();
  assert.equal(w.document.querySelector('#network-onboarding'), null, 'Skip finished the step');
  assert.equal(skipped, 1);
  calls.lateAnswer();
  await settle();
  assert.equal(calls.registered || 0, 0, 'the abandoned passkey never reached the server');
});

test('Back (or Not now, where it stands) ends a hanging attempt', async () => {
  const { w, calls } = boot();
  hangingPasskey(w, calls);
  await startPasskey(w);
  const back = w.document.querySelector('#onboarding-back') || w.document.querySelector('#onboarding-close')
    || w.document.querySelector('#onboarding-notnow');
  back.click();
  await settle();
  const err = w.document.querySelector('#onboarding-error');
  assert.equal(err ? err.textContent : '', '', 'no error for an abandoned attempt');
  calls.lateAnswer();
  await settle();
  assert.equal(calls.registered || 0, 0);
});

test('the page stops waiting after its limit, with the sentence it has for a cancel', async () => {
  const { w, calls } = boot();
  w.AutonomyOnboarding._internals.tuning.passkeyWaitMs = 30;
  hangingPasskey(w, calls);
  await startPasskey(w);
  for (let i = 0; i < 20 && !(w.document.querySelector('#onboarding-error') || {}).textContent; i++) await settle();
  assert.equal(w.document.querySelector('#onboarding-error').textContent, 'enrollment was cancelled or timed out — try again');
  calls.lateAnswer();
  await settle();
  assert.equal(calls.registered || 0, 0);
});

test('a second tap while the step is opening draws it once, and a failed opening lets the next tap open', async () => {
  const { w } = boot();
  let statusCalls = 0;
  const inner = w.fetch;
  let failNext = false;
  w.fetch = async (url, options) => {
    if (url === '/api/identity/status') {
      statusCalls += 1;
      await new Promise((r) => setTimeout(r, 40));   // a slow answer
      if (failNext) { failNext = false; throw new Error('network'); }
    }
    return inner(url, options);
  };
  const first = w.AutonomyOnboarding.open();
  await new Promise((r) => setTimeout(r, 10));
  const second = w.AutonomyOnboarding.open();      // the impatient second tap
  await Promise.all([first, second]);
  assert.equal(statusCalls, 1, 'opened once');
  assert.equal(w.document.querySelectorAll('#network-onboarding').length, 1);
  w.AutonomyOnboarding.close();
  // An opening that fails must not leave the door shut.
  failNext = true;
  await w.AutonomyOnboarding.open();
  await w.AutonomyOnboarding.open();
  assert.ok(statusCalls >= 3, 'the next tap after a failure opens again');
  assert.ok(w.document.querySelector('#network-onboarding'));
});

// A session that didn't start for want of a secret has a button for that one.
test('one secret is asked for by its vault entry, and the step closes when it is done', async () => {
  const { w } = boot();
  const deps = w.AutonomyOnboarding._internals.deps;
  const asked = [];
  w.Alpine = { data() {} };
  deps.load = async () => ({
    loadOneSecret: async (org, name) => {
      asked.push([org.slug, name]);
      if (name === 'nowhere') throw new Error('not described');
      return { org, only: name, registry: [], provided: [] };
    },
    createServer: () => ({}), onboardingSecrets: () => ({}), SECRETS_MARKUP: '<p>the step</p>',
  });
  const overlay = () => w.document.querySelector('#network-onboarding');
  await w.AutonomyOnboarding.openSecret('grokbot:github.token:a');   // a name may hold a colon
  assert.deepEqual(asked, [['grokbot', 'github.token:a']]);
  assert.equal(overlay().getAttribute('data-org'), 'grokbot');
  w.dispatchEvent(new w.CustomEvent('onboarding-secrets:done'));
  assert.equal(overlay(), null);
  await assert.rejects(w.AutonomyOnboarding.openSecret('elsewhere:github.token'), /isn.t on this computer/);
  await assert.rejects(w.AutonomyOnboarding.openSecret('grokbot:nowhere'), /not described/);
  assert.equal(overlay(), null);
});

// Seen on a slow computer: after 'You' the page asks in the background whether
// an organization wants secrets; that answer came after the tap on 'Secure
// your account' and, with nothing to ask, closed that screen without a word.
test('the background question after You closes only its own overlay, never one opened since', async () => {
  const { w } = boot();
  const deps = w.AutonomyOnboarding._internals.deps;
  const before = deps.load;
  let release; const held = new Promise(r => { release = r; });
  deps.load = async (p) => {
    if (p === './onboarding-secrets.js') { await held; return { loadOrgSecrets: async () => [] }; }
    return before(p);
  };
  await createIdentity(w);                        // 'You' done: the question is on its way, held back
  await w.AutonomyOnboarding.open({ step: 2 });   // the tap at Secure your account
  const overlay = () => w.document.querySelector('#network-onboarding');
  assert.equal(overlay() && overlay().getAttribute('data-step'), '2');
  release(); for (let i = 0; i < 5; i++) await settle();   // the late answer: nothing to ask
  assert.equal(overlay() && overlay().getAttribute('data-step'), '2', 'Secure your account still stands');
});

// Your picture is chosen at 'You' and stored, as a photo is, once the identity exists.
test('the picture chosen at You is stored once the identity exists, with the name typed', async () => {
  const { w } = boot();
  const saved = [], mounted = [];
  w.AutonomyInitialsPicture = {
    defaults: (name) => ({ name, hue: 262, size: 0.42, type: 0, own: '', photo: false }),
    mount: (host, state) => { mounted.push(state); host.innerHTML = '<div data-testid="initials-picture"></div>'; return { show() {} }; },
    save: async (state) => { saved.push(JSON.parse(JSON.stringify(state))); return { ok: true }; },
  };
  await w.AutonomyOnboarding.open();
  assert.ok(w.document.querySelector('[data-testid="onboarding-picture"] [data-testid="initials-picture"]'));
  mounted[0].hue = 40; mounted[0].type = 1;           // the person's choice
  assert.equal(saved.length, 0, 'nothing is stored before there is an identity');
  await createIdentity(w);
  for (let i = 0; i < 10 && !saved.length; i++) await settle();
  assert.equal(saved.length, 1);
  assert.equal(saved[0].name, 'Grok');
  assert.equal(saved[0].hue, 40);
  assert.equal(saved[0].type, 1);
});
