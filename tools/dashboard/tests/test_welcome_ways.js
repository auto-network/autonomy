/** Three ways back in: a code, a password, a passkey, one open at a time, and what each asks of the key's part. */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const read = (p) => fs.readFileSync(path.join(__dirname, '..', p), 'utf8');
const SRC = read('static/js/pages/welcome-ways.js');
const HTML = read('templates/partials/welcome-ways.html');
const KEY = read('static/js/network-onboarding.js');
const CODE = 'ABCDE-FGHJK-MNPQR';
const PASSWORD = 'violet anchor teapot drum';

function page({ held = {}, recovery = { printable: CODE, renewed: false }, store, save, passkey = { opens: true }, can = true, local = false, pdf, clipboard, measure } = {}) {
  const asked = [], events = [], later = [];
  const answer = (what, value) => async (...a) => { asked.push([what, ...a]); if (value instanceof Error) throw value; return value; };
  const ob = {
    heldState: held instanceof Error ? answer('heldState', held) : answer('heldState', { state: 'here', recoverySaved: false, ...held }),
    newRecovery: answer('newRecovery', recovery), storeRecovery: answer('store', store || { saved: true }),
    savePassword: answer('save', save || { ok: true }), createPasskey: answer('passkey', passkey), canCreatePasskey: () => can,
    passwordStrength: measure && (async () => measure),
  };
  const window = { AutonomyOnboarding: ob, AutonomyRecoveryPdf: pdf && { save: answer('pdf', pdf) },
    dispatchEvent: (e) => events.push(e.type), getSelection: () => ({ removeAllRanges() {}, addRange() {} }) };
  vm.runInNewContext(SRC, { window, Event, console, setTimeout: (f, ms) => { later.push([ms, f]); return 0; }, URL, location: { hostname: 'maya.example.net', origin: 'https://maya.example.net' },
    navigator: { clipboard: clipboard && { writeText: answer('clipboard', clipboard) } },
    document: { createRange: () => ({ selectNodeContents() {} }) } });
  const p = Object.assign({ passkeysForHost: 0, userName: 'Maya Chen', onItsComputer: () => local }, window.AutonomyWelcomeWays);
  return { p, ob, asked, events, later, names: () => asked.map((a) => a[0]) };
}
async function toPassword(o) { const x = page(o); await x.p.openWays(); x.p.waysCodeTick = true; await x.p.waysSavedIt(); return x; }
async function toPasskey(o) { const x = await toPassword(o); x.p.waysPassword = PASSWORD; await x.p.waysSavePassword(); x.p.waysSettling = false; return x; }

it('one after the other, to the end', async () => {
  const { p, asked, events } = await toPasskey();
  assert.equal(p.waysRow(), 2);
  await p.waysCreatePasskey();
  assert.equal(p.waysRow(), 3);
  assert.equal(p.waysDone, false);
  p.waysContinue();
  assert.equal(p.waysDone, true);
  assert.deepEqual(asked, [['heldState'], ['newRecovery'], ['store'], ['save', PASSWORD], ['passkey', PASSWORD]]);
  assert.deepEqual(events, ['autonomy:identity-changed']);
});

describe('the code', () => {
  it('stands whole, with its hyphens, until it is said to be saved', async () => {
    const { p, names } = page();
    await p.openWays();
    assert.equal(p.waysGroups().map((g, i) => p.waysGroup(i)).join(''), CODE);
    await p.waysSavedIt();                                   // not ticked
    assert.ok(!names().includes('store'));
    p.waysCodeTick = true;
    await p.waysSavedIt();
    assert.equal(p.waysCode, '');
    assert.equal(p.waysRow(), 1);
  });
  it('not stored: it stays, unticked, with the reason', async () => {
    const { p } = await toPassword({ store: new Error('that did not arrive') });
    assert.deepEqual([p.waysRow(), p.waysCodeTick, p.waysCode, p.waysError], [0, false, CODE, 'That did not arrive.']);
  });
  it('saved before: no new one is made', async () => {
    const { p, names } = page({ held: { recoverySaved: true } });
    await p.openWays();
    assert.equal(p.waysRow(), 1);
    assert.deepEqual(names(), ['heldState']);
  });
  it('a new one in place of one that was shown says so', async () => {
    const { p } = page({ recovery: { printable: CODE, renewed: true } });
    await p.openWays();
    assert.equal(p.waysRenewed, true);
    assert.match(HTML, /x-show="waysRenewed"[^>]*><strong>This is a new code\. The one you saw before doesn’t work\./);
  });
  it('Copy says what happened', async () => {
    const good = page({ clipboard: true }); await good.p.openWays(); await good.p.waysCopy({});
    assert.equal(good.p.waysSaid, 'Copied.');
    assert.deepEqual(good.asked.at(-1), ['clipboard', CODE]);
    for (const clipboard of [undefined, new Error('no')]) {
      const { p } = page({ clipboard }); await p.openWays(); await p.waysCopy({});
      assert.equal(p.waysSaid, 'Marked. Copy it from here.');
    }
  });
  it('Save as PDF says where it went; a closed share sheet is no fault', async () => {
    const closed = Object.assign(new Error('x'), { name: 'AbortError' });
    for (const [pdf, said] of [['shared', ''], ['downloaded', 'Look in your downloads. Print it or move it to a safe place.'], [closed, ''],
      [new Error('x'), 'The PDF couldn’t be made. Copy the code instead.'], [undefined, 'The PDF couldn’t be made. Copy the code instead.']]) {
      const { p } = page({ pdf }); await p.openWays(); await p.waysPdf();
      assert.equal(p.waysSaid, said);
    }
  });
});

describe('the password', () => {
  it('too short is not sent', async () => {
    const { p, names } = await toPassword();
    p.waysPassword = 'eleven char';
    await p.waysSavePassword();
    assert.ok(!names().includes('save'));
  });
  it('not saved: what was typed stays, and it can be sent again', async () => {
    const { p } = await toPassword({ save: new Error('That is too easy to guess.') });
    p.waysPassword = PASSWORD;
    await p.waysSavePassword();
    assert.deepEqual([p.waysRow(), p.waysPassword, p.waysError, p.waysBusy], [1, PASSWORD, 'That is too easy to guess.', '']);
  });
  it('a broken connection has its own words', async () => {
    const { p } = await toPassword({ save: new TypeError('Failed to fetch') });
    p.waysPassword = PASSWORD;
    await p.waysSavePassword();
    assert.equal(p.waysError, 'Autonomy didn’t answer. Try again in a moment.');
  });
  it('pressed twice it is saved once', async () => {
    const { p, names } = await toPassword();
    p.waysPassword = PASSWORD;
    await Promise.all([p.waysSavePassword(), p.waysSavePassword()]);
    assert.equal(names().filter((n) => n === 'save').length, 1);
  });
  it('is not left on the page’s state', async () => {
    const { p } = await toPasskey();
    assert.ok(!JSON.stringify(p).includes(PASSWORD));
  });
  it('says for which address the browser keeps it, where another one is still coming', async () => {
    const { p } = await toPassword();
    const usual = 'We recommend a password manager, like your browser’s or Apple’s Keychain.';
    for (const [stays, origin, says] of [[false, 'https://studio.example.net', usual], [true, 'https://studio.example.net', usual + ' Your browser saves the password for this address only.'],
      [true, 'https://maya.example.net', usual], [false, null, usual]]) {       // the third: arrived there after all
      p.staying = () => stays; p.reach = { origin };
      assert.equal(p.waysKeeps(), says);
    }
  });
  it('the browser is told whose it is and that it is new', () => {
    assert.match(HTML, /name="username" autocomplete="username" :value="userName"/);
    assert.match(HTML, /name="password" autocomplete="new-password"/);
  });
  it('the meter is the rule’s own, with the person’s name; what it refuses can’t be saved', async () => {
    const { passwordStrength } = await import('../static/js/ceremony/password-policy.js');
    const { p, names } = await toPassword({ measure: passwordStrength });
    for (const [typed, word, may] of [['', '', false], ['too few', 'Too short', false], ['  elevenchars  ', 'Too short', false], ['Maya Chen Maya', 'Too easy to guess', false],
      ['summerholiday2024', 'OK', true], [PASSWORD, 'Strong', true]]) {
      p.waysPassword = typed;
      assert.deepEqual([p.waysMeter().word, p.waysPasswordReady()], [word, may], typed);
    }
    p.waysPassword = 'Maya Chen Maya';
    await p.waysSavePassword();
    assert.ok(!names().includes('save'));
    assert.match(KEY, /passwordStrength: async function/);
  });
});

describe('the passkey', () => {
  it('Not now goes on, and is remembered for this address', async () => {
    const { p, events } = await toPasskey();
    p.waysNotNow();
    assert.deepEqual(events, ['autonomy:passkey-skipped'], 'remembered at the tap: the page may be loaded anew before Continue');
    assert.deepEqual([p.waysRow(), p.waysMark(2)], [3, 'later']);
    p.waysContinue();
    assert.deepEqual(events, ['autonomy:passkey-skipped', 'autonomy:identity-changed']);
  });
  it('Not now leads on while the device is still waited for, and the waiting ends', async () => {
    const { p, ob } = await toPasskey();
    let stop; const given = [];
    ob.createPasskey = () => new Promise((_, no) => { stop = no; });
    ob.abandonPasskey = () => { given.push('up'); stop(Object.assign(new Error('abandoned'), { abandoned: true })); };
    const waiting = p.waysCreatePasskey();
    assert.equal(p.waysBusy, 'passkey');
    p.waysNotNow();
    await waiting;
    assert.deepEqual([given, p.waysRow(), p.waysPasskey, p.waysBusy, p.waysError], [['up'], 3, 'later', '', '']);
    assert.match(KEY, /abandonPasskey: _abandonPasskey/);
  });
  it('cancelled: it can be tried again, and Not now still goes on', async () => {
    const { p } = await toPasskey({ passkey: new Error('enrollment was cancelled or timed out — try again') });
    await p.waysCreatePasskey();
    assert.deepEqual([p.waysRow(), p.waysBusy], [2, '']);
    assert.equal(p.waysError, 'No passkey was made. Try again, or choose Not now.');
    p.waysNotNow();
    assert.deepEqual([p.waysRow(), p.waysError], [3, '']);
  });
  it('page opened again after the password: it is asked for once', async () => {
    const { p, asked } = page({ held: { state: 'finished', recoverySaved: true } });
    await p.openWays();
    assert.equal(p.waysRow(), 2);
    assert.equal(p.waysPasskeyNeedsPassword(), true);
    await p.waysCreatePasskey();
    assert.equal(p.waysError, 'Type your password.');
    p.waysPassword = PASSWORD;
    await p.waysCreatePasskey();
    assert.deepEqual(asked.at(-1), ['passkey', PASSWORD]);
  });
  it('never the browser’s own words; a wrong password and no answer are told as what they are', async () => {
    for (const [e, said] of [[Object.assign(new Error('The operation is insecure.'), { name: 'SecurityError' }), 'No passkey was made. Try again, or choose Not now.'],
      [new Error('that password does not open your identity — check it and try again'), 'That password isn’t right. Try again.'],
      [new TypeError('Failed to fetch'), 'Autonomy didn’t answer. Try again in a moment.']]) {
      const { p } = await toPasskey({ passkey: e });
      await p.waysCreatePasskey();
      assert.deepEqual([p.waysRow(), p.waysError], [2, said]);
    }
  });
  it('one that can’t open Autonomy is never ticked; another try and Not now stand there', async () => {
    const said = [...KEY.matchAll(/'((?:This passkey can|The passkey couldn)[^']+)'/g)].map((m) => m[1].replace('\\u2019', '’').replace('\\u2019', '’'));
    assert.ok(said.length);
    for (const sentence of said) {
      const { p } = await toPasskey({ passkey: Object.assign(new Error(sentence), { name: 'PasskeyNotUsable' }) });
      await p.waysCreatePasskey();
      assert.deepEqual([p.waysRow(), p.waysPasskey, p.waysBusy, p.waysError], [2, '', '', sentence]);
      p.waysNotNow();
      assert.equal(p.waysRow(), 3);
    }
  });
  it('one that is there already is ticked, not an error', async () => {
    const { p } = await toPasskey({ passkey: new Error('this device is already enrolled') });
    await p.waysCreatePasskey();
    assert.deepEqual([p.waysRow(), p.waysMark(2), p.waysError], [3, 'ok', '']);
    const again = page({ held: { state: 'finished', recoverySaved: true } });
    again.p.passkeysForHost = 1;
    await again.p.openWays();
    assert.equal(again.p.waysRow(), 3);
  });
  it('for a moment the row’s buttons are visibly off: a second tap was meant for Save password', async () => {
    const { p, names, later } = await toPassword();
    p.waysPassword = PASSWORD;
    await p.waysSavePassword();
    assert.equal(p.waysSettling, true);
    p.waysNotNow();
    await p.waysCreatePasskey();
    assert.equal(p.waysRow(), 2);
    assert.ok(!names().includes('passkey'));
    for (const button of ['none', 'create', 'later-button']) assert.match(HTML, new RegExp(`data-testid="ways-passkey-${button}" :disabled="[^"]*waysSettling"`));
    const [ms, over] = later.pop();
    assert.equal(ms, 600);
    over();
    await p.waysCreatePasskey();
    assert.equal(p.waysPasskey, 'made');
  });
  it('says what it means to have none: at the network’s address only a passkey opens the door for good', async () => {
    const { p } = await toPasskey();
    for (const [mode, origin, door] of [['autonomy', 'https://maya.example.net', true], ['autonomy', 'https://studio.example.net', false],
      ['tailscale', 'https://maya.example.net', false], ['local', null, false]]) {
      p.reach = { mode, origin };
      for (const when of ['before', 'cannot', 'later']) assert.equal(/12 hours at most/.test(p.waysWithout(when)), door, mode + ' ' + when);
      assert.equal(/sign in with your password/.test(p.waysWithout('cannot')), !door);
      for (const [passkey, line] of [['', door], ['later', door], ['made', false]]) {
        p.waysPasskey = passkey;
        assert.equal(/a passkey opens it\.$/.test(p.waysLede()), line, mode + ' ' + passkey);
        assert.equal(/This is where you sign in from today on\.$/.test(p.waysLede()), !line);
      }
    }
  });
  it('a browser without passkeys is told, not asked', async () => {
    const { p } = await toPasskey({ can: false });
    assert.equal(p.waysPasskeyPossible(), false);
  });
});

describe('the line under the title', () => {
  it('names the address', async () => {
    const { p } = page(); await p.openWays();
    assert.equal(p.waysLede(), 'You’re at maya.example.net now. This is where you sign in from today on.');
  });
  it('on the computer itself: each opens the account by itself, only once that is so', async () => {
    for (const [opens, line] of [[true, 'Each one opens your account by itself.'], [false, '']]) {
      const { p } = await toPasskey({ local: true, passkey: { opens } });
      assert.equal(p.waysLede(), '');
      await p.waysCreatePasskey();
      assert.equal(p.waysLede(), line);
    }
  });
});

it('what went wrong stands in the row that is open', () => {
  assert.equal(HTML.match(/{{ wrong }}/g).length, 4);         // while it opens, and once in each row
});

it('no answer when it opens: the page can look again', async () => {
  const { p } = page({ held: new TypeError('Failed to fetch') });
  await p.openWays();
  assert.deepEqual([p.waysRead, p.waysError], [false, 'Autonomy didn’t answer. Try again in a moment.']);
});

describe('when the page stands', () => {
  function app(state) {
    global.window = { AutonomyOnboarding: { canCreatePasskey: () => true } };
    global.location = { origin: 'https://maya.example.net', host: 'maya.example.net', hostname: 'maya.example.net' };
    vm.runInThisContext(SRC);
    const at = require.resolve('../static/js/pages/welcome.js');
    delete require.cache[at];
    const a = require(at).welcomeApp();
    delete global.window.AutonomyWelcomeWays;
    return Object.assign(a, { newOrder: true, hasIdentity: true, hasRecovery: true, reach: { recorded: true, mode: 'local' },
      reachAwayFromFinal: () => false, showVault: () => false }, state);
  }
  for (const [what, state, step] of [
    ['the key is held', { heldUnfinished: true, hasRecovery: false }, 'ways'],
    ['the password is saved and the page looks again: the passkey is still to come', { waysRead: true }, 'ways'],
    ['the passkey is made, before Continue', { waysRead: true, passkeysForHost: 1 }, 'ways'],
    ['reloaded after the password', {}, 'ways'],
    ['Continue', { waysRead: true, waysDone: true, passkeysForHost: 1 }, 4],
    ['finished, reloaded', { passkeysForHost: 1 }, 4],
    ['no passkey wanted, reloaded', { passkeySkipped: true }, 4],
    ['set up in the old order without a recovery code', { hasRecovery: false }, 3],
    ['today’s order', { newOrder: false }, 3],
  ]) it(what, () => assert.equal(app(state).step, step));
});

it('the name field nobody sees stays inside its row, and there is one Show', () => {
  const CSS = read('static/css/onboarding.css');
  assert.match(CSS, /\.way-open \{[^}]*position: relative/, 'else it lengthens the page: two scroll bars');
  assert.match(CSS, /\.way-field input::-ms-reveal[^{]*\{ display: none/);
});
