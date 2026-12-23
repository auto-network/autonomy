/* Creating an organization registers it at auto.network, so the page asks
 * first when the person has not said yes; Not now leaves it as it was. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';

const require = createRequire(import.meta.url);
const { JSDOM } = require('jsdom');
const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

async function page({ yes, fail } = {}) {
  const dom = new JSDOM('<!doctype html><body></body>', { url: 'http://localhost/welcome' });
  global.window = dom.window; global.document = dom.window.document; global.Event = dom.window.Event;
  const said = { yes }; const asked = []; const created = [];
  dom.window.AutonomyRegistry = { ensure: async (o) => { asked.push(o.reason); return said.yes; } };
  const file = require.resolve('../static/js/create-org.js');
  delete require.cache[file];
  require(file);
  dom.window.AutonomyCreateOrg.open({ entry: 'onboarding', ceremony: {
    openRoot: async () => null,
    createOrganization: async (args) => {
      created.push(args.resume);
      if (fail && created.length === 1) throw Object.assign(new Error('stopped'), { founding: { kept: true }, progress: { succeeded: ['registry'], failed: { error: 'x' } } });
      return { org: { id: 'x', slug: args.slug }, setup: { ready: true } };
    },
  } });
  await settle();
  const name = document.getElementById('create-org-name');
  name.value = 'Maple Street';
  name.dispatchEvent(new dom.window.Event('input', { bubbles: true }));
  return { said, asked, created, submit: async () => { document.getElementById('create-org-submit').click(); await settle(); } };
}

test('Not now creates nothing and leaves the page ready to go on', async () => {
  const p = await page({ yes: false });
  await p.submit();
  assert.deepEqual(p.asked, ['organization']);
  assert.deepEqual(p.created, []);
  const button = document.getElementById('create-org-submit');
  assert.equal(button.disabled, false);
  assert.equal(button.textContent, 'Create organization');
  assert.equal(document.getElementById('create-org-name').value, 'Maple Street');
  p.said.yes = true;
  await p.submit();
  assert.equal(p.created.length, 1, 'a later yes creates it');
});

test('a creation that was registered and stopped resumes without asking again', async () => {
  const p = await page({ yes: true, fail: true });
  await p.submit();
  p.said.yes = false;
  await p.submit();
  assert.deepEqual(p.asked, ['organization']);
  assert.deepEqual(p.created, [null, { kept: true }]);
});
