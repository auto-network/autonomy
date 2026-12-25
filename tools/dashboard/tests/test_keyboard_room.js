/**
 * What an open keyboard leaves of the page, on readings from a real iPhone.
 *
 * Run: node --test tools/dashboard/tests/test_keyboard_room.js
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const read = (file) => fs.readFileSync(path.join(REPO_ROOT, 'tools/dashboard', file), 'utf8');
const SOURCE = read('static/js/lib/keyboard-room.js');

function phone({ standalone = true, on = true } = {}) {
  const css = {};
  const listeners = {};
  const timers = new Map();
  const history = [];
  let clock = 0, ids = 0;
  const vv = {
    height: 812, offsetTop: 0, scale: 1,
    addEventListener: (type, cb) => (listeners[type] ||= []).push(cb),
  };
  const window = {
    visualViewport: vv, innerWidth: 402, screen: { width: 402, height: 874 }, __followKeyboard: on,
    setTimeout: (cb, ms) => { timers.set(++ids, { at: clock + ms, cb }); return ids; },
    clearTimeout: (id) => timers.delete(id),
    document: { documentElement: {
      clientHeight: 812, classList: { contains: (name) => standalone && name === 'ios-standalone' },
      style: { setProperty: (name, value) => { css[name] = value; history.push(value); } },
    } },
  };
  vm.runInNewContext(SOURCE, { window, Math });
  return {
    window, listeners, history,
    room: () => ({ ...window.KeyboardRoom.read(window) }),
    /** iOS reports, and then nothing more for `ms`. */
    reports(height, offsetTop, { ms = 1000, ...more } = {}) {
      Object.assign(vv, { height, offsetTop, scale: 1 }, more.scale ? { scale: more.scale } : {});
      if (more.width) window.innerWidth = more.width;
      (listeners.resize || []).forEach((cb) => cb({}));
      (listeners.scroll || []).forEach((cb) => cb({}));
      clock += ms;
      for (const [id, t] of [...timers]) if (t.at <= clock) { timers.delete(id); t.cb(); }
      return css['--keyboard-cover'] || '0px';
    },
  };
}

describe('room above the keyboard', () => {
  it('reads what the phone recorded', () => {
    const p = phone();
    assert.deepEqual(p.room(), { up: false, above: 0, cover: 0 });
    p.reports(443, 369);
    assert.deepEqual(p.room(), { up: true, above: 369, cover: 0 });
    p.reports(416, 385);
    assert.deepEqual(p.room(), { up: true, above: 385, cover: 11 });
  });

  it('a zoomed picture is no keyboard, and neither is a phone on its side', () => {
    const p = phone();
    p.reports(252, 269, { scale: 3.2, width: 125 });
    assert.deepEqual(p.room(), { up: false, above: 0, cover: 0 });
    p.reports(402, 0, { width: 874 });
    assert.deepEqual(p.room(), { up: false, above: 0, cover: 0 });
  });
});

describe('a height iOS cannot mean', () => {
  it('is no keyboard: the page keeps its full height', () => {
    // Recorded: turned, left, opened again; then -62 on every page, for good.
    const p = phone();
    p.reports(402, 0, { width: 874 });
    p.window.innerWidth = 402;
    p.reports(812, 62);
    assert.equal(p.reports(-62, 0), '0px');
    assert.deepEqual(p.room(), { up: false, above: 0, cover: 0 });
    p.reports(0, 0);
    assert.equal(p.room().up, false);
  });

  it('while a keyboard on a small phone still counts', () => {
    const p = phone();
    p.window.screen.height = 568;
    p.window.document.documentElement.clientHeight = 548;
    p.reports(210, 338);
    assert.deepEqual(p.room(), { up: true, above: 338, cover: 0 });
  });
});

describe('the session page follows it', () => {
  it('a keyboard that grows: one move to what stays covered, and back at once', () => {
    const p = phone();
    p.reports(443, 369);
    // As recorded 2026-12-23, 16:23: 27 covered, then iOS moves the page and stops.
    p.reports(416, 369, { ms: 102 });
    p.reports(416, 373, { ms: 46 });
    p.reports(416, 377, { ms: 116 });
    p.reports(416, 384, { ms: 29 });
    assert.deepEqual(p.history, [], 'still moving');
    assert.equal(p.reports(416, 385), '11px');
    assert.equal(p.reports(443, 369, { ms: 0 }), '0px', 'nothing covered: without waiting');
    assert.deepEqual(p.history, ['11px', '0px']);
  });

  it('never moves while the keyboard opens', () => {
    // The first and the last reading are the phone's; it recorded none between
    // them, so the way from one to the other is filled in, frame by frame.
    const p = phone();
    for (let pan = 0; pan <= 369; pan += 9) p.reports(443, pan, { ms: 16 });
    p.reports(443, 369);
    assert.deepEqual(p.history, []);
  });

  it('nor when that stops for a moment before iOS has moved the page', () => {
    const p = phone();
    p.reports(443, 0, { ms: 600 });
    p.reports(443, 369);
    assert.deepEqual(p.history, []);
  });

  it('closing the keyboard before the wait is over leaves nothing behind', () => {
    const p = phone();
    p.reports(416, 385, { ms: 100 });
    p.reports(812, 0);
    assert.deepEqual(p.history, []);
  });

  it('stays out of browser tabs, and out of the way when switched off', () => {
    for (const how of [{ standalone: false }, { on: false }]) {
      const p = phone(how);
      p.reports(416, 385);
      assert.deepEqual(p.history, []);
      assert.deepEqual(p.listeners, {});
    }
  });
});

it('the front page fits itself with the same reading, loaded before it', () => {
  const app = read('static/app.js');
  const place = app.slice(app.indexOf('const place = () => {'), app.indexOf('const follow = () => {'));
  assert.match(place, /window\.KeyboardRoom\.read\(window\)/);
  assert.doesNotMatch(place, /screen\.height|clientHeight/);
  const base = read('templates/base.html');
  assert.ok(base.indexOf('js/lib/keyboard-room.js') < base.indexOf('src="/static/app.js'));
});
