/* The one registration opt-in (registry-offer.js): window.AutonomyRegistry
 * .offer({reason}) explains registering, and resolves 'chosen' only when the
 * person registered and it succeeded; Not now, a cancelled unlock followed by
 * Not now, or Continue without it after a failure all resolve 'declined'. A
 * failure is one plain state with the real cause under Technical detail.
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
  const calls = { opened: 0, prepared: [] };
  let attempt = 0;
  w.AutonomyRegistry._internals.deps.load = async (p) => ({
    '/static/js/ceremony/open-root.js': { openRoot: async () => {
      calls.opened += 1;
      return cancel ? null : { seed: new Uint8Array(32), signingKey: {} };
    } },
    '/static/js/ceremony/signon-phases.js': {
      fetchPreparation: async () => ({}),
      prepareSignon: async (seed, enc, session, opts) => { calls.prepared.push(opts); return {}; },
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
  assert.match(w.document.querySelector('#registry-offer').textContent, /optional/i);
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
  assert.equal(calls.opened, 0);
  assert.equal(w.document.querySelector('#registry-offer'), null);
});

test('Register runs the sign-on with the registry and resolves chosen', async () => {
  const { w, calls } = boot({ results: [[]] });
  const choice = w.AutonomyRegistry.offer({ reason: 'reach' });
  btn(w, 'register').click();
  assert.equal(await choice, 'chosen');
  assert.equal(calls.opened, 1);
  assert.deepEqual(calls.prepared, [undefined], 'a full sign-on, not the local mode');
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
});

test('cancelling the unlock returns to the explanation', async () => {
  const { w } = boot({ cancel: true });
  const choice = w.AutonomyRegistry.offer({ reason: 'link' });
  btn(w, 'register').click();
  await settle();
  assert.match(w.document.querySelector('#registry-offer').textContent, /Register with auto.network\?/);
  btn(w, 'decline').click();
  assert.equal(await choice, 'declined');
});
