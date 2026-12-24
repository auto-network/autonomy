// An open design looks for a newer revision when its page is back in view.
//
// Run: node --test tools/dashboard/tests/test_design_page_back_in_view.js
'use strict';
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const PAGE_JS = path.resolve(__dirname, '../plugins/design_studio/page.js');
const rev = (n) => ({ id: 'r' + n, revision_seq: n });

function designPage(revisions) {
  let make = null;
  const doc = { hidden: false, listeners: {}, addEventListener(n, f) { (this.listeners[n] ||= []).push(f); }, removeEventListener(n, f) { this.listeners[n] = (this.listeners[n] || []).filter((x) => x !== f); },
    body: { classList: { add() {}, remove() {} } } };
  const win = { location: { search: '', pathname: '/design/r1' }, addEventListener() {}, removeEventListener() {} };
  const box = { window: win, document: doc, console, setTimeout, clearTimeout, URLSearchParams, Alpine: { data(name, f) { if (name === 'designPage') make = f; }, store: () => ({}) },
    registerHandler() {}, unregisterHandler() {} };
  win.Alpine = box.Alpine; win.document = doc;
  vm.createContext(box);
  vm.runInContext(fs.readFileSync(PAGE_JS, 'utf8'), box, { filename: PAGE_JS });
  const page = make(), swapped = [];
  Object.assign(page, { state: 'ready', designId: 'd1', revisionId: 'r1', iterIndex: 0, iterCount: 1, _destroyed: false });
  page._loadSeries = async function () { this.series = { revisions }; };
  page._swapRevision = (id) => { swapped.push(id); };
  page._subscribeToDesign();
  const back = async () => { doc.listeners.visibilitychange.slice().forEach((f) => f()); await new Promise((r) => setImmediate(r)); };
  return { page, doc, swapped, back, revisions };
}

describe('a design page back in view', () => {
  it('shows a revision that was made meanwhile, once', async () => {
    const p = designPage([rev(1)]);
    await p.back(); assert.deepEqual(p.swapped, []);
    p.revisions.push(rev(3), rev(2));
    await p.back(); await p.back(); assert.deepEqual(p.swapped, ['r3']);
  });
  it('leaves alone who went back to an earlier one, and does nothing while hidden or gone', async () => {
    const p = designPage([rev(1), rev(2)]);
    p.page.iterCount = 2; await p.back(); assert.deepEqual(p.swapped, []);
    p.page.iterCount = 1; p.doc.hidden = true; await p.back(); assert.deepEqual(p.swapped, []);
    p.doc.hidden = false; p.page._destroyed = true; await p.back(); assert.deepEqual(p.swapped, []);
  });
});
