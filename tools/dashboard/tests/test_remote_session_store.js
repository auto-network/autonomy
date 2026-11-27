/**
 * The other machines' sessions in the session store. Presence (the synced
 * Settings, GET /api/sessions/presence) says which exist; forwarded events
 * (session:remote-rows, session:ended) update the ones they name. Keys are
 * name@machine_pub; the machine's display name is never part of one.
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const STORE_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/session-store.js');

function makeStore(presence, localPub, rows) {
  const stores = {};
  const alpine = {
    store(name, obj) {
      if (obj !== undefined) { stores[name] = obj; return obj; }
      return stores[name];
    },
  };
  const handlers = {};
  const docListeners = {};
  const doc = { addEventListener(n, cb) { (docListeners[n] ||= []).push(cb); },
    visibilityState: 'visible', referrer: '' };
  const fetchFn = (url) => Promise.resolve({ ok: true, json: () => Promise.resolve(
    url === '/api/sessions/presence'
      ? { sessions: presence ? presence() : [], machine_pub: localPub || null,
          rows: rows ? rows() : [] } : []) });
  const sandbox = {
    window: {}, document: doc, Alpine: alpine, fetch: fetchFn, console,
    setTimeout, clearTimeout, setInterval, clearInterval,
    Promise, JSON, Object, Array, Map, Set, Date, Error, parseInt, parseFloat,
  };
  Object.assign(sandbox.window, {
    document: doc, Alpine: alpine, fetch: fetchFn,
    registerHandler(topic, fn) { handlers[topic] = fn; },
    unregisterHandler() {},
    dispatchEvent() {},
  });
  sandbox.registerHandler = sandbox.window.registerHandler;
  sandbox.unregisterHandler = sandbox.window.unregisterHandler;
  sandbox.CustomEvent = class { constructor(t, i) { this.type = t; this.detail = (i || {}).detail; } };
  vm.createContext(sandbox);
  const src = fs.readFileSync(STORE_JS, 'utf8').replace(
    'setTimeout(ensureSessionMessages, 0);', 'setTimeout(window.ensureSessionMessages, 0);');
  vm.runInContext(src, sandbox, { filename: 'session-store.js' });
  for (const cb of (docListeners['alpine:init'] || [])) cb();
  sandbox.window.ensureSessionMessages();
  return { sessions: () => alpine.store('sessions'), handlers, win: sandbox.window };
}

const PUB = 'b1'.repeat(32);
const KEY = 'auto-9@' + PUB;
const ROW = { session_id: KEY, label: 'Sweep', type: 'container', is_live: true,
  state: 'LAUNCHING', startup_state: 'harness_starting', machine: 'sjc-2',
  machine_pub: PUB, machine_reachable: true };
const PRESENCE = { session_id: KEY, project: 'p', type: 'container', label: 'Sweep',
  state: 'ACTIVE', is_live: true, machine: 'sjc-2', machine_pub: PUB, machine_reachable: true };
const flush = () => new Promise((r) => setTimeout(r, 0));

describe('remote sessions in the store', () => {
  it('fills a remote card from the rows fetched with presence, not only the stream replay', async () => {
    // Operator, 2026-10-06: on a desktop page whose listener attached after
    // the event stream's connect-time replay, SJC cards stayed half-empty.
    const live = { ...ROW, entry_count: 412, context_tokens: 91000, last_activity: 1791000000,
      org: { slug: 'autonomy', name: 'Autonomy' } };
    const ended = { ...ROW, session_id: 'auto-gone@' + PUB };
    const h = makeStore(() => [{ ...PRESENCE, org: 'autonomy' }], null, () => [live, ended]);
    await h.win.loadRemotePresence();
    const s = h.sessions()[KEY];
    assert.equal(s.entryCount, 412);
    assert.equal(s.contextTokens, 91000);
    assert.deepEqual(s.org, { slug: 'autonomy', name: 'Autonomy' });
    assert.equal(h.sessions()['auto-gone@' + PUB], undefined,
      'a forwarded row of a session presence no longer lists is not brought back');
  });

  it('takes the organization from presence before any live row', async () => {
    const h = makeStore(() => [{ ...PRESENCE, org: 'autonomy' }]);
    await h.win.loadRemotePresence();
    assert.equal(h.sessions()[KEY].org, 'autonomy');
  });

  it('shows presence rows keyed by machine_pub, named by display name', async () => {
    const h = makeStore(() => [PRESENCE]);
    await h.win.loadRemotePresence();
    const s = h.sessions()[KEY];
    assert.equal(s.isLive, true);
    assert.equal(s.machine, 'sjc-2');
    assert.equal(s.machinePub, PUB);
  });

  it('a forwarded row updates the session it names; a presence row never clears its phase', async () => {
    const h = makeStore(() => [PRESENCE]);
    h.handlers['session:remote-rows']({ rows: [ROW] });
    await h.win.loadRemotePresence();
    assert.equal(h.sessions()[KEY].startupState, 'harness_starting');
    assert.equal(h.sessions()[KEY].state, 'LAUNCHING');
  });

  it('is not ended by this machine\'s registry, nor by missing from forwarded rows', () => {
    const h = makeStore();
    h.handlers['session:remote-rows']({ rows: [ROW] });
    h.handlers['session:registry']([{ session_id: 'auto-1', is_live: true }]);
    h.handlers['session:remote-rows']({ rows: [] });
    assert.equal(h.sessions()[KEY].isLive, true);
  });

  it('is ended by its session:ended, or by its presence row going away', async () => {
    const h = makeStore();
    h.handlers['session:remote-rows']({ rows: [ROW] });
    h.handlers['session:ended']({ id: KEY });
    assert.equal(h.sessions()[KEY].isLive, false);

    let rows = [PRESENCE];
    const g = makeStore(() => rows);
    await g.win.loadRemotePresence();
    rows = [];
    await g.win.loadRemotePresence();
    assert.equal(g.sessions()[KEY].isLive, false);
  });
});

describe('what people read for a remote session', () => {
  it('shows name@<display name>, never the machine key', () => {
    const h = makeStore();
    h.handlers['session:remote-rows']({ rows: [ROW] });
    assert.equal(h.win.sessionDisplayName(KEY), 'auto-9@sjc-2');
    assert.equal(h.win.sessionDisplayName(KEY, 'SJC'), 'auto-9@SJC');
    assert.equal(h.win.sessionDisplayName('auto-1'), 'auto-1');
    assert.equal(h.win.sessionDisplayName('auto-5@' + PUB), 'auto-5');   // name not loaded yet
  });
});

describe('the machine subscription state', () => {
  it('shows a machine\'s sessions unreachable while its subscription is down, and back when live', async () => {
    const h = makeStore(() => [PRESENCE]);
    h.handlers['session:remote-rows']({ rows: [ROW] });
    h.handlers['session:remote-machines']({ [PUB]: false });
    assert.equal(h.sessions()[KEY].machineReachable, false);
    // A presence re-read never turns it back on by itself.
    await h.win.loadRemotePresence();
    assert.equal(h.sessions()[KEY].machineReachable, false);
    h.handlers['session:remote-machines']({ [PUB]: true });
    assert.equal(h.sessions()[KEY].machineReachable, true);
  });
});


describe('an address naming this machine', () => {
  it('is the bare session name, once presence names this machine', async () => {
    const HOME = 'a1'.repeat(32);
    const { win } = makeStore(() => [PRESENCE], HOME);
    await win.remotePresenceReady;
    assert.equal(win.ownSessionKey('host-1@' + HOME), 'host-1');
    assert.equal(win.ownSessionKey(KEY), KEY);
    assert.equal(win.ownSessionKey('host-1'), 'host-1');
  });
});

// auto-q6upb: a microVM session's host reaches its card and the viewer on
// the VM seam (host, host_machine_pub, host_label), never as ``machine``:
// that names a remote dashboard (the model picker addresses it name@machine
// and the machine filter keys on it), and a VM session is this dashboard's.
describe('a microVM session in the store', () => {
  it('carries its host by its organization\'s label and is never a remote machine', () => {
    const h = makeStore();
    h.handlers['session:registry']([{ session_id: 'auto-vm', is_live: true, backend: 'microvm',
      host: 'SJC-3', host_machine_pub: 'c3'.repeat(32), host_label: 'Rack-7',
      machine_reachable: true }]);
    const s = h.sessions()['auto-vm'];
    assert.equal(s.backend, 'microvm');
    assert.equal(s.hostLabel, 'Rack-7');
    assert.equal(s.hostMachinePub, 'c3'.repeat(32));
    assert.equal(s.machine, undefined);
    assert.equal(s.machinePub, undefined);
  });
});

describe('share and attachment tiles from another machine', () => {
  it('draws a session:attachments event addressed name@machine_pub from the event alone', () => {
    // Operator, 2026-11-27: shares from an SJC session never reached the
    // viewer on Home. The tile now crosses as the row itself, keyed by its
    // session like a turn correction, and the viewer reads its file from the
    // session's machine.
    const h = makeStore();
    const store = h.win.getSessionStore(KEY);
    const upload = { rel_path: '.attachments/t/a.png', filename: 'a.png', mime: 'image/png',
      size: 7, target_session: 'auto-9', timestamp: '2026-11-27T23:41:00+00:00',
      alt: 'Alt', caption: 'Cap' };
    h.handlers['session:attachments']({ session_id: KEY, key: 'k1', upload });
    assert.equal(store.localEntries.length, 1);
    const tile = store.localEntries[0];
    assert.equal(tile.type, 'viewer_attachment');
    assert.equal(tile.session, KEY, 'the file is read from the session\'s machine');
    assert.equal(tile.rel_path, '.attachments/t/a.png');
    assert.equal(tile.caption, 'Cap');
    assert.equal(store._structureRev, store._mergeRev, 'the display rebuilds');
    // The same row again (an event and the reopen fetch) is one tile.
    h.handlers['session:attachments']({ session_id: KEY, key: 'k1', upload });
    assert.equal(store.localEntries.length, 1);
    // A session nobody has open has no store and gets none.
    h.handlers['session:attachments']({ session_id: 'auto-x@' + PUB, key: 'k2', upload });
    assert.equal(h.sessions()['auto-x@' + PUB], undefined);
  });
});
