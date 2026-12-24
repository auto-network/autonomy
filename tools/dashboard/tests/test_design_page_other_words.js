// A revision that changes only a design's states is shown in the design that
// stands there; any other revision is drawn whole.
//
// Run: node --test tools/dashboard/tests/test_design_page_other_words.js
'use strict';
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const PAGE_JS = path.resolve(__dirname, '../plugins/design_studio/page.js');
const LAYOUT = '<h1 x-text="title"></h1><p x-text="line"></p>';
const rev = (n, states, html = LAYOUT) => ({ id: 'r' + n, design_id: 'd1', revisions: ['r1', 'r2', 'r3'], variants: [{ id: 'main', html }], fixture: JSON.stringify(states ? { states } : {}) });
const said = (title, line) => ({ one: { title: 'One', line: 'First' }, two: { title, line } });

function designPage(revisions) {
  let make = null;
  const written = [], glowed = [], held = [];
  const el = (key) => ({ tagName: 'P', key, childNodes: [{ nodeType: 3, data: '' }], animate() { glowed.push(this.childNodes[0].data); } });
  const els = [el('title'), el('line')];
  // The iframe: its own states and hook, and two elements that show the state.
  const win = { JSON, requestAnimationFrame: (f) => f(), document: { body: { querySelectorAll: () => els }, open() {}, close() {}, write(html) { written.push(html); } } };
  win.__applyFixtureState = (key) => { const s = (win.FIXTURE_STATES || {})[key]; if (!s) return false; els.forEach((e) => { e.childNodes[0].data = s[e.key]; }); return true; };
  // Each frame knows how often it was written into; a fresh one is a copy without what stood in it.
  const frames = [], frame = () => { const fr = { writes: 0, contentWindow: win, get contentDocument() { return { ...win.document, open: () => { fr.writes++; } }; }, cloneNode: () => frame(), replaceWith(other) { current = other; } }; frames.push(fr); return fr; };
  let current = frame();
  const doc = { getElementById: (id) => (id === 'design-iframe' ? current : null), querySelector: () => null, addEventListener() {}, removeEventListener() {} };
  const top = { location: { search: '', pathname: '/design/r1' }, addEventListener() {}, removeEventListener() {} };
  const box = { window: top, document: doc, console, setTimeout() {}, clearTimeout() {}, URLSearchParams, history: { replaceState() {} }, registerHandler() {}, unregisterHandler() {},
    fetch: async (url) => ({ json: async () => revisions[/design\/(r\d)/.exec(url)[1]] }),
    Alpine: { data(name, f) { if (name === 'designPage') make = f; }, store: () => ({}) } };
  top.Alpine = box.Alpine; top.document = doc;
  vm.createContext(box);
  vm.runInContext(fs.readFileSync(PAGE_JS, 'utf8'), box, { filename: PAGE_JS });
  const page = make();
  Object.assign(page, { state: 'ready', designId: 'd1', revisionId: 'r1', design: revisions.r1, _destroyed: false, _drawn: null, _loadGen: 0, $nextTick: (f) => held.push(f) });
  page._injectIframe(revisions.r1);
  win.FIXTURE_STATES = JSON.parse(revisions.r1.fixture).states;
  written.length = 0;
  const draw = () => { while (held.length) held.shift()(); };
  const show = async (id) => { await page._swapRevision(id); draw(); };
  return { page, win, els, frames, written, glowed, draw, show, words: () => els.map((e) => e.childNodes[0].data) };
}

describe('a revision with other states', () => {
  it('changes the words in the chosen state, and only what changed glows', async () => {
    const p = designPage({ r1: rev(1, said('Two', 'Second')), r2: rev(2, said('Two', 'Said better')) });
    p.page.selectFixtureState('two');
    await p.show('r2');
    assert.deepEqual(p.words(), ['Two', 'Said better']);
    assert.deepEqual(p.glowed, ['Said better']);
    assert.equal(p.page.fixtureState, 'two');
    assert.equal(p.page.revisionId, 'r2');
    assert.deepEqual(p.written, []);
  });
  it('shows the first state when the chosen one is gone', async () => {
    const p = designPage({ r1: rev(1, said('Two', 'Second')), r2: rev(2, { one: { title: 'One', line: 'First' } }) });
    p.page.selectFixtureState('two');
    await p.show('r2');
    assert.equal(p.page.fixtureState, 'one');
    assert.deepEqual(p.words(), ['One', 'First']);
  });
  it('is drawn whole when the layout is another, or when it has no states', async () => {
    const p = designPage({ r1: rev(1, said('Two', 'Second')), r2: rev(2, said('Two', 'Second'), '<b x-text="title"></b>'), r3: rev(3, null, '<b x-text="title"></b>') });
    await p.show('r2'); assert.equal(p.written.length, 1);
    await p.show('r3'); assert.equal(p.written.length, 2);
  });
  it('gets a frame of its own for another layout: what is written into a used one finds the names of the page before', async () => {
    const p = designPage({ r1: rev(1, said('Two', 'Second')), r2: rev(2, said('Two', 'Said better')), r3: rev(3, said('Two', 'Second'), '<script>const NAME = 1</script>') });
    await p.show('r2'); assert.equal(p.frames.length, 1);      // other words: the same frame
    await p.show('r3'); assert.deepEqual(p.frames.map((x) => x.writes), [1, 1]);
  });
  it('compares with what stands there, not with one that was fetched and never drawn', async () => {
    const other = '<b x-text="title"></b>';
    const p = designPage({ r1: rev(1, said('Two', 'Second')), r2: rev(2, said('Two', 'Second'), other), r3: rev(3, said('Two', 'Third'), other) });
    await p.page._swapRevision('r2');          // fetched; before it is drawn the next one comes
    await p.page._swapRevision('r3');
    p.draw();
    assert.equal(p.written.length, 1);
    assert.match(p.written[0], /<b x-text="title">/);
  });
});
