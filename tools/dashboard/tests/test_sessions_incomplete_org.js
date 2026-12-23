/**
 * Sessions page: the + launch menu names an organization that isn't complete
 * on this computer yet, instead of leaving it out, and gives way by itself.
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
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
  it('is said under the workspaces that are here already, until it is complete', async () => {
    const desk = { ...SPACE, org: ACORN, graph_project: 'acorn' };
    const { p, timers } = page({ projects: [desk], incomplete: [ACORN] }, { projects: [desk] });
    await p._fetchProjects();
    assert.deepEqual(plain(p.orgGroups).map((g) => [g.org.slug, g.projects.length, !!g.incomplete]), [['acorn', 1, true]]);
    await timers.at(-1)[0]();
    await new Promise((r) => setImmediate(r));
    assert.deepEqual(plain(p.orgGroups).map((g) => [g.org.slug, g.projects.length, !!g.incomplete]), [['acorn', 1, false]]);
    assert.equal(timers.length, 1);
  });
  it('is never said where the server says nothing', async () => {
    const { p, timers } = page({ projects: [SPACE] });
    await p._fetchProjects();
    assert.deepEqual(plain(p.orgGroups).map((g) => [g.org.slug, !!g.incomplete]), [['mine', false]]);
    assert.equal(timers.length, 0);
  });
  it('has its words in the menu, below the workspaces, and nothing of an order', () => {
    const menu = fs.readFileSync(SESSIONS_HTML, 'utf8');
    assert.match(menu, /x-for="p in group\.projects"[\s\S]*x-show="group\.incomplete"[\s\S]{0,160}complete on this computer yet\.'"/);
    assert.doesNotMatch(menu, /come last/);
  });
});

describe("the organization's Workspaces", () => {
  /* just enough of a page for org-settings.js to draw in */
  const node = (tag) => ({ tag, children: [], className: '', textContent: '', dataset: {}, style: {}, setAttribute() {}, getAttribute() {}, addEventListener() {}, appendChild(c) { this.children.push(c); return c; } });
  const words = (n) => [n.textContent, ...n.children.map(words)].filter(Boolean).join(' | ');
  const drawn = async (report) => {
    const document = { createElement: node, addEventListener() {} }, window = { document, addEventListener() {} };
    const fetch = async () => ({ ok: true, json: async () => report });
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../static/js/org-settings.js'), 'utf8'), { window, document, fetch, console, setTimeout, clearTimeout, encodeURIComponent });
    return words(await window.AutonomyOrgSettings.screens().find((x) => x.id === 'workspaces').render('acorn'));
  };
  const LINE = 'Acorn isn\u2019t complete on this computer yet.', desk = { id: 'desk', name: 'Desk', ready: true, unresolved: 0 };
  it('says it in place of an empty list', async () => assert.equal(await drawn({ incomplete: 'Acorn', workspaces: [], things: [] }), LINE));
  it('says it under the ones that are here, and not that nothing is missing', async () => {
    const now = await drawn({ incomplete: 'Acorn', workspaces: [desk], things: [] });
    assert.ok(now.endsWith(LINE) && /Desk/.test(now), now);
    assert.doesNotMatch(now, /Nothing to install|Everything these workspaces/);
  });
  it('and as before once it is complete', async () => {
    const then = await drawn({ workspaces: [desk], things: [] });
    assert.match(then, /Nothing to install/);
    assert.doesNotMatch(then, /complete on this computer/);
  });
});
