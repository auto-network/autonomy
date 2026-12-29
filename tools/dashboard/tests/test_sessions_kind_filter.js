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

test('off at first: every session is listed, as before', () => {
  const { page, ids } = setup();
  assert.equal(page.kindOn, false);
  assert.equal(ids().length, 5);
  assert.deepEqual(Array.from(page.kindOptions, (o) => o.l), ['Active', 'Working', 'Idle']);
});

test('Active is what works now, Working also what did lately, Idle the rest', () => {
  const { page, ids } = setup();
  page.showKind('active', true);
  assert.deepEqual(ids(), ['runs-a-tool', 'thinks']);
  page.showKind('working', true);
  assert.deepEqual(ids(), ['just-now', 'runs-a-tool', 'thinks']);
  page.showKind('idle', true);
  assert.deepEqual(ids(), ['long-ago', 'never']);
  page.showKind('idle', false);
  assert.equal(ids().length, 5);
});

test('a session changes its place with its state and with the clock', () => {
  const { page, ids } = setup();
  page.showKind('idle', true);
  page.interactive.find((s) => s.session_id === 'long-ago').activity_state = 'thinking';
  assert.deepEqual(ids(), ['never']);
  page.kindNow += 120;
  assert.deepEqual(ids(), ['just-now', 'never']);
});

test('the choice stays when one comes back to the page', () => {
  const { page } = setup();
  page.showKind('working', true);
  const again = page.__again();
  assert.notEqual(again, page);
  assert.equal(again.kindOn, true);
  assert.equal(again.kindLabel, 'Working');
});

test('an empty list names the kind', () => {
  const { page } = setup();
  assert.equal(page.activeEmptyMessage(), 'No active sessions');
  page.showKind('idle', true);
  assert.equal(page.activeEmptyMessage(), 'No idle sessions');
});
