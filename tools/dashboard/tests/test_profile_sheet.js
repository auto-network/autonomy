// The profile sheet's model (static/js/profile-sheet.js, auto-334wu): the
// real-API replacement for design dce5f427 rev 30's fixture. Exercised without
// a DOM: the tiles from unlock-state, failures and their catalog lines, the
// organization rows from the shipped screens, Leave (Forget) and its refusal,
// and the editor writing an organization's member profile.
const { describe, it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');

const STATIC = path.join(__dirname, '..', 'static');
const CATALOG = JSON.parse(fs.readFileSync(path.join(STATIC, 'operator-messages.json'), 'utf8')).messages;

function freshWindow(routes) {
  const calls = [];
  const win = {
    calls,
    location: { assign() {}, pathname: '/', search: '', hash: '' },
    history: { entries: [], pushState(state) { this.entries.push(state); }, go(n) { this.went = n; }, back() { this.went = -1; } },
    addEventListener() {},
    dispatchEvent() {},
    sessionStorage: { getItem: () => null },
    fetch: async (url, options = {}) => {
      const method = (options.method || 'GET').toUpperCase();
      calls.push([method, String(url), options.body ? JSON.parse(options.body) : null]);
      const key = method + ' ' + String(url).split('?')[0];
      const hit = routes[key];
      const [status, body] = typeof hit === 'function' ? hit(url, options) : (hit || [404, { error: 'not found' }]);
      return { ok: status < 300, status, json: async () => body };
    },
  };
  global.window = win;
  global.fetch = win.fetch;   // the editor calls bare fetch(), which is window.fetch in a page
  for (const file of ['js/operator-messages.js', 'js/pages/personal-profile.js', 'js/profile-sheet.js']) {
    delete require.cache[require.resolve(path.join(STATIC, file))];
  }
  // operator-messages.js exports through module.exports in node; the sheet
  // reads window.AutonomyOperatorMessages.
  win.AutonomyOperatorMessages = require(path.join(STATIC, 'js/operator-messages.js'));
  win.AutonomyOperatorMessages._set(CATALOG);
  require(path.join(STATIC, 'js/pages/personal-profile.js'));
  require(path.join(STATIC, 'js/profile-sheet.js'));
  win.AutonomyIdentityIndicator = {
    FLAGS: [{ id: 'cert', key: 'certificates', title: 'Certificate', body: 'Your certificate.', shapes: [] },
      { id: 'tunnel', key: 'tunnel', title: 'Tunnel', body: 'The tunnel.', shapes: [] }],
  };
  return win;
}

function sheet(win) {
  const s = win.profileSheet();
  s.$nextTick = (fn) => fn();
  s.$refs = {};
  return s;
}

const m = (code, params = {}) => ({ code, params });

describe('profile sheet model', () => {
  let win;
  beforeEach(() => {
    win = freshWindow({
      'GET /api/identity/unlock-state': [200, {
        certificates: { needs: false, value: 'Current', messages: [m('certificates.all_current')] },
        tunnel: { needs: true, value: 'Degraded', messages: [m('tunnel.orgs_down.one', { orgs: 'boatlore' })] },
      }],
      'GET /api/orgs': [200, { orgs: [
        { org: { slug: 'personal' } }, { org: { slug: 'machine' } },
        { org: { slug: 'boatlore', id: 'o3' }, identity_resolved: { name: 'Boatlore', color: '#10b981', initial: 'B' } },
      ] }],
      'GET /api/network/binding': [404, { error: 'not registered' }],
      'GET /api/orgs/boatlore/member-profile': [200, { ok: true, profile: { display_name: 'Alex', byline: 'b', avatar_url: '', persisted: false } }],
      'DELETE /api/orgs/boatlore': [409, { error: 'referenced', messages: [m('leave.referenced', { org: 'boatlore' })] }],
      'PUT /api/orgs/boatlore/member-profile': [200, { ok: true, profile: { display_name: 'Alex at Boatlore', byline: 'b', avatar_url: '', persisted: true } }],
    });
  });

  it('lights tiles from unlock-state and words them from the catalog', async () => {
    const s = sheet(win);
    await s.loadFlags();
    const tunnel = s.profFlags.find(f => f.id === 'tunnel');
    assert.equal(tunnel.needs, true);
    assert.equal(s.profMsgs(tunnel.messages),
      '1 organisation connector (boatlore) is not serving, so this dashboard is not reachable for it. Personal sync is unaffected.');
    assert.equal(s.profTileValue(tunnel), 'Degraded');
  });

  it('an organization joined without keys yet: the button says Finish joining it, and signs on without a restart', async () => {
    const s = sheet(win);
    win.AutonomyIdentityIndicator.FLAGS.push({ id: 'key', key: 'agent', title: 'Delegate key', body: '', shapes: [] });
    win.fetch = async (url) => {
      if (String(url).startsWith('/api/identity/unlock-state')) return { ok: true, status: 200, json: async () => ({
        agent: { needs: true, value: 'Missing', messages: [m('agent.vault_warm'), m('agent.org_key_missing', { org: 'boatlore' })] } }) };
      return { ok: false, status: 404, json: async () => ({}) };
    };
    await s.loadFlags();
    s.profOrgs = [{ slug: 'boatlore', name: 'Boatlore' }];
    assert.equal(s.profJoinMissing, 'boatlore');
    const runs = [];
    s.runCeremony = (title, busy, restore) => { runs.push([title, busy, restore]); return Promise.resolve(); };
    await s.profFinishJoining();
    assert.deepEqual(runs, [['Finish joining Boatlore', 'join', false]]);   // no restart
    win.AutonomyIdentityIndicator.FLAGS.pop();
  });

  it('a tile with stored failures counts problems instead of its status value', async () => {
    const s = sheet(win);
    await s.loadFlags();
    s.profFailures = [{ cause: null, step: 'serve-cert', org: 'boatlore', reason: 'x',
      messages: [m('step.serve-cert'), m('reason.unrecognized'), m('consequence.serve-cert')] }];
    const cert = s.profFlags.find(f => f.id === 'cert');
    assert.equal(s.profTileLit(cert), true);
    assert.equal(s.profTileValue(cert), '1 problem');
    assert.equal(s.profFailureLine(s.profFailures[0]),
      'The serving certificate was not renewed. The cause was not recognized. Serving keeps running on the existing certificate until it expires.');
  });

  it('a grouped cause names organizations by name and reads its copy from the catalog', async () => {
    const s = sheet(win);
    await s.loadOrgs();
    const notice = { cause: 'registry-binding-expired', title: 'cause.registry-binding-expired.title',
      effects: 'cause.registry-binding-expired.effects', remedy: 'cause.registry-binding-expired.remedy',
      tag: 'serve-cert/registry-binding-expired', orgs: [{ slug: 'boatlore', name: 'boatlore', remedies: ['leave'] }] };
    assert.equal(s.profFailureTile(notice), 'cert');
    assert.ok(s.profFailureLine(notice).startsWith('Registration expired: Boatlore — '));
  });

  it('lists Personal first, never the local stores, and rows from the shipped screens', async () => {
    win.AutonomyOrgSettings = { screens: () => [
      { id: 'membership', label: 'Membership', order: 30, count: () => ({ text: '2 members' }) },
      { id: 'charter', label: 'Charter', order: 10 },
    ] };
    const s = sheet(win);
    await s.loadOrgs();
    assert.deepEqual(s.profOrgs.map(o => o.slug), ['personal', 'boatlore']);
    const rows = s.profScreens(s.profOrgs[1]);
    assert.deepEqual(rows.map(r => r.id), ['profile', 'charter', 'membership']);
    assert.equal(rows[2].detail, '2 members');
    assert.deepEqual(s.profScreens(s.profOrgs[0]).map(r => r.id), ['profile', 'emblem', 'published-links', 'machines']);
  });

  it('an organization with no registry binding is private', async () => {
    const s = sheet(win);
    await s.loadOrgs();
    s.profSelectOrg('boatlore');
    await new Promise(r => setTimeout(r, 0));
    assert.equal(s.profRegLine(s.profOrgSel), 'Private — not on auto.network');
  });

  it('Leave forgets the organization everywhere and shows a refusal from the catalog', async () => {
    const s = sheet(win);
    await s.loadOrgs();
    s.profSelectOrg('boatlore');
    s.profLeave();
    await new Promise(r => setTimeout(r, 0));
    await new Promise(r => setTimeout(r, 0));
    const call = win.calls.find(c => c[0] === 'DELETE');
    assert.equal(call[1], '/api/orgs/boatlore?everywhere=1');
    assert.equal(s.profRowErr.leave, "boatlore can't be removed yet: settings in other organizations still refer to it.");
    assert.ok(s.profOrgs.some(o => o.slug === 'boatlore'), 'a refused Leave keeps the organization');
  });

  it('says before Leave which of their sessions still run there, and nothing when none does', async () => {
    const s = sheet(win);
    await s.loadOrgs();
    s.profSelectOrg('boatlore');
    assert.equal(s.profLeaveSessions, '');
    const of = (slug, isLive = true) => ({ isLive, org: { slug } });
    const all = { a: of('boatlore'), b: of('boatlore', false), c: of('personal'), 'pending-1': of('boatlore'), d: { isLive: true } };
    win.Alpine = { store: () => all };
    assert.equal(s.profLeaveSessions, "1 of your sessions still runs there. After you leave, it can't use Boatlore's notes.");
    all['e@Shed'] = { isLive: true, org: 'boatlore' };   // another computer's, as its row says it
    assert.equal(s.profLeaveSessions, "2 of your sessions still run there. After you leave, they can't use Boatlore's notes.");
  });

  it('the editor saves an organization profile to its member-profile route', async () => {
    const s = sheet(win);
    await s.loadTarget('boatlore');
    assert.equal(s.name, 'Alex');
    s.name = 'Alex at Boatlore';
    await s.save();
    const put = win.calls.find(c => c[0] === 'PUT');
    assert.equal(put[1], '/api/orgs/boatlore/member-profile');
    assert.deepEqual(put[2], { display_name: 'Alex at Boatlore', byline: 'b' });
    assert.equal(s.saveState, 'saved');
  });

  it('the Personal editor keeps its own route and fields', async () => {
    const e = win.personalProfile();
    assert.equal(e.editTarget, 'personal');
  });

  it('a swipe back steps out of a page, then closes the sheet; the router never sees it', () => {
    const s = sheet(win);
    s.loadAll = () => {};
    s.openProfile();
    assert.deepEqual(win.history.entries, [{ profileSheet: 1 }]);
    s.profGo({ kind: 'credentials' });
    assert.deepEqual(win.history.entries.at(-1), { profileSheet: 2 });
    assert.equal(s.onPopstate({ state: { profileSheet: 1 } }), true);
    assert.equal(s.profPage, null);
    assert.equal(s.menuOpen, true, 'one step back returns to the sheet');
    assert.equal(s.onPopstate({ state: null }), true);
    assert.equal(s.menuOpen, false, 'the next closes it');
    assert.equal(s.onPopstate({ state: null }), false, 'a closed sheet leaves popstate to the router');
  });

  it('the front page asks for one unlock: its own title, no restart, and whether it was opened', async () => {
    const s = sheet(win), asked = [];
    let way = 0;
    win.AutonomyOnboarding = { makeWay() { way += 1; } };
    s.init();
    s.runCeremony = (title, busy, restore, opened) => { asked.push([title, busy, restore]); if (asked.length !== 2) opened(); s.profError = asked.length === 3 ? 'No connection' : ''; return Promise.resolve(); };
    assert.equal(await win.AutonomyProfileSheet.signInAgain(), true);
    assert.equal(await win.AutonomyProfileSheet.finishJoining('Birch'), false, 'closed without it');
    await assert.rejects(win.AutonomyProfileSheet.signInAgain(), /No connection/);
    assert.deepEqual(asked.slice(0, 2), [['Sign in here once more', 'join', false], ['Finish joining Birch', 'join', false]]);
    assert.equal(way, 3, 'what had opened by itself makes way first');
  });

  it('the sheet\'s own back and X go through history', () => {
    const s = sheet(win);
    s.loadAll = () => {};
    s.openProfile();
    s.profGo({ kind: 'credentials' });
    s.profBack();
    assert.equal(win.history.went, -1);
    s.closeProfile();
    assert.equal(win.history.went, -2);
  });
});

describe('Browser sign-ins', () => {
  const at = (older) => ({ 'GET /api/vault/browser-sign-ins': () => [200, { older: older.n }] });
  async function tapped(n, update) {
    const older = { n };
    const s = sheet(freshWindow(at(older)));
    await s.loadSignIns();
    const asked = [];
    s._signInsLoad = async () => ({ openRoot: 'the unlock', updateSignIns: async (o) => { asked.push(o); return update(older); } });
    const line = s.profSignInsLine();
    const done = s.profUpdateSignIns();
    assert.equal(s.profBusy, 'sign-ins');
    await done;
    assert.equal(s.profBusy, null);
    return { s, line, asked: asked[0] };
  }
  it('is there only while there are some', async () => {
    const s = sheet(freshWindow(at({ n: 0 })));
    await s.loadSignIns();
    assert.ok(!s.profSignIns.older && !s.profSignIns.said);
    const gone = sheet(freshWindow({ 'GET /api/vault/browser-sign-ins': [503, {}] }));
    await gone.loadSignIns();
    assert.ok(!gone.profSignIns.older && !gone.profSignIns.said);
  });
  for (const [n, update, line, said, left] of [
    [10, () => ({ done: 10, left: 0 }), '10 still have the older protection.', 'All 10 are updated.', 0],
    [1, () => ({ done: 1, left: 0 }), '1 still has the older protection.', 'It is updated.', 0],
    [10, () => ({ done: 7, left: 3 }), '10 still have the older protection.', '7 updated, 3 left. Try again.', 3],
    [10, () => ({ done: 0, left: 10 }), '10 still have the older protection.', 'That didn\u2019t work. Nothing was changed. Try again.', 10],
    [10, () => null, '10 still have the older protection.', '10 still have the older protection.', 10],                // unlock closed
    [10, () => { throw new Error('x'); }, '10 still have the older protection.', 'That didn\u2019t work. Nothing was changed. Try again.', 10],
    [10, (older) => { older.n = 0; throw new Error('the answer was lost'); }, '10 still have the older protection.', 'All 10 are updated.', 0],
  ]) {
    it(`${n}: ${said}`, async () => {
      const got = await tapped(n, update);
      assert.equal(got.line, line);
      assert.equal(got.s.profSignInsLine(), said);
      assert.equal(got.s.profSignIns.older, left);
      assert.deepEqual([got.asked.agreed, got.asked.title, got.asked.detail], [n, `Update the protection of ${n} browser sign-in${n === 1 ? '' : 's'}`, '']);
    });
  }
});

describe('the update in the sheet, from the tap to its end', () => {
  const due = { behind: 1, can_update: true, release: 'r26', at_tip: false, doing: null, went_wrong: null,
    checked_at: '2026-12-24T11:00:00Z', fetched: false };
  let real, timers;
  beforeEach(() => { timers = []; real = global.setTimeout; });
  const settle = async () => { for (let i = 0; i < 8; i++) await new Promise((r) => real(r, 0)); };

  async function tapped(answers) {
    let current = due;
    const win = freshWindow({
      'GET /api/software/update-status': () => { if (!current) throw new Error('away'); return [200, current]; },
      'POST /api/software/update': () => { current = answers.after === undefined ? null : answers.after; return answers.post; },
    });
    global.setTimeout = (fn, ms) => (ms === 4000 ? (timers.push(fn), 0) : real(fn, ms));
    const s = sheet(win);
    s.menuOpen = true;
    await s.loadUpdate();
    assert.equal(s.profUpdateLabel, 'Software update available');
    s.profRunUpdate();
    await settle();
    return { s, win, now: async (status) => { current = status; timers.pop()(); await settle(); } };
  }

  it('stands at "Updating…" while nothing answers, and ends at "Up to date" by itself', async () => {
    try {
      const { s, win, now } = await tapped({ post: [200, { updated: false, started: true, id: 'u' }] });
      assert.equal(s.profUpdateLabel, 'Updating…');
      assert.match(s.profUpdateDetail, /Looking for the new version/);
      s.profRunUpdate();
      assert.equal(win.calls.filter((c) => c[0] === 'POST').length, 1, 'a second tap starts nothing');
      await now(null);
      assert.equal(s.profUpdateLabel, 'Updating…');
      await now({ ...due, doing: 'Starting the new version.' });
      assert.equal(s.profUpdateDetail, 'Starting the new version.');
      await now({ ...due, behind: 0, can_update: false, at_tip: true });
      assert.match(s.profUpdateDetail, /^Up to date as of /);
      assert.equal(timers.length, 0, 'nobody asks on after the end');
    } finally { global.setTimeout = real; }
  });

  it('an update that ended badly or never started is not "Up to date"', async () => {
    try {
      const { s, now } = await tapped({ post: [200, { started: true, id: 'u' }] });
      await now({ ...due, went_wrong: 'The version from before runs again.' });
      assert.equal(s.profUpdateLabel, 'Software update available');
      assert.match(s.profWentWrong, /The version from before runs again/);
      const refused = await tapped({ post: [409, { error: 'The update could not be started. Nothing was changed.' }], after: due });
      assert.equal(refused.s.profUpdateLabel, 'Software update available');
      assert.equal(refused.s.profResult, 'The update could not be started. Nothing was changed.');
    } finally { global.setTimeout = real; }
  });

  it('Auto: there only when switched on; a choice is saved, a failed one said, and leaving silences it', async () => {
    const win = freshWindow({}), saved = [];
    // As Alpine does it: an object that is kept comes back as another one.
    const s = new Proxy(sheet(win), { get(t, k, r) { const v = Reflect.get(t, k, r); return k === '_auto' && v ? new Proxy(v, {}) : v; } });
    let change, stopped = 0, fails = false;
    s.loadAll = () => {}; s.$refs = { autoMount: { innerHTML: '' } }; s.$nextTick = (f) => f();
    win.Autonomy = { flags: { get: async (n) => n === 'onboarding.auto' } };
    win.AutoMoves = {};
    win.AutonomyYourAuto = { load: async () => ({ figure: 'robot', voice: 'pip' }), save: async (x) => { if (fails) throw new Error('no'); saved.push({ ...x }); },
      mount: (host, state, cb) => { change = () => { state.voice = 'gus'; cb(state); }; return { stop() { stopped += 1; } }; } };
    assert.equal(s.profAutoOn, false);
    s.openProfile();
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(s.profAutoOn, true);
    s.profGo({ kind: 'auto' });
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(s.profTitle, 'Auto');
    change(); await new Promise((r) => setTimeout(r, 0));
    assert.deepEqual(saved, [{ figure: 'robot', voice: 'gus' }]);
    fails = true; change(); await new Promise((r) => setTimeout(r, 0));
    assert.match(s.profAutoError, /couldn’t be saved/);
    s.backToMain();
    assert.equal(stopped, 1);
    s.profGo({ kind: 'auto' }); s.backToMain(); change = null;
    await new Promise((r) => setTimeout(r, 0));
    assert.equal(change, null, 'left before it was there: nothing is drawn or speaks');
  });
});

describe('Publish on auto.network', () => {
  // The person's own address answers 502 for a moment, at a file or at a call.
  for (const broken of ['open-root.js', 'the call']) {
    it(`says so in plain words and the next tap works: ${broken}`, async () => {
      const win = freshWindow({ 'GET /api/network/binding': [200, {}], 'GET /key': [200, {}] });
      const s = sheet(win);
      const org = { slug: 'boatlore', id: 'o3', registration: { state: 'private' } };
      let away = true, seen = 0, registered = 0;
      s.$refs = { publishError: { scrollIntoView() { seen += 1; } } };
      s._load = async (file) => {
        if (away && file.endsWith(broken)) throw new TypeError('Failed to fetch dynamically imported module: https://x/open-root.js');
        return { openRoot() {}, registerFoundedOrganizationLater: async ({ org: slug, transport }) => {
          assert.equal(slug, 'boatlore');
          await transport.fetch('/key');
          registered += 1;
        } };
      };
      const fetch = win.fetch;
      win.fetch = async (...a) => { if (away && a[0] === '/key') throw new TypeError('Failed to fetch'); return fetch(...a); };
      const first = s.profPublishOrg(org);
      assert.equal(s.profBusy, 'publish-org');        // from the tap on, not only once the files are there
      await first;
      assert.deepEqual([s.profRowErr.publish, s.profBusy, registered, seen],
        ['This dashboard didn\u2019t answer just now. Try again in a moment.', null, 0, 1]);
      away = false;
      await s.profPublishOrg(org);
      await new Promise((r) => setTimeout(r, 0));
      assert.deepEqual([s.profRowErr, registered, org.registration.state], [{}, 1, 'live']);
    });
  }

  it('keeps the words of a refusal', async () => {
    const s = sheet(freshWindow({}));
    s._load = async () => ({ registerFoundedOrganizationLater: async () => { throw new Error('Registration was cancelled.'); } });
    await s.profPublishOrg({ slug: 'boatlore' });
    assert.equal(s.profRowErr.publish, 'Registration was cancelled.');
  });
});
