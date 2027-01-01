// The line under the heading: what the listed sessions are and use together.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { makeSessionsPage } = require('./sessions_page_harness');

function page() {
  const p = makeSessionsPage();
  const s = (id, org) => ({ session_id: id, tmux_session: id, is_live: true, org: { slug: org } });
  p.interactive = [s('a', 'tools'), s('b', 'tools'), s('c', 'family')];
  return p;
}
const text = (p) => ['sessions', 'cpu', 'ram', 'disk'].map((k) => p.totals[k].text).join(' | ');

test('the numbers follow the organization that is chosen', () => {
  const p = page();
  p.resources = {
    a: { cpu_pct: 150, mem_bytes: 2e9, disk: { total: 600e9 } },
    b: { cpu_pct: 20, mem_bytes: 9e9, disk: null },
    c: { cpu_pct: 900, mem_bytes: 0.4e9, disk: { total: 700e9 } },
  };
  assert.equal(text(p), '3 | 11 cores | 11 GB | 1.3 TB');
  p.pickOrgFilter('tools');
  assert.equal(text(p), '2 | 1.7 cores | 11 GB | 600 GB');
  p.pickOrgFilter('family');
  assert.equal(text(p), '1 | 9.0 cores | 0.4 GB | 700 GB');
});

test('without any report there is a dash, and never a zero', () => {
  const p = page();
  assert.equal(text(p), '3 | \u2014 | \u2014 | \u2014');
  p.resources = { a: { cpu_pct: 0, mem_bytes: null, disk: null } };
  assert.equal(text(p), '3 | 0.0 cores | \u2014 | \u2014');
});
