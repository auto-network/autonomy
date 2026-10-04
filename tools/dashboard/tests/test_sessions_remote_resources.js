// Per-session CPU/RAM/disk on cards for sessions on other machines: each
// machine's map arrives on its own topic (this machine: `resources`; another:
// `session:remote-resources`, named name@machine) and replaces only that
// machine's entries -- a local push never erases a remote card's figures, or
// the reverse (auto-1003-225404's gap, 2026-10-04).
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { makeSessionsPage } = require('./sessions_page_harness');

const STORE_JS = path.join(__dirname, '../static/js/lib/session-store.js');
const PUB = 'b1'.repeat(32);

function page() {
  const p = makeSessionsPage();
  // The two shared helpers, from the end of session-store.js.
  const src = fs.readFileSync(STORE_JS, 'utf8');
  const tail = src.slice(src.indexOf('window.resourcesOutside = function'));
  vm.runInContext(tail, vm.createContext({ window: p.__window }));
  return p;
}

const sample = (cpu) => ({ sampled_at: Date.now() / 1000, cpu_pct: cpu, mem_bytes: 1 });

describe('card resources across machines', () => {
  it('keeps each machine\'s figures when the other machine pushes', () => {
    const p = page();
    global.window = p.__window;
    try {
      p._applyResourceRows({ 'auto-local': sample(10) });
      p._applyResourceRows({ ['auto-9@' + PUB]: sample(55) }, PUB);
      assert.deepEqual(Object.keys(p.resources).sort(), ['auto-9@' + PUB, 'auto-local'].sort());
      p._applyResourceRows({ 'auto-local': sample(12) });          // a local push
      assert.equal(p.resources['auto-9@' + PUB].cpu_pct, 55, 'the remote card keeps its figures');
      p._applyResourceRows({}, PUB);                                // the remote session ended
      assert.deepEqual(Object.keys(p.resources), ['auto-local'], 'a machine\'s map replaces its own');
    } finally {
      delete global.window;
    }
  });
});
