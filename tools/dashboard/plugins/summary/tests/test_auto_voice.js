// Auto says its answers (page/auto-voice.js): a new one, once, here; and silence beats everything.
const { it, beforeEach, afterEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { JSDOM } = require('jsdom');

const CODE = fs.readFileSync(path.join(__dirname, '..', 'page', 'auto-voice.js'), 'utf8');
const tick = (ms = 5) => new Promise((r) => setTimeout(r, ms));
let w, v, page, calls, played, server, old, made, did;

function piece(n) { return new Uint8Array(n); }
beforeEach(async () => {
  w = new JSDOM('<button id="b">x</button><div id="line"></div>', { url: 'https://dash.test/summary', runScripts: 'outside-only', pretendToBeVisual: true }).window;
  page = { shows: true, listening: false, drawn: 0 };
  calls = []; played = []; server = { here: true, aloud: true, pieces: [piece(481), piece(479)], hold: null, status: 200 };
  made = 0; did = [];
  w.AudioContext = class {
    constructor() { made += 1; this.state = 'suspended'; this.currentTime = 0; }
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
    return { ok: true, status: server.status, body: server.status === 200 ? { getReader: () => ({ read: async () => {
      if (server.hold && left.length === 1) await new Promise((ok, no) => o.signal.addEventListener('abort', () => no(new Error('gone'))));
      return left.length ? { value: left.shift(), done: false } : { done: true };
    } }) } : null };
  };
  w.eval(CODE);
  v = w.AutoVoice.make({ shows: () => page.shows, listening: () => page.listening, changed: () => { page.drawn += 1; } });
  old = { id: 'old', text: 'Old.', at: ago(60) }; v.heard(old);
  v.opened(); await tick(); touch();
});
afterEach(() => { v.hush(); w.close(); });
const ago = (s) => new Date(Date.now() - s * 1000).toISOString();
const touch = (el = w.document.getElementById('b')) => el.dispatchEvent(new w.Event('pointerdown', { bubbles: true }));
const answer = (id = 'a1', s = 1) => ({ id, text: 'It ran \n this morning.', at: ago(s) });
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
  v.heard(old); v.heard(answer('late', 100)); const a = answer(); v.heard(a); v.heard(a); await tick();
  assert.deepEqual(said().map((s) => s.answer), ['a1']);
});

for (const [why, set] of [['Auto\'s page isn\'t in front', () => { page.shows = false; }], ['a microphone is open', () => { page.listening = true; }], ['the page is hidden', () => { Object.defineProperty(w.document, 'hidden', { value: true }); }]]) {
  it('nothing is asked for while ' + why + ', and nothing is said later instead', async () => {
    set(); const a = answer(); v.heard(a); await tick(); page.shows = true; page.listening = false; v.heard(a); await tick();
    assert.deepEqual(said(), []);
  });
}

it('a page they haven\'t touched stays silent: they are at another one', async () => {
  const u = w.AutoVoice.make({ shows: () => true, listening: () => false, changed() {} }); u.heard(null); u.opened(); await tick(); u.heard(answer()); await tick();
  assert.deepEqual(said(), []);
});

for (const [why, does] of [['a tap', () => touch()], ['a key', () => w.document.body.dispatchEvent(new w.Event('keydown', { bubbles: true }))], ['a microphone', () => { page.listening = true; }], ['leaving Auto\'s page', () => { page.shows = false; }], ['leaving the page', () => w.dispatchEvent(new w.Event('pagehide'))]]) {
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

it('while a microphone is open no tap makes or resumes a sound output', async () => {
  const u = w.AutoVoice.make({ shows: () => true, listening: () => page.listening, changed() {} }); u.opened(); await tick();
  const before = made; page.listening = true; tapped(); assert.equal(made, before);
  w.dispatchEvent(new w.Event('summary:microphone')); did = []; tapped(); assert.deepEqual(did, []);
  page.listening = false; touch(); assert.equal(made, before + 1);
});

it('the tap on the microphone itself makes none either', () => {
  w.dispatchEvent(new w.Event('summary:microphone')); did = [];
  const m = w.document.createElement('button'); m.className = 'mic'; w.document.body.append(m); tapped(m); assert.deepEqual(did, []);
});

it('before a microphone is asked for it is silent and its output suspended', async () => {
  server.hold = true; v.heard(answer()); await tick(); assert.equal(v.speaking(), true); did = [];
  w.dispatchEvent(new w.Event('summary:microphone'));
  assert.equal(v.speaking(), false); assert.deepEqual(did, ['suspend']); assert.ok(played.every((s) => s.stopped));
});

it('after Send it speaks again if the browser lets it', async () => {
  w.dispatchEvent(new w.Event('summary:microphone')); page.listening = true; tapped(); page.listening = false;
  v.heard(answer()); await tick(20); assert.deepEqual(said().map((s) => s.answer), ['a1']); assert.equal(played.length, 2);
});

it('and if not, that answer is lost: nothing is asked for, and nothing later', async () => {
  w.dispatchEvent(new w.Event('summary:microphone')); server.mute = true; const a = answer(); v.heard(a); await tick(20);
  assert.deepEqual(said(), []); server.mute = false; touch(); v.heard(a); await tick(20); assert.deepEqual(said(), []);
});

for (const [why, leaves, back] of [
  ['Auto\'s page is left', () => { page.shows = false; v.left(); }, () => { page.shows = true; }],
  ['the page is hidden', () => { Object.defineProperty(w.document, 'hidden', { value: true, configurable: true }); w.document.dispatchEvent(new w.Event('visibilitychange')); }, () => { Object.defineProperty(w.document, 'hidden', { value: false, configurable: true }); }],
  ['the page goes', () => w.dispatchEvent(new w.Event('pagehide')), () => {}],
]) {
  it('when ' + why + ' no output of ours runs on; back there a tap brings it back', async () => {
    v.heard(answer()); await tick(20); did = []; leaves(); assert.deepEqual(did, ['suspend']); assert.equal(v.speaking(), false);
    if (!page.shows) { tapped(); assert.deepEqual(did, ['suspend'], 'taps elsewhere on the page don\'t'); }
    back(); touch(); assert.equal(did.at(-1), 'resume');
  });
}

it('a tap in the app around the page suspends it: it may be on the app\'s microphone', async () => {
  const outer = new JSDOM('', { url: 'https://dash.test/', pretendToBeVisual: true }).window;
  Object.defineProperty(w, 'parent', { value: outer, configurable: true }); w.eval(CODE);
  const u = w.AutoVoice.make({ shows: () => true, listening: () => false, changed() {} }); u.opened(); await tick(); touch(); did = [];
  outer.document.body.dispatchEvent(new outer.Event('pointerdown', { bubbles: true })); assert.deepEqual(did, ['suspend']); outer.close();
});

it('a microphone opened while it is being resumed wins', async () => {
  w.dispatchEvent(new w.Event('summary:microphone')); did = []; v.heard(answer()); page.listening = true; await tick(20);
  assert.deepEqual(said(), []); assert.equal(did.at(-1), 'suspend');
});

it('dictation says so before it asks for the microphone, and Auto\'s page counts the app\'s own microphone', () => {
  const at = (f, a) => { const c = fs.readFileSync(path.join(__dirname, '..', 'page', f), 'utf8'), i = c.indexOf(a); assert.ok(i > 0, a); return i; };
  assert.ok(at('dictate.js', "new Event('summary:microphone')") < at('dictate.js', "if (typeof ask === 'function') ask();"));
  at('auto.js', "s.micMode === 'listening' || s.micMode === 'vad_paused'");
});
