// A session's page when its start fails: the reason and "Start it again",
// also when it fails while the page waits (seen 2026-12-23: an empty session).
const { it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = path.resolve(__dirname, '../static/js');
const FAILED = { state: 'FAILED', start_failure: { reason: 'Its code is missing.', needs: 'secret:library:door.code', start_again: true } };

function page({ answers = [FAILED], live = false, entries = [], refusal = '' } = {}) {
  const made = {}, listeners = {}, asked = [];
  const window = {
    SessionRenderer: {}, addEventListener() {}, removeEventListener() {},
    location: { reloaded: 0, reload() { this.reloaded += 1; } },
    Autonomy: { lifecycle: { retry: async (s) => { asked.push(s.tmux_name); return refusal; } } },
  };
  const document = { addEventListener(n, cb) { (listeners[n] ||= []).push(cb); }, removeEventListener() {} };
  const Alpine = { data(n, f) { made[n] = f; }, store: () => ({ 'auto-1': { isLive: live, entries } }) };
  const fetch = async () => ({ ok: true, json: async () => (answers.length > 1 ? answers.shift() : answers[0]) });
  const box = { window, document, Alpine, fetch, console, setTimeout: (f) => setTimeout(f, 0), clearTimeout, setInterval, clearInterval };
  Object.assign(window, { document, Alpine, fetch });
  vm.createContext(box);
  vm.runInContext(fs.readFileSync(path.join(JS, 'pages/session-viewer.js'), 'utf8'), box);
  for (const cb of listeners['alpine:init'] || []) cb();
  const v = made.sessionViewerPage({});
  Object.assign(v, { sessionKey: 'auto-1', sessionId: 'auto-1', state: 'loading', _mode: 'page',
    _rebuildDisplay() {}, _scrollToBottom() {} });
  return { v, window, asked };
}

it('a start that fails while the page waits shows its reason, after the clean-up', async () => {
  const { v } = page({ live: true, answers: [{ state: 'STOPPING', start_failure: null }, FAILED] });
  await v._launchChanged(false);
  assert.deepEqual([v.state, v.errorMsg, v.errorSecret, v.errorAgain], ['error', 'Its code is missing.', 'library:door.code', true]);
});

it('a start that worked opens as before', async () => {
  for (const how of [{ live: true, answers: [{ state: 'ACTIVE', start_failure: null }] }, { entries: [{}] }, { answers: [{ state: 'ENDED', start_failure: null }] }]) {
    const { v } = page(how);
    await v._launchChanged(false);
    assert.equal(v.state, 'ready');
  }
  const { v } = page();
  await v._launchChanged(true);
  assert.equal(v.state, 'loading');
});

it('Start it again tries the same session and reads the page anew; a refusal is said', async () => {
  let { v, window, asked } = page();
  await Promise.all([v.startAgain(), v.startAgain()]);
  assert.deepEqual([asked.join(), window.location.reloaded], ['auto-1', 1]);
  ({ v, window, asked } = page({ refusal: 'The note is gone.' }));
  await v.startAgain();
  assert.deepEqual([v.againSaid, v.againBusy, window.location.reloaded], ['The note is gone.', false, 0]);
});

it('no button where the choices are unknown, nor for a session of another computer', async () => {
  const { v } = page();
  v._showNotStarted({ ...FAILED.start_failure, start_again: false }, '', 'test');
  assert.equal(v.errorAgain, false);
  v.sessionId = 'auto-1@Attic';
  v._showNotStarted(FAILED.start_failure, '', 'test');
  assert.equal(v.errorAgain, false);
});

it('once the secret is stored the page says so, and only for that one', () => {
  const { v } = page();
  v._showNotStarted(FAILED.start_failure, '', 'test');
  for (const other of ['', undefined, 'library:till.code']) v.secretStored(other);
  assert.deepEqual([v.errorMsg, v.errorSecret], ['Its code is missing.', 'library:door.code']);
  v.secretStored('library:door.code');
  assert.deepEqual([v.errorMsg, v.errorSecret, v.errorAgain], ['It’s added. Start the session again.', '', true]);
});
