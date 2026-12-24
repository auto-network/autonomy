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
  const fn = new Function('_hold', '_fetchJson', '_signInUnfinished', '_takeHoldFromAddress', source + ';return heldState;');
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
