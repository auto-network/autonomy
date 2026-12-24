/** Coming back to a set-up that isn't finished: which page stands for each answer of the key's part, and what each asks for. */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const SRC = fs.readFileSync(path.join(__dirname, '../static/js/pages/welcome-come-back.js'), 'utf8');
const KEY = fs.readFileSync(path.join(__dirname, '../static/js/network-onboarding.js'), 'utf8');
const HTML = fs.readFileSync(path.join(__dirname, '../templates/partials/welcome-come-back.html'), 'utf8');
const AT = { mode: 'autonomy', recorded: true, origin: 'https://maya.example.net' };

/** The real heldState(), told by a server and a browser that are as *what* says: the answers can't drift from the pages. */
function realHeldState(what, { local, saved, name, codePage }) {
  const at = KEY.indexOf('  async function heldState() {');
  const source = KEY.slice(at, KEY.indexOf('\n  }\n', at) + 5);
  const status = { signed_in: true, personal_identity: what === 'none' ? null : { display_name: name },
    setup: { unfinished: what === 'here' || what === 'elsewhere', recovery_saved: saved, at_computer: local, code_page: codePage } };
  return new Function('_hold', '_fetchJson', '_signInUnfinished', 'window', source + ';return heldState;')(
    async () => ({ takeHold() {}, forgetHold() {}, findHold: async () => (what === 'here' ? 'the hold' : null) }), async () => status, async () => {}, {});
}

function page(held, { codePage = false, local = true, name = 'Maya Chen', saved = false, reach = AT, key = {}, givesBack = async () => ({ ok: true, json: async () => ({ name: 'stays' }) }) } = {}) {
  const asked = [], went = [];
  const fetch = async (url) => { asked.push([url]); return givesBack(); };
  const answer = (what, value) => async (...a) => { asked.push([what, ...a]); if (value instanceof Error) throw value; return value; };
  const ob = { heldState: held instanceof Error ? answer('heldState', held) : realHeldState(held, { local, saved, name, codePage }), resumeWithRecovery: answer('resume', key.resume), restartUnfinished: answer('restart', key.restart) };
  const window = { AutonomyOnboarding: ob };
  vm.runInNewContext(SRC, { window, URL, fetch, setTimeout: (f) => setTimeout(f, 0), location: { replace: (u) => went.push(u) }, console });
  const p = Object.assign({ hasIdentity: true, userName: name, reach, reachStatus: null, refreshed: 0,
    async refresh() { this.refreshed++; } }, window.AutonomyWelcomeComeBack);
  return { p, ob, asked, went };
}

describe('which page stands', () => {
  for (const [what, held, local, stands] of [
    ['nothing begun', 'none', true, ''], ['finished', 'finished', true, ''], ['finished, at the address', 'finished', false, ''],
    ['begun in this browser', 'here', true, 'here'], ['this tab holds it, at the address', 'here', false, ''],
    ['begun in another browser', 'elsewhere', true, 'elsewhere'], ['at the address, its tab was closed', 'elsewhere', false, 'at-computer'],
  ]) {
    it(what, async () => {
      const { p } = page(held, { local });
      await p.lookWhetherBack();
      assert.equal(p.comeBack, stands);
      assert.equal(p.heldUnfinished, held === 'here');
    });
  }
  it('begun in another browser, on a server without a screen: its code leads on', async () => {
    const { p } = page('elsewhere', { local: false, codePage: true });
    await p.lookWhetherBack();
    assert.equal(p.comeBack, 'by-code');
    assert.match(HTML, /href="\/first-setup" data-hard-reload data-testid="come-back-type-code"/);
    const typed = page('elsewhere', { local: true, codePage: false }).p;      // after the code this browser counts as there
    await typed.lookWhetherBack();
    assert.equal(typed.comeBack, 'elsewhere');
  });
  it('before there is a key nobody is asked', async () => {
    const { p, asked } = page('elsewhere');
    p.hasIdentity = false;
    await p.lookWhetherBack();
    assert.equal(p.comeBack, '');
    assert.equal(asked.length, 0);
  });
  it('a key part that does not say never counts as begun elsewhere', async () => {
    const { p } = page(new Error('The dashboard doesn’t answer.'));
    await p.lookWhetherBack();
    assert.equal(p.comeBack, 'unknown');
    assert.equal(p.comeBackError, 'The dashboard doesn’t answer.');
  });
  it('while the first answer is on its way no step can be tapped', async () => {
    const { p, ob } = page('here');
    let say;
    ob.heldState = () => new Promise((r) => { say = r; });
    p.comeBackHolds();
    assert.equal(p.comeBack, 'asking');                // before the page is ready
    const looked = p.lookWhetherBack();
    assert.equal(p.comeBack, 'asking');
    say({ state: 'none' });
    await looked;
    assert.equal(p.comeBack, '');
  });
  it('an answer that never comes ends in "Try again"', async () => {
    const { p, ob } = page('here');
    ob.heldState = () => new Promise(() => {});
    p.comeBackHolds();
    await p.lookWhetherBack();
    assert.deepEqual([p.comeBack, p.comeBackError, p.comeBackTitle()], ['unknown', 'Autonomy doesn’t answer right now.', 'That didn’t work.']);
  });
  it('with today’s order, where there is no such question, nothing stands', async () => {
    const { p, ob } = page('elsewhere');
    delete ob.heldState;
    p.comeBackHolds();
    assert.equal(p.comeBack, '');
    await p.lookWhetherBack();
    assert.equal(p.comeBack, '');
  });
});

describe('what it says', () => {
  const said = async (held, o) => { const { p } = page(held, o); await p.lookWhetherBack(); return p.comeBackTitle(); };
  it('greets by name, and without one', async () => {
    assert.equal(await said('here'), 'Welcome back, Maya Chen.');
    assert.equal(await said('here', { name: '' }), 'Welcome back.');
  });
  it('names the address one would lose, and none with "This computer only"', async () => {
    for (const [reach, title, address] of [[AT, 'Start again without maya.example.net?', 'maya.example.net'],
      [{ mode: 'local', recorded: true, origin: 'http://localhost:8080' }, 'Start again?', ''],
      [{ mode: null, recorded: false }, 'Start again?', ''], [null, 'Start again?', '']]) {
      const { p } = page('elsewhere', { reach });
      await p.lookWhetherBack();
      p.askStartAgain();
      assert.equal(p.comeBackTitle(), title);
      assert.equal(p.comeBackAddress(), address);
    }
  });
  it('never asks for a password, and offers the code wherever one may be saved', async () => {
    assert.doesNotMatch(HTML, /type="password"/);
    assert.match(HTML, /data-testid="come-back-use-code" x-show="comeBackCodeMaybe\(\)"/);
    for (const [saved, button, sure] of [[true, true, true], [undefined, true, false], [false, false, false]]) {
      const { p } = page('elsewhere', { saved });
      if (saved === undefined) p.comeBackSaved = undefined; else await p.lookWhetherBack();
      assert.deepEqual([p.comeBackCodeMaybe(), p.comeBackCodeSaved()], [button, sure]);
    }
  });
});

describe('on a phone, at the address', () => {
  const on = (navigator, matches) => {
    const window = { AutonomyOnboarding: {}, ...(matches === null ? {} : { matchMedia: () => ({ matches }) }) };
    vm.runInNewContext(SRC, { window, URL, navigator, location: {}, console });
    return window.AutonomyWelcomeComeBack.comeBackOnPhone();
  };
  it('is known where the browser says so, and not guessed where it does not', () => {
    assert.equal(on({ userAgentData: { mobile: true } }, false), true);
    assert.equal(on({ userAgentData: { mobile: false } }, false), false);
    assert.equal(on({}, true), true);        // Safari on an iPhone: a finger, nothing that hovers
    assert.equal(on({}, false), false);
    assert.equal(on({}, null), false);
  });
});

describe('what it does', () => {
  it('Go on leads to the steps', async () => {
    const { p } = page('here');
    await p.lookWhetherBack();
    p.goOn();
    assert.equal(p.comeBack, '');
  });
  it('the code goes to the key once, is forgotten, and the steps go on', async () => {
    const { p, asked } = page('elsewhere', { saved: true });
    await p.lookWhetherBack();
    p.askForCode();
    p.comeBackCode = '  AAAA-BBBB \n';
    await Promise.all([p.useCode(), p.useCode()]);
    assert.deepEqual(asked.filter((a) => a[0] === 'resume'), [['resume', 'AAAA-BBBB']]);
    assert.deepEqual([p.comeBack, p.comeBackCode, p.refreshed, p.comeBackBusy], ['', '', 1, false]);
  });
  it('a wrong code is said, stays in the field and can be corrected', async () => {
    const { p } = page('elsewhere', { saved: true, key: { resume: new Error('That isn’t your recovery code.') } });
    p.askForCode();
    p.comeBackCode = 'AAAA';
    await p.useCode();
    assert.deepEqual([p.comeBack, p.comeBackCode, p.comeBackError, p.comeBackBusy], ['code', 'AAAA', 'That isn’t your recovery code.', false]);
  });
  it('a connection that broke is said in words', async () => {
    const { p } = page('elsewhere', { key: { resume: new TypeError('Failed to fetch') } });
    p.askForCode();
    p.comeBackCode = 'AAAA';
    await p.useCode();
    assert.equal(p.comeBackError, 'Autonomy didn’t answer. Try again in a moment.');
  });
  it('an empty field asks nobody', async () => {
    const { p, asked } = page('elsewhere');
    p.askForCode();
    await p.useCode();
    assert.equal(asked.length, 0);
    assert.equal(p.comeBackError, 'Type or paste your recovery code.');
  });
  it('says that the address comes back only once the network has said so', async () => {
    let say;
    const { p } = page('elsewhere', { givesBack: () => new Promise((r) => { say = (name) => r({ ok: true, json: async () => ({ name }) }); }) });
    const asked = p.askStartAgain();
    assert.deepEqual([p.comeBack, p.comeBackName], ['start-again', 'stays']);
    say('free');
    await asked;
    assert.equal(p.comeBackName, 'free');
    for (const givesBack of [async () => ({ ok: false }), async () => { throw new TypeError('x'); }, async () => ({ ok: true, json: async () => ({ name: 'perhaps' }) })]) {
      const other = page('elsewhere', { givesBack }).p;
      await other.askStartAgain();
      assert.equal(other.comeBackName, 'stays');
    }
  });
  it('names no address where none was chosen', async () => {
    const { p } = page('elsewhere', { givesBack: async () => ({ ok: true, json: async () => ({ name: 'none' }) }) });
    await p.askStartAgain();
    assert.equal(p.comeBackTitle(), 'Start again?');
  });
  it('Start again asks first, and nothing happens on the way back', async () => {
    const { p, asked, went } = page('elsewhere');
    await p.lookWhetherBack();
    p.askStartAgain();
    assert.equal(p.comeBack, 'start-again');
    p.backFromHere();
    assert.equal(p.comeBack, 'elsewhere');
    assert.deepEqual([asked.some((a) => a[0] === 'restart'), went.length], [false, 0]);
  });
  it('after the yes it is done once and the page begins anew', async () => {
    const { p, asked, went } = page('elsewhere');
    p.askStartAgain();
    await Promise.all([p.startAgain(), p.startAgain()]);
    assert.equal(asked.filter((a) => a[0] === 'restart').length, 1);
    assert.deepEqual(went, ['/welcome']);
  });
  it('Try again shows at once that it is asking', async () => {
    const { p, ob } = page(new Error('No.'));
    await p.lookWhetherBack();
    assert.equal(p.comeBack, 'unknown');
    ob.heldState = () => new Promise(() => {});
    p.comeBackTryAgain();
    assert.equal(p.comeBack, 'asking');
  });
  it('a key part that refuses is said, and one can go back', async () => {
    const { p, went } = page('elsewhere', { key: { restart: new Error('There is a session already.') } });
    p.askStartAgain();
    await p.startAgain();
    assert.deepEqual([p.comeBack, p.comeBackError, p.comeBackBusy, went.length], ['start-again', 'There is a session already.', false, 0]);
    p.backFromHere();
    assert.equal(p.comeBackError, '');
  });
  it('from the recovery code one goes back to where one came from', async () => {
    const { p } = page('elsewhere', { local: false, codePage: true, saved: true });
    await p.lookWhetherBack();
    p.askForCode();
    p.backFromHere();
    assert.equal(p.comeBack, 'by-code');
  });
  it('looks again when one returns, but never takes a question away', async () => {
    const { p, ob } = page('elsewhere');
    await p.lookWhetherBack();
    p.askForCode();
    p.comeBackCode = 'AAAA';
    ob.heldState = async () => ({ state: 'finished' });
    await p.comeBackLooksAgain();
    assert.deepEqual([p.comeBack, p.comeBackCode], ['code', 'AAAA']);
    p.backFromHere();
    await p.comeBackLooksAgain();
    assert.equal(p.comeBack, '');
  });
});
