/* The organization's Workspaces page: a secret the person can add has its
 * button there, and the page looks again once it is stored (auto-0t4on: on
 * 23 December 2026 it named six things and nothing could be pressed).
 *
 *   node --test tools/dashboard/tests/org_settings_workspaces.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';

const { JSDOM } = createRequire(import.meta.url)('jsdom');
const SOURCE = fs.readFileSync(new URL('../static/js/org-settings.js', import.meta.url), 'utf8');

const TOKEN = {
  kind: 'missing_repository_credential', severity: 'blocking', subject: 'library:github.token', name: 'library/books',
  help: "Seal 'library:github.token' at the audited tier: graph vault request github.token", needed_by: ['Desk', 'Shelves'],
  add: { entry: 'library:github.token', title: 'GitHub token' },
};
const FOLDER = { kind: 'missing_path', severity: 'advisory', subject: 'orgs/library/desk', needed_by: ['Desk'] };

async function page(things, openSecret = async () => 1) {
  const w = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url: 'http://localhost/' }).window;
  const seen = { asked: [], loads: 0, things };
  w.matchMedia = () => ({ matches: false });
  w.fetch = async (url) => {
    if (url.endsWith('/workspaces/health')) seen.loads += 1;
    return { ok: true, json: async () => (url.endsWith('/workspaces/health')
      ? { org: 'library', things: seen.things, workspaces: [{ id: 'desk', name: 'Desk', ready: !seen.things.length, unresolved: seen.things.length }] }
      : {}) };
  };
  w.AutonomyOnboarding = { openSecret: async (entry) => { seen.asked.push(entry); return openSecret(entry); } };
  w.eval(SOURCE);
  w.AutonomyOrgSettings.open('library');
  const settle = () => new Promise((r) => setTimeout(r, 10));
  await settle();
  return { w, seen, settle, buttons: () => [...w.document.querySelectorAll('[data-testid^="orgset-add-"]')],
    stored: (entry) => w.dispatchEvent(new w.CustomEvent('onboarding-secrets:done', { detail: { stored: entry } })) };
}

test('the secret has a button for exactly that one, and no command; the rest has none', async () => {
  const { w, seen, buttons } = await page([TOKEN, FOLDER]);
  assert.deepEqual(buttons().map((b) => b.textContent), ['Add it now']);
  const row = buttons()[0].closest('.orgset-thing');
  assert.match(row.textContent, /your \u201cGitHub token\u201d/);
  assert.doesNotMatch(w.document.body.textContent, /graph vault/);
  buttons()[0].click();
  assert.deepEqual(seen.asked, ['library:github.token']);
});

test('once it is stored the page looks again and the row goes; closing the step unstored changes nothing', async () => {
  const { w, seen, settle, stored, buttons } = await page([TOKEN]);
  stored('');
  await settle();
  assert.equal(seen.loads, 1);
  seen.things = [];
  stored('library:github.token');
  await settle();
  assert.deepEqual([seen.loads, buttons().length], [2, 0]);
  assert.equal(w.document.querySelector('[data-testid="orgset-workspace-state-desk"]').textContent, '✓');
  w.AutonomyOrgSettings.close();
  stored('library:github.token');
  await settle();
  assert.equal(seen.loads, 2, 'a closed page asks for nothing');
});

test('a step that cannot open says why beside the button', async () => {
  const { w, settle, buttons } = await page([TOKEN], async () => { throw new Error('Library doesn’t say how.'); });
  buttons()[0].click();
  await settle();
  assert.match(w.document.querySelector('.orgset-thing [role="alert"]').textContent, /doesn’t say how/);
});
