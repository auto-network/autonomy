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

async function page(things) {
  const w = new JSDOM('<!doctype html><body></body>', { runScripts: 'outside-only', url: 'http://localhost/' }).window;
  w.matchMedia = () => ({ matches: false });
  w.fetch = async (url) => ({ ok: true, json: async () => (url.endsWith('/workspaces/health') ? { org: 'library', things,
    workspaces: [{ id: 'desk', name: 'Desk', ready: false, unresolved: 1 }] } : {}) });
  w.eval(SOURCE);
  w.AutonomyOrgSettings.open('library');
  await new Promise((r) => setTimeout(r, 10));
  return w.document;
}
const SILENT = { kind: 'repository_unchecked', severity: 'advisory', subject: 'library/books', name: 'library/books', needed_by: ['Desk'] };
const TOKEN = { kind: 'missing_repository_credential', severity: 'blocking', subject: 'library:github.token', needed_by: ['Desk'] };
const FOLDER = { kind: 'missing_path', severity: 'advisory', subject: 'orgs/library/desk', needed_by: ['Desk'] };
const ELSEWHERE = { kind: 'unanswerable_here', severity: 'blocking', subject: '/x', needed_by: ['Desk'] };

test('no answer is said as no answer', async () => {
  const d = await page([SILENT]);
  const row = d.querySelector('.orgset-thing');
  assert.equal(row.querySelector('.orgset-thing-state').textContent, 'Couldn\u2019t be checked: GitHub didn\u2019t answer');
  assert.doesNotMatch(row.textContent, /token|runs without|Blocks/);
  assert.equal(d.querySelector('[data-testid="orgset-workspace-state-desk"]').textContent, '1');
});

test('the heading counts only what is missing, and is not there without it', async () => {
  for (const [things, said] of [
    [[SILENT], undefined], [[FOLDER], undefined], [[SILENT, FOLDER, ELSEWHERE], undefined],
    [[TOKEN], '1 thing to install on this machine'],
    [[TOKEN, { ...TOKEN, subject: 'library:door.code' }, FOLDER, SILENT], '2 things to install on this machine'],
    [[], 'Nothing to install'],
  ]) {
    const d = await page(things);
    assert.equal(d.querySelector('.orgset-things-head')?.textContent, said);
    assert.equal(d.querySelectorAll('.orgset-frame').length, said ? 1 : 0);
    assert.equal(d.querySelectorAll('.orgset-thing').length, things.length);
  }
});
