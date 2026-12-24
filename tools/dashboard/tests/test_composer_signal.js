/**
 * auto-xkdoi / voice #28: the "composer surface active" cross-component signal.
 *
 * The pending/outbox tile and the voice side MUST key on the IDENTICAL
 * condition for "this viewer's bottom composer surface is active" or they
 * disagree (caption suppressed but no tile, or tile up but voice still POSTs).
 * The viewer owns that signal: getter `_composerActive` mirrors the exact
 * condition .sv-input renders under (session-view.html:289), and
 * `_syncComposerSignal()` publishes it to document.body as
 * `body.sv-viewer-composer-active` + `body.dataset.svComposerSession = <sid>`.
 * Contract note: cbb8497c-a1f.
 *
 * Run: node --test tools/dashboard/tests/test_composer_signal.js
 */
const { describe, it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const STORE_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/session-store.js');
const VIEWER_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/pages/session-viewer.js');

function makeBody() {
  const classes = new Set();
  const dataset = {};
  return {
    dataset,
    classList: {
      add: (c) => classes.add(c),
      remove: (c) => classes.delete(c),
      toggle: (c, on) => { if (on) classes.add(c); else classes.delete(c); },
      contains: (c) => classes.has(c),
    },
    _classes: classes,
  };
}

function harness(more = {}) {
  const docListeners = {};
  const stores = {};
  const components = {};
  const body = makeBody();
  const document = {
    body,
    addEventListener(name, cb) { (docListeners[name] ||= []).push(cb); },
  };
  const windowObj = { visualViewport: null };
  const alpine = {
    data(name, factory) { components[name] = factory; },
    store(name, obj) {
      if (obj !== undefined) { stores[name] = obj; return obj; }
      return stores[name];
    },
    watch() { return function () {}; },
  };
  const sandbox = {
    window: windowObj, document, Alpine: alpine,
    fetch: () => Promise.resolve({ json: () => Promise.resolve([]) }),
    console, setTimeout, clearTimeout, setInterval, clearInterval,
    URLSearchParams, JSON, Object, Array, Date, Math, ...more,
  };
  vm.createContext(sandbox);
  // Disable the load-time SSE bootstrap (bare ident not bound in vm).
  const storeSrc = fs.readFileSync(STORE_JS, 'utf8')
    .replace('setTimeout(ensureSessionMessages, 0);', '/* disabled in test */');
  vm.runInContext(storeSrc, sandbox, { filename: STORE_JS });
  vm.runInContext(fs.readFileSync(VIEWER_JS, 'utf8'), sandbox, { filename: VIEWER_JS });
  (docListeners['alpine:init'] || []).forEach((cb) => cb());

  function makeViewer(sessionKey) {
    const v = components.sessionViewerPage({});
    v.$watch = function () { return function () {}; };
    v.$nextTick = function (fn) { if (typeof fn === 'function') fn(); };
    v.sessionKey = sessionKey;
    return v;
  }
  return { windowObj, document, body, stores, makeViewer, alpine };
}

describe('composer-active signal (_composerActive + _syncComposerSignal)', () => {
  let h, store;
  beforeEach(() => {
    h = harness();
    store = h.windowObj.getSessionStore('auto-test');
  });

  it('is true for a live, tmux-linked container session', () => {
    store.isLive = true; store.sessionType = 'container'; store.resolved = false;
    const v = h.makeViewer('auto-test');
    assert.equal(v._composerActive, true);
  });

  it('publishes class + dataset sid to body when active', () => {
    store.isLive = true; store.sessionType = 'container';
    const v = h.makeViewer('auto-test');
    v._syncComposerSignal();
    assert.equal(h.body.classList.contains('sv-viewer-composer-active'), true);
    assert.equal(h.body.dataset.svComposerSession, 'auto-test');
  });

  it('asks the voice shell to resync capture after publishing the active composer', () => {
    store.isLive = true; store.sessionType = 'container';
    let viewed = '';
    let syncCalls = 0;
    h.stores.voice = {
      setViewedSession(sessionId) {
        viewed = sessionId;
      },
    };
    h.windowObj.Autonomy = {
      voice: {
        shell: {
          syncViewerOutboxCapture() {
            syncCalls += 1;
            assert.equal(viewed, 'auto-test');
            assert.equal(h.body.classList.contains('sv-viewer-composer-active'), true);
            assert.equal(h.body.dataset.svComposerSession, 'auto-test');
          },
        },
      },
    };
    const v = h.makeViewer('auto-test');
    v._syncComposerSignal();
    assert.equal(syncCalls, 1);
  });

  it('clears the signal when the terminal is shown (composer hidden)', () => {
    store.isLive = true; store.sessionType = 'container';
    const v = h.makeViewer('auto-test');
    v._syncComposerSignal();
    assert.equal(h.body.classList.contains('sv-viewer-composer-active'), true);
    v.showTerminal = true;
    v._syncComposerSignal();
    assert.equal(h.body.classList.contains('sv-viewer-composer-active'), false);
    assert.equal(h.body.dataset.svComposerSession, undefined);
  });

  it('restores the durable composer draft after closing the terminal', () => {
    store.isLive = true; store.sessionType = 'container';
    const v = h.makeViewer('auto-test');
    const oldComposer = { innerText: '' };
    v.$refs = { messageInput: oldComposer };
    v.writeComposerText('message queued before opening terminal');

    // x-if removes the original composer while the terminal is displayed,
    // then supplies a distinct empty element on close.
    v.showTerminal = true;
    const remountedComposer = { innerText: '' };
    v.$refs.messageInput = remountedComposer;
    v.toggleTerminal();

    assert.equal(v.showTerminal, false);
    assert.equal(remountedComposer.innerText, 'message queued before opening terminal');
    assert.equal(store.draftText, 'message queued before opening terminal');
  });

  it('is false for a dead session', () => {
    store.isLive = false; store.sessionType = 'container';
    const v = h.makeViewer('auto-test');
    assert.equal(v._composerActive, false);
  });

  it('host terminal composer is active like any live session, linked or not', () => {
    store.isLive = true; store.sessionType = 'host'; store.resolved = false;
    const v = h.makeViewer('auto-test');
    assert.equal(v._composerActive, true);
  });

  it('outbox getter reflects the store; tile-present flag tracks render condition', () => {
    store.isLive = true; store.sessionType = 'container';
    const v = h.makeViewer('auto-test');
    // idle: no outbox, no tile-present even though composer is active
    assert.equal(v.outbox, null);
    v._syncTilePresent();
    assert.equal(h.body.classList.contains('sv-outbox-tile-present'), false);
    // a pending message appears (e.g. voice sets capturing)
    store.outbox = { localId: 'ob_1', state: 'capturing', source: 'voice', text: 'hel', ts: 1 };
    assert.equal(v.outbox.state, 'capturing');
    assert.equal(v.outboxTileClass(), 'is-capturing');
    v._syncTilePresent();
    assert.equal(h.body.classList.contains('sv-outbox-tile-present'), true);
    // message clears (merged into log) → tile-present drops
    store.outbox = null;
    v._syncTilePresent();
    assert.equal(h.body.classList.contains('sv-outbox-tile-present'), false);
  });

  it('tile-present is false when composer inactive even if outbox set', () => {
    store.isLive = false; store.sessionType = 'container';
    store.outbox = { localId: 'ob_2', state: 'sending', source: 'manual', text: 'x', ts: 1 };
    const v = h.makeViewer('auto-test');
    v._syncTilePresent();
    assert.equal(h.body.classList.contains('sv-outbox-tile-present'), false);
  });

  it('empty outbox text does not count as a renderable pending tile', () => {
    store.isLive = true; store.sessionType = 'container';
    store.outbox = { localId: 'ob_empty', state: 'sending', source: 'voice', text: '', ts: 1 };
    const v = h.makeViewer('auto-test');
    assert.equal(v.outbox, null);
    v._syncTilePresent();
    assert.equal(h.body.classList.contains('sv-outbox-tile-present'), false);
  });

  it('resendOutbox flips state back to sending', () => {
    store.isLive = true; store.sessionType = 'container';
    store.outbox = { localId: 'ob_3', state: 'unconfirmed', source: 'manual', text: 'x', ts: 1 };
    const v = h.makeViewer('auto-test');
    v.resendOutbox();
    assert.equal(h.stores.sessions['auto-test'].outbox.state, 'sending');
  });

  it('shows a local dictation mirror when the outbox slot is occupied by sending', () => {
    store.isLive = true; store.sessionType = 'container';
    store.outbox = { localId: 'ob_send', state: 'sending', source: 'voice', text: 'previous send', ts: 1 };
    h.stores.voice = {
      enabled: true,
      boundSessionId: 'auto-test',
      bufferText: 'new speech while previous send is pending',
    };
    const v = h.makeViewer('auto-test');
    assert.equal(v._localDictationText, 'new speech while previous send is pending');
    assert.equal(v._showLocalDictationMirror, true);
  });

  it('does not duplicate the normal capturing outbox tile', () => {
    store.isLive = true; store.sessionType = 'container';
    store.outbox = { localId: 'ob_cap', state: 'capturing', source: 'voice', text: 'live text', ts: 1 };
    h.stores.voice = {
      enabled: true,
      boundSessionId: 'auto-test',
      bufferText: 'live text',
    };
    const v = h.makeViewer('auto-test');
    assert.equal(v._localDictationText, 'live text');
    assert.equal(v._showLocalDictationMirror, false);
  });

  it('does not show the local mirror for cross-session dictation', () => {
    store.isLive = true; store.sessionType = 'container';
    store.outbox = { localId: 'ob_send', state: 'sending', source: 'voice', text: 'previous send', ts: 1 };
    h.stores.voice = {
      enabled: true,
      boundSessionId: 'other-session',
      bufferText: 'remote speech',
    };
    const v = h.makeViewer('auto-test');
    assert.equal(v._localDictationText, '');
    assert.equal(v._showLocalDictationMirror, false);
  });

  it('does not stomp another viewer\'s signal when clearing', () => {
    // viewer B owns the signal; viewer A (inactive) must not clear it.
    h.body.classList.add('sv-viewer-composer-active');
    h.body.dataset.svComposerSession = 'other-session';
    const a = h.makeViewer('auto-test');  // inactive (store not live)
    a._syncComposerSignal();
    assert.equal(h.body.classList.contains('sv-viewer-composer-active'), true);
    assert.equal(h.body.dataset.svComposerSession, 'other-session');
  });
});

describe('/login is not sent (auto-gq26e)', () => {
  const send = async (text, { harness: name = 'claude', attachments = [] } = {}) => {
    const h = harness(), store = h.windowObj.getSessionStore('auto-test'), staged = [];
    store.harness = name; store.isLive = true;
    h.windowObj.stageOutboxSend = (sid, box) => { staged.push(box.text); return Promise.resolve(true); };
    const v = h.makeViewer('auto-test');
    let box = text;
    for (const [k, value] of [['showDesktopVoiceImport', false], ['_tmuxSession', 'auto-test'], ['uploading', false]]) Object.defineProperty(v, k, { value });
    Object.assign(v, { $refs: { messageInput: { blur() {} } }, attachments, sending: false, readComposerText: () => box,
      readComposerTextFromElement: () => box, persistComposerDraft() {}, canSendComposerText: () => true, buildComposerBody: (t) => t, clearComposer() { box = ''; }, clearAttachments() {}, _refetchAfterTimeout() {} });
    await v.sendMessage();
    return { v, staged, box };
  };
  it('the words stay in the box, and it says why until they change them', async () => {
    for (const text of ['/login', '  /LOGIN\n']) {
      const { v, staged, box } = await send(text);
      assert.deepEqual([staged.length, box, v.loginSaid, v.sending], [0, text, true, false]);
      v.onInput({}); assert.equal(v.loginSaid, false);
    }
  });
  it('anything else goes out as always', async () => {
    for (const [text, more] of [['What does /login do?'], ['/compact'], ['/login', { harness: 'codex' }], ['/login', { attachments: [{ rel_path: 'a.png', name: 'a.png' }] }]]) {
      const { v, staged } = await send(text, more);
      assert.deepEqual([staged, v.loginSaid], [[text], false]);
    }
  });
});

describe('a refused sign-in (auto-gq26e)', () => {
  const refused = { type: 'assistant_text', api_error: 'authentication_failed', content: 'Please run /login' }, user = { type: 'user', content: 'x' };
  const RENDERER_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/session-renderer.js');
  const page = (...entries) => pageWith({}, ...entries);
  const pageWith = (more, ...entries) => {
    const h = harness(more), sent = [], ids = [], store = h.windowObj.getSessionStore('auto-test'), box = { window: {}, document: { addEventListener() {} }, console, setTimeout };
    vm.createContext(box); vm.runInContext(fs.readFileSync(RENDERER_JS, 'utf8'), box);
    const v = h.makeViewer('auto-test'); for (const f of ['isRefusedSignin', 'isUserNoise']) v[f] = box.window.SessionRenderer[f];
    store.entries = entries; store.isLive = true; v._refetchAfterTimeout = () => {};
    h.windowObj.stageOutboxSend = (sid, o) => { sent.push(o.text); ids.push(o.localId); return Promise.resolve(true); };
    return { v, sent, ids };
  };
  const says = (...entries) => page(...entries).v.signinRefused();
  it('stands until the session really says or does something', () => {
    assert.equal(says(user, refused), true);
    assert.equal(says(user, refused, user), true);
    assert.equal(says(refused, user, { type: 'assistant_text', content: 'Yes.' }), false);
    assert.equal(says(refused, { type: 'tool_use', tool_name: 'Read' }), false);
    assert.equal(says({ type: 'assistant_text', content: 'Please run /login' }), false);
    assert.equal(says({ type: 'assistant_text', api_error: 'overloaded_error' }), false);
    assert.equal(says(), false);
  });
  // As it stood in the play of 24 December: a person's message, the refusal, our own words at the restart, the answer to them.
  const at = '2026-12-24T21:20:00Z', since = Date.parse(at) / 1000 + 60, no = (t = at) => ({ ...refused, timestamp: t }), by = (content) => ({ type: 'user', content }), yes = { type: 'assistant_text', content: 'Ready.' };
  const ours = by('Session auto-1 resumed at 2026-12-24T22:00:00+00:00. Your prior context is intact.'), peer = { type: 'crosstalk', content: 'x' };
  const may = (state, ...entries) => { const { v } = page(...entries); v.refusedSignin = state; return entries.filter((e) => v.canSendAgain(e)).map((e) => entries.indexOf(e)); }, ready = { state: 'ready', since };
  it('the person\'s last message can go out once more when an answer is possible again', () => {
    assert.deepEqual(may(ready, by('A short note?'), no(), ours, yes), [1]);
    assert.deepEqual(may(ready, by('A short note?'), no(), ours, yes, { type: 'tool_use', tool_name: 'Read' }, peer, yes), [1]);
    assert.deepEqual(may(ready, by('One'), no(), by('Two'), no()), [3]);
    for (const state of [null, { state: 'refused' }, { state: 'restart' }, { state: 'ready' }, { state: 'ready', since: since - 120 }]) assert.deepEqual(may(state, by('A short note?'), no()), []);     // ready, but not started since: not noted yet
  });
  it('not what somebody else or we ourselves wrote, and not once they have written again', () => {
    assert.deepEqual([may(ready, peer, no()), may(ready, ours, no()), may(ready, by('One'), no(), ours, yes, by('Never mind.')), may(ready, by('One'), no(), ours, no(at), by('x'))], [[], [], [], []]);
    assert.deepEqual(may(ready, by('One'), no(), peer, no(), ours, yes), [1]);
  });
  it('one tap sends it once, also from two pages, and then nothing stands under it', async () => {
    const line = no(), all = [by('A short note?'), line, ours, yes], ids = [];
    for (const n of [1, 2]) {
      const { v, sent, ids: used } = page(...all); v.refusedSignin = ready;
      assert.equal(v.refusedIsOver(line), false);
      await v.sendAgain(line); await v.sendAgain(line);
      assert.deepEqual(sent, ['A short note?']); ids.push(...used);
    }
    assert.equal(new Set(ids).size, 1);
    // the page stays open, and later another one is refused
    const { v: open, sent, ids: used } = page(...all), later = '2026-12-25T08:00:00Z', second = no(later), h = open.entries; open.refusedSignin = ready;
    await open.sendAgain(line);
    h.push(by('A short note?'), yes, by('And a list?'), second, ours, yes);
    assert.equal(open.canSendAgain(second), true); await open.sendAgain(second); await open.sendAgain(second);
    assert.deepEqual([sent, new Set(used).size], [['A short note?', 'And a list?'], 2]);
    const { v } = page(...all, by('A short note?')); v.refusedSignin = ready;
    assert.deepEqual([v.canSendAgain(line), v.refusedIsOver(line)], [false, true]);
  });
  it('a page that is open when it happens gets the way out, the restart, and then its peace', async () => {
    let answer = { state: 'ready', since: since - 120 }, asked = 0, fails = false, timer = null;
    const more = {
      fetch: (url, o) => { if (o || url !== '/api/session/auto-test') return Promise.resolve({ ok: true, json: () => Promise.resolve([]) }); asked++; return fails ? Promise.reject(new Error('x')) : Promise.resolve({ ok: true, json: () => Promise.resolve({ refused_signin: answer }) }); },
      setTimeout: (f, ms) => { if (ms < 1000) return setTimeout(f, ms); timer = { f, ms }; return timer; }, clearTimeout: (t) => { if (t && t === timer) timer = null; },
    };
    const { v } = pageWith(more, by('A short note?')), settle = () => new Promise((ok) => setImmediate(ok)), later = async () => { const t = timer; timer = null; t.f(); await settle(); };
    // askSignin is what the line's x-effect runs, as often as anything it reads changes.
    const look = async () => { v.askSignin(); v.askSignin(); await settle(); v.askSignin(); await settle(); };
    await v._loadMissingKeys(); await look();
    assert.deepEqual([asked, timer], [1, null]);                                     // well: asked at its opening only
    v.entries.push(no()); await look();
    assert.deepEqual([asked, timer.ms, v.refusedSignin.state], [2, 3000, 'ready']);  // not noted yet
    answer = { state: 'refused', href: '/welcome' }; await later(); await look();
    assert.deepEqual([asked, timer.ms, v.refusedSignin.href], [3, 20000, '/welcome']);
    answer = { state: 'restart', label: 'Restart' }; await later(); await look();
    assert.deepEqual([asked, timer.ms, v.refusedSignin.state, v.missingBusy], [4, 20000, 'restart', false]);
    await v.restartSignedIn(); await settle(); await look();
    assert.deepEqual([asked, timer.ms, v.missingBusy], [5, 3000, true]);              // still the old start: no second tap
    answer = { state: 'ready', since }; await later(); await look();
    assert.deepEqual([asked, timer, v.missingBusy, v.signinReady()], [6, null, false, true]);
    // the next refusal, while the dashboard does not answer: a few times quickly, then every 20 s, never at once
    fails = true; v.entries.push(yes, by('x'), no('2026-12-25T08:00:00Z')); await look();
    const waits = [timer.ms]; for (let n = 0; n < 6; n++) { await later(); await look(); waits.push(timer.ms); }
    assert.deepEqual([asked, waits], [13, [3000, 3000, 3000, 3000, 3000, 20000, 20000]]);
    fails = false; answer = { state: 'refused', href: '/welcome' }; await later();
    assert.equal(v.refusedSignin.href, '/welcome');
  });
});
