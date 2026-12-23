/**
 * The layout recorder's judgement and what it sends.
 *
 * Geometry is an iPhone with a 402 x 874 screen and a 62-point status bar: the
 * page has 812 points. What iOS reports, and when, is only known from a real
 * phone; these tests cover what the recorder does with a given report.
 *
 * Run: node --test tools/dashboard/tests/test_layout_recorder.js
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const SOURCE = fs.readFileSync(
  path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/layout-recorder.js'), 'utf8');

function phone({ standalone = true, status = 200 } = {}) {
  const state = {
    ih: 812, vh: 812, vt: 0, sat: 0, composerBottom: 812, typing: false,
    visibility: 'visible', path: '/session/secret-project/secret-name', clock: 0,
  };
  const posts = [];
  const timers = [];
  const listeners = {};
  const listen = (scope) => (type, cb) => { (listeners[scope + type] ||= []).push(cb); };
  const rect = (top, bottom) => ({ top, bottom, height: bottom - top, width: 402 });
  const element = () => {
    const el = {
      style: {}, children: [], isConnected: false, setAttribute() {},
      appendChild(child) { child.isConnected = true; el.children.push(child); },
      getBoundingClientRect() {
        const css = el.style.cssText;
        if (css.includes('lvh')) return rect(0, 874);
        if (css.includes('inset-top')) return rect(0, state.sat);
        if (css.includes('inset-bottom')) return rect(0, 34);
        return rect(0, state.ih);
      },
    };
    return el;
  };
  // The front page's frame: 57 below the top, its reply bar on its bottom edge.
  const frame = {
    getBoundingClientRect: () => rect(57, state.composerBottom),
    contentDocument: {
      get activeElement() { return state.typing ? { isContentEditable: true, tagName: 'DIV' } : null; },
      querySelector: (selector) => (selector === '.say'
        ? { getBoundingClientRect: () => rect(state.composerBottom - 57 - 90, state.composerBottom - 57) } : null),
    },
  };
  const onFront = () => state.path === '/summary';
  const document = {
    querySelector: (selector) => (selector === '.sc-va-lightbox' && state.picture ? {} : null),
    getElementById: (id) => (id === 'summary-frame' && onFront() ? frame : null),
    addEventListener: listen('doc:'), createElement: element, body: element(),
    get visibilityState() { return state.visibility; },
    get activeElement() {
      if (onFront()) return frame;
      return state.typing ? { isContentEditable: true, tagName: 'DIV' } : null;
    },
    documentElement: {
      clientHeight: 812, scrollHeight: 812, style: { getPropertyValue: () => state.composerBottom + 'px' },
    },
    querySelectorAll(selector) {
      const at = selector === '.sv-input' ? rect(state.composerBottom - 77, state.composerBottom)
        : selector === '.sv-header' ? rect(0, 57) : null;
      return at ? [{ getBoundingClientRect: () => at }] : [];
    },
  };
  const window = {
    document, navigator: { standalone }, screen: { width: 402, height: 874 },
    performance: { now: () => state.clock },
    get location() { return { pathname: state.path }; },
    get innerHeight() { return state.ih; }, innerWidth: 402, outerHeight: 874, devicePixelRatio: 3,
    get scrollY() { return state.sy || 0; },
    addEventListener: listen('win:'),
    visualViewport: {
      addEventListener: listen('vv:'), get scale() { return state.scale || 1; },
      get height() { return state.vh; }, get offsetTop() { return state.vt; }, get pageTop() { return state.vt; },
    },
    setTimeout(cb, ms) { timers.push({ at: state.clock + ms, cb }); return timers.length; },
    setInterval(cb, ms) { timers.push({ at: state.clock + ms, cb, every: ms }); return timers.length; },
    fetch(url, options) {
      posts.push({ url, options, body: JSON.parse(options.body) });
      return Promise.resolve({ status });
    },
  };
  vm.runInNewContext(SOURCE, { window, JSON, Math, Array, Promise, parseFloat, isFinite });
  function pass(ms) {
    const end = state.clock + ms;
    for (;;) {
      const due = timers.filter((t) => t.at <= end).sort((a, b) => a.at - b.at)[0];
      if (!due) break;
      state.clock = due.at;
      if (due.every) due.at += due.every; else timers.splice(timers.indexOf(due), 1);
      due.cb();
    }
    state.clock = end;
  }
  const fire = (name) => (listeners[name] || []).forEach((cb) => cb({}));
  const faults = () => posts.filter((p) => p.body.reason !== 'baseline').map((p) => p.body.reason);
  return { state, posts, window, fire, pass, faults };
}

describe('layout recorder', () => {
  it('does nothing outside the Home Screen app', () => {
    const p = phone({ standalone: false });
    p.pass(60000);
    assert.equal(p.window.layoutRecorder, undefined);
    assert.equal(p.posts.length, 0);
  });

  it('sends one baseline and no fault while the page fits', () => {
    const p = phone();
    p.pass(10 * 60000);
    assert.deepEqual(p.posts.map((x) => x.body.reason), ['baseline']);
  });

  it('saves when the composer stays below the screen (page 874 tall in an 812 window)', () => {
    const p = phone();
    p.pass(10000);
    p.state.composerBottom = 874;
    p.fire('win:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), ['composer-low']);
    p.pass(5 * 60000);
    assert.deepEqual(p.faults(), ['composer-low'], 'one save per episode');
  });

  it('saves when the composer floats above the bottom (the opposite failure)', () => {
    const p = phone();
    p.pass(10000);
    p.state.composerBottom = 480;
    p.fire('win:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), ['composer-high']);
  });

  it('saves when iOS calls the window as tall as the screen, though everything agrees', () => {
    const p = phone();
    p.pass(10000);
    Object.assign(p.state, { ih: 874, vh: 874, composerBottom: 874 });
    p.fire('win:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), ['window-too-tall']);
  });

  it('saves when the resting height changes at one width', () => {
    const p = phone();
    p.pass(10000);
    Object.assign(p.state, { ih: 744, vh: 744, composerBottom: 744 });
    p.fire('win:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), ['height-moved']);
  });

  it('knows a keyboard opened inside a framed page (recorded in Design Studio)', () => {
    const p = phone();
    p.state.path = '/design/x';
    p.pass(10000);
    Object.assign(p.state, { ih: 443, vh: 443, vt: 369 });
    p.fire('vv:resize');
    p.pass(5000);
    Object.assign(p.state, { ih: 812, vh: 812, vt: 0 });
    p.fire('vv:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), []);
  });

  it('saves a window that stays short after the keyboard has closed', () => {
    for (const path of ['/session/p/s', '/summary']) {
      const p = phone();
      p.state.path = path;
      p.pass(10000);
      Object.assign(p.state, { typing: true, ih: 443, vh: 443, vt: 369, sy: 369, composerBottom: 443 });
      p.fire('vv:resize');
      p.pass(5000);
      assert.deepEqual(p.faults(), [], `${path}: keyboard open`);
      Object.assign(p.state, { typing: false, vt: 0, sy: 0 });
      p.fire('doc:focusout');
      p.pass(5000);
      assert.deepEqual(p.faults(), ['height-moved'], `${path}: closed, still 443`);
    }
  });

  it('ignores a wrong position that corrects itself, and a fitted keyboard', () => {
    const p = phone();
    p.pass(10000);
    p.state.composerBottom = 874;
    p.fire('win:resize');
    p.pass(500);
    p.state.composerBottom = 812;
    p.pass(5000);
    Object.assign(p.state, { typing: true, vh: 471, composerBottom: 471 });
    p.fire('vv:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), []);
  });

  it('tells a gap above the keyboard from a composer under it', () => {
    for (const [bottom, reason] of [[430, 'gap-above-keyboard'], [520, 'composer-under-keyboard']]) {
      const p = phone();
      p.pass(10000);
      Object.assign(p.state, { typing: true, vh: 471, composerBottom: bottom });
      p.fire('vv:resize');
      p.pass(5000);
      assert.deepEqual(p.faults(), [reason]);
    }
  });

  it('judges rows recorded on a real iPhone (Safari 27.2) correctly', () => {
    const { judge } = phone({ standalone: false }).window.LayoutRecorder;
    const rest = { vis: 1, kb: 0, iw: 402, ih: 812, vh: 812, vt: 0, vp: 0, sy: 0, sat: 0, ct: 734, cb: 812 };
    const keyboard = { ...rest, kb: 1, ih: 443, vh: 443, vt: 369, vp: 369, sy: 369, ct: 391, cb: 443 };
    assert.equal(judge(rest, 874), null);
    assert.equal(judge(keyboard, 874), null, 'the scroll is reported twice; the composer fits');
    // The keyboard grew by 27: innerHeight had not caught up, the bar had.
    const grown = { ...keyboard, ih: 432, vh: 416, vt: 380, vp: 380, sy: 380, ct: 348, cb: 416 };
    assert.equal(judge(grown, 874), null);
    assert.equal(judge({ ...grown, cb: 400 }, 874), 'gap-above-keyboard');
    assert.equal(judge({ ...keyboard, cb: 409 }, 874), 'gap-above-keyboard');
    assert.equal(judge({ ...rest, cb: 874 }, 874), 'composer-low');
    // A Safari-style keyboard: the window keeps its height and the offset is real.
    assert.equal(judge({ ...rest, kb: 1, vh: 443, vt: 200, vp: 200, cb: 643 }, 874), null);
  });

  it('calls a pinch zoom a zoom, not a composer fault (recorded on a real iPhone)', () => {
    const { judge } = phone({ standalone: false }).window.LayoutRecorder;
    const zoomed = { vis: 1, kb: 0, iw: 122, ih: 246, vh: 246, vt: 275, sy: 275, vs: 3.3, sat: 0, ct: 485, cb: 537 };
    assert.equal(judge(zoomed, 874), 'zoomed-in');
    assert.equal(judge({ ...zoomed, vs: 1, iw: 402, ih: 812, vh: 812, vt: 0, sy: 0, ct: 734, cb: 812 }, 874), null);
  });

  it('shows a zoom that outlives its picture when the app is left', () => {
    const p = phone();
    p.pass(10000);
    Object.assign(p.state, { picture: true, scale: 2.8, ih: 289, vh: 289, vt: 251 });
    p.fire('vv:resize');
    p.pass(5000);
    p.state.picture = false;
    p.pass(60000);
    p.state.visibility = 'hidden';
    p.fire('doc:visibilitychange');
    p.fire('win:pagehide');
    assert.deepEqual(p.faults(), ['zoomed-in', 'left-while-wrong']);
    const { columns, rows } = p.posts.at(-1).body;
    const at = (row, name) => row[columns.indexOf(name)];
    assert.ok(rows.some((row) => at(row, 'lb') === 1 && at(row, 'vs') === 2.8));
    assert.deepEqual([at(rows.at(-1), 'lb'), at(rows.at(-1), 'vs')], [0, 2.8]);
  });

  it('records how an episode ended', () => {
    const p = phone();
    p.pass(10000);
    p.state.composerBottom = 874;
    p.fire('win:resize');
    p.pass(5000);
    p.state.composerBottom = 812;
    p.fire('win:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), ['composer-low', 'back-to-normal']);
  });

  it('measures the front page reply bar inside its frame', () => {
    const p = phone();
    p.state.path = '/summary';
    p.pass(10000);
    const row = p.window.layoutRecorder.rows.at(-1);
    assert.deepEqual([row.pg, row.ct, row.cb, row.kb], ['summary', 722, 812, 0]);
    Object.assign(p.state, { typing: true, vh: 471, composerBottom: 471 });
    p.fire('vv:resize');
    p.pass(5000);
    assert.equal(p.window.layoutRecorder.rows.at(-1).kb, 1);
    assert.deepEqual(p.faults(), [], 'a fitted keyboard is not a fault');
    p.state.composerBottom = 430;
    p.fire('vv:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), ['gap-above-keyboard']);
  });

  it('saves on the way to a force quit without waiting to confirm', () => {
    const p = phone();
    p.pass(10000);
    p.state.composerBottom = 874;
    p.fire('win:resize');
    p.pass(200);
    p.state.visibility = 'hidden';
    p.fire('doc:visibilitychange');
    assert.deepEqual(p.faults(), ['composer-low']);
    assert.equal(p.posts.at(-1).options.keepalive, true);
  });

  it('keeps the first minute and the moment the stored height changed', () => {
    const p = phone();
    p.pass(30000);
    p.fire('win:pageshow');
    p.pass(1000);
    for (let i = 0; i < 100; i++) { p.fire('win:resize'); p.pass(100); }      // a busy first minute
    p.pass(120000);
    const changed = p.state.clock;
    Object.assign(p.state, { ih: 874, vh: 874, composerBottom: 874 });
    p.fire('win:resize');
    Object.assign(p.state, { ih: 812, vh: 812 });
    p.pass(20 * 60000);
    p.window.layoutRecorder.save('baseline');
    const { columns, rows } = p.posts.at(-1).body;
    const at = (row, name) => row[columns.indexOf(name)];
    assert.ok(rows.some((row) => at(row, 't') === 30000 && at(row, 'ev') === 'pageshow'));
    const moment = rows.find((row) => at(row, 'ah') === 874);
    assert.deepEqual([at(moment, 't'), at(moment, 'ev'), at(moment, 'ih')], [changed, 'resize', 874]);
    assert.ok(rows.length <= 240);
  });

  it('stays bounded, and sends no session name', () => {
    const p = phone();
    for (let i = 0; i < 1000; i++) { p.fire('win:resize'); p.pass(50); }
    assert.ok(p.window.layoutRecorder.rows.length <= 240);
    p.window.layoutRecorder.save('baseline');
    const sent = p.posts.at(-1).options.body;
    assert.ok(sent.length < 64 * 1024, `keepalive allows 64 KB, sent ${sent.length}`);
    assert.doesNotMatch(sent, /secret/);
  });

  it('stops sending once the server says the recorder is off', async () => {
    const p = phone({ status: 403 });
    p.pass(10000);
    await new Promise(setImmediate);
    p.state.composerBottom = 874;
    p.fire('win:resize');
    p.pass(5000);
    assert.deepEqual(p.faults(), []);
  });
});
