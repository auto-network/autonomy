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
  a.reachNameCheck = { state: 'not_asked' }; assert.equal(a.homeSays(), '');
  a.reachNameCheck = { state: 'free' }; assert.equal(a.homeSays(), 'Available');
  a.reachNameCheck = { state: 'taken' }; assert.equal(a.homeSays(), 'Taken. Try another.'); assert.equal(a.homeTone(), 'bad');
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
    'Custom domains are freely supported and can be set up once Autonomy is fully installed.',
  ]) assert.ok(page.includes(words), words);
});
