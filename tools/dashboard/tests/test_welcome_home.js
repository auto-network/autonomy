/** "Let's find your dashboard a home": one choice on each screen, and the trail
 * back, through the real welcomeApp(). */
const { it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { runInThisContext } = require('node:vm');

const read = (p) => fs.readFileSync(path.join(__dirname, '..', p), 'utf8');
const WORDS = ['serve', 'home', 'build'], DOMAINS = ['auto.example', 'uni.example', 'tap.example'];
const ALL = DOMAINS.flatMap((d) => WORDS.map((w) => w + '.' + d));

function page({ domains = ALL, mine = null } = {}) {
  global.window = {};
  global.location = { hostname: 'localhost', search: '', hash: '' };
  runInThisContext(read('static/js/pages/welcome-home.js'));
  delete require.cache[require.resolve('../static/js/pages/welcome.js')];
  const p = require('../static/js/pages/welcome.js').welcomeApp();
  p.checkReachName = () => {};
  p.names = { state: 'not_asked', domains, mine };
  p.reachName = 'maya-chen'; p.reachMachine = 'studio';
  return p;
}
const at = (p) => [p.homeScreen(), p.homeTrail().map((t) => t.label).join(' > ')];

it('the network, a domain, the name: each choice joins the trail, and a tap on it leads back there', () => {
  const p = page();
  assert.deepEqual([...at(p), p.homeTitle()], ['way', '', 'Let\u2019s find your dashboard a home']);
  p.homeWay('autonomy');
  assert.deepEqual([...at(p), p.homeTitle(), p.homeExample()], ['kind', 'Autonomy Network', 'What kind of address?', 'maya-chen.home.auto.example']);
  p.homeKind = 'premium'; assert.equal(p.homeExample(), 'maya-chen.uni.example');
  p.homeKind = 'custom'; assert.equal(p.homeExample(), 'home.your-domain.com');
  p.homeKindChosen();                       // looked at Custom: it goes on with a free address
  assert.deepEqual(at(p), ['domain', 'Autonomy Network > Free']);
  assert.deepEqual(p.homeBases(), DOMAINS);
  assert.equal(p.homeEnding('uni.example'), 'home.uni.example', 'home stands there first');
  p.homeDomain('uni.example');
  assert.deepEqual([...at(p), p.homeWords(), p.reachNameAddress()], ['name', 'Autonomy Network > Free > uni.example', WORDS, 'studio.maya-chen.home.uni.example']);
  assert.deepEqual(p.homeAddressParts(), ['studio.', 'maya-chen.', 'home.', 'uni.example'], 'no line breaks inside a domain');
  p.chooseEnding('build.uni.example');
  p.homeBack('domain');
  assert.deepEqual(at(p), ['domain', 'Autonomy Network > Free']);
  p.homeDomain('tap.example');
  assert.equal(p.reachNameAddress(), 'studio.maya-chen.build.tap.example', 'the word chosen before goes along');
  p.homeBack('kind');
  assert.deepEqual(at(p), ['kind', 'Autonomy Network']);
  p.homeBack('way');
  assert.deepEqual([...at(p), p.reachChoice], ['way', '', '']);
});

it('the other two ways are one screen each', () => {
  const p = page();
  p.homeWay('tailscale');
  assert.deepEqual(at(p), ['vpn', 'Tailscale / Private VPN']);
  p.homeBack('way'); p.homeWay('local');
  assert.deepEqual([...at(p), p.reachCanSubmit()], ['local', 'Local machine only', true]);
});

it('nothing is asked where there is nothing to choose: one domain, or a name they have already', () => {
  for (const [names, end] of [[{ domains: ['serve.auto.example'] }, 'serve.auto.example'], [{ mine: 'maya-chen' }, 'serve.auto.example']]) {
    const p = page(names);
    p.homeWay('autonomy'); if (!names.mine) p.homeKindChosen();
    assert.deepEqual([p.homeScreen(), p.reachEnding()], ['name', end]);
    p.homeBack('domain');
    assert.equal(p.homeScreen(), 'name');
  }
});

it('until the domains are known the page waits, and no screen changes under a finger', async () => {
  const p = page();
  p.names = null;
  let answered; p.loadNames = () => new Promise((done) => { answered = (names) => { p.names = names; done(); }; });
  p.homeWay('autonomy'); const chosen = p.homeKindChosen();
  assert.deepEqual([...at(p), p.homeTitle()], ['wait', 'Autonomy Network > Free', 'Which domain?']);
  answered({ state: 'not_asked', domains: ALL, mine: null }); await chosen;
  assert.equal(p.homeScreen(), 'domain');
  // No answer at all: on with what is known, never waiting for good.
  const q = page(); q.names = null; q.loadNames = async () => {};
  q.homeWay('autonomy'); await q.homeKindChosen();
  assert.equal(q.homeScreen(), 'name');
});

it('a network with fewer domains: said, with the one it has, and Continue takes it', () => {
  const p = page({ domains: ['serve.auto.example'] });
  p.homeWay('autonomy');
  p.reachMachineCheck = { ok: true, label: 'studio' };
  p.reachNameCheck = { name: 'maya-chen', state: 'ending' };
  assert.deepEqual([p.reachNameText(), p.reachCanSubmit()], ['This network only offers serve.auto.example. Continue with it?', true]);
  p.names.domains = ALL;
  assert.equal(p.reachNameText(), 'That domain can\u2019t be had here. Choose another.');
});

it('no way back while the address is being made', () => {
  const p = page();
  p.homeWay('autonomy'); p.homeKindChosen(); p.homeDomain('uni.example');
  p.reachBusy = true; p.homeBack('way');
  assert.deepEqual(at(p), ['name', 'Autonomy Network > Free > uni.example']);
});

it('the first screen says the settled words', () => {
  const text = read('templates/pages/welcome.html');
  for (const words of [
    'Choose how you will securely access your agents and your data from anywhere.',
    '<b>Autonomy Network</b><span>Use a public address to reach your dashboard, which also lets you connect, share, and publish content online directly from your own devices.</span>',
    '<b>Tailscale / Private VPN</b><span>Use a private VPN to connect to your agents. Only devices joined on your private network can access your dashboard. Some sharing and publishing features are disabled.</span>',
    '<b>Local machine only</b><span>Your Autonomy Dashboard will operate entirely offline and cannot be accessed remotely. Combine with local inference for top secret projects and research.</span>',
  ]) assert.ok(text.includes(words), words);
});
