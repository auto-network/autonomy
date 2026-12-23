/**
 * Sessions page: the + launch menu names an organization that isn't complete
 * on this computer yet, instead of leaving it out, and gives way by itself.
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const { SESSIONS_HTML, makeSessionsPage } = require('./sessions_page_harness');

const plain = (v) => JSON.parse(JSON.stringify(v));
const HERE = { slug: 'mine', name: 'Mine', color: '#111' }, ACORN = { slug: 'acorn', name: 'Acorn', color: '#222' };
const SPACE = { id: 'desk', name: 'Desk', graph_project: 'mine', org: HERE };

function page(...answers) {
  const timers = [];
  const p = makeSessionsPage({
    fetch: () => Promise.resolve({ json: () => Promise.resolve(answers.length > 1 ? answers.shift() : answers[0]) }),
    setTimeout: (f, ms) => { timers.push([f, ms]); return timers.length; }, clearTimeout: () => {},
  });
  p.$root = { isConnected: true };
  return { p, timers };
}

describe('an organization that is still incomplete', () => {
  it('stands in the menu without a workspace, and is asked for again until it has one', async () => {
    const { p, timers } = page({ projects: [SPACE], incomplete: [ACORN] }, { projects: [SPACE, { id: 'yard', name: 'Yard', graph_project: 'acorn', org: ACORN }] });
    await p._fetchProjects();
    assert.deepEqual(plain(p.orgGroups).map((g) => [g.org.slug, g.projects.length, !!g.incomplete]), [['mine', 1, false], ['acorn', 0, true]]);
    const n = timers.length;
    assert.ok(n >= 1);
    await timers[n - 1][0]();
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(plain(p.orgGroups).map((g) => [g.org.slug, g.projects.length, !!g.incomplete]), [['mine', 1, false], ['acorn', 1, false]]);
    assert.equal(timers.length, n);
  });
  it('is never said of one that has workspaces, nor where the server says nothing', async () => {
    const { p, timers } = page({ projects: [{ ...SPACE, org: ACORN, graph_project: 'acorn' }], incomplete: [ACORN] });
    await p._fetchProjects();
    assert.deepEqual(plain(p.orgGroups).map((g) => [g.org.slug, !!g.incomplete]), [['acorn', false]]);
    assert.equal(timers.length, 0);
  });
  it('has its words in the menu', () => assert.match(fs.readFileSync(SESSIONS_HTML, 'utf8'), /x-show="group\.incomplete"[\s\S]{0,160}complete on this computer yet\. Its workspaces come last\./));
});
