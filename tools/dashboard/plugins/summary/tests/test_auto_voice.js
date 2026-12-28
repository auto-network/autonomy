// Auto says its answers (page/auto-voice.js): a new one, once, here; and only their own voice or the loudspeaker stops it.
const { it, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const CODE = fs.readFileSync(path.join(__dirname, '..', 'page', 'auto-voice.js'), 'utf8');
const tick = (ms = 90) => new Promise((r) => setTimeout(r, ms));
let w, v, page, calls, played, server, old, made, did, ctxs;

function piece(n) { return new Uint8Array(n); }
beforeEach(async () => {
  w = new JSDOM('<button id="b">x</button><div id="line"></div>', { url: 'https://dash.test/summary', runScripts: 'outside-only', pretendToBeVisual: true }).window;
  page = { shows: true, listening: false, drawn: 0 };
  calls = []; played = []; server = { here: true, aloud: true, pieces: [piece(481), piece(479)], hold: null, status: 200 };
  made = 0; did = []; ctxs = [];
  server.Context = w.AudioContext = class {
    constructor() { made += 1; ctxs.push(this); this.state = 'suspended'; this.from = Date.now(); this.still = !!server.still; }
    get currentTime() { return this.state === 'running' && !this.still ? (Date.now() - this.from) / 1000 + 1 : 1; }
    close() { did.push('close'); this.state = 'closed'; return Promise.resolve(); }
    resume() { did.push('resume'); if (server.mute) return Promise.reject(new Error('NotAllowedError')); this.state = 'running'; return Promise.resolve(); }
    suspend() { did.push('suspend'); this.state = 'suspended'; return Promise.resolve(); }
    createBuffer(c, n, r) { assert.equal(r, 24000); return { duration: n / r, getChannelData: () => new Float32Array(n), n }; }
    createBufferSource() { const s = { connect() {}, start(at) { s.at = at; played.push(s); }, stop() { s.stopped = true; } }; return s; }
  };
  w.AbortController = AbortController;
  w.fetch = async (u, o) => {
    const what = String(u).replace('/api/auto/', ''); calls.push([o.method, what, o.body ? JSON.parse(o.body) : null]);
    if (what === 'voice') return { ok: true, json: async () => ({ here: server.here, aloud: server.aloud }) };
    if (what !== 'say') return { ok: true, status: 204 };
    const left = server.pieces.slice();
    return { ok: true, status: server.status, headers: new Map([['X-Auto-Voice', server.why]]), body: server.status === 200 ? { getReader: () => ({ read: async () => {
      if (server.hold && left.length === 1) await new Promise((ok, no) => o.signal.addEventListener('abort', () => no(new Error('gone'))));
      return left.length ? { value: left.shift(), done: false } : { done: true };
    } }) } : null };
  };
  w.eval(CODE);
  v = w.AutoVoice.make({ shows: () => page.shows, listening: () => page.listening, changed: () => { page.drawn += 1; }, sorry: (tap) => { page.sorry = (page.sorry || 0) + 1; page.tap = tap; } });
  old = { id: 'old', text: 'Old.', at: ago(60) }; v.heard(old);
  v.opened(); await tick(); touch();
});
afterEach(() => { v.hush(); w.close(); });
const ago = (s) => new Date(Date.now() - s * 1000).toISOString();
const touch = (el = w.document.getElementById('b')) => el.dispatchEvent(new w.Event('pointerdown', { bubbles: true }));
const answer = (id = 'a1', s = 1) => ({ id, text: 'It ran \n this morning.', at: ago(s) });
const told = () => calls.filter((c) => c[1] === 'told').map((c) => c[2]);
const mic = () => w.dispatchEvent(new w.Event('summary:microphone'));
const said = () => calls.filter((c) => c[1] === 'say').map((c) => c[2]);

it('a new answer is said, whole and in order, and the voice was woken before', async () => {
  v.heard(answer()); await tick();
  assert.deepEqual(said(), [{ text: 'It ran this morning.', answer: 'a1', again: false }]);
  assert.deepEqual(played.map((s) => s.buffer.n), [240, 240], 'an odd byte waits for its other half');
  assert.ok(played[1].at >= played[0].at + 0.01 - 1e-9);
  assert.ok(calls.findIndex((c) => c[1] === 'wake') < calls.findIndex((c) => c[1] === 'say'));
  played.slice().forEach((s) => s.onended()); assert.equal(v.speaking(), false);
});

it('not what stood here before, not twice, and not what comes late', async () => {
  v.heard(old); v.heard(answer('late', 200)); const a = answer(); v.heard(a); v.heard(a); await tick();
  assert.deepEqual(said().map((s) => s.answer), ['a1']);
});

for (const [why, set] of [['Auto\'s page isn\'t in front', () => { page.shows = false; }], ['a microphone is open', () => { page.listening = true; }], ['the page is hidden', () => { Object.defineProperty(w.document, 'hidden', { value: true }); }]]) {
  it('nothing is asked for while ' + why + ', and nothing is said later instead', async () => {
    set(); const a = answer(); v.heard(a); await tick(); page.shows = true; page.listening = false; v.heard(a); await tick();
    assert.deepEqual(said(), []);
  });
}

it('a page they haven\'t touched stays silent: they are at another one', async () => {
  delete w.AUTO_VOICE; const u = w.AutoVoice.make({ shows: () => true, listening: () => false, changed() {} }); u.heard(null); u.opened(); await tick(); u.heard(answer()); await tick();
  assert.deepEqual(said(), []);
});

const on = (name, make = () => new w.Event(name, { bubbles: true })) => () => w.document.getElementById('b').dispatchEvent(make());
for (const [why, does] of [['a tap', on('pointerdown')], ['a finger lifted', on('touchend')], ['a click in a menu', on('click')], ['a key', on('keydown')], ['typing', on('input')], ['scrolling', () => { on('scroll')(); on('wheel')(); on('touchmove')(); }],
  ['another organization chosen', () => { const tab = w.document.createElement('button'); tab.setAttribute('role', 'tab'); w.document.body.append(tab); tapped(tab); page.shows = false; v.left(); }],
  ['Auto\'s page left', () => { page.shows = false; v.left(); }], ['the dashboard hidden', () => hides(true)]]) {
  it(why + ' does not stop it: it is said to its end', async () => {
    let go; server.hold = false; v.heard(answer()); await tick(); assert.equal(v.speaking(), true);
    does(); await tick(200);
    assert.equal(v.speaking(), true); assert.ok(played.length && played.every((s) => !s.stopped)); assert.equal(open(), 1);
    played.slice().forEach((s) => s.onended()); assert.deepEqual(told().map((t) => t.end), ['spoken']);
  });
}

for (const [why, does] of [['a microphone', () => { page.listening = true; }], ['dictation about to open one', () => mic()], ['the whole window going', () => w.dispatchEvent(new w.Event('pagehide'))]]) {
  it(why + ' silences it', async () => {
    server.hold = true; v.heard(answer()); await tick(); assert.equal(v.speaking(), true);
    does(); await tick(100);
    assert.equal(v.speaking(), false); assert.ok(played.every((s) => s.stopped));
  });
}

it('a voice that can\'t speak: nothing stands there, nobody is told', async () => {
  server.status = 204; v.heard(answer()); await tick();
  assert.equal(v.speaking(), false); assert.equal(played.length, 0);
});

it('the loudspeaker: not there without a voice; a tap switches on and says what stands there; while it speaks a tap is silence', async () => {
  server.here = false; server.aloud = false; v.opened(); await tick(); assert.equal(v.sign(answer()), null);
  server.here = true; v.opened(); await tick();
  const line = w.document.getElementById('line'); let b = v.sign(answer()); line.append(b); assert.equal(b.getAttribute('aria-pressed'), 'false');
  server.hold = true; touch(b); b.click(); await tick();
  assert.deepEqual(calls.filter((c) => c[1] === 'choice').map((c) => c[2]), [{ aloud: true }]);
  assert.deepEqual(said().map((s) => [s.answer, s.again]), [['a1', true]]);
  b = v.sign(answer()); line.replaceChildren(b); touch(b); assert.equal(v.speaking(), true); b.click(); assert.equal(v.speaking(), false);
  assert.equal(b.getAttribute('aria-pressed'), 'true', 'still on for the next answer');
  b = v.sign(answer()); line.replaceChildren(b); b.click(); await tick(); assert.deepEqual(calls.filter((c) => c[1] === 'choice').at(-1)[2], { aloud: false });
});

const TAPS = ['pointerdown', 'touchend', 'click', 'keydown'];
const tapped = (el = w.document.body) => TAPS.forEach((k) => el.dispatchEvent(new w.Event(k, { bubbles: true })));

const hides = (x) => { Object.defineProperty(w.document, 'hidden', { value: x, configurable: true }); w.document.dispatchEvent(new w.Event('visibilitychange')); };
const open = () => ctxs.filter((c) => c.state !== 'closed').length;
const send = () => { let b = w.document.querySelector('.send'); if (!b) { b = w.document.createElement('button'); b.className = 'send'; w.document.body.append(b); } tapped(b); };
it('a conversation: they dictate, send, and it answers aloud, each time; no output of ours while they dictate, a new one from the tap on Send', async () => {
  for (const [i, id] of ['a1', 'a2', 'a3'].entries()) {
    mic(); page.listening = true; await tick(20); assert.equal(open(), 0); tapped(); assert.equal(open(), 0, 'other taps make none');
    send(); assert.equal(open(), 1); assert.equal(made, i + 2); await tick(250); assert.equal(open(), 1, 'the microphone needs a moment to close'); page.listening = false;
    v.heard(answer(id, 0)); await tick(); assert.equal(played.length, 2); played.splice(0).forEach((s) => s.onended());
  }
  assert.deepEqual(said().map((s) => s.answer), ['a1', 'a2', 'a3']); assert.ok(!did.includes('suspend')); assert.deepEqual(told().map((t) => [t.end, t.bytes]), [['spoken', 960], ['spoken', 960], ['spoken', 960]]);
});

it('answers that come close together: each is said to its last word, in order', async () => {
  const a = answer('a1', 3), b = answer('a2', 2), c = answer('a3', 1), end = () => played.splice(0).forEach((s) => { assert.ok(!s.stopped); s.onended(); });
  v.heard([old, a]); await tick(); v.heard([old, a, b, c]); await tick(); assert.deepEqual(said().map((s) => s.answer), ['a1']);
  end(); await tick(); assert.deepEqual(said().map((s) => s.answer), ['a1', 'a2']); end(); await tick(); assert.deepEqual(said().map((s) => s.answer), ['a1', 'a2', 'a3']); end();
  assert.deepEqual(told().map((t) => t.end), ['spoken', 'spoken', 'spoken']);
});

it('right after a dictation the voice is still held silent: the answer is said a moment later, not lost', async () => {
  server.status = 204; server.why = 'busy'; v.heard(answer()); await tick(); assert.equal(v.speaking(), true); assert.equal(page.sorry, undefined);
  server.status = 200; await tick(1300); assert.deepEqual(said().map((s) => [s.answer, s.again]), [['a1', false], ['a1', true]]); assert.equal(played.length, 2);
});

it('but not once they are silent again or dictate themselves', async () => {
  server.status = 204; server.why = 'busy'; v.heard(answer()); await tick(); mic(); server.status = 200; await tick(1300); assert.equal(said().length, 1); assert.equal(played.length, 0);
});

it('a tap leaves those that wait; their own voice ends them all', async () => {
  const a = answer('a1', 3), b = answer('a2', 2); v.heard(a); await tick(); v.heard([a, b]); touch(); page.shows = false; v.left(); played.splice(0).forEach((s) => s.onended()); await tick();
  assert.deepEqual(said().map((s) => s.answer), ['a1', 'a2']); v.heard([a, b]); mic(); await tick(); assert.equal(v.speaking(), false);
  assert.deepEqual(told().map((t) => t.end), ['spoken', 'cut']); assert.equal(open(), 0);
});

it('once all is said on a page that isn\'t in front, no output of ours is left', async () => {
  v.heard(answer()); await tick(); page.shows = false; v.left(); assert.equal(open(), 1); played.slice().forEach((s) => s.onended()); assert.equal(open(), 0);
});

it('the app\'s own microphone, which says nothing before: ours is closed as soon as it is open', async () => {
  page.listening = true; await tick(300); assert.equal(open(), 0);
});

const dictates = async () => { mic(); page.listening = true; await tick(20); page.listening = false; };
for (const [why, goes, back] of [
  ['the loudspeaker is off', async () => { const b = v.sign(answer('x')); w.document.getElementById('line').replaceChildren(b); touch(b); b.click(); await tick(); }, async () => { server.aloud = true; v.opened(); await tick(); }],
  ['they switched it off elsewhere', async () => { server.aloud = false; v.opened(); await tick(); }, async () => { server.aloud = true; v.opened(); await tick(); }],
  ['Auto\'s page is left', async () => { page.shows = false; v.left(); }, async () => { page.shows = true; }],
  ['they look at another page', async () => { hides(true); }, async () => { hides(false); await tick(); }],
  ['the page goes', async () => w.dispatchEvent(new w.Event('pagehide')), async () => {}],
]) {
  it('when ' + why + ' no output of ours stands beside a dictation; back there, after a tap, it speaks', async () => {
    assert.equal(open(), 1); await goes(); await dictates(); assert.equal(open(), 0);
    if (!page.shows) { tapped(); assert.equal(open(), 0, 'nor by taps elsewhere on the page'); }
    await back(); tapped(); assert.equal(open(), 1); v.heard(answer('a9', 0)); await tick(); assert.equal(said().length, 1); assert.equal(played.length, 2);
  });
}

it('back from another page without a tap: the next answer is heard where the browser allows it', async () => {
  hides(true); await tick(); hides(false); await tick(); assert.equal(open(), 0); v.heard(answer()); await tick(); assert.equal(open(), 1); assert.equal(played.length, 2);
});

it('left while it is asked whether it plays: it is still said', async () => {
  ctxs[0].still = true; v.heard(answer()); await tick(50); page.shows = false; v.left(); await tick(900); assert.equal(said().length, 1); assert.equal(played.length, 2);
});

it('the tap on the microphone makes none', () => {
  mic(); const m = w.document.createElement('button'); m.className = 'mic'; w.document.body.append(m); tapped(m); assert.equal(open(), 0);
});

it('a microphone silences it at once, also while it wakes up', async () => {
  server.hold = true; v.heard(answer()); await tick(); assert.equal(v.speaking(), true); mic();
  assert.equal(v.speaking(), false); assert.ok(played.length && played.every((s) => s.stopped)); assert.deepEqual(told().map((t) => [t.end, t.why]), [['cut', 'microphone']]);
  w.fetch = ((f) => (u, o) => (/say$/.test(u) ? new Promise(() => {}) : f(u, o)))(w.fetch);
  touch(); v.heard(answer('a2', 0)); await tick(); assert.equal(v.speaking(), true); mic(); assert.equal(v.speaking(), false);
});

it('an output that says it runs and stands still (Safari\'s engine after a resume) is replaced, and the answer heard', async () => {
  ctxs[0].still = true; v.heard(answer()); await tick(600);
  assert.equal(made, 2); assert.deepEqual(did.filter((d) => d === 'close'), ['close']); assert.equal(played.length, 2); assert.equal(page.sorry, undefined);
});

it('if no new one plays without a tap, that is said; the next tap makes one, and the loudspeaker says what was missed', async () => {
  ctxs[0].still = true; server.still = true; const a = answer(); v.heard(a); await tick(1000);
  assert.deepEqual(said(), []); assert.deepEqual([page.sorry, page.tap], [1, true]); assert.deepEqual(told().map((t) => [t.end, t.why]), [['skipped', 'silent']]);
  server.still = false; const line = w.document.getElementById('line'), b = v.sign(a); assert.equal(b.getAttribute('aria-label'), 'Hear this answer'); line.replaceChildren(b); tapped(b); b.onclick({ stopPropagation() {} }); await tick();
  assert.deepEqual(said().map((s) => [s.answer, s.again]), [['a1', true]]); assert.equal(calls.filter((c) => c[1] === 'choice').length, 0, 'not switched off');
});

it('an output that stops in the middle: it doesn\'t stand there as speaking for ever', async () => {
  server.hold = true; v.heard(answer()); await tick(); assert.equal(v.speaking(), true); ctxs[0].still = true; await tick(1000);
  assert.equal(v.speaking(), false); assert.deepEqual([page.sorry, page.tap], [1, true]);
});

it('what came while a microphone was open is not said later by itself; a tap on the loudspeaker says it', async () => {
  page.listening = true; const a = answer(); v.heard(a); await tick(); page.listening = false; v.heard(a); await tick(); assert.deepEqual(said(), []);
  assert.deepEqual(told().map((t) => [t.end, t.why]), [['skipped', 'microphone']]); const b = v.sign(a); w.document.getElementById('line').replaceChildren(b); b.click(); await tick(); assert.equal(said().length, 1);
});

/* the dashboard's window with the front page in a frame of it: the frame goes with every other page, the player stays */
const inApp = async () => {
  const app = new JSDOM('', { url: 'https://dash.test/', runScripts: 'outside-only', pretendToBeVisual: true }).window;
  Object.assign(app, { AudioContext: server.Context, AbortController, fetch: w.fetch });
  const front = () => {
    const f = new JSDOM('<button id="b">x</button><div id="line"></div>', { url: 'https://dash.test/summary', runScripts: 'outside-only' }).window;
    Object.defineProperty(f, 'parent', { value: app }); f.eval(CODE);
    const u = f.AutoVoice.make({ shows: () => true, listening: () => false, changed() {} });
    return { f, u, goes: () => Object.defineProperty(f, 'closed', { value: true }) };
  };
  return { app, front };
};
const started = async (p) => { p.u.heard(null); p.u.opened(); await tick(); touch(p.f.document.getElementById('b')); p.u.heard(answer()); await tick(); assert.equal(p.u.speaking(), true); };

it('another page of the dashboard takes the frame away: the answer is said to its end, and the one that waits after it', async () => {
  const { app, front } = await inApp(), first = front(); server.pieces = [piece(480)]; const a = answer(); first.u.heard(null); first.u.opened(); await tick(); touch(first.f.document.getElementById('b')); first.u.heard(a); await tick(); first.u.heard([a, answer('a2', 0)]);
  first.goes(); app.document.body.dispatchEvent(new app.Event('pointerdown', { bubbles: true })); await tick(300);
  assert.equal(first.u.speaking(), true); assert.ok(played.every((s) => !s.stopped));
  played.splice(0).forEach((s) => s.onended()); await tick(); assert.deepEqual(said().map((s) => s.answer), ['a1', 'a2']);
  played.splice(0).forEach((s) => s.onended()); assert.equal(ctxs.at(-1).state, 'closed', 'no output of ours is left there'); app.close();
});

it('back on the front page it is the same player: the new page shows it speaking, and its loudspeaker stops it', async () => {
  const { app, front } = await inApp(), first = front(); await started(first); first.goes();
  const again = front(); again.u.heard(answer()); again.u.opened(); await tick();
  const b = again.u.sign(answer()); assert.equal(b.ownerDocument, again.f.document); assert.match(b.className, /now_/);
  b.click(); assert.equal(again.u.speaking(), false); assert.ok(played.every((s) => s.stopped)); assert.equal(said().length, 1, 'what stood there is not said again'); app.close();
});

it('the app\'s microphone, on a page that has no front page, stops it', async () => {
  const { app, front } = await inApp(), first = front(); await started(first); first.goes();
  app.Alpine = { store: () => ({ boundSessionId: 's', micMode: 'listening' }) }; await tick(200);
  assert.equal(first.u.speaking(), false); assert.ok(played.every((s) => s.stopped)); app.close();
});

it('what is told about an answer has no word of it', async () => {
  v.heard(answer()); await tick(); played.slice().forEach((s) => s.onended());
  assert.deepEqual(Object.keys(told()[0]).sort(), ['bytes', 'end', 'played', 'ready', 'state', 'waited', 'why']); assert.ok(!JSON.stringify(told()).includes('morning'));
});

it('dictation says so before it asks for the microphone, and Auto\'s page counts the app\'s own microphone', () => {
  const at = (f, a) => { const c = fs.readFileSync(path.join(__dirname, '..', 'page', f), 'utf8'), i = c.indexOf(a); assert.ok(i > 0, a); return i; };
  assert.ok(at('dictate.js', "new Event('summary:microphone')") < at('dictate.js', "if (typeof ask === 'function') ask();"));
  at('auto.js', "s.micMode === 'listening' || s.micMode === 'vad_paused'");
});

it('while the voice wakes up the loudspeaker shows it; a tap elsewhere leaves it, a tap on the loudspeaker calls it off', async () => {
  w.fetch = ((f) => (u, o) => (/say$/.test(u) ? new Promise(() => {}) : f(u, o)))(w.fetch);
  v.heard(answer()); await tick(20); const b = v.sign(answer()); w.document.getElementById('line').replaceChildren(b);
  assert.match(b.className, /soon_/); assert.equal(b.getAttribute('aria-label'), 'Auto is about to speak');
  touch(); assert.equal(v.speaking(), true); touch(b); b.click(); assert.equal(v.speaking(), false); assert.equal(calls.filter((c) => c[1] === 'choice').length, 0, 'still switched on');
});

const tapSign = async (a) => { server.aloud = false; v.opened(); await tick(); const line = w.document.getElementById('line'), b = v.sign(a); line.replaceChildren(b); touch(b); b.click(); await tick(30); };

it('they tapped for it and it can\'t speak: that is said, once; so it is when the voice is away, but not when another page said it', async () => {
  server.status = 204; server.why = 'service'; await tapSign(answer()); await tick(); assert.deepEqual([page.sorry, page.tap], [1, false]); assert.equal(v.speaking(), false);
  for (const [id, why, n] of [['a2', 'said', 1], ['a4', 'service', 2]]) { server.why = why; v.heard(answer(id, 0.5 - id[1] / 10)); await tick(); assert.equal(page.sorry, n, why); }
});

it('the browser let the output go while the voice woke up: it is taken up again, whole and in order', async () => {
  const f = w.fetch; w.fetch = async (u, o) => { if (/say$/.test(u)) for (const c of ctxs) c.state = 'suspended'; return f(u, o); };
  await tapSign(answer()); await tick(); assert.deepEqual(played.map((s) => s.buffer.n), [240, 240]); assert.equal(page.sorry, undefined);
});

it('and if it isn\'t given back, that is said', async () => {
  const f = w.fetch; w.fetch = async (u, o) => { if (/say$/.test(u)) { for (const c of ctxs) c.state = 'suspended'; server.mute = true; } return f(u, o); };
  await tapSign(answer()); await tick(1000); assert.equal(played.length, 0); assert.deepEqual([page.sorry, page.tap], [1, true]);
});
