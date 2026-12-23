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
  const frames = [];
  const vv = {
    height: 812, offsetTop: 0, scale: 1,
    addEventListener: (type, cb) => (listeners[type] ||= []).push(cb),
  };
  const window = {
    visualViewport: vv, innerWidth: 402, screen: { width: 402, height: 874 }, __followKeyboard: on,
    requestAnimationFrame: (cb) => frames.push(cb),
    document: { documentElement: {
      clientHeight: 812, classList: { contains: (name) => standalone && name === 'ios-standalone' },
      style: { setProperty: (name, value) => { css[name] = value; } },
    } },
  };
  vm.runInNewContext(SOURCE, { window, Math });
  return {
    window, listeners, frames,
    room: () => ({ ...window.KeyboardRoom.read(window) }),
    /** iOS reports; the page fits itself in the next frame. */
    reports(height, offsetTop, more = {}) {
      Object.assign(vv, { height, offsetTop, scale: 1 }, more.scale ? { scale: more.scale } : {});
      if (more.width) window.innerWidth = more.width;
      (listeners.resize || []).forEach((cb) => cb({}));
      (listeners.scroll || []).forEach((cb) => cb({}));
      assert.ok(frames.length <= 1, 'one fit for each frame');
      frames.splice(0).forEach((cb) => cb());
      return css['--keyboard-cover'];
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

describe('the session page follows it', () => {
  it('through the recorded keyboard: open, grown, shrunk, closed', () => {
    const p = phone();
    const seen = [[443, 369], [416, 369], [416, 373], [416, 385], [443, 369], [812, 0]].map((r) => p.reports(...r));
    assert.deepEqual(seen, ['0px', '27px', '23px', '11px', '0px', '0px']);
  });

  it('is not thrown by the moment in which the keyboard opens', () => {
    const p = phone();
    assert.equal(p.reports(443, 0), '0px', 'reported before iOS has moved the page');
    assert.equal(p.reports(443, 369), '0px');
  });

  it('stays out of browser tabs, and out of the way when switched off', () => {
    for (const how of [{ standalone: false }, { on: false }]) {
      const p = phone(how);
      assert.equal(p.reports(416, 385), undefined);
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
