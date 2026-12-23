/* The one registration opt-in (registry-offer.js): window.AutonomyRegistry
 * .offer({reason}) explains registering, and resolves 'chosen' only when the
 * person registered and it succeeded; Not now, a cancelled unlock followed by
 * Not now, or Continue without it after a failure all resolve 'declined'. A
 * failure is one plain state with the real cause under Technical detail.
 * The answer is remembered (auto-m2op1): Register records opted_in before it
 * registers, Not now and Continue without it record declined, and a
 * cancelled unlock records nothing.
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

function boot({ results = [[]], cancel = false } = {}) {
  const dom = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url: 'http://localhost/welcome' });
  const w = dom.window;
  w.fetch = async () => ({ ok: true, status: 200, json: async () => ({}) });
  w.eval(SOURCE);
  const calls = { opened: 0, prepared: [], choices: [], order: [] };
  w.AutonomyRegistry._internals.deps.fetch = async (url, opts) => {
    assert.equal(url, '/api/network/registration-choice');
    assert.equal(opts.method, 'POST');
    const body = JSON.parse(opts.body);
    calls.choices.push(body);
    calls.order.push('choice:' + body.choice);
    return { ok: true, status: 200, json: async () => ({ ok: true }) };
  };
  let attempt = 0;
  w.AutonomyRegistry._internals.deps.load = async (p) => ({
    '/static/js/ceremony/open-root.js': { openRoot: async () => {
      calls.opened += 1;
      return cancel ? null : { seed: new Uint8Array(32), signingKey: {} };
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

test('Not now declines without registering', async () => {
  const { w, calls } = boot();
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  // What registering provides, as a screen (operator, Mac run 5), with the
  // reason it opened as the kicker; no sentence fragments.
  const screen = w.document.querySelector('#registry-offer').textContent;
  assert.match(screen, /Connect beyond this computer/);
  assert.match(screen, /To reach this dashboard from anywhere/);
  assert.equal(w.document.querySelectorAll('#registry-offer .ro-feat').length, 4);
  assert.match(screen, /End-to-end encrypted/);
  assert.doesNotMatch(screen, /It is optional|needs it\./);
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
  assert.equal(calls.opened, 0);
  assert.equal(w.document.querySelector('#registry-offer'), null);
  assert.deepEqual(calls.choices, [{ choice: 'declined', reason: 'reach' }], 'Not now is recorded');
});

test('adding another computer says why it needs auto.network', async () => {
  const { w, calls } = boot();
  const choice = w.AutonomyRegistry.offer({ reason: 'computer' });
  const screen = w.document.querySelector('#registry-offer').textContent;
  assert.match(screen, /To add another of your computers/);
  assert.match(screen, /reach each other through auto\.network, so adding one needs it/);
  btn(w, 'decline').click();
  await choice;
  assert.deepEqual(calls.choices, [{ choice: 'declined', reason: 'invite' }], 'a reason the stored choice knows');
});

test('Register runs the sign-on with the registry and resolves chosen', async () => {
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

test('Register does not run when the choice cannot be recorded', async () => {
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

test('cancelling the unlock returns to the explanation', async () => {
  const { w, calls } = boot({ cancel: true });
  const choice = w.AutonomyRegistry.offer({ reason: 'link' });
  btn(w, 'register').click();
  await settle();
  assert.match(w.document.querySelector('#registry-offer').textContent, /Connect beyond this computer/);
  assert.deepEqual(calls.choices, [], 'a cancelled unlock records nothing');
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
  assert.deepEqual(calls.choices, [{ choice: 'declined', reason: 'link' }]);
});

function bootEnsure(answer) {
  const it = boot();
  const post = it.w.AutonomyRegistry._internals.deps.fetch;
  it.reads = 0;
  it.w.AutonomyRegistry._internals.deps.fetch = async (url, opts) => {
    if (opts && opts.method === 'POST') return post(url, opts);
    it.reads += 1;
    return answer();
  };
  return it;
}

test('creating an organization asks only someone who has not said yes', async () => {
  const yes = bootEnsure(async () => ({ ok: true, json: async () => ({ ok: true, registry: true }) }));
  assert.equal(await yes.w.AutonomyRegistry.ensure({ reason: 'organization' }), true);
  assert.equal(yes.w.document.getElementById('registry-offer'), null, 'nothing is shown');

  for (const answer of [async () => ({ ok: true, json: async () => ({ ok: true, registry: false, choice: 'declined' }) }),
    async () => ({ ok: false, json: async () => ({}) }), async () => { throw new Error('offline'); }]) {
    const it = bootEnsure(answer);
    const asked = it.w.AutonomyRegistry.ensure({ reason: 'organization' });
    await settle();
    assert.match(it.w.document.body.textContent, /To create an organization/);
    btn(it.w, 'decline').click();
    assert.equal(await asked, false);
    assert.deepEqual(it.calls.choices.map((c) => [c.choice, c.reason]), [['declined', 'invite']]);
    assert.equal(it.calls.prepared.length, 0, 'nothing is registered');
  }
  const it = bootEnsure(async () => ({ ok: true, json: async () => ({ registry: false }) }));
  const asked = it.w.AutonomyRegistry.ensure({ reason: 'organization' });
  await settle();
  btn(it.w, 'register').click();
  assert.equal(await asked, true);
  assert.deepEqual(it.calls.choices.map((c) => [c.choice, c.reason]), [['opted_in', 'invite']]);
});
