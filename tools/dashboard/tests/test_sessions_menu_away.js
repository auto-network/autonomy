/** The + menu while the dashboard gets no answer: it says so, asks again
 * while it stands open, and fills itself. The server's own error keeps its words. */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const { SESSIONS_HTML, makeSessionsPage } = require('./sessions_page_harness');

const LIST = { projects: [{ id: 'desk', name: 'Desk', graph_project: 'club', org: { slug: 'club', name: 'Club' } }] };
const says = (status, body) => async () => ({ ok: status < 400, status, json: async () => {
  if (body === undefined) throw new SyntaxError('not JSON');
  return body;
} });
const gone = async () => { throw new TypeError('Failed to fetch'); };

/** *answer* is what the next request gets; tick() is the two seconds going by. */
function page(more) {
  const w = { answer: gone, asked: [], open: true, timers: [] };
  const p = makeSessionsPage({
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
    ...more,
    fetch: (url, opts) => { w.asked.push(url.split('?')[0]); return w.answer(url, opts); },
    setTimeout: (f, ms) => w.timers.push({ f, ms }), clearTimeout: (n) => { if (n) w.timers[n - 1] = null; },
  });
  p._launchMenuIsOpen = () => w.open;
  p.$nextTick = (f) => f && f();
  p._revealLaunchOrg = () => {};
  w.settle = async () => { for (let i = 0; i < 20; i++) await null; };
  w.tick = async () => { const due = w.timers.filter((t) => t && t.ms === 2000); w.timers = []; for (const t of due) await t.f(); };
  return { p, w };
}
const answers = async (url) => says(200, url.startsWith('/api/projects') ? LIST
  : url.startsWith('/api/fleet') ? { targets: [{ label: 'here', local: true }] } : { accounts: [] })();

describe('the + menu while the dashboard is away', () => {
  it('says so in words, asks again while it is open, and fills itself', async () => {
    const { p, w } = page();
    await p.openLaunchMenu(); await w.settle();
    assert.equal(p.projectsState, 'away');
    assert.equal(p.launchTargetsState, 'away');
    assert.equal(p.projectsError + p.launchTargetsError, '');
    w.asked = []; await w.tick(); await w.settle();
    assert.ok(w.asked.includes('/api/projects') && w.asked.includes('/api/fleet/launch-targets'));
    assert.equal(p.projectsState, 'away');
    w.answer = answers; await w.tick(); await w.settle();
    assert.equal(p.projectsState, 'ready');
    assert.equal(p.launchTargetsState, 'ready');
    assert.equal(p.orgGroups.map((g) => g.projects.map((x) => x.id)).join(), 'desk');
    w.asked = []; await w.tick();
    assert.deepEqual(w.asked, []);                       // answered: nobody asks on
  });

  it('asks nothing once it is closed', async () => {
    const { p, w } = page();
    await p.openLaunchMenu(); await w.settle();
    w.open = false; w.asked = []; await w.tick();
    assert.deepEqual(w.asked, []);
  });

  it('takes what stands in front of the dashboard for no answer', async () => {
    const { p, w } = page();
    w.answer = says(502);
    await p.openLaunchMenu(); await w.settle();
    assert.equal(p.projectsState, 'away');
  });

  for (const [seconds, state] of [[12, 'ready'], [25, 'away']]) {
    it(`takes an answer after ${seconds} s for ${state}`, async () => {
      const { p, w } = page({ AbortController });
      const slow = [];
      w.answer = (url, opts) => new Promise((ok, no) => {
        opts.signal.addEventListener('abort', () => no(new Error('aborted')));
        slow.push(async () => ok(await answers(url)));
      });
      const opened = p.openLaunchMenu(); await w.settle();
      w.timers.filter((t) => t && t.ms <= seconds * 1000).forEach((t) => t.f());   // so much time goes by
      for (const answer of slow) await answer();
      await opened; await w.settle();
      assert.equal(p.projectsState, state);
      assert.equal(p.orgGroups.length, state === 'ready' ? 1 : 0);
    });
  }

  it("keeps the server's own words, and doesn't ask again", async () => {
    const { p, w } = page();
    w.answer = says(500, { projects: [], error: 'the settings are broken' });
    await p.openLaunchMenu(); await w.settle();
    assert.equal(p.projectsState, 'failed');
    assert.equal(p.projectsError, 'the settings are broken');
    assert.equal(p.launchTargetsError, 'the settings are broken');
    w.asked = []; await w.tick();
    assert.deepEqual(w.asked, []);
  });

  it('still starts here when only the other computers get no answer', async () => {
    const { p, w } = page();
    w.answer = async (url) => url.startsWith('/api/fleet') ? gone() : answers(url);
    await p.openLaunchMenu(); await w.settle();
    assert.equal(p.projectsState, 'ready');
    assert.equal(p.pickWorkspace(LIST.projects[0]), false);
    await w.settle();
    assert.equal(p.launchTargetsState, 'away');
    assert.equal(p.launchPanel, 'machines');
    assert.equal(p.launchHere(), true);
  });

  it('shows the host terminal only beside an answer', () => {
    const html = fs.readFileSync(SESSIONS_HTML, 'utf8');
    const at = html.indexOf('data-testid="host-terminal-option"');
    assert.match(html.slice(at - 400, at), /x-show="projectsState === 'ready' \|\| projectsState === 'failed'"/);
    assert.match(html, /Autonomy is away for a moment\./);
  });
});
