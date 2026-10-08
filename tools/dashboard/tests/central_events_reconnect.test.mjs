// The attention stream is reopened after the browser gives up on it, and every
// reopen refetches: an approval raised while it was down still pops
// (operator, 2026-10-08: none popped until the PWA was restarted).
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

class FakeEventSource {
  static CONNECTING = 0;
  static OPEN = 1;
  static CLOSED = 2;
  static made = [];
  constructor(url) {
    this.url = url;
    this.readyState = FakeEventSource.CONNECTING;
    this.listeners = {};
    FakeEventSource.made.push(this);
  }
  addEventListener(name, fn) { (this.listeners[name] ||= []).push(fn); }
  emit(name) { this.readyState = FakeEventSource.OPEN; (this.listeners[name] || []).forEach(fn => fn({})); }
  fail() { this.readyState = FakeEventSource.CLOSED; this.onerror?.(); }
  close() { this.readyState = FakeEventSource.CLOSED; }
}

function surface() {
  FakeEventSource.made = [];
  const timers = [];
  const window = {EventSource: FakeEventSource, addEventListener() {}, removeEventListener() {}};
  vm.runInNewContext(
    fs.readFileSync(new URL('../static/js/components/central-attention.js', import.meta.url), 'utf8'),
    {window, EventSource: FakeEventSource,
     setTimeout: (fn, ms) => { timers.push({fn, ms}); return timers.length; },
     clearTimeout: () => {}});
  const ui = window.centralAttentionSurface();
  let refreshes = 0;
  ui.scheduleRefresh = () => { refreshes += 1; };
  return {ui, timers, refreshes: () => refreshes};
}

test('a stream the browser closed is reopened, with backoff', () => {
  const {ui, timers} = surface();
  ui.connectEvents();
  FakeEventSource.made[0].fail();
  assert.equal(ui._events, null);
  assert.equal(timers.length, 1);
  assert.equal(timers[0].ms, 2000);
  timers[0].fn();
  assert.equal(FakeEventSource.made.length, 2);
  FakeEventSource.made[1].fail();
  assert.equal(timers[1].ms, 4000);
});

test('the first open does not refetch; every reopen does', () => {
  const {ui, timers, refreshes} = surface();
  ui.connectEvents();
  FakeEventSource.made[0].emit('attention:ready');
  assert.equal(refreshes(), 0);
  FakeEventSource.made[0].fail();
  timers[0].fn();
  FakeEventSource.made[1].emit('attention:ready');
  assert.equal(refreshes(), 1);
  FakeEventSource.made[1].emit('attention:refresh');
  assert.equal(refreshes(), 2);
});

test('a destroyed surface does not reopen', () => {
  const {ui, timers} = surface();
  ui.connectEvents();
  ui.destroy();
  FakeEventSource.made[0].fail();
  assert.equal(timers.length, 0);
});
