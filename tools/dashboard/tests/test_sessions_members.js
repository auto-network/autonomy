/** Sessions page: other members' sessions stand in a section of their own, listed and never opened. */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const { SESSIONS_HTML, makeSessionsPage } = require('./sessions_page_harness');

const ROW = { id: '1', org: 'harbour', member: 'Carol', label: 'The pelican desk', harness: 'claude', state: 'ACTIVE', started_at: 1767261600, reachable: true };
const answer = (sessions, ok = true) => () => Promise.resolve({ ok, status: ok ? 200 : 403, json: () => Promise.resolve({ sessions }) });
async function page(...rows) {
  const p = makeSessionsPage({ fetch: answer(rows) });
  await p.loadMemberSessions();
  return p;
}

describe("other members' sessions", () => {
  it('says whose, which assistant and that it is running', async () => {
    const p = await page(ROW);
    assert.equal(p.memberTitle(ROW), 'The pelican desk');
    assert.equal(p.memberLine(ROW), 'Carol \u00b7 Claude \u00b7 running');
    assert.equal(p.memberSentence(ROW), "This is Carol's session. You see its title and whether it's running, nothing more.");
  });
  it("says a computer can't be reached, never that the session ended", async () => {
    const p = await page(ROW);
    assert.equal(p.memberLine({ ...ROW, reachable: false }), "Carol \u00b7 Claude \u00b7 Carol's computer can't be reached");
  });
  it('does without a name, a title and an assistant it knows', async () => {
    const p = await page(ROW), bare = { ...ROW, member: '', label: '', harness: 'other', state: 'LAUNCHING' };
    assert.equal(p.memberLine(bare), 'Another member \u00b7 starting');
    assert.equal(p.memberLine({ ...bare, reachable: false }), "Another member \u00b7 Their computer can't be reached");
    assert.match(p.memberTitle({ ...bare, started_at: Date.now() / 1000 }), /^A session from \d+:\d\d/);
    assert.match(p.memberTitle(bare), /^A session from 1 January, \d+:\d\d/);
    const yesterday = new Date(); yesterday.setDate(yesterday.getDate() - 1);
    assert.match(p.memberTitle({ ...bare, started_at: yesterday / 1000 }), /^A session from yesterday, \d+:\d\d/);
    assert.equal(p.memberTitle({ ...bare, started_at: null }), 'A session without a title');
    assert.match(p.memberSentence(bare), /^This is another member's session\./);
  });
  it('names the organization only when there is more than one', async () => {
    const p = await page(ROW, { ...ROW, id: '2', org: 'light' });
    p.orgFilterList = [{ slug: 'harbour', name: 'Harbour House' }];
    assert.equal(p.memberLine(ROW), 'Carol \u00b7 Harbour House \u00b7 Claude \u00b7 running');
  });
  it("follows the page's filters", async () => {
    const p = await page(ROW, { ...ROW, id: '2', org: 'light', label: 'Lamps' });
    const shown = () => Array.from(p.shownMemberSessions, (m) => m.id).join();
    assert.equal(shown(), '1,2');
    p.selectedOrg = 'light'; assert.equal(shown(), '2');
    p.selectedOrg = ''; p.searchQuery = 'carol pelican'; assert.equal(shown(), '1');
    p.searchQuery = 'nothing'; assert.equal(shown(), '');
  });
  it('keeps the last list when it is refused or unreachable', async () => {
    const p = await page(ROW);
    assert.equal(p.memberSessions.length, 1);
    const q = makeSessionsPage({ fetch: answer([], false) });
    q.memberSessions = [ROW];
    await q.loadMemberSessions();
    assert.equal(q.memberSessions.length, 1);
  });
  it('is not there without such sessions, and its rows go nowhere', () => {
    const html = fs.readFileSync(SESSIONS_HTML, 'utf8');
    const part = html.slice(html.indexOf('<template x-if="shownMemberSessions.length">'), html.indexOf('aria-label="Recent Sessions"'));
    assert.match(part, /Other members' sessions<\/h2>/);
    assert.doesNotMatch(part, /navigate|href|x-html/);
    assert.ok(html.indexOf('aria-label="Active Sessions"') < html.indexOf('shownMemberSessions.length'));
  });
});
