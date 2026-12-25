/** The set-up in the new order, from step to step, through the real
 * welcomeApp() and the real heldState() of the key's part: the hold goes
 * along to the final address, a held key keeps the new order whatever the
 * switch says, an answer that doesn't come is not "finished", and a broken
 * connection is said in the pages' own words. */
const { it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const KEY = fs.readFileSync(path.join(__dirname, '../static/js/network-onboarding.js'), 'utf8');
const AT = { mode: 'autonomy', recorded: true, origin: 'https://maya.example.net' };

/** The real heldState(), told by a server and a browser that are as *what* says. */
function realHeldState(what, { local = true, saved = false, name = 'Maya Chen' } = {}) {
  const at = KEY.indexOf('  async function heldState() {');
  const source = KEY.slice(at, KEY.indexOf('\n  }\n', at) + 5);
  const status = { signed_in: true, personal_identity: what === 'none' ? null : { display_name: name },
    setup: { unfinished: what === 'here' || what === 'elsewhere', recovery_saved: saved, at_computer: local } };
  const fn = new Function('_hold', '_fetchJson', '_signInIfNeeded', '_takeHoldFromAddress', source + ';return heldState;');
  return fn(async () => ({ takeHold() {}, forgetHold() {}, findHold: async () => (what === 'here' ? 'the hold' : null) }),
    async () => status, async () => {}, () => {});
}

function page({ held = 'here', switchOn = true, key = {} } = {}) {
  const went = [], posted = [];
  global.window = { AutonomyOnboarding: Object.assign({ heldState: held instanceof Function ? held : realHeldState(held) }, key) };
  global.location = { assign: (u) => went.push(u), hostname: 'localhost', origin: 'http://localhost', search: '', hash: '' };
  global.localStorage = { getItem: () => null, setItem() {}, removeItem() {} };
  global.fetch = async (url, options) => {
    if (options && options.method === 'POST') posted.push(url);
    const body = url === '/api/identity/status' ? { personal_identity: { display_name: 'Maya Chen' } }
      : url === '/api/orgs' ? { orgs: [] } : { state: {} };
    return { ok: true, json: async () => body };
  };
  delete require.cache[require.resolve('../static/js/pages/welcome.js')];
  const p = require('../static/js/pages/welcome.js').welcomeApp();
  p.newOrder = switchOn;
  p.refreshReach = async function () { this.reach = AT; };
  p.reachAwayFromFinal = () => false;
  p.$watch = () => {};
  return { p, went, posted };
}

it('a key held in this browser leads to the three ways, after the hold was taken from the address', async () => {
  const { p } = page({ held: 'here' });
  await p.refresh();
  assert.equal(p.heldUnfinished, true);
  assert.equal(p.step, 'ways');
  assert.equal(p.stepCount(), 'Step 3 of 6');
});

it('a held key keeps the new order whatever the switch says on this load', async () => {
  const { p } = page({ held: 'here', switchOn: false });
  await p.refresh();
  assert.equal(p.newOrder, true);
  assert.equal(p.step, 'ways', 'never the old order\'s page 3, which cannot finish this key');
});

it('an answer that does not come is not "finished": the last one is kept', async () => {
  let fails = false;
  const answer = realHeldState('here');
  const { p } = page({ held: async () => { if (fails) throw new Error('The dashboard doesn’t answer.'); return answer(); } });
  await p.refresh();
  fails = true;
  await p.refresh();
  assert.equal(p.heldUnfinished, true);
  assert.equal(p.step, 'ways');
});

it('Open it takes the hold along to the final address, both ways, never the plain hand-over', async () => {
  const { p, went, posted } = page({ held: 'here', key: { handOverLink: async () => 'https://maya.example.net/welcome#h=the-hold' } });
  await p.refresh();
  await p.goToFinal();
  assert.deepEqual(went, ['https://maya.example.net/welcome#h=the-hold']);
  assert.deepEqual(posted, []);
  assert.equal(p.handoffBusy, false, 'back with the browser\'s Back, Open it works again');
  p.reachStatus = { mode: 'tailscale', origin: 'https://home.tail1234.ts.net' };
  p.handoffBusy = false;
  await p.goToFinal();
  assert.equal(went[1], 'https://maya.example.net/welcome#h=the-hold');
});

it('a broken connection at the choice is said in the pages\' words, a refusal in its own', async () => {
  const { p } = page({ held: 'none', key: { beginHeld: async () => { throw new TypeError('Failed to fetch'); } } });
  p.hasIdentity = false; p.heldName = 'Maya Chen'; p.reachChoice = 'local'; p.reachCanSubmit = () => true;
  await p.submitReach();
  assert.equal(p.reachError, 'Autonomy didn’t answer. Check that it’s running and try again.');
  window.AutonomyOnboarding.beginHeld = async () => { throw new Error('This browser keeps nothing. Open Autonomy in a normal window.'); };
  await p.submitReach();
  assert.equal(p.reachError, 'This browser keeps nothing. Open Autonomy in a normal window.');
});

it('back from the choice to the name only while nothing is made', async () => {
  const { p } = page({ held: 'none' });
  p.hasIdentity = false; p.heldName = 'Maya Chen';
  assert.equal(p.step, 2);
  p.backToName();
  assert.deepEqual([p.step, p.nameDraft], [1, 'Maya Chen']);
  p.heldName = 'Maya Chen'; p.hasIdentity = true;
  p.backToName();
  assert.equal(p.heldName, 'Maya Chen');
});

// The address's status: what is recorded at once (?stored=1), the full answer
// behind it. *quick* and *full* are 'hang', 'fail', or a status.
function reachPage(quick, full) {
  const { p } = page({ held: 'none' });
  p.refreshReach = require('../static/js/pages/welcome.js').welcomeApp().refreshReach;
  const clocks = [], forgotten = [];
  p.later = (f, ms) => { clocks.push({ f, ms }); return clocks.length; };
  p.forget = (id) => forgotten.push(id);
  p.startReachPolling = () => {};
  const answer = (what) => what === 'hang' ? new Promise(() => {})
    : what === 'fail' ? Promise.reject(new TypeError('Failed to fetch'))
    : Promise.resolve({ ok: true, json: async () => ({ ok: true, status: what }) });
  const said = { quick, full };
  global.fetch = (url) => url === '/api/network/remote-access/status?stored=1' ? answer(said.quick)
    : url === '/api/network/remote-access/status' ? answer(said.full)
    : Promise.resolve({ ok: true, json: async () => (url === '/api/identity/status' ? { personal_identity: { display_name: 'Maya Chen' } } : {}) });
  p.newOrder = false;
  return { p, clocks, forgotten, said };
}
const RECORDED = { recorded: true, mode: 'autonomy', origin: 'https://maya.example.net' };
const tick = () => new Promise((r) => setImmediate(r));

it('recorded at once while the full answer hangs: the page is ready and the right step stands from the first second', async () => {
  const { p } = reachPage(RECORDED, 'hang');
  await p.refresh();
  assert.equal(p.ready, true);
  assert.notEqual(p.step, 'reach-wait');
  assert.notEqual(p.step, 2, 'the recorded choice counts');
});

it('a new person on a first load: nothing recorded and the full answer hangs: ready, "One moment", never the empty choice', async () => {
  const { p } = reachPage({ recorded: false }, 'hang');
  await p.refresh();
  assert.equal(p.ready, true);
  assert.equal(p.step, 'reach-wait');
  assert.equal(p.stepCount(), 'Step 2 of 6');
});

it('both hang: running out of time counts as no answer, asked again on one clock only', async () => {
  const { p, clocks, forgotten, said } = reachPage('hang', 'hang');
  const opening = p.refresh();
  for (let i = 0; i < 20 && !clocks.length; i++) await tick();
  assert.deepEqual(clocks.map((c) => c.ms), [5000]);            // a limit on the quick question
  clocks[0].f();                                                // it runs out
  await opening;
  assert.equal(p.ready, true);
  assert.equal(p.step, 'reach-wait');
  assert.deepEqual(clocks.map((c) => c.ms), [5000, 20000]);    // and on the full one
  clocks[1].f(); await tick(); await tick();                    // which runs out too
  assert.equal(p.reachUnread, 1);
  const again = clocks.filter((c) => c.ms === 1000);
  assert.equal(again.length, 1, 'asked again after 1 s');
  p.reachAnswered(false);                                       // a second chain (the page became visible)
  assert.ok(forgotten.length >= 1, 'the older clock is cleared before a new one');
  said.quick = RECORDED;
  await again[0].f(); await tick();
  assert.notEqual(p.step, 'reach-wait');
  clocks.filter((c) => c.ms >= 5000).forEach((c) => c.f());     // nothing left waiting
  await tick();
});

it('once recorded is known, a later full answer that says otherwise never brings the choice back', async () => {
  const { p, said } = reachPage(RECORDED, { recorded: false });
  await p.refresh(); for (let i = 0; i < 5; i++) await tick();
  assert.equal(p.reach.recorded, true);
  assert.notEqual(p.step, 2);
  said.full = 'fail';
});

// The new order makes the key IN the choice's own tap: whatever comes after it
// (registering declined, a name to choose, publishing that fails) finds the
// choice still there, never 'One moment…'.
function choicePage({ offer = 'chosen', names = null, publish = 'ok' } = {}) {
  const { p } = page({ held: 'none', key: { beginHeld: async () => ({ ok: true }) } });
  p.refreshReach = async function () {};                  // what it proposes comes behind; not this test's
  window.AutonomyRegistry = { offer: async () => offer };
  global.fetch = async (url, options) => {
    if (url === '/api/network/remote-access/publish') return publish === 'ok'
      ? { ok: true, json: async () => ({ ok: true, remote_access: { mode: 'autonomy', recorded: true } }) }
      : { ok: false, status: 500, json: async () => ({ error: 'The relay didn’t answer.' }) };
    return { ok: true, json: async () => ({}) };
  };
  p.newOrder = true; p.hasIdentity = false; p.heldName = 'Maya Chen'; p.reach = null;
  p.reachChoice = 'autonomy'; p.reachCanSubmit = () => true; p.reachName = 'maya-chen'; p.reachMachine = 'home';
  p.loadNames = async function () { this.names = names; };
  p.askReachName = async (name) => ({ name, state: names ? 'taken' : 'free' });
  return p;
}

it('registering declined right after the key is made: back at the choice, which is there', async () => {
  const p = choicePage({ offer: 'declined' });
  await p.submitReach();
  assert.equal(p.hasIdentity, true);
  assert.equal(p.step, 2);
  assert.equal(p.reachChoice, 'local');
});

it('a name to choose right after the key is made: the choice with its field stays', async () => {
  const p = choicePage({ names: { state: 'ready' } });
  await p.submitReach();
  assert.equal(p.step, 2);
  assert.ok(p.names);
});

it('publishing that fails right after the key is made: its sentence under the choice, which is there', async () => {
  const p = choicePage({ publish: 'fail' });
  await p.submitReach();
  assert.equal(p.step, 2);
  assert.ok(p.reachError, 'the sentence stands');
});

it('Continue on the name asks what the choice proposes, and the choice stands whatever comes', async () => {
  const { p } = page({ held: 'none' });
  let asked = 0;
  p.refreshReach = async function () { asked++; this.reachAsked = true; };   // no answer yet
  p.hasIdentity = false; p.nameDraft = 'Maya Chen';
  p.nameContinue();
  assert.equal(asked, 1);
  assert.equal(p.step, 2, 'never One moment before there is a key');
});

/** A new person at the choice, name given, nothing made yet; the real submitReach() and beginHeld(). */
function atTheChoice({ offer = 'chosen', names = null, publish }) {
  const { p } = page({ held: 'here', key: { beginHeld: async () => { await p.refresh(); return { ok: true }; } } });
  const steps = [];
  p.refreshReach = require('../static/js/pages/welcome.js').welcomeApp().refreshReach;
  p.reachAwayFromFinal = () => false;
  p.later = () => 0; p.forget = () => {};
  window.AutonomyRegistry = { offer: async () => { steps.push(p.step); return offer; } };
  global.fetch = async (url) => {
    if (url.startsWith('/api/network/remote-access/status')) { steps.push(p.step); return url.endsWith('stored=1') ? { ok: true, json: async () => ({ status: { recorded: false } }) } : new Promise(() => {}); }
    if (url === '/api/network/remote-access/publish') { steps.push(p.step); return publish(); }
    return { ok: true, json: async () => (url === '/api/identity/status' ? { personal_identity: { display_name: 'Maya Chen' } } : {}) };
  };
  p.loadNames = async function () { if (names) this.names = names; };
  p.reachName = 'maya-chen'; p.askReachName = async (name) => ({ name, state: 'free' });
  p.nameDraft = 'Maya Chen'; p.nameContinue();
  p.reachChoice = 'autonomy'; p.reachCanSubmit = () => true;
  return { p, steps };
}

it('Go back from the relay page: the choice stands as it was, and the next tap asks again', async () => {
  const { p, steps } = atTheChoice({ offer: 'back' });
  await p.submitReach();
  assert.deepEqual([p.step, p.reachBusy, p.reachChoice, p.reachError, p.hasIdentity], [2, false, 'autonomy', '', true]);
  let asked = 0;
  window.AutonomyRegistry = { offer: async () => { asked++; return 'back'; } };
  await p.submitReach();
  assert.deepEqual([asked, p.reachBusy, p.reachChoice], [1, false, 'autonomy']);
  assert.ok(steps.length && steps.every((s) => s === 2), steps.join());
});

/** The choice with its real checks of the names; *signedIn* says whether they are answered. */
function withNames(offers, published = []) {
  const { p } = page({ held: 'none', key: { beginHeld: async () => {
    // As it really comes: between the key and its sign-in nobody is answered.
    p.signedIn = false;
    p.reach = { recorded: false, default_machine: 'studio', address: null };
    p.reachSettle(); p.loadNames(); p.checkReachName(); await p.clock();
    p.signedIn = true; return { ok: true };
  } } });
  const clocks = [];
  p.clock = async () => { clocks.splice(0).forEach((f) => f()); for (let i = 0; i < 6; i++) await tick(); };
  const real = global.setTimeout;
  p.refreshReach = async function () {};
  p.asked = []; p.signedIn = true; p.startReachPolling = () => {};
  window.dispatchEvent = () => {};
  window.AutonomyRegistry = { offer: async () => { p.asked.push('offer'); const said = offers.shift(); p.connected = said === 'chosen'; return said; } };
  global.fetch = async (url, options) => {
    if (url.startsWith('/api/network/remote-access/label/check')) {
      p.asked.push(p.signedIn ? 'check' : 'check refused');
      const name = new URLSearchParams(url.split('?')[1]).get('app_label');
      if (!p.signedIn) return { ok: false, status: 401, json: async () => ({ error: 'authentication required' }) };
      return { ok: true, status: 200, json: async () => ({ ok: true, app_label: { ok: true, label: name } }) };
    }
    if (url.startsWith('/api/network/remote-access/name')) {
      const q = new URLSearchParams(url.split('?')[1]);
      p.asked.push(p.signedIn ? 'name' : 'name refused');
      if (!p.signedIn) return { ok: false, status: 401, json: async () => ({ error: 'authentication required' }) };
      if (q.has('for')) return { ok: true, json: async () => ({ state: p.connected ? 'ready' : 'not_asked', domains: ['serve.example.net'], suggested: q.get('for').toLowerCase().replace(' ', '-'), mine: null }) };
      return { ok: true, json: async () => (q.get('name') === 'autonomy' ? { state: 'refused', reason: 'reserved' } : { name: q.get('name'), state: p.connected ? 'free' : 'not_asked' }) };
    }
    if (url === '/api/network/remote-access/publish') { p.asked.push('publish ' + JSON.parse(options.body).mode); return published.shift() || { ok: true, json: async () => ({ ok: true, remote_access: { mode: 'local', recorded: true } }) }; }
    return { ok: true, json: async () => ({}) };
  };
  p.newOrder = true; p.hasIdentity = false; p.heldName = 'Maya Chen'; p.reach = null; p.reachChoice = 'autonomy';
  // Before the key the dashboard is open, and proposes.
  p.look = async () => { await p.loadNames(); await p.clock(); };
  p.with = async (go) => { global.setTimeout = (f, ms) => (ms === 250 ? (clocks.push(f), 0) : real(f, ms)); try { await p.look(); return await go(); } finally { global.setTimeout = real; } };
  return p;
}
const LATER = 'Anyone can see this name. Checked for availability after you connect.';
const bright = (p) => [p.step, p.reachBusy, p.reachCanSubmit(), p.reachMachineText(), p.reachNameText(), p.reachError];

it('Continue, Go back, Continue, Confirm: nothing red, and it goes on to publish', async () => {
  const p = withNames(['back', 'chosen']);
  await p.with(async () => {
    assert.deepEqual([p.reachName, p.reachNameText(), p.reachCanSubmit()], ['maya-chen', LATER, true]);
    await p.submitReach();
    assert.ok(p.asked.includes('check refused') && p.asked.includes('name refused'), 'the names were asked about while nobody was signed in');
    assert.deepEqual([p.step, p.reachBusy, p.reachMachineText()], [2, false, '']);
    await p.clock();
    assert.deepEqual(bright(p), [2, false, true, '', LATER, '']);
    await p.submitReach();
  });
  assert.equal(p.asked.filter((x) => x === 'offer').length, 2);
  assert.equal(p.asked.at(-1), 'publish autonomy');
});

it('and with no answer about the names at all Continue stays as well', async () => {
  const p = withNames(['back', 'chosen']);
  await p.with(async () => { await p.submitReach(); await p.clock(); p.signedIn = false; p.checkReachName(); await p.clock(); });
  assert.deepEqual([p.reachCanSubmit(), p.reachNameText()], [true, LATER]);
});

it('Continue, Go back, This computer only: on to the end', async () => {
  const p = withNames(['back']);
  await p.with(async () => { await p.submitReach(); p.reachChoice = 'local'; assert.equal(p.reachCanSubmit(), true); await p.submitReach(); });
  assert.deepEqual([p.asked.at(-1), p.reachError], ['publish local', '']);
});

it('Confirm, and publishing fails: its sentence, and Continue can be tapped again', async () => {
  const p = withNames(['chosen'], [{ ok: false, status: 503, json: async () => ({ ok: false, error: 'not_published' }) }]);
  await p.with(async () => { await p.submitReach(); await p.clock(); });
  assert.ok(p.reachError);
  assert.deepEqual([p.step, p.reachBusy, p.reachCanSubmit()], [2, false, true]);
});

it('a name that really cannot be had still holds Continue, with its sentence', async () => {
  const p = withNames(['back']);
  await p.with(async () => { await p.submitReach(); await p.clock(); p.reachName = 'autonomy'; p.checkReachName(); await p.clock(); });
  assert.deepEqual([p.reachCanSubmit(), p.reachNameText(), p.reachNameAddress()], [false, 'That name is kept for Autonomy.', '']);
});

it('Continue without it after a failure: the choice never went away and can be tapped again', async () => {
  const { p, steps } = atTheChoice({ offer: 'declined' });
  await p.submitReach();
  assert.deepEqual([p.step, p.reachBusy, p.reachChoice, p.hasIdentity], [2, false, 'local', true]);
  assert.ok(steps.length && steps.every((s) => s === 2), steps.join());
});

it('a name has to be chosen: its field stands on the page', async () => {
  const { p } = atTheChoice({});
  p.askReachName = async (name) => ({ name, state: 'taken' });
  await p.submitReach();
  assert.deepEqual([p.step, p.reachBusy, p.reachName, p.reachNameText()], [2, false, 'maya-chen', 'Taken. Try another.']);
});

it('publishing is refused: its sentence is seen, and nothing proposed was made up meanwhile', async () => {
  const { p } = atTheChoice({ publish: async () => ({ ok: false, status: 503, json: async () => ({ ok: false, error: 'not_published' }) }) });
  await p.submitReach();
  assert.deepEqual([p.step, p.reachBusy, p.reachMachine || ''], [2, false, '']);
  assert.ok(p.reachError);
});

it('a broken connection at the choice and at Open it is said in the pages\u2019 own words', async () => {
  const { p } = page({ held: 'finished', key: { openAddress: async () => { throw new TypeError('Failed to fetch'); } } });
  p.hasIdentity = true; p.newOrder = false; p.reach = { recorded: false }; p.reachChoice = 'local'; p.reachCanSubmit = () => true;
  global.fetch = async () => { throw new TypeError('Failed to fetch'); };
  await p.submitReach();
  assert.match(p.reachError, /didn\u2019t answer/);
  await p.openReadyAddress();
  assert.match(p.handoffError, /didn\u2019t answer/);
});

it('the choice proposes this computer\u2019s name before there is a key; what was typed stays', async () => {
  for (const [typed, stands] of [['', 'studio'], ['atelier', 'atelier']]) {
    const { p } = page({ held: 'none' });
    p.checkReachMachine = () => {};
    p.refreshReach = require('../static/js/pages/welcome.js').welcomeApp().refreshReach;
    global.fetch = async () => ({ ok: true, json: async () => ({ status: { recorded: false, default_machine: 'studio', address: null } }) });
    p.nameDraft = 'Maya Chen'; p.reachMachine = typed;
    p.nameContinue();
    assert.equal(p.step, 2);
    await new Promise((done) => setTimeout(done, 5));
    assert.deepEqual([p.reachMachine, p.step, p.hasIdentity], [stands, 2, false]);
  }
});

it('the first look at the choice of the network, before any key: name, ending and this computer are filled in', async () => {
  const { p } = page({ held: 'none' });
  p.checkReachMachine = () => {}; p.reachNameRetryMs = [];
  const asked = [];
  global.fetch = async (url) => {
    asked.push(url);
    if (url.startsWith('/api/network/remote-access/name?for=')) return { ok: true, json: async () => ({ state: 'not_asked', domains: ['serve.example.net', 'home.example.org'], suggested: 'maya-chen', mine: null }) };
    if (url.startsWith('/api/network/remote-access/name?name=')) return { ok: true, json: async () => ({ state: 'not_asked' }) };
    return { ok: true, json: async () => ({ status: { recorded: false, default_machine: 'studio', address: null } }) };
  };
  p.refreshReach = require('../static/js/pages/welcome.js').welcomeApp().refreshReach;
  p.nameDraft = 'Maya Chen'; p.nameContinue();
  await new Promise((done) => setTimeout(done, 300));
  p.reachChoice = 'autonomy';
  assert.deepEqual([p.hasIdentity, p.reachName, p.reachEndings(), p.reachEnding(), p.reachMachine], [false, 'maya-chen', ['serve.example.net', 'home.example.org'], 'serve.example.net', 'studio']);
  assert.deepEqual([p.reachNameText(), p.reachNameTone(), p.reachNameAddress()], ['Anyone can see this name. Checked for availability after you connect.', '', 'studio.maya-chen.serve.example.net']);
  assert.match(asked.at(-1), /name=maya-chen&domain=serve\.example\.net$/);
  p.chooseEnding('home.example.org');
  await new Promise((done) => setTimeout(done, 300));
  assert.equal(p.reachNameAddress(), 'studio.maya-chen.home.example.org');
  assert.match(asked.at(-1), /name=maya-chen&domain=home\.example\.org$/);
  // Another name given on step 1 is proposed anew; one typed here stays.
  p.backToName(); p.nameDraft = 'Noor Haddad';
  const before = global.fetch;
  global.fetch = async (url) => (url.includes('?for=') ? { ok: true, json: async () => ({ state: 'not_asked', domains: ['serve.example.net'], suggested: 'noor-haddad', mine: null }) } : before(url));
  p.nameContinue(); await tick(); await tick(); await tick();
  assert.equal(p.reachName, 'noor-haddad');
  p.names = null; p.reachName = ''; p.heldName = '陈美雅';
  global.fetch = async () => ({ ok: true, json: async () => ({ state: 'not_asked', domains: ['serve.example.net'], suggested: '', mine: null }) });
  await p.loadNames();
  assert.deepEqual([p.reachName, p.reachNameText(), p.reachCanSubmit()], ['', 'At least six characters: small letters, digits and dashes.', false]);
  p.reachName = 'maya'; p.reachNameCheck = { name: 'maya', state: 'refused', reason: 'short' };
  assert.deepEqual([p.reachNameText(), p.reachNameTone(), p.reachCanSubmit()], ['At least six characters.', '', false], 'proposed and too short: said, not in red');
  p.reachNameTyped = true;
  assert.equal(p.reachNameTone(), 'bad');
  p.reachName = 'boat-lore';
  await p.loadNames();
  assert.equal(p.reachName, 'boat-lore');
});

it('connected, and the names can\u2019t be asked: said on the page, Try again, and never an address made up', async () => {
  const { p } = atTheChoice({ publish: async () => ({ ok: true, json: async () => ({ ok: true, remote_access: { mode: 'autonomy', recorded: true } }) }) });
  const sent = []; const before = global.fetch;
  global.fetch = async (url, options) => { if (url.endsWith('/publish')) sent.push(JSON.parse(options.body)); return before(url, options); };
  p.startReachPolling = () => {}; window.dispatchEvent = () => {}; p.reachNameRetryMs = [1];
  p.askReachName = async (name) => ({ name, state: 'unknown' });
  await p.submitReach();
  assert.deepEqual([p.step, p.reachBusy, p.reachNameText(), p.reachSubmitText(), sent], [2, false, 'Can\u2019t check names right now.', 'Try again', []]);
  let offers = 0; window.AutonomyRegistry = { offer: async () => { offers++; return 'chosen'; } };
  p.askReachName = async (name) => ({ name, state: 'free' });
  await p.submitReach();
  assert.deepEqual([offers, sent], [0, [{ mode: 'autonomy', name: 'maya-chen', domain: 'serve.auto.network' }]]);
});

it('the ending they saw isn\u2019t given after connecting: the page stops and says so, and never takes another in silence', async () => {
  const { p } = atTheChoice({ publish: async () => ({ ok: true, json: async () => ({ ok: true, remote_access: { mode: 'autonomy', recorded: true } }) }) });
  const sent = [], before = global.fetch;
  global.fetch = async (url, options) => { if (url.endsWith('/publish')) sent.push(JSON.parse(options.body)); return before(url, options); };
  p.startReachPolling = () => {}; window.dispatchEvent = () => {};
  p.names = { state: 'not_asked', domains: ['serve.example.net', 'home.example.org'], mine: null };
  p.chooseEnding('home.example.org');
  let given = ['serve.example.net'];
  p.loadNames = async function () { this.names = { state: 'ready', domains: given, mine: null }; };
  await p.submitReach();
  assert.deepEqual([sent, p.step, p.reachBusy, p.reachName, p.reachNameText(), p.reachNameTone()],
    [[], 2, false, 'maya-chen', 'This network only offers serve.example.net. Continue with it?', 'bad']);
  assert.deepEqual([p.reachEnding(), p.reachCanSubmit()], ['serve.example.net', true], 'what the list shows now is theirs to take');
  // Only the order changed meanwhile: the one they saw stays.
  given = ['home.example.org', 'serve.example.net'];
  await p.submitReach();
  assert.deepEqual(sent.map((b) => b.domain), ['serve.example.net']);
});

it('coming back while the address is ready: nobody is carried off behind the page, and after Go on it is counted down in sight', (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const { runInThisContext } = require('node:vm');
  page({});
  runInThisContext(fs.readFileSync(path.join(__dirname, '../static/js/pages/welcome-come-back.js'), 'utf8'));
  delete require.cache[require.resolve('../static/js/pages/welcome.js')];
  const p = require('../static/js/pages/welcome.js').welcomeApp();
  const went = [];
  p.goToFinal = () => { went.push(p.comeBack); p.stopHandoffCountdown(); };
  p.hasIdentity = true;
  p.reach = p.reachStatus = { ...AT, advertised: true, gate: 'up', gateway_state: 'healthy' };
  for (const stands of ['asking', 'here', 'elsewhere', 'code', 'start-again', 'by-code']) {
    p.comeBack = stands; p.comeBackCountdown();                 // the page watches comeBack
    p.startHandoffCountdown();                                  // what the asking behind it does once the address is ready
    t.mock.timers.tick(20000);
    assert.deepEqual([went, p.handoffSeconds || 0], [[], 0], stands);
  }
  p.comeBack = ''; p.startHandoffCountdown();
  t.mock.timers.tick(2000);
  p.comeBack = 'elsewhere'; p.comeBackCountdown();              // begun before the page stood
  t.mock.timers.tick(20000);
  assert.deepEqual(went, []);
  p.goOn(); p.comeBackCountdown();
  assert.equal(p.handoffSeconds, 5);
  t.mock.timers.tick(5000);
  assert.deepEqual(went, ['']);
});

it('after a restart of the computer the address is not called slow before the server could begin', () => {
  const ago = (s) => new Date(Date.now() - s * 1000).toISOString();
  const { p } = page({});
  p.reachAwayFromFinal = () => true;
  for (const [what, held, more, offered] of [
    ['chosen long ago, the vault still locked', true, { working_since: null }, false],
    ['the vault open since a moment', true, { working_since: ago(5) }, false],
    ['a minute later', true, { working_since: ago(61) }, true],
    ['locked and at the weekly limit', true, { working_since: null, certificate: 'pending', certificate_waiting_for: 'weekly_limit' }, false],
    ['a finished account, locked: from when the page saw it', false, { working_since: null }, false],
    ['a server that does not say it', true, {}, true],
  ]) {
    p.heldUnfinished = held; p.reachSeenAt = p.reachShutAt = 0;
    p.reachStatus = { mode: 'autonomy', recorded: true, published_at: ago(3600), ...more };
    assert.equal(!!p.reachCanGoOnHere(), offered, what);
  }
  p.heldUnfinished = true; p.reachShutAt = 0;
  p.reachStatus = { mode: 'autonomy', recorded: true, published_at: ago(3600), working_since: null };
  assert.equal(p.reachCanGoOnHere(), false);
  p.reachShutAt -= 61000;                                     // it stays shut
  assert.equal(p.reachCanGoOnHere(), true, 'locked for longer than a minute');
  p.reachStatus = { ...p.reachStatus, working_since: ago(5) };
  assert.equal(p.reachCanGoOnHere(), false, 'open now: its own minute');
  p.reachSeenAt = Date.now() - 61000;
  p.heldUnfinished = false; p.reachStatus = { mode: 'autonomy', recorded: true, published_at: ago(3600), working_since: null };
  assert.equal(p.reachCanGoOnHere(), true, 'nobody is left without the way on');
});

it('the page never stops asking for an address that is still wanted: advertised without its gate is a moment', async (t) => {
  t.mock.timers.enable({ apis: ['setInterval'] });
  const { p } = page({});
  let status = { mode: 'autonomy', recorded: true, origin: AT.origin, certificate: 'ok', advertised: true, gate: 'pending' }, asked = 0;
  global.fetch = async () => { asked += 1; return { ok: true, json: async () => ({ status }) }; };
  const later = async (ms) => { t.mock.timers.tick(ms); for (let i = 0; i < 9; i++) await null; };
  p.goToFinal = () => {};
  p.startReachPolling(); await later(0);
  await later(2000); await later(2000);
  assert.equal(asked, 3);
  status = { ...status, certificate: 'failed' };              // given up on: less often, with the button beside it
  await later(2000);
  assert.equal(p.reachPollingStopped, true);
  const before = asked;
  await later(9000); assert.equal(asked, before);
  await later(1000); assert.equal(asked, before + 1);
  status = { ...status, certificate: 'ok', gate: 'up', gateway_state: 'healthy' };
  await later(10000);
  assert.equal(p.reachLive(), true);
  assert.deepEqual([p.reachTimer, p.reachPollingStopped, p.handoffSeconds], [null, false, 5]);
});

// Begun in the order before (name and password first), closed, and updated
// meanwhile: the account is a finished one, so nothing is asked twice. The way
// in is chosen as ever, and what is missing is made on the page of that order.
it('begun in the order before and closed after the password: goes on at the way in, then to the recovery code', async () => {
  const made = [];
  const { p, went, posted } = page({ held: 'finished', key: { beginHeld: async () => { made.push('key'); }, handOverLink: async () => { made.push('link'); }, hasRecoveryCode: async () => false, canCreatePasskey: () => true } });
  p.splashSeen = true;
  p.refreshReach = async function () { this.reach = { recorded: false }; };
  await p.refresh();
  assert.deepEqual([p.newOrder, p.heldUnfinished, p.step, p.stepCount()], [true, false, 2, 'Step 2 of 6']);
  p.reachChoice = 'local';
  window.dispatchEvent = () => {};
  const answered = global.fetch;
  global.fetch = async (url, options) => (url === '/api/network/remote-access/publish'
    ? { ok: true, json: async () => ({ ok: true, remote_access: { mode: 'local', recorded: true } }) } : answered(url, options));
  await p.submitReach();
  assert.deepEqual([p.reachError, p.step, p.stepCount(), made], ['', 3, 'Step 3 of 6', []], 'Secure your account; no second key');
  p.reach = AT; p.reachAwayFromFinal = () => true;
  assert.equal(p.step, 2, 'with an address it goes on there');
  await p.goToFinal();
  assert.ok(posted.includes('/api/network/remote-access/handoff') && !made.length, 'with the plain sign-in, nothing is held');
  p.reachAwayFromFinal = () => false; p.hasRecovery = true;
  assert.equal(p.step, 'ways', 'the code is saved: only the passkey is asked for');
  p.passkeysForHost = 1;
  assert.equal(p.step, 'vault');
  assert.deepEqual(went, []);
});

it('loaded anew after "Not now": what this browser remembers is known before a step can stand', async () => {
  const { p } = page({ held: 'finished', key: { hasRecoveryCode: async () => true, canCreatePasskey: () => true } });
  const kept = { [p._skipKey()]: '1', [p._splashKey()]: '1', [p._vaultSeenKey()]: '1' };
  global.localStorage = { getItem: (k) => kept[k] || null, setItem() {}, removeItem() {} };
  Object.assign(global.location, { host: 'localhost' });
  Object.assign(kept, { [p._skipKey()]: '1', [p._splashKey()]: '1', [p._vaultSeenKey()]: '1' });
  global.document = { documentElement: { classList: { remove() {} } }, addEventListener() {}, visibilityState: 'visible', querySelector: () => null };
  window.addEventListener = () => {};
  p.$root = { dataset: { newOrder: 'true' } };
  p.loadUpdatePref = p.loadNamesIfRegistered = p.resumeSignin = async () => {};
  const steps = [];
  const refresh = p.refresh;
  p.refresh = async function () { await refresh.call(this); steps.push(this.step); };
  await p.init();
  assert.deepEqual(steps, [4], 'never the page with the three ways, which would stay once it has opened');
  assert.deepEqual([p.step, p.splashSeen], [4, true]);
  delete global.document;
});

/** One browser over several loads of the page: what it keeps, and init() as it runs. */
function loads({ held = 'none', full = false } = {}) {
  const kept = {};
  return async (state = held) => {
    const made = [];
    const { p } = page({ held: state, key: { beginHeld: async (what) => { made.push(what); return { ok: true }; }, canCreatePasskey: () => true } });
    global.localStorage = { getItem: (k) => (k in kept ? kept[k] : null), removeItem: (k) => { delete kept[k]; },
      setItem: (k, v) => { if (full && v.length > 2000) throw new Error('QuotaExceeded'); kept[k] = v; } };
    global.location.host = 'localhost';
    global.document = { documentElement: { classList: { remove() {} } }, addEventListener() {}, visibilityState: 'visible', querySelector: () => null };
    window.addEventListener = window.dispatchEvent = () => {};
    window.AutonomyInitialsPicture = { defaults: (name) => ({ name, hue: 262, size: 0.42, type: 0, own: '', photo: false }), NOT_KEPT_LINE: '', notKept: () => false, save: async (x) => { made.push(x); }, noteNotKept() {} };
    const answered = global.fetch;
    global.fetch = async (url, options) => (url === '/api/identity/status'
      ? { ok: true, json: async () => (state === 'none' ? {} : { personal_identity: { display_name: 'Maya Chen' } }) } : answered(url, options));
    p.$root = { dataset: { newOrder: 'true' } };
    p.loadUpdatePref = p.loadNamesIfRegistered = p.resumeSignin = async () => {};
    p.asked = 0; p.refreshReach = async function () { this.asked++; this.reach = { recorded: false }; };
    const watch = {}; p.$watch = (name, f) => { watch[name] = f; };
    await p.init();
    p.pick = (way) => { p.reachChoice = way; watch.reachChoice(); };
    return { p, kept, made };
  };
}
const PHOTO = 'data:image/jpeg;base64,' + 'A'.repeat(4000);

it('loaded anew at the second step: name, picture and the ticked way in are there, and nobody is asked again', async () => {
  const load = loads();
  let { p } = await load();
  assert.equal(p.step, 1);
  p.nameDraft = ' Maya Chen '; p.picture = { name: '', hue: 120, size: 0.5, type: 1, own: PHOTO, photo: true };
  p.nameContinue(); p.pick('tailscale');
  let kept; ({ p, kept } = await load());
  assert.deepEqual([p.step, p.heldName, p.userName, p.reachChoice, p.asked], [2, 'Maya Chen', 'Maya Chen', 'tailscale', 1]);
  assert.deepEqual(p.picture, { name: 'Maya Chen', hue: 120, size: 0.5, type: 1, own: PHOTO, photo: true });
  p.backToName();
  ({ p } = await load());
  assert.deepEqual([p.step, p.nameDraft, p.picture.own], [1, 'Maya Chen', PHOTO], 'Back is kept, too');
  p.nameContinue();
  await p.beginHeld();
  assert.deepEqual(kept, {}, 'the account exists: nothing of it stays in the browser');
});

it('what was kept goes when the account was made elsewhere, and a photo too large is left out alone', async () => {
  const load = loads({ full: true });
  let { p, kept } = await load();
  p.nameDraft = 'Maya Chen'; p.picture = { name: '', hue: 10, size: 0.5, type: 0, own: PHOTO, photo: true };
  p.nameContinue();
  ({ p, kept } = await load());
  assert.deepEqual([p.step, p.picture.hue, p.picture.own, p.picture.photo], [2, 10, '', false]);
  await load('elsewhere');
  assert.deepEqual(kept, {});
});

it('something that is no name, no way and no picture is not taken up', async () => {
  const load = loads();
  const { p, kept } = await load();
  for (const odd of ['{', '7', '{"name":7,"on":true}', '{"name":"","on":true}']) {
    kept[p._begunKey()] = odd;
    assert.equal((await load()).p.step, 1, odd);
  }
  kept[p._begunKey()] = JSON.stringify({ name: 'Maya', on: 'yes', way: 'elsewhere', picture: { own: 'x) url(//out.example', hue: 'red', photo: true } });
  const again = (await load()).p;
  assert.deepEqual([again.step, again.nameDraft, again.reachChoice, again.picture.own, again.picture.hue, again.picture.photo], [1, 'Maya', p.reachChoice, '', 262, false]);
});

/** Auto's part of the page (your-auto.js), as far as the page speaks to it. */
function autoOnThePage() {
  const heard = [];
  const node = (name) => ({ name, has: [], appendChild(x) { this.has.push(x.name); }, querySelector: () => node('what it says') });
  global.document.createElement = () => node('its choice');
  window.AutoMoves = {};
  window.AutonomyYourAuto = {
    defaults: () => ({ figure: 'flame', voice: 'walt' }),
    mount: (host, state, changed) => {
      heard.push(['made', state.figure, state.voice]);
      return { greet: () => heard.push('speaks'), stop: () => heard.push('stops'), choose: (voice) => { state.voice = voice; changed(state); } };
    },
    save: async (state) => { heard.push(['kept', state.figure, state.voice]); },
  };
  return { heard, node };
}

it('Auto speaks inside the tap on Get started, before its page is drawn, and what is chosen reaches the account', async () => {
  const load = loads();
  let { p } = await load();
  let { heard, node } = autoOnThePage();
  p.yourAuto = true; p._autoLoads = Promise.resolve();
  p.getStarted();
  assert.deepEqual(heard, [['made', 'flame', 'walt'], 'speaks'], 'synchronously: later no browser lets it');
  const above = node(''), below = node('');
  await p.placeAuto(above, below);
  assert.deepEqual([above.has, below.has, heard.length], [['what it says'], ['its choice'], 2], 'the one that speaks is the one that is placed');
  p._auto.choose('pip');
  p = (await load()).p;
  ({ heard, node } = autoOnThePage());
  p.yourAuto = true; p._autoLoads = Promise.resolve();
  await p.placeAuto(node(''), node(''));
  assert.deepEqual(heard, [['made', 'flame', 'pip']], 'loaded anew before a name was given: the choice is there, and it stays quiet');
  p.nameDraft = 'Maya Chen'; p.nameContinue();
  assert.equal(heard.pop(), 'stops');
  let kept; ({ p, kept } = await load());
  ({ heard } = autoOnThePage());
  p.yourAuto = true;
  await p.beginHeld();
  assert.deepEqual([heard, p._begunKey() in kept], [[['kept', 'flame', 'pip']], false]);
});

it('switched off, or without its script, the page is the page without Auto', async () => {
  for (const [on, script] of [[false, true], [true, false]]) {
    const { p } = await loads()();
    const { heard, node } = autoOnThePage();
    if (!script) delete window.AutonomyYourAuto;
    p.yourAuto = on; p._autoLoads = Promise.resolve();
    p.getStarted(); await p.placeAuto(node(''), node(''));
    p.nameDraft = 'Maya Chen'; p.nameContinue();
    await p.beginHeld();
    assert.deepEqual([heard, p.heldUnfinished], [[], true]);
  }
});
