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
  a.walkOn(); assert.equal(a.walkScreen(), 'updates');
  a.walkMark('agents'); assert.equal(a.walkScreen(), 'agents');
  a.assistantReady = 'codex'; assert.equal(a.walkScreen(), 'look');
  a.walkLooked = true; assert.equal(a.walkScreen(), 'meet'); assert.deepEqual(a.walkTitle(), ['Launch', 'Auto']);
  assert.deepEqual(a.walkRows().map((r) => r.done), [true, true, true]);
  assert.ok(a.walkRows()[2].lines.includes('ChatGPT'));
  a.walkOn(); assert.equal(a.walkScreen(), 'auto');
  a.walkFirst = a.walkFirsts[0]; assert.equal(a.walkScreen(), 'first');
});

test('a page loaded anew stands where it stood', () => {
  const a = app(inside({ orgSkipped: true }));
  a.walkMark('org'); a.walkMark('updates');
  a.walkUpdates = a.walkOrg = false; a.walkBegin();
  assert.equal(a.walkScreen(), 'updates');
});

test('the question of the locked vault has its own screen, and only on the network', () => {
  const a = app(inside({ vaultRemote: '', reach: { recorded: true, mode: 'autonomy', origin: 'http://localhost:8080' } }));
  assert.equal(a.walkScreen(), 'vault'); a.walkVault = true; assert.equal(a.walkScreen(), 'vault', 'nobody is asked while a restart does not obey the answer');
  a.vaultQuestionLive = true; assert.equal(a.walkScreen(), 'lock');
  a.reach = LOCAL; assert.equal(a.walkScreen(), 'vault');
});

test('the wish goes to the first session once it runs, and only if there is one', async () => {
  const a = app(inside()), sent = [];
  global.fetch = async (url, o) => { sent.push([url, JSON.parse(o.body)]); return { ok: true }; };
  await a.walkSendWish(); assert.equal(sent.length, 0);
  a.walkWish = 'Plan a trip'; await a.walkSendWish();
  assert.deepEqual(sent, [['/api/summary/start', { org: 'personal', text: 'Plan a trip' }]]);
  // A tile is one of a kind; asked twice, after a failure, the kind stands there once.
  a.launchFirstSession = async () => {}; a.imagesChecked = true;
  await a.walkAsk('Plan a trip', 'app'); await a.walkAsk(a.walkWish, 'app'); await a.walkSendWish();
  assert.equal(sent.pop()[1].text, 'Your first app: Plan a trip'); assert.equal(a.walkWish, 'Plan a trip');
  await a.walkAsk('Water the plants'); await a.walkSendWish(); assert.equal(sent.pop()[1].text, 'Water the plants');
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
