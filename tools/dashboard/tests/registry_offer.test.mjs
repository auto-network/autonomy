/* The one registration opt-in (registry-offer.js): window.AutonomyRegistry
 * .offer({reason}) explains registering, and resolves 'chosen' only when the
 * person registered and it succeeded; Go back, also after a cancelled unlock,
 * resolves 'back' and records nothing; Continue without it after a failure
 * resolves 'declined'. A failure is one plain state with the real cause under
 * Technical detail. The answer is remembered (auto-m2op1): Confirm records
 * opted_in before it registers, Continue without it records declined.
 *
 *   node --test tools/dashboard/tests/registry_offer.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const here = path.dirname(fileURLToPath(import.meta.url));
const { JSDOM } = createRequire(import.meta.url)('jsdom');
const SOURCE = fs.readFileSync(path.join(here, '../static/js/registry-offer.js'), 'utf8');

function boot({ results = [[]], cancel = false, cancelFrom = Infinity, bound = false } = {}) {
  const dom = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url: 'http://localhost/welcome' });
  const w = dom.window;
  w.fetch = async () => ({ ok: true, status: 200, json: async () => ({}) });
  w.eval(SOURCE);
  const calls = { opened: 0, prepared: [], choices: [], order: [] };
  w.AutonomyRegistry._internals.deps.fetch = async (url, opts) => {
    assert.equal(url, '/api/network/registration-choice');
    if (opts.method !== 'POST') {
      if (bound === 'unreadable') throw new Error('offline');
      return { ok: true, status: 200, json: async () => ({ registry: true, bound }) };
    }
    const body = JSON.parse(opts.body);
    calls.choices.push(body);
    calls.order.push('choice:' + body.choice);
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };
  let attempt = 0;
  w.AutonomyRegistry._internals.deps.load = async (p) => ({
    '/static/js/ceremony/open-root.js': { openRoot: async () => {
      calls.opened += 1;
      return cancel || calls.opened >= cancelFrom ? null : { seed: new Uint8Array(32), signingKey: {} };
    } },
    '/static/js/ceremony/signon-phases.js': {
      fetchPreparation: async () => ({}),
      prepareSignon: async (seed, enc, session, opts) => {
        calls.prepared.push(opts); calls.order.push('prepare'); return {};
      },
      submitSignon: async () => ({ failed: results[Math.min(attempt++, results.length - 1)] }),
    },
  })[p];
  return { w, calls };
}

const settle = () => new Promise(resolve => setTimeout(resolve, 20));
const btn = (w, id) => w.document.querySelector(`[data-testid="registry-offer-${id}"]`);

test('Go back returns where it was asked, records nothing, registers nothing', async () => {
  const { w, calls } = boot();
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  const screen = w.document.querySelector('#registry-offer').textContent;
  assert.match(screen, /Connect with the Autonomy Network relay/);
  assert.doesNotMatch(screen, /Connect beyond this computer/);
  assert.match(screen, /To reach this dashboard from anywhere/);
  assert.equal(w.document.querySelectorAll('#registry-offer .ro-feat').length, 4);
  assert.match(screen, /Share notes, slides, designs and entire folders/);
  assert.match(screen, /End-to-end encrypted/);
  assert.match(screen, /What auto\.network can see/);
  assert.equal(btn(w, 'register').textContent, 'Confirm');
  assert.equal(btn(w, 'decline').textContent, 'Go back');
  btn(w, 'decline').click();
  assert.equal(await choice, 'back');
  assert.equal(calls.opened, 0);
  assert.equal(w.document.querySelector('#registry-offer'), null);
  assert.deepEqual(calls.choices, [], 'Go back records nothing');
});

test('adding another computer says why it needs auto.network', async () => {
  const { w, calls } = boot({ results: [[]] });
  const choice = w.AutonomyRegistry.offer({ reason: 'computer' });
  const screen = w.document.querySelector('#registry-offer').textContent;
  assert.match(screen, /To add another of your computers/);
  assert.match(screen, /reach each other through auto\.network, so adding one needs it/);
  btn(w, 'register').click();
  await choice;
  assert.deepEqual(calls.choices[0], { choice: 'opted_in', reason: 'invite' }, 'a reason the stored choice knows');
});

test('Confirm runs the sign-on with the registry and resolves chosen', async () => {
  const { w, calls } = boot({ results: [[]] });
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  btn(w, 'register').click();
  assert.equal(await choice, 'chosen');
  assert.equal(calls.opened, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(calls.prepared)), [{ registry: true }],
    'a full sign-on with the registry, not the local mode');
  assert.deepEqual(calls.choices, [{ choice: 'opted_in', reason: 'reach' }]);
  assert.deepEqual(calls.order, ['choice:opted_in', 'prepare'], 'the choice is recorded before the sign-on');
});

test('Confirm does not run when the choice cannot be recorded', async () => {
  const { w, calls } = boot({ results: [[]] });
  w.AutonomyRegistry._internals.deps.fetch = async () =>
    ({ ok: false, status: 403, json: async () => ({ ok: false, error: 'forbidden' }) });
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  btn(w, 'register').click();
  await settle();
  assert.deepEqual(calls.prepared, [], 'no sign-on on an unrecorded choice');
  assert.match(w.document.querySelector('[data-testid="registry-offer-detail"]').textContent,
    /could not record the registration choice/);
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
});

test('a registry failure is one plain state: Try again, then Continue without it', async () => {
  const failure = [{ step: 'binding', org: 'personal', error: 'could not reach the registry' }];
  const { w, calls } = boot({ results: [failure, failure] });
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  btn(w, 'register').click();
  await settle();
  const screen = w.document.querySelector('#registry-offer');
  assert.match(screen.textContent, /Not registered yet/);
  const detail = w.document.querySelector('[data-testid="registry-offer-detail"]').textContent;
  assert.match(detail, /binding \(personal\): could not reach the registry/);
  const visible = screen.textContent.replace(detail, '');
  assert.ok(!/binding|could not reach the registry:?\s*$/.test(visible), 'the code stays under Technical detail');
  assert.equal(btn(w, 'register').textContent, 'Try again');
  btn(w, 'register').click();
  await settle();
  assert.equal(calls.opened, 2);
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
  assert.deepEqual(calls.choices.map(c => c.choice), ['opted_in', 'opted_in', 'declined'],
    'Continue without it after a failure is recorded as declined');
});

test('the network takes nobody new: said in one line, and the one button goes on without it', async () => {
  const { w, calls } = boot({ results: [[{ step: 'binding', org: 'personal', error: 'registry refused the registration (503): closed', reason: 'no-new-organizations', reached: true }]] });
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  btn(w, 'register').click(); await settle();
  const screen = w.document.querySelector('#registry-offer');
  assert.equal(screen.querySelector('.ob-body').textContent, 'Autonomy Network isn’t taking new people yet.Go on without it');
  assert.equal(btn(w, 'register'), null, 'trying again would change nothing');
  assert.equal(btn(w, 'decline').className, 'ob-btn');
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
  assert.deepEqual(calls.choices.map((c) => c.choice), ['opted_in', 'declined']);
});

test('where the network answered and refused, nobody is told that it could not be reached', async () => {
  for (const [reached, says] of [[true, /Autonomy Network refused the registration\./], [false, /couldn’t be reached from this computer/], [undefined, /couldn’t be reached from this computer/]]) {
    const { w } = boot({ results: [[{ step: 'binding', org: 'personal', error: 'registry refused the registration (429): try again in 5 minutes', reached }]] });
    w.AutonomyRegistry.offer({ reason: 'reach' });
    btn(w, 'register').click(); await settle();
    assert.match(w.document.querySelector('#registry-offer .ob-lede').textContent, says);
    assert.equal(btn(w, 'register').textContent, 'Try again');
    assert.match(w.document.querySelector('[data-testid="registry-offer-detail"]').textContent, /try again in 5 minutes/);
  }
});

test('cancelling the unlock returns to the explanation', async () => {
  const { w, calls } = boot({ cancel: true });
  const choice = w.AutonomyRegistry.offer({ reason: 'link' });
  btn(w, 'register').click();
  await settle();
  assert.match(w.document.querySelector('#registry-offer').textContent, /Connect with the Autonomy Network relay/);
  assert.deepEqual(calls.choices, [], 'a cancelled unlock records nothing');
  btn(w, 'decline').click();
  assert.equal(await choice, 'back');
  assert.deepEqual(calls.choices, [], 'Go back after a cancelled unlock records nothing either');
});

test('a yes that failed is taken back even when the next unlock is cancelled', async () => {
  const { w, calls } = boot({ results: [[{ step: 'binding', error: 'no answer' }]], cancelFrom: 2 });
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  btn(w, 'register').click(); await settle();
  btn(w, 'register').click(); await settle();
  assert.equal(calls.opened, 2);
  assert.equal(btn(w, 'decline').textContent, 'Continue without it');
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
  assert.deepEqual(calls.choices.map((c) => c.choice), ['opted_in', 'declined']);
});

test('while it connects the button says so', async () => {
  const { w } = boot();
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  btn(w, 'register').click();
  assert.equal(btn(w, 'register').textContent, 'Connecting…');
  assert.equal(await choice, 'chosen');
});

function bootWith(answers, options) {
  const it = boot(options);
  const post = it.w.AutonomyRegistry._internals.deps.fetch;
  it.w.AutonomyRegistry._internals.deps.fetch = async (url, opts) =>
    (opts && opts.method === 'POST') || options && 'bound' in options && /registration-choice/.test(url) ? post(url, opts) : answers(url);
  const load = it.w.AutonomyRegistry._internals.deps.load;
  it.registered = [];
  it.w.AutonomyRegistry._internals.deps.load = async (p) => p !== '/static/js/ceremony/founding.js' ? load(p) : {
    registerFoundedOrganizationLater: async (args) => {
      const { seed } = await args.openRoot();
      it.registered.push([args.org, seed.length]); it.seed = seed;
      if (options && options.orgThrows) throw Object.assign(new Error('closed'), options.orgThrows);
      return { setup: options && options.orgFails ? { ready: false, failed: [{ org: args.org, step: 'registration', error: 'no' }] } : { ready: true, failed: [] } };
    } };
  return it;
}

test('saidYes is only a readable yes', async () => {
  const says = async (answer) => bootWith(answer).w.AutonomyRegistry.saidYes();
  assert.equal(await says(async () => ({ ok: true, json: async () => ({ registry: true }) })), true);
  assert.equal(await says(async () => ({ ok: true, json: async () => ({ registry: false, choice: 'declined' }) })), false);
  assert.equal(await says(async () => ({ ok: false, json: async () => ({ registry: true }) })), false);
  assert.equal(await says(async () => { throw new Error('offline'); }), false);
});

test('inviting asks when the organization is not registered, and registers it in the same unlock', async () => {
  const registered = bootWith(async (url) => { assert.match(url, /binding\?org=harbor$/); return { ok: true, status: 200 }; });
  assert.equal(await registered.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' }), true);
  assert.equal(registered.w.document.getElementById('registry-offer'), null);

  const missing = async (url) => (/org-key/.test(url) ? { ok: true, status: 200 } : { ok: false, status: 404 });
  const no = bootWith(missing);
  const declined = no.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
  await settle(); btn(no.w, 'decline').click();
  assert.equal(await declined, false);
  assert.deepEqual([no.registered, no.calls.opened], [[], 0]);

  const yes = bootWith(missing);
  const chosen = yes.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
  await settle(); btn(yes.w, 'register').click();
  assert.equal(await chosen, true);
  assert.deepEqual([yes.registered, yes.calls.opened], [[['harbor', 32]], 1]);
  assert.ok(yes.seed.every((b) => b === 0), 'the root is zeroed');

  await assert.rejects(bootWith(async () => ({ ok: false, status: 500 })).w.AutonomyRegistry
    .ensureOrganization({ org: 'harbor', reason: 'invite' }), /could not read/);
});

test('for one\'s own area the same is asked about the person, and a fault in reading asks nothing', async () => {
  const own = { org: 'personal', reason: 'link' };
  const there = bootWith(async (url) => { assert.match(url, /binding\?org=personal$/); return { ok: true, status: 200 }; });
  assert.equal(await there.w.AutonomyRegistry.ensureOrganization(own), true);
  assert.deepEqual([there.calls.opened, there.calls.choices], [0, []]);

  const missing = bootWith(async () => ({ ok: false, status: 404 }));
  const answer = missing.w.AutonomyRegistry.ensureOrganization(own);
  await settle(); btn(missing.w, 'register').click();
  assert.equal(await answer, true);
  assert.deepEqual(missing.registered, [], 'no organization is registered');

  const fault = bootWith(async () => ({ ok: false, status: 500 }));
  await assert.rejects(fault.w.AutonomyRegistry.ensureOrganization(own), /could not read whether you are registered/);
  assert.equal(fault.w.document.getElementById('registry-offer'), null, 'no Not now to press');
  assert.deepEqual(fault.calls.choices, [], 'and no answer stored');
});

test('an organization that could not be registered is a failure with Try again', async () => {
  const it = bootWith(async (url) => (/org-key/.test(url) ? { ok: true, status: 200 } : { ok: false, status: 404 }), { orgFails: true });
  const asked = it.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
  await settle(); btn(it.w, 'register').click(); await settle();
  assert.match(it.w.document.body.textContent, /Not registered yet/);
  btn(it.w, 'decline').click();
  assert.equal(await asked, false);
});

test('an organization that was refused leaves the person connected: no is never recorded for them', async () => {
  const missing = async (url) => (/org-key/.test(url) ? { ok: true, status: 200 } : { ok: false, status: 404 });
  for (const [options, says, button] of [
    [{ orgThrows: { refusal: 'no-new-organizations', reached: true } }, /^Autonomy Network isn’t taking new organizations right now\.Close$/, 'Close'],
    [{ orgThrows: { reached: true } }, /refused the registration/, 'Continue without it'], [{ orgFails: true }, /couldn’t be reached/, 'Continue without it']]) {
    const it = bootWith(missing, options);
    const asked = it.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
    await settle(); btn(it.w, 'register').click(); await settle();
    assert.match(it.w.document.querySelector('#registry-offer .ob-body').textContent, says);
    assert.equal(btn(it.w, 'decline').textContent, button);
    btn(it.w, 'decline').click();
    assert.equal(await asked, false);
    assert.deepEqual(it.calls.choices.map((c) => c.choice), ['opted_in']);
  }
  // Their own registration failed on the way to the organization's: that no is theirs.
  const own = bootWith(missing, { bound: false, results: [[{ step: 'binding', org: 'personal', error: 'closed', reason: 'no-new-organizations', reached: true }]] });
  const asked = own.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
  await settle(); btn(own.w, 'register').click(); await settle();
  assert.match(own.w.document.querySelector('#registry-offer .ob-body').textContent, /new people yet\.Go on without it$/);
  btn(own.w, 'decline').click();
  assert.equal(await asked, false);
  assert.deepEqual(own.calls.choices.map((c) => c.choice), ['opted_in', 'declined']);
});

test('whoever is connected stays so, also when their own step fails', async () => {
  for (const [bound, recorded] of [[true, ['opted_in']], ['unreadable', ['opted_in']], [false, ['opted_in', 'declined']]]) {
    const { w, calls } = boot({ bound, results: [[{ step: 'binding', org: 'personal', error: 'away', reached: false }]] });
    const choice = w.AutonomyRegistry.offer({ reason: 'invite' });
    btn(w, 'register').click(); await settle();
    btn(w, 'decline').click();
    assert.equal(await choice, 'declined', 'the caller goes on without it either way');
    assert.deepEqual(calls.choices.map((c) => c.choice), recorded);
  }
});

test('a person who is connected is not asked, and anybody else is', async () => {
  const connected = boot({ bound: true });
  assert.equal(await connected.w.AutonomyRegistry.ensurePerson({ reason: 'reach' }), true);
  assert.equal(connected.w.document.querySelector('#registry-offer'), null);
  for (const bound of [false, 'unreadable']) {
    for (const [button, answer] of [['decline', false], ['register', true]]) {
      const { w } = boot({ bound });
      const asked = w.AutonomyRegistry.ensurePerson({ reason: 'reach' });
      await settle(); btn(w, button).click();
      assert.equal(await asked, answer);
    }
  }
});

test('on a computer the organization was not created on, it says where, and asks for nothing', async () => {
  const it = bootWith(async (url) => ({ ok: false, status: 404, url }));
  const asked = it.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
  await settle();
  assert.match(it.w.document.body.textContent, /created on another of your computers/);
  assert.equal(btn(it.w, 'register'), null);
  btn(it.w, 'elsewhere-ok').click();
  assert.equal(await asked, false);
  assert.deepEqual([it.calls.opened, it.calls.choices, it.registered], [0, [], []], 'no password, no answer recorded');
  // The person's own registration doesn't need an organization's key.
  const own = bootWith(async () => ({ ok: false, status: 404 }));
  own.w.AutonomyRegistry.offer({ reason: 'computer', org: 'personal' });
  await settle();
  assert.ok(btn(own.w, 'register'));
});

function bootRegistered({ cert = 'ok', ready = true, cancel = false, unreadable = false } = {}) {
  const it = bootWith(async (url) => {
    if (/vault\/organizations/.test(url)) {
      if (unreadable) throw new Error('offline');
      return { ok: true, status: 200, json: async () => ({ organizations: [{ org: 'harbor', serve_cert: cert }] }) };
    }
    return { ok: true, status: 200 };
  }, { cancel });
  const load = it.w.AutonomyRegistry._internals.deps.load;
  it.finished = [];
  it.w.AutonomyRegistry._internals.deps.load = async (p) => p !== '/static/js/ceremony/founding.js' ? load(p) : {
    finishFoundedOrganization: async (args) => {
      it.finished.push([args.org, args.personalRootSeed.length]); it.seed = args.personalRootSeed;
      if (ready === 'throws') throw new Error('Failed to fetch');
      return ready ? { ready: true, failed: [] } : { ready: false, failed: [{ step: 'checkpoint', error: '503' }] };
    } };
  it.ask = () => it.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
  return it;
}

test('a registered organization without this computer\'s permit is finished before anything is signed', async () => {
  const fine = bootRegistered();
  assert.equal(await fine.ask(), true);
  assert.deepEqual([fine.calls.opened, fine.finished], [0, []], 'nothing is asked when all is there');
  const missing = bootRegistered({ cert: 'missing' });
  assert.equal(await missing.ask(), true);
  assert.deepEqual([missing.calls.opened, missing.finished], [1, [['harbor', 32]]]);
  assert.ok(missing.seed.every((b) => b === 0), 'the root is zeroed');
  assert.equal(await bootRegistered({ cert: 'missing', cancel: true }).ask(), false, 'cancelled: no invitation');
  const refused = bootRegistered({ cert: 'expired', ready: false });
  await assert.rejects(refused.ask(), /Nothing was signed/);
  assert.ok(refused.seed.every((b) => b === 0));
  assert.equal(await bootRegistered({ unreadable: true }).ask(), true);
  const unread = bootRegistered({ cert: 'unreadable: database is locked' });
  assert.equal(await unread.ask(), true);
  assert.equal(unread.calls.opened, 0, 'no password for a state nobody could read');
  const offline = bootRegistered({ cert: 'missing', ready: 'throws' });
  await assert.rejects(offline.ask(), (e) => /Nothing was signed/.test(e.message) && !/fetch/.test(e.message));
  assert.ok(offline.seed.every((b) => b === 0));
});

test('registered but not finished is not called unregistered', async () => {
  const it = boot({ results: [[{ step: 'checkpoint', org: 'harbor', error: '503' }]] });
  it.w.AutonomyRegistry.offer({ reason: 'invite' });
  btn(it.w, 'register').click(); await settle();
  assert.match(it.w.document.body.textContent, /Not finished yet/);
  assert.doesNotMatch(it.w.document.body.textContent.replace(/Technical detail.*/, ''), /Not registered|couldn.t be reached/);
});

test('the offer says what kept an organization from being registered, by the real registration', async () => {
  const { registerFoundedOrganizationLater } = await import('../static/js/ceremony/founding.js');
  const said = async (answer) => {
    const it = bootWith(async (url) => (/org-key/.test(url) ? { ok: true, status: 200 } : { ok: false, status: 404 }));
    const load = it.w.AutonomyRegistry._internals.deps.load;
    it.w.AutonomyRegistry._internals.deps.load = async (p) => (p.endsWith('founding.js') ? { registerFoundedOrganizationLater } : load(p));
    it.w.fetch = async () => answer;
    it.w.AutonomyRegistry.ensureOrganization({ org: 'harbor', reason: 'invite' });
    await settle(); btn(it.w, 'register').click(); await settle();
    return it.w.document.querySelector('[data-testid="registry-offer-detail"]').textContent;
  };
  const html = async () => { throw new SyntaxError('html'); };
  assert.match(await said({ ok: false, status: 502, json: html }), /This dashboard didn.t answer just now/);
  assert.match(await said({ ok: false, status: 500, json: async () => ({ error: 'x' }) }), /This dashboard didn.t answer just now/);
  assert.match(await said({ ok: false, status: 404, json: async () => ({ error: 'x' }) }), /Created on another of your computers/);
});
