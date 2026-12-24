/* The organization's Workspaces page where GitHub didn't answer whether a
 * repository needs a sign-in: it says that, and neither asks for a token nor
 * claims that the workspace starts.
 *
 *   node --test tools/dashboard/tests/org_settings_unchecked.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';

const { JSDOM } = createRequire(import.meta.url)('jsdom');
const SOURCE = fs.readFileSync(new URL('../static/js/org-settings.js', import.meta.url), 'utf8');

test('no answer is said as no answer', async () => {
  const w = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url: 'http://localhost/' }).window;
  w.matchMedia = () => ({ matches: false });
  w.fetch = async (url) => ({ ok: true, json: async () => (url.endsWith('/workspaces/health') ? { org: 'library',
    things: [{ kind: 'repository_unchecked', severity: 'advisory', subject: 'library/books', name: 'library/books', needed_by: ['Desk'] }],
    workspaces: [{ id: 'desk', name: 'Desk', ready: false, unresolved: 1 }] } : {}) });
  w.eval(SOURCE);
  w.AutonomyOrgSettings.open('library');
  await new Promise((r) => setTimeout(r, 10));
  const row = w.document.querySelector('.orgset-thing');
  assert.equal(row.querySelector('.orgset-thing-state').textContent, 'Couldn\u2019t be checked: GitHub didn\u2019t answer');
  assert.doesNotMatch(row.textContent, /token|runs without|Blocks/);
  assert.equal(w.document.querySelector('[data-testid="orgset-workspace-state-desk"]').textContent, '1');
});
