// The front page has its own microphone (front_page.own_microphone). The shipped
// voice-store.js and voice-capture.js together, over a played socket: nothing
// listens there unseen, and the words of a session stay that session's.
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const LIB = path.resolve(__dirname, '../static/js/lib');
const quiet = (arm) => (...a) => { const t = arm(...a); t.unref?.(); return t; };

function app({ at = '/summary', own = true, tab = {}, reset = true } = {}) {
  const kept = { ...tab }, sockets = [], effects = [], stores = {}, on = {};
  const storage = { getItem: (k) => (k in kept ? kept[k] : null), setItem: (k, v) => { kept[k] = String(v); }, removeItem: (k) => { delete kept[k]; } };
  const none = { getItem: () => null, setItem() {}, removeItem() {} };
  class WS {
    constructor(url) { this.url = url; this.readyState = 0; this.l = {}; this.sent = []; sockets.push(this); }
    addEventListener(t, f) { (this.l[t] ||= []).push(f); }
    send(d) { this.sent.push(d); }
    close() { this.readyState = 3; }
    fire(t, e) { for (const f of this.l[t] || []) f(e); }
    says(o) { this.fire('message', { data: JSON.stringify({ epoch: 0, ...o }) }); }
    opened() { this.readyState = 1; this.fire('open', {}); return this; }
    get told() { return this.sent.filter((d) => typeof d === 'string').map((d) => JSON.parse(d).type); }
  }
  WS.OPEN = 1;
  const alpine = { effect(f) { effects.push(f); f(); }, store(n, o) { if (o !== undefined) stores[n] = o; return stores[n]; } };
  const document = { visibilityState: 'visible', addEventListener(n, f) { (on[n] ||= []).push(f); }, removeEventListener() {} };
  stores.flags = { isLoaded: true, get: (n) => ({ 'voice.client_enabled': true, 'front_page.own_microphone': own, 'voice.reset_suppression': reset })[n] === true };
  const window = { console, addEventListener() {}, removeEventListener() {}, location: { pathname: at }, localStorage: none, sessionStorage: storage, document, Alpine: alpine,
    Autonomy: { _activePluginId: 'summary', plugins: [], voiceSurfaces: [{ id: 'summary', voice: { live_transcript: true, replace_caption: true, replace_controls: true } }] } };
  const box = { console, setTimeout: quiet(setTimeout), clearTimeout, setInterval: quiet(setInterval), clearInterval, Promise, JSON, Math, Date, Object, Array, String, Number,
    localStorage: none, sessionStorage: storage, fetch: () => Promise.resolve({ ok: true }), WebSocket: WS, location: { protocol: 'https:', host: 'x', search: '' }, navigator: {}, document, window, Alpine: alpine };
  window.window = window; box.globalThis = box; vm.createContext(box);
  for (const f of ['voice-store.js', 'voice-capture.js']) vm.runInContext(fs.readFileSync(path.join(LIB, f), 'utf8'), box, { filename: f });
  for (const f of on['alpine:init'] || []) f();
  const run = () => { for (let i = 0; i < 3; i += 1) for (const f of effects) f(); };
  run();
  return { voice: stores.voice, api: window.Autonomy.voice, sockets, run, kept, go(p) { window.location.pathname = p; run(); } };
}

/* what dictate.js does with the recorder, start to end */
function page(a, frames) {
  const theirs = a.api.keepWords(), claim = a.api.claimSurface({ caption: 'plugin', controls: 'plugin' });
  a.voice.setMicMode('listening'); a.run(); frames(a.sockets[a.sockets.length - 1]); const heard = a.voice.bufferText;
  a.voice.setMicMode('muted'); a.api.clearBuffer('clear'); a.api.giveWordsBack(theirs); claim.release(); a.run();
  return { theirs, heard };
}

function atWork() {        // in a session, with words waiting in the capsule
  const a = app({ at: '/session/a' }); a.voice.requestBind('auto-A', { isLive: true }); a.run();
  a.sockets[0].opened().says({ type: 'transcript', kind: 'final', text: 'Please look at the shed' });
  assert.equal(a.voice.bufferText, 'Please look at the shed');
  return a;
}

describe('on the front page nothing listens unseen', () => {
  it('coming in from a session: paused, bound to it still, its words untouched', () => {
    const a = atWork(); a.go('/summary');
    assert.equal(a.voice.micMode, 'muted'); assert.equal(a.voice.boundSessionId, 'auto-A'); assert.equal(a.voice.bufferText, 'Please look at the shed');
    a.go('/session/a'); assert.equal(a.voice.micMode, 'muted');         // there again, paused
    a.voice.setMicMode('listening'); a.run(); assert.equal(a.voice.micMode, 'listening');
  });
  it('opened anew while it listened: it never begins', () => {
    const tab = { 'autonomy.voice.resumeIntent': JSON.stringify({ sessionId: 'auto-A', micMode: 'listening' }) };
    const a = app({ tab }); assert.equal(a.voice.micMode, 'muted'); assert.equal(a.sockets.length, 0);
    // nor without the switch, nor on another page: its session is there, and a tap begins
    [{ tab, own: false }, { tab, at: '/session/a' }].forEach((where) => {
      const b = app(where); assert.equal(b.voice.micMode, 'muted'); assert.equal(b.voice.boundSessionId, 'auto-A'); assert.equal(b.sockets.length, 0);
      if (where.at) { b.voice.setMicMode('listening'); b.run(); assert.equal(b.sockets.length, 1); }
    });
  });
  it('a box of the page that asked may listen, and only while it holds the microphone', () => {
    const a = app(); a.voice.requestBind('auto-B', { isLive: true }); const claim = a.api.claimSurface({ caption: 'plugin', controls: 'plugin' }); a.run();
    assert.equal(a.voice.micMode, 'listening'); claim.release(); a.run(); assert.equal(a.voice.micMode, 'muted');
  });
});

describe('the words of a session stay that session\'s', () => {
  it('the page speaks in between: the session has its words back, and goes on after them', () => {
    const a = atWork(); a.go('/summary');
    const p = page(a, (ws) => { ws.says({ type: 'transcript', kind: 'final', text: 'and buy milk' }); });
    assert.equal(p.theirs, 'Please look at the shed'); assert.equal(p.heard, 'Please look at the shed and buy milk');
    assert.equal(a.voice.bufferText, 'Please look at the shed'); assert.ok(a.sockets[0].told.includes('reset'));        // the server forgets what was the page's
    a.go('/session/a'); a.voice.setMicMode('listening'); a.run();
    a.sockets[0].says({ type: 'transcript', kind: 'final', text: 'before noon', epoch: 1 });
    assert.equal(a.voice.bufferText, 'Please look at the shed before noon');
  });
  it('loaded anew afterwards, or in the middle: they are there still, without the page\'s', () => {
    const a = atWork(); a.go('/summary'); page(a, (ws) => ws.says({ type: 'transcript', kind: 'final', text: 'and buy milk' }));
    const again = app({ at: '/session/a', tab: a.kept }); assert.equal(again.voice.bufferText, 'Please look at the shed');
    again.voice.setMicMode('listening'); again.run(); again.sockets[0].opened().says({ type: 'buffer_state', text: 'and buy milk' });
    assert.equal(again.voice.bufferText, 'Please look at the shed');
    const b = atWork(); b.go('/summary'); b.api.keepWords(); b.api.claimSurface({ caption: 'plugin', controls: 'plugin' }); b.voice.setMicMode('listening'); b.run();
    b.sockets[0].says({ type: 'transcript', kind: 'partial', text: 'and buy' });
    assert.equal(app({ tab: b.kept }).voice.bufferText, 'Please look at the shed');
  });
  it('the page\'s box is emptied while one goes on talking: a reload right then loses none either', () => {
    const a = atWork(); a.go('/summary'); const theirs = a.api.keepWords(); a.api.claimSurface({ caption: 'plugin', controls: 'plugin' }); a.voice.setMicMode('listening'); a.run();
    a.api.clearBuffer('clear'); a.api.keepWords(theirs);                          // dictate.js, wipe()
    assert.equal(app({ at: '/session/a', tab: a.kept }).voice.bufferText, 'Please look at the shed');
  });
  it('without the switch nothing is kept, given back or carried: all as it was', () => {
    const a = app({ at: '/session/a', own: false }); a.voice.requestBind('auto-A', { isLive: true }); a.run(); a.sockets[0].opened().says({ type: 'transcript', kind: 'final', text: 'Please look at the shed' });
    a.go('/summary'); assert.equal(a.voice.micMode, 'listening'); assert.equal(a.api.keepWords(), ''); assert.equal(a.kept['autonomy.voice.keptWords'], undefined);
    const tab = { 'autonomy.voice.resumeIntent': JSON.stringify({ sessionId: 'auto-A', micMode: 'muted' }) };
    const b = app({ at: '/session/a', own: false, tab }); b.voice.setBufferText('typed before'); b.voice.setMicMode('listening'); b.run(); b.sockets[0].opened().says({ type: 'buffer_state', text: 'from the server' });
    assert.equal(b.voice.bufferText, 'from the server');                          // the server's word stands, as ever
  });
  it('sent, cleared or ended, nothing of them is kept', () => {
    for (const end of [(a) => a.api.clearBuffer('clear'), (a) => a.voice.endSession(), (a) => a.voice.setBufferText('', { update: 'send' })]) {
      const a = atWork(); a.go('/summary'); a.api.keepWords(); assert.ok(a.kept['autonomy.voice.keptWords']); end(a); assert.equal(a.kept['autonomy.voice.keptWords'], undefined);
    }
    const a = app(); assert.equal(a.api.keepWords(), ''); assert.equal(a.api.giveWordsBack('x'), false);                // no session, no words
  });
  it('another session never gets them', () => {
    const a = atWork(); a.go('/summary'); a.api.keepWords();
    const tab = { ...a.kept, 'autonomy.voice.resumeIntent': JSON.stringify({ sessionId: 'auto-B', micMode: 'muted' }) };
    assert.equal(app({ at: '/session/b', tab }).voice.bufferText, '');
  });
});
