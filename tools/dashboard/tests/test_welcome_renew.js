// /welcome?assistant=1&renew=claude&account=<id>: one account whose sign-in
// was refused, straight to that assistant's own sign-in.
const { it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const JS = fs.readFileSync(path.resolve(__dirname, '../static/js/pages/welcome.js'), 'utf8');
const HTML = fs.readFileSync(path.resolve(__dirname, '../templates/pages/welcome.html'), 'utf8');
const view = (state, more) => ({ id: 'one', harness: 'claude', state, needs_paste: true, link: null, code: null, reason: null,
  renews: { account_id: 'acc 1', name: 'Work' }, same: null, ...more });

function page(answer) {
  const asked = [], ticks = [], went = [];
  const box = { console, window: {}, document: {}, navigator: {}, location: { assign: (to) => went.push(to) }, setTimeout,
    setInterval: (f) => { ticks.push(f); return ticks.length; }, clearInterval: () => { ticks.length = 0; },
    fetch: async (url, how) => {
      const what = `${(how && how.method) || 'GET'} ${url.replace('/api/plugins/getting_started/', '')}`;
      asked.push(how && how.body ? [what, JSON.parse(how.body)] : [what]);
      const [status, body] = answer(what);
      return { ok: status < 300, status, json: async () => body };
    } };
  vm.createContext(box);
  vm.runInContext(JS + '\nthis.app = welcomeApp();', box);
  box.app.assistantReturn = true;
  return { v: box.app, asked: () => JSON.parse(JSON.stringify(asked)), went,
    tick: async () => { for (const f of [...ticks]) f(); await new Promise((r) => setTimeout(r, 5)); } };
}

it('straight to its sign-in, for this account; nothing found here is offered', async () => {
  let state = 'starting';
  const { v, asked, went, tick } = page((what) => (what.startsWith('GET signin?') ? [200, null] : [200, view(state, state === 'connected' && { same: true })]));
  await v.goRenew('claude', 'acc 1');
  assert.deepEqual(asked(), [['GET signin?account=acc%201'], ['POST signin', { harness: 'claude', purpose: 'renew', account: 'acc 1' }]]);
  assert.deepEqual([v.assistantOpen, v.renewTitle(), v.renewName()], [true, 'Sign in to Claude', 'Work']);
  state = 'connected';
  await tick();
  assert.deepEqual([went, v.renewOther()], [['/summary'], false]);
});

it('another account came back: said, not taken for done, and another try is a new sign-in', async () => {
  let n = 0;
  const { v, asked, went, tick } = page((what) => (what.startsWith('GET signin?') ? [200, null]
    : what === 'POST signin' ? [200, view('starting', { id: 'n' + ++n })] : [200, view('connected', { same: false })]));
  await v.goRenew('claude', 'acc 1');
  await tick();
  assert.deepEqual([went, v.renewOther(), v.renewTitle()], [[], true, 'You signed in to a different account']);
  await v.signinStartOver(); await new Promise((r) => setTimeout(r, 5));
  assert.deepEqual([v.renewOther(), v.signin.id, asked().at(-1)[1].account], [false, 'n2', 'acc 1']);
});

it('where nobody can say whose it is, nothing is claimed', async () => {
  const { v, went, tick } = page((what) => (what.startsWith('GET signin?') ? [200, null] : [200, view(what === 'POST signin' ? 'starting' : 'connected')]));
  await v.goRenew('claude', 'acc 1');
  await tick();
  assert.deepEqual([went, v.renewOther()], [['/summary'], false]);
});

it('a page read anew goes on with its own; Back ends it and leads to the front page', async () => {
  const { v, asked, went } = page(() => [200, view('link', { link: 'https://claude.ai/x' })]);
  await v.goRenew('claude', 'acc 1');
  assert.deepEqual([asked().length, v.signin.id], [1, 'one']);
  await v.assistantBack();
  assert.deepEqual([asked().at(-1)[0], went], ['POST signin/one/cancel', ['/summary']]);
});

it('an account that isn’t here: the choice as without it', async () => {
  const { v } = page((what) => (what === 'POST signin' ? [404, { error: 'no such account' }] : what === 'harnesses' || what === 'GET harnesses' ? [200, { harnesses: [] }] : [200, null]));
  await v.goRenew('claude', 'gone');
  assert.deepEqual([v.renewing, v.assistantOpen, v.assistantMode, v.assistantError], [null, true, 'setup', '']);
});

it('it could not begin: the reason, and Try again', async () => {
  const { v } = page((what) => (what.startsWith('GET signin?') ? [200, null] : [429, {}]));
  await v.goRenew('claude', 'acc 1');
  assert.deepEqual([v.signin, v.assistantBusy], [null, false]);
  assert.match(v.assistantError, /^Another sign-in is open/);
  assert.match(HTML, /renewing && !signin && !assistantBusy">\s*<button data-testid="welcome-signin-again"/);
});

it('the page’s words and no others', () => {
  const at = HTML.indexOf('data-testid="welcome-renew"'), view = HTML.slice(at, HTML.indexOf('</template>', at));
  assert.deepEqual([...view.matchAll(/x-text="([^"]*)"/g)].map((m) => m[1]), ["'Account: ' + renewName()", "'Open ' + signinName()", "'Code from ' + signinName()"]);
  const other = HTML.slice(HTML.indexOf('data-testid="welcome-renew-other"')).split('</template>')[0];
  assert.deepEqual([...other.matchAll(/x-text="([^"]*)"/g)].map((m) => m[1]), ["renewName() + ' is still signed out.'"]);
  assert.doesNotMatch(HTML, /kept as an account of its own|Use the account you call/);
  assert.match(HTML, /assistant-keep" x-show="!renewing/);
  assert.equal(HTML.match(/assistantMode === 'setup' && !signin && !renewing/g).length, 2);
});

it('while it is being opened the button stands there, off; other states keep their own view', async () => {
  const { v } = page(() => [200, null]);
  v.renewing = { harness: 'claude', account: 'acc 1' };
  v.assistantBusy = true; assert.deepEqual([v.renewLink(), v.renewPastes()], [true, true]);
  for (const [state, own] of [['starting', true], ['link', true], ['preparing', false], ['waiting', false], ['expired', false], ['failed', false], ['connected', false]]) {
    v.signin = view(state); assert.equal(v.renewLink(), own, state);
  }
  v.renewing = { harness: 'codex', account: 'acc 1' };
  v.signin = view('link', { harness: 'codex', needs_paste: false, code: 'HU6W-SPTGA', link: 'https://auth.openai.com/codex/device' });
  assert.deepEqual([v.renewLink(), v.renewPastes(), v.renewTitle()], [false, false, 'Sign in to Codex']);
  assert.match(HTML, /x-if="signin && !renewOther\(\) && !renewLink\(\)"/, 'the view with its code and Copy');
});
