// The set-up's sign-in while the computer still prepares the assistants
// (seen 2026-12-24 on a fresh install: it ended in an error).
const { it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = fs.readFileSync(path.resolve(__dirname, '../static/js/pages/welcome.js'), 'utf8');
const HTML = fs.readFileSync(path.resolve(__dirname, '../templates/pages/welcome.html'), 'utf8');
const view = (state, more) => ({ id: 'one', harness: 'codex', state, link: null, code: null, reason: null, ...more });

function page(answer) {
  const asked = [], ticks = [];
  const box = { console, window: {}, document: {}, navigator: {}, location: {}, setTimeout,
    setInterval: (f) => { ticks.push(f); return ticks.length; }, clearInterval: () => { ticks.length = 0; },
    fetch: async (url, how) => {
      const what = `${(how && how.method) || 'GET'} ${url.replace('/api/plugins/getting_started/signin', '')}`;
      asked.push(what);
      const [status, body] = answer(what);
      return { ok: status < 300, status, json: async () => body };
    } };
  vm.createContext(box);
  vm.runInContext(JS + '\nthis.app = welcomeApp();', box);
  return { v: box.app, asked, tick: async () => { for (const f of [...ticks]) f(); await new Promise((r) => setTimeout(r, 5)); }, ticks };
}

it('it waits, and goes on into the sign-in by itself', async () => {
  let state = 'preparing';
  const { v, tick } = page(() => [200, view(state, state === 'link' && { link: 'https://auth.openai.com/codex/device', code: 'HU6W-SPTGA' })]);
  v.assistantPick = 'codex';
  await v.startSignin();
  assert.deepEqual([v.signin.state, v.signinOver(), v.assistantError], ['preparing', false, '']);
  await tick();
  state = 'link';
  await tick();
  assert.deepEqual([v.signin.state, v.signin.code], ['link', 'HU6W-SPTGA']);
});

it('a page opened again goes on with the one under way; without one the choice stands', async () => {
  const { v, ticks } = page(() => [200, view('preparing')]);
  await v.resumeSignin();
  assert.deepEqual([v.signin.id, v.assistantPick, v.assistantMode, ticks.length], ['one', 'codex', 'setup', 1]);
  for (const none of [[200, null], [401, { error: 'x' }]]) {
    const { v: other, ticks: t } = page(() => none);
    await other.resumeSignin();
    assert.deepEqual([other.signin, other.assistantMode, t.length], [null, 'found', 0]);
  }
});

it('after a new start of the dashboard it waits on; one that had begun is not begun again', async () => {
  const { v, asked, tick } = page((what) => (what === 'GET /one' ? [404, { error: 'no such sign-in' }] : [200, view('preparing', { id: 'two' })]));
  v.signin = view('preparing');
  v.watchSignin();
  await tick();
  assert.deepEqual([v.signin.id, v.assistantPick, asked.join()], ['two', 'codex', 'GET /one,POST ']);
  v.signin = view('link');
  await tick();
  assert.equal(asked.filter((a) => a === 'POST ').length, 1);
});

it('the sheet says it in one line, and a failed build in its own words', () => {
  assert.match(HTML, /signin\.state === 'preparing'[\s\S]{0,260}Your computer is still preparing the assistant\./);
  assert.match(HTML, /x-text="signin\.reason"/);
});
