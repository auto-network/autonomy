/**
 * Sessions page: the machine chooser and remote Active cards (auto-mje3g,
 * design 64906530 revision f984e30b). Workspace first; a chooser only when
 * another machine can be launched on; remote rows become ordinary cards
 * whose machine is named and whose reachability is the session's own dot.
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const { SESSIONS_HTML, makeSessionsPage } = require('./sessions_page_harness');

const REFUSAL_JS = path.join(__dirname, '..', 'static', 'js', 'lib', 'refusal-text.js');
function loadRefusalText(win) {
  new Function('window', 'globalThis', fs.readFileSync(REFUSAL_JS, 'utf8'))(win, win);
  return win;
}

class CustomEvent {
  constructor(type, init) { this.type = type; this.detail = (init || {}).detail; }
}

const HOME = { machine_pub: 'a1', label: 'home', local: true, reachable: true, state: 'reachable',
  live_sessions: 3, ram_free_gb: 11.6, disk_free_gb: 184.4, load_1m: 3.2, cpus: 16 };
const SJC = { machine_pub: 'b1', label: 'sjc-2', local: false, reachable: true, state: 'reachable',
  live_sessions: 2, ram_free_gb: 47.3, disk_free_gb: 812, load_1m: 1.4, cpus: 32 };

describe('machine chooser', () => {
  it('launches here directly when no other machine can be launched on', () => {
    const p = makeSessionsPage({ CustomEvent });
    p.launchTargetsState = 'ready';
    p.launchTargets = [HOME];
    const closes = p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' });
    assert.equal(closes, true);
    assert.equal(p.launchPanel, 'workspaces');
  });

  it('opens the chooser after a workspace when another machine exists', () => {
    const p = makeSessionsPage({ CustomEvent });
    p.launchTargetsState = 'ready';
    p.launchTargets = [HOME, SJC];
    assert.equal(p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' }), false);
    assert.equal(p.launchPanel, 'machines');
    assert.equal(p.launchWorkspace.id, 'autonomy-docs');
  });

  it('refuses an unreachable machine and returns to the workspace list after a launch', () => {
    const p = makeSessionsPage({ CustomEvent });
    p.launchTargets = [HOME, Object.assign({}, SJC, { reachable: false, state: 'unreachable' })];
    p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' });
    assert.equal(p.launchOn(p.launchTargets[1]), false);
    assert.equal(p.launchPanel, 'machines');
    assert.equal(p.launchOn(p.launchTargets[0]), true);
    assert.equal(p.launchPanel, 'workspaces');
    assert.equal(p.launchWorkspace, null);
  });

  it('never launches on a machine that is reachable but not enabled', () => {
    const p = makeSessionsPage({ CustomEvent });
    const armed = Object.assign({}, SJC, { state: 'not_enabled', reason: 'session-control-not-granted', at: 'local' });
    p.launchTargets = [HOME, armed];
    p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' });
    assert.equal(p.launchOn(armed), false);
    assert.equal(p.launchOn(Object.assign({}, armed, { reachable: true })), false);
    assert.equal(p.launchPanel, 'machines');
  });

  it('states each machine\'s figures, and why one cannot be used', () => {
    const p = makeSessionsPage({ CustomEvent });
    loadRefusalText(p.__window);
    p.launchTargets = [HOME];
    assert.equal(p.launchTargetStats(SJC),
      '2 live · 47.3 GB RAM free · 812 GB disk free · load 0.04');
    // The refusal names the machine that decided it and keeps its code.
    assert.equal(
      p.launchTargetStats({ label: 'sjc', state: 'not_enabled', reason: 'session-control-not-granted', at: 'local' }),
      "Home's runtime delegation does not include session:control [session-control-not-granted]");
    assert.equal(
      p.launchTargetStats({ label: 'sjc', state: 'not_enabled', reason: 'peer-scope-missing', at: 'peer' }),
      "Home's runtime delegation does not include session:control (refused by Sjc) [peer-scope-missing]");
    assert.equal(
      p.launchTargetStats({ label: 'sjc', state: 'not_enabled', reason: 'session-control-not-negotiated', at: 'local' }),
      "Home's relay tunnel did not negotiate session control [session-control-not-negotiated]");
    assert.match(p.launchTargetStats({ reachable: false, state: 'unreachable', unreachable_since: 1800000000 }),
      /^unreachable since /);
  });
});

describe('refusal text', () => {
  const win = loadRefusalText({});
  const names = { here: 'home', there: 'sjc' };

  it('states handshake codes about the right machine, from either side', () => {
    // own-* is the checker's own material; the checker is whoever decided.
    assert.equal(win.describeRefusal({ reason: 'own-delegation-expired', at: 'local' }, names),
      "Home's runtime delegation has expired [own-delegation-expired]");
    assert.equal(win.describeRefusal({ reason: 'own-delegation-expired', at: 'peer' }, names),
      "Sjc's runtime delegation has expired (refused by Sjc) [own-delegation-expired]");
    assert.equal(win.describeRefusal({ reason: 'peer-scope-excess', at: 'local' }, names),
      "Sjc's runtime delegation carries a scope outside fleet:sync and session:control [peer-scope-excess]");
  });

  it('never invents a cause for a code it does not know', () => {
    assert.equal(win.describeRefusal({ reason: 'something-new' }, names),
      'Remote sessions refused [something-new]');
  });
});

describe('remote Active cards', () => {
  it('name the machine a remote session runs on, and say when it is unreachable', () => {
    const p = makeSessionsPage({ CustomEvent });
    assert.match(p.machineTitle({ machine: 'sjc-2', machine_reachable: false,
      machine_unreachable_since: 1800000000 }), /^sjc-2 unreachable since /);
    assert.equal(p.machineTitle({ machine: 'sjc-2', machine_reachable: true }), 'Runs on sjc-2');
    assert.equal(p.machineTitle({}), '');
  });
});

describe('remote card actions', () => {
  function sheet(card) {
    const calls = [];
    const p = makeSessionsPage({ CustomEvent, fetch: (url, opts) => { calls.push([url, opts && opts.method]); return Promise.resolve({ ok: true }); } });
    let shown = null;
    p.__window.actionSheet = { show(o) { shown = o; } };
    p.showSessionActions(card);
    return { labels: Array.from(shown.actions, (a) => a.label), shown, calls };
  }

  it('offer a live remote session the same actions as a local one, each by its address', async () => {
    // Nag, restart and kill are @remote routes (parity board).
    const card = { session_id: 'auto-9@sjc-2', is_live: true, machine: 'sjc-2', nag_enabled: false };
    const r = sheet(card);
    assert.deepEqual(r.labels, ['Enable Nag (15m)', 'Memory limit…', 'Restart Session', 'Close Session']);
    await r.shown.actions[2].handler();
    await r.shown.actions[3].handler();
    assert.deepEqual(r.calls.slice(-2).map((c) => c[0]), [
      '/api/session/auto-9%40sjc-2/restart', '/api/terminal/auto-9%40sjc-2/kill']);
  });

  it('offer only Open when an ended remote session has no transcript', () => {
    const r = sheet({ session_id: 'auto-9@sjc-2', is_live: false, machine: 'sjc-2' });
    assert.deepEqual(r.labels, ['Open']);
  });

  it('offer Resume for an ended remote session with a transcript', () => {
    const r = sheet({ session_id: 'auto-9@sjc-2', is_live: false, machine: 'sjc-2', resumable: true });
    assert.deepEqual(r.labels, ['Open', 'Resume']);
  });

  it('keep nag and restart for a local session', () => {
    const r = sheet({ session_id: 'auto-1', is_live: true, nag_enabled: false });
    assert.deepEqual(r.labels, ['Enable Nag (15m)', 'Memory limit…', 'Restart Session', 'Close Session']);
  });
});

describe('templates', () => {
  it('the + menu has the chooser panel and the card reuses the session dot', () => {
    const html = fs.readFileSync(SESSIONS_HTML, 'utf8');
    assert.match(html, /data-testid="launch-machine-chooser"/);
    assert.match(html, /pickWorkspace\(p\)/);
    const card = fs.readFileSync(SESSIONS_HTML.replace('pages/sessions.html', 'partials/session-card.html'), 'utf8');
    assert.match(card, /isLive: !!s\.is_live && s\.machine_reachable !== false/);
    assert.doesNotMatch(card, /sc-machine-dot/);
    assert.doesNotMatch(card, /is-unreachable/);
    // The worktree link renders for any session: a remote session's rows
    // come from its own machine (sessionWorktreeRows). Retry stays local-only.
    assert.match(card, /x-show="typeof hasWorkspaceChanges/);
    assert.doesNotMatch(card, /!s\.machine && typeof hasWorkspaceChanges/);
    assert.equal((card.match(/x-if="!s\.is_live && s\.resumable/g) || []).length, 2);
    assert.match(card, /x-if="!s\.machine && window\.Autonomy && window\.Autonomy\.lifecycle && window\.Autonomy\.lifecycle\.inlineAction/);
  });

  it('the viewer never branches its controls on where a session runs', () => {
    // ESC, Ctrl-B, rename and the terminal are @remote routes: name@machine
    // reaches the session's own machine (parity board, test_session_parity.py;
    // the terminal is terminal_stream). Punch-list 8: no isRemote gate.
    const view = fs.readFileSync(SESSIONS_HTML.replace('sessions.html', 'session-view.html'), 'utf8');
    assert.doesNotMatch(view, /x-if="!isRemote/);
    const js = fs.readFileSync(SESSIONS_HTML.replace('templates/pages/sessions.html', 'static/js/pages/session-viewer.js'), 'utf8');
    assert.doesNotMatch(js, /this\.isRemote\) return;/);
  });
});

describe('machine list not ready', () => {
  it('opens the chooser in its loading state instead of launching here unasked', () => {
    const p = makeSessionsPage({ CustomEvent });
    const created = [];
    p.__window.addEventListener('create-terminal', (e) => created.push(e.detail));
    p.launchTargetsState = 'loading';
    assert.equal(p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' }), false);
    assert.equal(p.launchPanel, 'machines');
    assert.equal(created.length, 0);
  });

  it('opens the chooser with the failure, and launches here only when asked', () => {
    const p = makeSessionsPage({ CustomEvent });
    const created = [];
    p.__window.addEventListener('create-terminal', (e) => created.push(e.detail));
    p.launchTargetsState = 'failed';
    p.launchTargetsError = 'HTTP 502';
    assert.equal(p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' }), false);
    assert.equal(created.length, 0);
    assert.equal(p.launchHere(), true);
    assert.equal(created.length, 1);
    assert.equal(created[0].project, 'autonomy-docs');
  });

  it('launches here directly once the list is ready and no other machine exists', () => {
    const p = makeSessionsPage({ CustomEvent });
    p.launchTargetsState = 'ready';
    p.launchTargets = [HOME];
    assert.equal(p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' }), true);
  });
});

describe('a refused create is stated, not swallowed', () => {
  it('names the machine, the refusal in words, its code and the detail', () => {
    const p = makeSessionsPage({ CustomEvent });
    loadRefusalText(p.__window);
    p.launchTargets = [HOME];
    const text = p._createErrorText(
      { refusal: 'destination-slot-absent', at: 'local', error: 'the relay reports no serving slot' },
      { machineLabel: 'sjc' });
    assert.match(text, /^Could not launch on sjc: /);
    assert.match(text, /\[destination-slot-absent\]/);
    assert.match(text, /the relay reports no serving slot$/);
  });

  it('falls back to the server error when no refusal code came back', () => {
    const p = makeSessionsPage({ CustomEvent });
    assert.equal(p._createErrorText({ error: 'Unknown project' }, {}),
                 'Could not launch: Unknown project');
  });
});

describe('machine list never fetched', () => {
  it('starts the fetch and opens the chooser instead of launching here', () => {
    const fetched = [];
    const p = makeSessionsPage({ CustomEvent, fetch: (u) => { fetched.push(u); return new Promise(() => {}); } });
    const created = [];
    p.__window.addEventListener('create-terminal', (e) => created.push(e.detail));
    assert.equal(p.launchTargetsState, 'idle');
    assert.equal(p.pickWorkspace({ id: 'autonomy-docs', name: 'Docs' }), false);
    assert.deepEqual(Array.from(fetched), ['/api/fleet/launch-targets']);
    assert.equal(p.launchPanel, 'machines');
    assert.equal(created.length, 0);
  });
});

// auto-q8gyj (operator, 2026-11-20): the picker is for one workspace, so one
// organization. It asks for that organization's targets, and asks again for
// another workspace's organization; the machines read with no organization
// (or for another one) are never the list shown.
describe('a workspace picker reads its own organization', () => {
  it("asks for the workspace's organization, and again for another's", () => {
    const fetched = [];
    const p = makeSessionsPage({ CustomEvent, fetch: (u) => { fetched.push(u); return new Promise(() => {}); } });
    p.launchTargetsState = 'ready';            // the page's own fetch, no organization
    p.launchTargets = [HOME, SJC];
    assert.equal(p.pickWorkspace({ id: 'autonomy-developer', name: 'Developer', graph_project: 'autonomy' }), false);
    assert.equal(p.launchTargetsState, 'loading', 'the no-organization list is not shown');
    assert.equal(p.pickWorkspace({ id: 'anchore-dev', name: 'Dev', org: { slug: 'anchore' } }), false);
    assert.deepEqual(Array.from(fetched), ['/api/fleet/launch-targets?org=autonomy',
                                           '/api/fleet/launch-targets?org=anchore']);
  });
});

// auto-ih76z (design bbf22200, accepted 2026-11-25): the organization's
// Firecracker hosts are one pooled card, never a tile each. It opens in place
// to their machine types, each with room or none from the hosts' live admits;
// a type with room goes on to the account step and launches a microVM at that
// type, placed by the server (no host is named). A launch no host took
// reopens the menu on the open card with the refusals.
describe('the Firecracker card', () => {
  const SMALL = { vcpu: 16, mem_mib: 16384 };
  const LARGE = { vcpu: 32, mem_mib: 32768 };
  const host = (pub, label, admits, vms) => ({
    machine_pub: pub, label, local: false, reachable: true, state: 'reachable',
    org: 'autonomy', host: { org: 'autonomy', persona_pub: 'p' + pub, machine_pub: pub },
    live_sessions: vms, cpus: 64, load_1m: 0,
    firecracker: { machine_types: [SMALL, LARGE],
      admits: [{ ...SMALL, ok: admits[0], check: admits[0] ? null : 'memory' },
               { ...LARGE, ok: admits[1], check: admits[1] ? null : admits[2] || 'memory' }],
      usage: { vms } },
  });
  function chooser(rows) {
    const p = makeSessionsPage({ CustomEvent });
    const created = [], events = [];
    p.__window.addEventListener('create-terminal', (e) => created.push(e.detail));
    p.__window.addEventListener('launch-menu-open', (e) => events.push(e.type));
    p.__window.addEventListener('launch-menu-close', (e) => events.push(e.type));
    p.launchTargetsState = 'ready';
    p.launchTargetsOrg = 'autonomy';
    p.launchTargets = [HOME, SJC, ...rows];
    p.pickWorkspace({ id: 'autonomy-developer', name: 'Developer', graph_project: 'autonomy' });
    return { p, created, events };
  }

  it('partitions the rows: the machines, the pooled hosts, their types once and their VMs summed', () => {
    const { p } = chooser([host('c3', 'SJC-3', [true, false], 2), host('c4', 'SJC-4', [true, true], 3)]);
    assert.deepEqual(Array.from(p.machineTargets(), (t) => t.label), ['home', 'sjc-2']);
    assert.deepEqual(Array.from(p.fcHosts(), (t) => t.label), ['SJC-3', 'SJC-4']);
    assert.deepEqual(Array.from(p.fcTypes(), (t) => p.typeLabel(t)), ['16 vCPU · 16 GB', '32 vCPU · 32 GB']);
    assert.equal(p.fcVms(), 5);
  });

  it('says per type whether any host has room, and what it is short of', () => {
    const { p } = chooser([host('c3', 'SJC-3', [true, false, 'memory'], 0),
                           host('c4', 'SJC-4', [true, false, 'cpu'], 0)]);
    assert.equal(p.roomFor(SMALL), true);
    assert.equal(p.typeNote(SMALL), 'Room on 2 hosts now');
    assert.equal(p.roomFor(LARGE), false);
    assert.equal(p.typeNote(LARGE), 'Every host is full for this type');
    assert.equal(p.noRoomText(LARGE), 'Short of memory and CPU load');
  });

  it('a type with room goes to the account step and launches a placed microVM', () => {
    const { p, created, events } = chooser([host('c3', 'SJC-3', [true, true], 0)]);
    p.toggleFc();
    assert.equal(p.fcOpen, true);
    p.pickType(LARGE);
    // One account or none to choose between: the launcher picks, the menu closes.
    assert.deepEqual(Array.from(events), ['launch-menu-close']);
    assert.equal(created.length, 1);
    const d = created[0];
    assert.equal(d.machine, undefined);
    assert.equal(d.host, undefined);
    assert.deepEqual({ backend: d.backend, size: { ...d.size } }, { backend: 'microvm', size: LARGE });
    assert.equal(p.fcOpen, false);
    assert.equal(p.launchPanel, 'workspaces');
  });

  it('names the type in the account step, and a type with no room does nothing', () => {
    const { p, created } = chooser([host('c3', 'SJC-3', [true, false], 0)]);
    p.launchAccountsState = { claude: 'ready' };
    p.launchAccounts = { claude: [
      { account_id: 'a', harness: 'claude', source: 'personal', launchable: true },
      { account_id: 'b', harness: 'claude', source: 'personal', launchable: true }] };
    p.pickType(LARGE);
    assert.equal(p.launchPanel, 'machines');
    assert.equal(created.length, 0);
    p.pickType(SMALL);
    assert.equal(p.launchPanel, 'accounts');
    assert.equal(p.launchTargetLabel(), 'Firecracker 16 vCPU · 16 GB');
    p.accountBack();
    assert.equal(p.launchPanel, 'machines');
  });

  it('a launch no host took reopens the menu on the open card, its types refreshed', async () => {
    // The create request itself: POST /api/session/create answers 409 with
    // one refusal per host, as microvm_placement.place does.
    const refusals = [
      { machine_pub: 'c3', label: 'SJC-3', refusal: 'host-at-capacity', check: 'memory',
        measured: { mem_available_min_15m_mib: 16486, expected_mib: 32768, reserve_mib: 4096 } },
      { machine_pub: 'c4', label: 'SJC-4', refusal: 'host-at-capacity', check: 'cpu',
        measured: { load_15m: 61.2, threads: 64 } }];
    const posted = [];
    const toasts = [];
    const p = makeSessionsPage({ CustomEvent, fetch: (url, opts) => {
      posted.push([url, JSON.parse(opts.body)]);
      return Promise.resolve({ ok: false, status: 409, json: () => Promise.resolve(
        { error: 'no Firecracker host has room for 32 vCPU / 32 GB', refusal: 'no-host-has-room',
          size: LARGE, tmux_name: 'auto-x', refusals }) });
    } });
    const events = [];
    p.__window.addEventListener('launch-menu-open', (e) => events.push(e.type));
    p.__window.showToast = (text) => toasts.push(text);
    p.__stores.sessions = {};
    p.__window.getSessionStore = (id) => (p.__stores.sessions[id] = p.__stores.sessions[id] || {});
    p._updateFromStore = () => {};
    p.launchTargetsState = 'ready';
    p.launchTargetsOrg = 'autonomy';
    p.launchTargets = [HOME, SJC, host('c3', 'SJC-3', [true, true], 0), host('c4', 'SJC-4', [true, true], 0)];
    const ws = { id: 'autonomy-developer', name: 'Developer', graph_project: 'autonomy' };
    const dispatched = [];
    p.__window.addEventListener('create-terminal', (e) => dispatched.push(e.detail));
    p.pickWorkspace(ws);
    p.pickType(LARGE);                                   // one account: launches at once
    assert.equal(dispatched.length, 1);
    await p.createSession(dispatched[0]);                // what the create-terminal listener runs
    assert.deepEqual(posted.map(([u, b]) => [u, b.backend, { ...b.size }, b.host]),
      [['/api/session/create', 'microvm', LARGE, undefined]]);
    assert.deepEqual(Array.from(events), ['launch-menu-open']);
    assert.deepEqual(toasts, []);
    assert.deepEqual(Object.keys(p.__stores.sessions), []);   // the optimistic tile is gone
    assert.equal(p.launchPanel, 'machines');
    assert.equal(p.launchWorkspace, ws);
    assert.equal(p.fcOpen, true);
    assert.equal(p.roomFor(LARGE), false);
    assert.equal(p.roomFor(SMALL), true);
    assert.equal(p.noRoomText(LARGE), 'Short of memory and CPU load');
    assert.deepEqual(Array.from(p.bounce.refusals, (r, i) => p.refusalText(r, i)), [
      'Host 1: short of memory (16.1 GB available, needs 36 GB)',
      'Host 2: short of CPU load (load 61.2 of 64 threads)']);
    p.toggleFc();
    assert.equal(p.bounce, null);
  });
});
