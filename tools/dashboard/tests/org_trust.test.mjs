// Organization settings → Workspace access: two choices, the one that counts marked,
// and a tap shows only what was stored.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');
const SCREEN = readFileSync(new URL('../static/js/org-trust.js', import.meta.url), 'utf8');

async function open(t, ...answers) {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const { window } = dom, asked = [];
  let screen;
  window.AutonomyOrgSettings = { register: definition => { screen = definition; } };
  window.fetch = async (url, options) => {
    asked.push([options.method || 'GET', url, options.body || '']);
    const answer = answers.shift();
    return { ok: !answer.error, json: async () => answer };
  };
  window.eval(SCREEN);
  const root = await screen.render('garden & co');
  const settled = () => new Promise(r => setTimeout(r, 5));
  const on = () => [...root.querySelectorAll('button')].filter(b => b.getAttribute('aria-pressed') === 'true').map(b => b.firstChild.textContent);
  return { root, asked, on, settled, tap: async name => { root.querySelector(`[data-testid=trust-${name}]`).click(); await settled(); } };
}

test('the choice that counts is marked, and another is stored before it shows', async t => {
  const { asked, on, tap, root } = await open(t, { full: false, name: 'Garden' }, { full: true, name: 'Garden' });
  assert.deepEqual(on(), ['Sandboxed']);
  assert.match(root.textContent, /^Sandboxed.*Your sessions run in Garden’s workspaces.*Garden’s members can define/);
  await tap('sandboxed');
  assert.equal(asked.length, 1);
  await tap('full');
  assert.deepEqual(asked[1], ['PUT', '/api/orgs/garden%20%26%20co/trust', '{"full":true}']);
  assert.deepEqual(on(), ['Full trust']);
  assert.match(root.querySelector('[role=status]').textContent, /^Saved/);
});

test('what was not stored is said and changes nothing', async t => {
  const { on, tap, root } = await open(t, { full: true }, { error: 'Sign in again.' });
  await tap('sandboxed');
  assert.deepEqual(on(), ['Full trust']);
  assert.equal(root.querySelector('[role=status]').textContent, 'Sign in again.');
  assert.ok([...root.querySelectorAll('button')].every(b => !b.disabled));
});
