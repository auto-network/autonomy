/* vault-lock.js: a page loaded anew goes to the unlock page's locked state
 * only when two reads agree, never when the status can't be read, never after
 * "Not now" to the same dashboard process; then only one line at the top.
 *
 *   node --test tools/dashboard/tests/vault_lock.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const here = path.dirname(fileURLToPath(import.meta.url));
const { JSDOM } = createRequire(import.meta.url)('jsdom');
const SRC = fs.readFileSync(path.join(here, '..', 'static', 'js', 'vault-lock.js'), 'utf8');

// replies: one entry per status read; a string is an unreadable answer
async function boot({ replies, pathname = '/beads', search = '?id=7', hash = '#c', notNow = null, justUnlocked = null }) {
  const dom = new JSDOM('<!doctype html><html><body></body></html>',
    { url: 'https://localhost' + pathname + search + hash, pretendToBeVisual: true });
  const win = dom.window;
  if (notNow !== null) win.localStorage.setItem('autonomy.vault.not-now', String(notNow));
  if (justUnlocked !== null) win.sessionStorage.setItem('autonomy.vault.just-unlocked', String(justUnlocked));
  const reads = [];
  const fetch = async (url) => {
    reads.push(url);
    const reply = replies[Math.min(reads.length - 1, replies.length - 1)];
    if (typeof reply === 'string') return { ok: false, status: 503, json: async () => ({}) };
    return { ok: true, json: async () => reply };
  };
  const nav = { target: null };
  const location = { pathname, search, hash, replace(t) { nav.target = t; }, assign(t) { nav.target = t; } };
  const fastTimeout = (fn) => { Promise.resolve().then(fn); return 0; };
  const run = new Function('window', 'document', 'fetch', 'location', 'localStorage', 'sessionStorage',
    'setTimeout', 'setInterval', SRC);
  run(win, win.document, fetch, location, win.localStorage, win.sessionStorage, fastTimeout, () => 0);
  // The script checks once by itself on load; let that finish, then start
  // each test from a clean slate.
  for (let i = 0; i < 20; i += 1) await new Promise((r) => setImmediate(r));
  reads.length = 0;
  nav.target = null;
  win.document.getElementById('vault-locked-line')?.remove();
  return { win, nav, reads, api: win.AutonomyVaultLock._internals, close: () => dom.window.close() };
}

const LOCKED = { pid: 7, audited_delegate_warm: false, locked: true };
const OPEN = { pid: 7, audited_delegate_warm: true, locked: false };

test('locked twice: a fresh page goes to the unlock page and comes back to the same place', async () => {
  const t = await boot({ replies: [LOCKED, LOCKED] });
  await t.api.onLoad();
  assert.equal(t.nav.target, '/unlock?next=%2Fbeads%3Fid%3D7#c');
  t.close();
});

test('locked, then warm a moment later (a hand-over): nobody is sent', async () => {
  const t = await boot({ replies: [LOCKED, OPEN] });
  await t.api.onLoad();
  assert.equal(t.nav.target, null);
  assert.equal(t.win.document.getElementById('vault-locked-line'), null);
  t.close();
});

test('an unreadable status sends nobody', async () => {
  for (const replies of [['down'], [LOCKED, 'down'], [{ pid: 7 }]]) {
    const t = await boot({ replies });
    await t.api.onLoad();
    assert.equal(t.nav.target, null, JSON.stringify(replies));
    t.close();
  }
});

test('after Not now to this process only the line shows; a restart (new pid) asks again', async () => {
  const same = await boot({ replies: [LOCKED, LOCKED], notNow: 7 });
  await same.api.onLoad();
  assert.equal(same.nav.target, null);
  assert.ok(same.win.document.querySelector('[data-testid="vault-locked-line"]'));
  same.close();
  const restarted = await boot({ replies: [{ ...LOCKED, pid: 8 }, { ...LOCKED, pid: 8 }], notNow: 7 });
  await restarted.api.onLoad();
  assert.match(restarted.nav.target, /^\/unlock\?next=/);
  restarted.close();
});

test('right after an unlock the status may lag: the line, never a loop', async () => {
  const t = await boot({ replies: [LOCKED, LOCKED], justUnlocked: Date.now() });
  await t.api.onLoad();
  assert.equal(t.nav.target, null);
  assert.ok(t.win.document.getElementById('vault-locked-line'));
  t.close();
});

test('an open page is never sent away: the poll only shows or hides the line', async () => {
  const t = await boot({ replies: [LOCKED, LOCKED, OPEN] });
  await t.api.poll();
  assert.equal(t.nav.target, null);
  assert.ok(t.win.document.getElementById('vault-locked-line'));
  await t.api.poll();
  assert.equal(t.win.document.getElementById('vault-locked-line'), null);
  t.close();
});

test('onboarding pages are left alone', async () => {
  for (const pathname of ['/welcome', '/unlock', '/network/join', '/bootstrap']) {
    const t = await boot({ replies: [LOCKED, LOCKED], pathname, search: '', hash: '' });
    await t.api.onLoad();
    assert.equal(t.nav.target, null, pathname);
    assert.equal(t.reads.length, 0, pathname);
    t.close();
  }
});
