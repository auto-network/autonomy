/* The one line in the header of the front page. Drives the shipped _frontPageStatus of app.js. */
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import path from 'node:path';

const here = path.dirname(fileURLToPath(import.meta.url)), app = readFileSync(path.join(here, '../static/app.js'), 'utf8');
const code = app.slice(app.indexOf('const FRONT_PAGE_COLORS'), app.indexOf("// With the front page's own row of buttons"));

function says(counts, approvals = 0) {
  const window = { Alpine: { store: () => ({ connectionLost: false }), $data: () => ({ badgeCount: approvals }) } };
  const f = new Function('window', 'navigator', 'document', code + '; return _frontPageStatus;')(window, { onLine: true }, { querySelector: () => ({}) });
  return f({ contentWindow: { SUMMARY_COUNTS: () => ({ asks: 0, working: 0, fresh: 0, trouble: 0, live: null, ...counts }) } }).map((x) => [x.text, x.go || '']);
}

test('nothing to say: all is clear, on a machine in use too', () => {
  assert.deepEqual(says({}), [['All clear', '']]);              // a page from before it could say so
  assert.deepEqual(says({ setup: false }), [['All clear', '']]);
});
test('sessions that stopped: not all is clear, after all that needs the person, and no question', () => {
  assert.deepEqual(says({ stopped: 1 }), [['1 session stopped', 'stopped']]);
  assert.deepEqual(says({ stopped: 3, asks: 1 }), [['1 question for you', 'ask'], ['3 sessions stopped', 'stopped']]);
  assert.deepEqual(says({ stopped: 1, setup: true }), [['1 session stopped', 'stopped']]);
  assert.deepEqual(says({ stopped: 0 }), [['All clear', '']]);
});
test('the set-up was left half-way: not all is clear, and a tap goes on with it', () => assert.deepEqual(says({ setup: true }), [['Set-up not finished', 'setup']]));
test('what waits for them comes first', () => {
  assert.deepEqual(says({ setup: true, asks: 1 }), [['1 question for you', 'ask']]);
  assert.deepEqual(says({ setup: true }, 2), [['2 approvals waiting', 'approvals']]);
});
