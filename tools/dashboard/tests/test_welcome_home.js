// Step 1 of the set-up: how one connects to the dashboard, one screen at a
// time, and the address on the network.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const read = (p) => fs.readFileSync(path.join(__dirname, '..', p), 'utf8');
const page = read('templates/partials/welcome-walk.html');
const ALL = ['home.auto.network', 'share.auto.network', 'home.uni.lat', 'share.uni.lat', 'home.taplink.net', 'share.taplink.net'];

function app(over) {
  global.window = global.window || { scrollTo() {}, location: {} };
  delete require.cache[require.resolve('../static/js/pages/welcome-home.js')];
  delete require.cache[require.resolve('../static/js/pages/welcome-walk.js')];
  delete require.cache[require.resolve('../static/js/pages/welcome.js')];
  require('../static/js/pages/welcome-home.js');
  require('../static/js/pages/welcome-walk.js');
  const a = require('../static/js/pages/welcome.js').welcomeApp();
  a.walkTop = () => {};
  a.checkReachName = function () { this.reachNameCheck = { state: 'free' }; };
  return Object.assign(a, { newOrder: true, heldName: 'Maya Chen' }, over);
}

test('until the domains are known the page waits, and no screen changes under a finger', async () => {
  const a = app(); let go;
  a.loadNames = () => new Promise((r) => { go = r; });
  const tapped = a.homeWay('autonomy');
  assert.equal(a.homeScreen(), 'wait');
  a.names = { state: 'ready', domains: ALL, mine: null }; go(); await tapped;
  assert.equal(a.homeScreen(), 'address');
});

test('it begins with home where the network has it, and with what there is otherwise', async () => {
  const a = app({ names: { domains: ['serve.auto.network'].concat(ALL) } });
  await a.homeWay('autonomy'); assert.equal(a.reachEnding(), 'home.auto.network');
  a.chooseEnding('share.uni.lat'); await a.homeWay('autonomy'); assert.equal(a.reachEnding(), 'share.uni.lat', 'a choice stays');
  const b = app({ names: { domains: ['serve.auto.network'] } });
  await b.homeWay('autonomy'); assert.equal(b.reachEnding(), 'serve.auto.network');
  assert.equal(b.homeParts().map((p) => p.text).join('.').endsWith('.serve.auto.network'), true);
  assert.match(page, /class="wk-under" x-show="reachEndings\(\)\.length > 1"/, 'one ending is no choice');
});

test('the address is the computer, the name, the subdomain and the domain, and the edited part is lit', () => {
  const a = app({ reachChoice: 'autonomy', names: { domains: ALL }, reachName: 'Maya-Chen', reachMachine: 'studio', homeFocus: 'word' });
  const text = () => a.homeParts().map((p) => p.text).join('.');
  assert.equal(text(), 'studio.maya-chen.home.auto.network');
  assert.deepEqual(a.homeParts().filter((p) => p.on).map((p) => p.id), ['word']);
  a.chooseEnding('share.' + a.homeBase()); assert.equal(text(), 'studio.maya-chen.share.auto.network');
  a.chooseEnding(a.homeEnding('uni.lat')); assert.equal(text(), 'studio.maya-chen.share.uni.lat', 'the word stays with another domain');
  a.reachName = ''; assert.equal(a.homeParts()[1].none, true);
});

test('what is known of the name stands with the address, and nothing where nothing is known', () => {
  const a = app({ reachChoice: 'autonomy', names: { domains: ALL }, reachName: 'maya-chen' });
  a.reachNameCheck = { state: 'not_asked' }; assert.equal(a.homeSays(), 'Public');
  a.reachNameCheck = { state: 'free' }; assert.equal(a.homeSays(), 'Available · Public');
  a.reachNameCheck = { state: 'taken' }; assert.equal(a.homeSays(), 'Name taken'); assert.equal(a.homeTone(), 'bad');
});

test('Premium shows what it gives and sells nothing; both ways lead back to a free address', () => {
  const a = app({ reachChoice: 'autonomy', names: { domains: ALL }, reachName: 'maya-chen' });
  a.homeTab('premium'); assert.equal(a.homeScreen(), 'premium');
  a.homePanel = 'later'; assert.equal(a.homeScreen(), 'later');
  a.homeFree(); assert.equal(a.homeScreen(), 'address'); assert.equal(a.homeKind, 'free');
  a.homeTab('own'); assert.equal(a.homeScreen(), 'address'); assert.equal(a.homeKind, 'own');
  assert.equal(a.reachEnding(), 'home.auto.network', 'the free address is untouched');
});

test('the other two ways are one screen each, and the trail leads back unless something is being made', () => {
  const a = app();
  a.homeWay('tailscale'); assert.equal(a.homeScreen(), 'vpn');
  a.reachBusy = true; a.homeBack(); assert.equal(a.homeScreen(), 'vpn');
  a.reachBusy = false; a.homeBack(); assert.equal(a.homeScreen(), 'way');
  a.homeWay('local'); assert.equal(a.homeScreen(), 'local');
});

test('the settled words stand as they are', () => {
  for (const words of [
    'Your agentic operating system is now ready.',
    'Direct a team of superintelligent agents, powered by your existing Claude, ChatGPT and Grok subscriptions.',
    'A knowledge graph learns your styles and preferences, so agents work the way you want, every time.',
    'Autonomy runs on your own devices, not in the cloud. You host the service, and you hold all the keys.',
    'Autonomy is an open platform that your agents can customize and grow to meet your every need.',
    'Just a few quick steps to get online.',
    'Choose how you will securely access your agents and your data from anywhere.',
    'Use a public address to reach your dashboard, which also lets you connect, share, and publish content online directly from your own devices.',
    'Use a private VPN to connect to your agents. Only devices joined on your private network can access your dashboard. Some sharing and publishing features are disabled.',
    'Your Autonomy Dashboard will operate entirely offline and cannot be accessed remotely. Combine with local inference for top secret projects and research.',
    'Custom domains can also be set up at any time later.',
  ]) assert.ok(page.includes(words), words);
});

test('one\u2019s own domain: name, piece and domain make the address, and the records are named as a provider wants them', () => {
  const a = app({ reachChoice: 'autonomy', names: { domains: ALL }, reachName: 'maya', reachMachine: 'studio', homeKind: 'own' });
  a.reachMachineCheck = { ok: true, label: 'studio' };
  assert.equal(a.reachCanSubmit(), false, 'no domain yet');
  assert.equal(a.homeParts()[3].none, true);
  a.homeOwn = 'https://Example.co.uk/'; assert.equal(a.reachCanSubmit(), true);
  assert.equal(a.homeParts().map((p) => p.text).join('.'), 'studio.maya.home.example.co.uk');
  assert.equal(a.homeOwnDomain(), 'maya.home.example.co.uk');
  assert.equal(a.homeOwnRoot(), 'example.co.uk'); assert.equal(a.homeRecordName(), 'maya.home');
  a.homeOwn = 'lab.example.com'; assert.equal(a.homeRecordName(), 'maya.home.lab');
  a.homeOwn = 'not a domain'; assert.equal(a.reachCanSubmit(), false);
});

test('the records are asked for until they are there, and nothing is published before', async () => {
  const kept = new Map(), sent = [];
  global.localStorage = { getItem: (k) => (kept.has(k) ? kept.get(k) : null), setItem: (k, v) => kept.set(k, v), removeItem: (k) => kept.delete(k) };
  global.location = { host: 'localhost:8080' };
  global.window.dispatchEvent = () => {}; global.Event = global.Event || class {};
  const a = app({ newOrder: false, hasIdentity: true, reachRegistered: true, reachChoice: 'autonomy', names: { domains: ALL }, reachName: 'maya', reachMachine: 'studio', homeKind: 'own', homeOwn: 'example.com' });
  a.reachMachineCheck = { ok: true, label: 'studio' };
  a.startReachPolling = () => {};
  let state = 'waiting', refused = '';
  global.fetch = async (url, o) => { sent.push([url, o && o.body && JSON.parse(o.body)]);
    if (refused && /publish/.test(url)) return { ok: false, status: 409, json: async () => ({ ok: false, error: refused }) };
    return { ok: true, json: async () => (/own-domain/.test(url) ? { domain: 'maya.home.example.com', records: [], state } : { ok: true, remote_access: { mode: 'local' } }) }; };
  await a.submitReach();
  assert.equal(a.homeScreen(), 'dns'); assert.equal(sent.length, 0);
  await a.homeLookForRecords(); assert.ok(a.homeRecordsAgain, 'asked again'); assert.equal(kept.size, 1);
  await a.submitReach(); assert.equal(sent.filter((x) => /publish/.test(x[0])).length, 0);
  state = 'unknown'; await a.homeLookForRecords(); assert.match(a.homeRecordsSay(), /Couldn.t reach/, 'no answer is not "not there yet"');
  state = 'waiting'; await a.homeLookForRecords(); assert.match(a.homeRecordsSay(), /^Checking/);
  state = 'found'; await a.homeLookForRecords(); assert.equal(a.homeRecordsAgain, null); assert.equal(a.homeRecordsSay(), 'Records found');
  refused = 'zone_owned_elsewhere'; state = 'owned_elsewhere'; await a.submitReach();
  assert.equal(a.homeScreen(), 'dns'); assert.equal(a.reachBusy, false); assert.match(sent[sent.length - 1][0], /own-domain/, 'lost meanwhile: the records are looked for again');
  await new Promise((r) => setTimeout(r, 5)); assert.match(a.homeRecordsSay(), /already in use/);
  refused = ''; state = 'found'; await a.homeLookForRecords();
  await a.submitReach();
  assert.deepEqual(sent[sent.length - 1], ['/api/network/remote-access/publish', { mode: 'autonomy', app_label: 'studio', own_domain: 'maya.home.example.com' }]);
  assert.equal(kept.size, 0);
});

test('a page loaded anew stands at the records again, and going back forgets them', () => {
  global.localStorage = { getItem: () => JSON.stringify(['maya', 'home', 'example.com', 'studio']), setItem() {}, removeItem() { this.gone = true; } };
  global.location = { host: 'localhost:8080' };
  const a = app(); a.checkReachMachine = () => {};
  a.homeTakeUpOwn(); assert.equal(a.homeScreen(), 'dns'); assert.equal(a.homeOwnDomain(), 'maya.home.example.com');
  a.homeBack(); assert.equal(a.homeScreen(), 'way'); assert.equal(global.localStorage.gone, true);
});

test('the records are asked for ten minutes at most, and not while nobody looks', async () => {
  global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} }; global.location = { host: 'localhost:8080' };
  const a = app({ reachChoice: 'autonomy', reachName: 'maya', homeKind: 'own', homeOwn: 'example.com', homePanel: 'dns' }), wait = global.setTimeout;
  let asked = 0, waits = [];
  global.fetch = async () => { asked += 1; return { ok: true, json: async () => ({ domain: a.homeOwnDomain(), records: [], state: 'waiting' }) }; };
  global.setTimeout = (f, ms) => { waits.push(ms); return 1; };
  try {
    for (let i = 0; i < 20; i++) await a.homeLookForRecords();
    assert.equal(asked, 20); assert.equal(waits.length, 19); assert.ok(waits.every((ms) => ms === 30000)); assert.equal(a.homeRecordsStopped(), true);
    await a.homeCheckAgain(); assert.equal(a.homeRecordsStopped(), false); assert.equal(asked, 21);
    let seen; global.document = { visibilityState: 'hidden', addEventListener: (_n, f) => { seen = f; } };
    await a.homeLookForRecords(); assert.equal(asked, 21, 'hidden: nothing is asked');
    global.document.visibilityState = 'visible'; seen(); assert.equal(asked, 22);
    a.homePanel = ''; await new Promise((r) => wait(r, 5));          // it asks no more once the page is left
  } finally { global.setTimeout = wait; delete global.document; }
});

test('the address is two halves: computer and account, then subdomain and domain; the fields stand in that order, in the same colours', () => {
  const a = app({ reachChoice: 'autonomy', names: { domains: ALL }, reachName: 'robin-vale', reachMachine: 'studio' });
  assert.deepEqual(a.homeHalves().map((h) => h.map((p) => p.text)), [['studio', 'robin-vale'], ['home', 'auto.network']]);
  a.reachSummary = () => 'https://studio.robin-vale.home.example.co.uk/'; a.reach = { mode: 'autonomy' };
  assert.deepEqual(a.walkAddress().map((h) => h.map((p) => p.text)), [['studio', 'robin-vale'], ['home', 'example.co.uk']]);
  a.reachSummary = () => 'http://localhost:8080'; a.reach = { mode: 'local' }; assert.deepEqual(a.walkAddress(), [[{ id: 'machine', text: 'localhost:8080' }]]);
  for (const pre of ['reach', 'own']) {
    const labels = [...page.matchAll(new RegExp(`for="welcome-${pre}-(machine|name|word|base|domain)" class="wk-p-(\\w+)">([^<]+)<`, 'g'))].map((m) => [m[2], m[3]]);
    assert.deepEqual(labels, [['machine', 'Computer name'], ['name', 'Account name'], ['word', 'Subdomain'], ['base', pre === 'own' ? 'Your domain' : 'Domain']]);
  }
});

test('both names are proposed: long enough for an address, and another one where it is taken', async () => {
  const a = app(); a.reachMachine = 'studio';
  assert.equal(a.reachNameFit('robin-vale'), 'robin-vale'); assert.equal(a.reachNameFit('ada'), 'ada-studio'); assert.equal(a.reachNameFit(''), '');
  a.reachMachine = ''; assert.equal(a.reachNameFit('ada'), 'ada-computer');
  const b = app({ names: { domains: ALL }, reachName: 'robin-vale' }), asked = [], wait = global.setTimeout;
  b.askReachName = async (n) => { asked.push(n); return { state: n === 'robin-vale3' ? 'free' : 'taken' }; };
  global.setTimeout = (f) => wait(f, 0);
  try { await b.reachNextFree('robin-vale'); } finally { global.setTimeout = wait; }
  assert.deepEqual(asked, ['robin-vale2', 'robin-vale3']); assert.equal(b.reachFreeName, 'robin-vale3');
  b.useFreeName(); assert.equal(b.reachName, 'robin-vale3'); assert.equal(b.reachFreeName, '');
});

test('without an answer the page asks again and goes on by itself; it never shows an address made of nothing', async () => {
  const a = app(); let tries = 0; a.later = (f) => setImmediate(f);
  a.loadNames = async function () { tries += 1; if (tries === 4) this.names = { domains: ALL }; };
  const going = a.homeWay('autonomy'); assert.equal(a.homeScreen(), 'wait'); await going;
  assert.equal(tries, 4); assert.equal(a.homeScreen(), 'address');
});

test('the top stays as it is: one arrow, which leads back one step', () => {
  assert.doesNotMatch(page, /wk-trail/);
  const a = app({ reachChoice: 'autonomy', names: { domains: ALL } });
  a.homePanel = 'dns'; a.homeStepBack(); assert.equal(a.homeScreen(), 'address'); a.homeStepBack(); assert.equal(a.homeScreen(), 'way');
  assert.match(read('static/js/pages/welcome-walk.js'), /reach: this\.homeScreen\(\) !== 'way' \? function \(\) \{ self\.homeStepBack\(\); \}/);
});

test('a press the dashboard never answered goes on by itself when it is back, and only at the same choice', async () => {
  let back = null; const lost = { ask: async () => false, unanswered: () => 'x', whenBack: (f) => { back = f; } };
  window.AutonomyLine = lost;
  try {
    const a = app({ reachChoice: 'local' }); let again = 0; a.submitReach = () => { again += 1; };
    await a.reachFailed(new TypeError('Failed to fetch')); assert.equal(a.reachError, ''); back(); assert.equal(again, 1);
    await a.reachFailed(new TypeError('Failed to fetch')); a.reachChoice = ''; back(); assert.equal(again, 1);
    await a.reachFailed(new Error('Name taken\nChoose another name')); assert.ok(a.reachError);
  } finally { delete window.AutonomyLine; }
});

test('a page loaded anew at the address begins with home as well, and a choice stays', async () => {
  const was = global.fetch; global.fetch = async () => ({ ok: true, json: async () => ({ state: 'not_asked', suggested: 'maya-chen', domains: ['serve.auto.network'].concat(ALL) }) });
  try {
    const a = app({ reachChoice: 'autonomy', userName: 'Maya Chen' }); await a.loadNames();
    assert.equal(a.homeScreen(), 'address'); assert.equal(a.reachEnding(), 'home.auto.network');
    a.chooseEnding('share.uni.lat'); await a.loadNames(); assert.equal(a.reachEnding(), 'share.uni.lat');
  } finally { global.fetch = was; }
});

test('a page loaded anew keeps the address as it was chosen and typed; a subdomain that is gone gives way to home', async () => {
  const was = [global.fetch, global.localStorage], store = new Map(); let offered = ['serve.auto.network'].concat(ALL);
  global.localStorage = { getItem: (k) => (store.has(k) ? store.get(k) : null), setItem: (k, v) => store.set(k, v), removeItem: (k) => store.delete(k) };
  global.fetch = async () => ({ ok: true, json: async () => ({ state: 'not_asked', suggested: 'maya-chen', machine: 'studio', domains: offered }) });
  const open = async () => { const a = app({ heldName: '' }); a.takeUpBegun(); await a.loadNames(); return a; };
  const stands = (a) => [a.reachMachine, a.reachName, a.reachEnding()];
  try {
    const a = app({ reachChoice: 'autonomy' }); await a.loadNames();
    a.chooseEnding('share.uni.lat'); assert.deepEqual(stands(await open()), ['studio', 'maya-chen', 'share.uni.lat']);
    a.reachName = 'maya-shop'; a.reachNameTyped = true; a.reachMachine = 'atelier'; a.reachMachineTyped = true; a.keepBegun();
    assert.deepEqual(stands(await open()), ['atelier', 'maya-shop', 'share.uni.lat']);
    offered = ['serve.auto.network', 'home.auto.network'];
    assert.deepEqual(stands(await open()), ['atelier', 'maya-shop', 'home.auto.network']);
  } finally { [global.fetch, global.localStorage] = was; }
});
