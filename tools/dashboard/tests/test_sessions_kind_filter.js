// The button beside the sort: which sessions the Sessions page lists.
const { test } = require('node:test');
const assert = require('node:assert/strict');
const { makeSessionsPage } = require('./sessions_page_harness');

function setup() {
  const page = makeSessionsPage(), now = page.kindNow;
  page.interactive = [
    { session_id: 'thinks', is_live: true, activity_state: 'thinking', last_activity: now - 5000 },
    { session_id: 'runs-a-tool', is_live: true, activity_state: 'tool_running', last_activity: now },
    { session_id: 'just-now', is_live: true, activity_state: 'idle', last_activity: now - 14 * 60 },
    { session_id: 'long-ago', is_live: true, activity_state: 'idle', last_activity: now - 16 * 60 },
    { session_id: 'never', is_live: true, activity_state: 'idle', last_activity: 0 },
  ];
  page.refreshActiveOrder();
  const ids = () => Array.from(page.sortedInteractive, (s) => s.session_id).sort();
  return { page, ids };
}

test('all at first: every session is listed, as before', () => {
  const { page, ids } = setup();
  assert.equal(page.kind, 'all');
  assert.equal(ids().length, 5);
  assert.deepEqual(Array.from(page.kindOptions, (o) => o.l), ['All', 'Active', 'Working', 'Idle']);
});

test('Active is what works now, Working also what did lately, Idle the rest', () => {
  const { page, ids } = setup();
  page.showKind('active');
  assert.deepEqual(ids(), ['runs-a-tool', 'thinks']);
  page.showKind('working');
  assert.deepEqual(ids(), ['just-now', 'runs-a-tool', 'thinks']);
  page.showKind('idle');
  assert.deepEqual(ids(), ['long-ago', 'never']);
  page.showKind('all');
  assert.equal(ids().length, 5);
});

test('a session changes its place with its state and with the clock', () => {
  const { page, ids } = setup();
  page.showKind('idle');
  page.interactive.find((s) => s.session_id === 'long-ago').activity_state = 'thinking';
  assert.deepEqual(ids(), ['never']);
  page.kindNow += 120;
  assert.deepEqual(ids(), ['just-now', 'never']);
});

test('the choice stays when one comes back to the page', () => {
  const { page } = setup();
  page.showKind('working');
  const again = page.__again();
  assert.notEqual(again, page);
  assert.equal(again.kindLabel, 'Working');
});

test('an empty list names the kind', () => {
  const { page } = setup();
  assert.equal(page.activeEmptyMessage(), 'No active sessions');
  page.showKind('idle');
  assert.equal(page.activeEmptyMessage(), 'No idle sessions');
});

test('Closing is there only while a session is marked, and an active one is not closing', () => {
  const { page, ids } = setup();
  assert.ok(!Array.from(page.kindOptions, (o) => o.k).includes('closing'));
  page.interactive.find((s) => s.session_id === 'thinks').close_after = '2027-01-03T12:00:00Z';
  assert.ok(!Array.from(page.kindOptions, (o) => o.k).includes('closing'), 'it is active');
  page.interactive.find((s) => s.session_id === 'never').close_after = '2027-01-03T12:00:00Z';
  assert.ok(Array.from(page.kindOptions, (o) => o.k).includes('closing'));
  page.showKind('closing');
  assert.deepEqual(ids(), ['never']);
  assert.equal(page.kindCount('closing'), 1);
});

test('each choice says how many it would list, under the other filters', () => {
  const { page } = setup();
  const counts = () => Object.fromEntries(Array.from(page.kindOptions, (o) => [o.k, page.kindCount(o.k)]));
  assert.deepEqual(counts(), { all: 5, active: 2, working: 3, idle: 2 });
  page.interactive[0].org = { slug: 'tools' };
  page.selectedOrg = 'tools';
  assert.deepEqual(counts(), { all: 1, active: 1, working: 1, idle: 0 });
});
