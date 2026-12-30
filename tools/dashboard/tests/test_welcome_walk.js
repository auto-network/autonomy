// The set-up as a walk of three steps: which screen stands there, what is
// ticked, and that nothing goes back or on by itself.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (p) => fs.readFileSync(path.join(__dirname, '..', p), 'utf8');

function app(over) {
  const kept = new Map();
  global.localStorage = { getItem: (k) => (kept.has(k) ? kept.get(k) : null), setItem: (k, v) => kept.set(k, String(v)), removeItem: (k) => kept.delete(k) };
  global.location = { host: 'localhost:8080', origin: 'http://localhost:8080', hostname: 'localhost', search: '', assign() {} };
  global.window = { scrollTo() {}, addEventListener() {}, dispatchEvent() {} };
  for (const f of ['welcome-home', 'welcome-walk', 'welcome']) delete require.cache[require.resolve('../static/js/pages/' + f + '.js')];
  require('../static/js/pages/welcome-home.js');
  require('../static/js/pages/welcome-walk.js');
  const a = require('../static/js/pages/welcome.js').welcomeApp();
  a.walkTop = () => {};
  Object.assign(a, { newOrder: true, setupOpen: true }, over);
  a.walkBegin();
  return a;
}
const LOCAL = { recorded: true, mode: 'local', origin: 'http://localhost:8080' };
const inside = (over) => Object.assign({ hasIdentity: true, userName: 'Maya Chen', reach: LOCAL, vaultRemote: 'seen', hasRecovery: true, passkeysForHost: 1, waysDone: true }, over);

test('the name, the three steps, then how one connects', () => {
  const a = app();
  assert.equal(a.walkScreen(), 'you');
  a.heldName = a.userName = 'Maya Chen';
  assert.equal(a.walkScreen(), 'meet');
  assert.deepEqual(a.walkTitle(), ['Nice to meet you,', 'Maya']);
  assert.deepEqual(a.walkRows().map((r) => r.done), [false, false, false]);
  a.walkPicture = true; assert.equal(a.walkScreen(), 'picture');
  a.walkGoBack(); assert.equal(a.walkScreen(), 'meet');
  a.walkOn(); assert.equal(a.walkScreen(), 'reach');
  assert.equal(a.walkCount(), 'Step 1 of 3');
  a.walkGoBack(); assert.equal(a.walkScreen(), 'meet');
});

test('after each step the list comes back with it ticked and what was decided', () => {
  const a = app(inside());
  assert.equal(a.walkScreen(), 'meet'); assert.deepEqual(a.walkTitle(), ['Step 2', 'of 3']);
  assert.deepEqual(a.walkRows()[0].lines, ['localhost:8080']);
  a.walkOn(); assert.equal(a.walkScreen(), 'org');
  a.orgSkipped = true;
  assert.equal(a.walkScreen(), 'meet'); assert.deepEqual(a.walkTitle(), ['Step 3', 'of 3']);
  assert.deepEqual(a.walkRows()[1].lines, ['Just me for now']);
  a.goToWorkspace = async () => {};
  a.walkOn(); assert.equal(a.walkScreen(), 'agents', 'nothing about updates in between');
  a.assistantReady = 'codex'; assert.equal(a.walkScreen(), 'look');
  a.walkLooked = true; assert.equal(a.walkScreen(), 'meet'); assert.deepEqual(a.walkTitle(), ['Launch', 'Auto']);
  assert.deepEqual(a.walkRows().map((r) => r.done), [true, true, true]);
  assert.match(a.walkRows()[2].lines[0], /^ChatGPT/);
  assert.deepEqual(a.walkLine('macbook.maya-chen.home.auto.network'), ['macbook.maya-chen.', 'home.auto.network']);
  assert.deepEqual([a.walkLine('box.example.net'), a.walkLine('Just me for now')], [['box.', 'example.', 'net'], ['Just me for now']]);
});

test('a page loaded anew stands where it stood', () => {
  const a = app(inside({ orgSkipped: true }));
  a.walkMark('org'); a.walkMark('agents');
  a.walkStep3 = a.walkOrg = false; a.walkBegin();
  assert.equal(a.walkScreen(), 'agents');
});

test('the question of the locked vault has its own screen, and only on the network', () => {
  const a = app(inside({ vaultRemote: '', reach: { recorded: true, mode: 'autonomy', origin: 'http://localhost:8080' } }));
  assert.equal(a.walkScreen(), 'vault'); a.walkVault = true; assert.equal(a.walkScreen(), 'vault', 'nobody is asked while a restart does not obey the answer');
  a.vaultQuestionLive = true; assert.equal(a.walkScreen(), 'lock');
  a.reach = LOCAL; assert.equal(a.walkScreen(), 'vault');
});

test('Launch Auto finishes the set-up, starts Auto and leads to the front page, once, also when Auto cannot start', async () => {
  const went = [], asked = [], was = global.location, fetched = global.fetch; let finished = 0;
  const a = app(inside({ orgSkipped: true, assistantReady: 'claude', walkLooked: true, walkStep3: true }));
  a.recordFinished = async () => { finished += 1; };
  Object.defineProperty(global, 'location', { configurable: true, value: { host: 'localhost:8080', assign: (to) => went.push(to) } });
  global.fetch = (url, o) => { asked.push(o.method + ' ' + url + ' ' + finished); return Promise.reject(new Error('away')); };
  try { const first = a.walkOn(), again = a.walkOn(); await first; await again; } finally { global.fetch = fetched; Object.defineProperty(global, 'location', { configurable: true, value: was }); }
  assert.deepEqual([finished, asked, went], [1, ['POST /api/summary/begin 1'], ['/summary']]);
});

test('the page with the last button says whose account Auto uses', () => {
  assert.match(read('templates/partials/welcome-walk.html'), /data-testid="welcome-launch-uses" x-text="'Auto uses your ' \+ assistantLabel\(assistantReady\) \+ ' account\.'"/);
});

test('no expression of the page hands Alpine the way back itself: it would call it', () => {
  const html = read('templates/pages/welcome.html') + read('templates/partials/welcome-walk.html');
  assert.equal((html.match(/walkBack\(\)/g) || []).length, (html.match(/!!walkBack\(\)/g) || []).length);
});

test('assistants opened after the set-up keep their own sheet', () => {
  const a = app(inside({ orgSkipped: true, assistantReturn: true }));
  assert.equal(a.walkScreen(), 'sheet');
});

test('a sign-in that runs is shown again after a reload', () => {
  const a = app(inside({ orgSkipped: true, signin: { state: 'link', harness: 'claude' } }));
  assert.equal(a.walkScreen(), 'agents');
  a.assistantConnected('claude'); assert.equal(a.walkScreen(), 'meet');
});
