/* vault-lock.js: a page loaded anew goes to the unlock page's locked state
 * only when two reads agree and the operator did nothing on the page
 * meanwhile, never when the status can't be read, and never after "Not now"
 * until the vault has been seen unlocked; otherwise only the notice.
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
async function boot({ replies, pathname = '/beads', search = '?id=7', hash = '#c', notNow = false, justUnlocked = null, withMedia = false }) {
  const dom = new JSDOM('<!doctype html><html><body></body></html>',
    { url: 'https://localhost' + pathname + search + hash, pretendToBeVisual: true });
  const win = dom.window;
  if (withMedia) Object.defineProperty(win.navigator, 'mediaDevices', { configurable: true,
    value: { getUserMedia: async () => ({}) } });
  if (notNow) win.localStorage.setItem('autonomy.vault.not-now', '1');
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
  const run = new Function('window', 'document', 'navigator', 'fetch', 'location', 'localStorage', 'sessionStorage',
    'setTimeout', 'setInterval', SRC);
  run(win, win.document, win.navigator, fetch, location, win.localStorage, win.sessionStorage, fastTimeout, () => 0);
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

test('after Not now only the notice shows, across hand-overs, until the vault is seen unlocked', async () => {
  const handedOver = await boot({ replies: [{ ...LOCKED, pid: 8 }, { ...LOCKED, pid: 8 }], notNow: true });
  await handedOver.api.onLoad();
  assert.equal(handedOver.nav.target, null, 'a new process, still locked: no page');
  assert.ok(handedOver.win.document.getElementById('vault-locked-line'));
  // Unlocked once, then locked again: a new time, the page comes back.
    handedOver.close();
  const later = await boot({ replies: [OPEN, LOCKED, LOCKED], notNow: true });
  await later.api.status();
  assert.equal(later.win.localStorage.getItem('autonomy.vault.not-now'), null, 'seen unlocked clears it');
  await later.api.onLoad();
  assert.match(later.nav.target, /^\/unlock\?next=/);
  later.close();
});

for (const [what, act] of [
  ['a touch', (win) => win.dispatchEvent(new win.Event('pointerdown'))],
  ['a key', (win) => win.dispatchEvent(new win.KeyboardEvent('keydown', { key: 'a' }))],
  ['a microphone', (win) => win.navigator.mediaDevices.getUserMedia({ audio: true })],
]) {
  test(`${what} during the check keeps them on the page, with the notice`, async () => {
    const t = await boot({ replies: [LOCKED, LOCKED], withMedia: true });
    act(t.win);
    await t.api.onLoad();
    assert.equal(t.nav.target, null);
    assert.ok(t.win.document.getElementById('vault-locked-line'));
    t.close();
  });
}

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
