/**
 * The page height of the installed iPhone app, replayed from a real phone.
 *
 * Runs the script in base.html that sets --app-height, once with the flag
 * layout.css_app_height off (a stored measurement) and once with it on
 * (100dvh, nothing stored). The window sizes are those recorded on the
 * operator's iPhone; the one 874 is inferred from the height it left behind.
 *
 * Run: node --test tools/dashboard/tests/test_app_height.js
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const HTML = fs.readFileSync(path.join(REPO_ROOT, 'tools/dashboard/templates/base.html'), 'utf8');
const SWITCH = "{{ 'true' if css_app_height else 'false' }}";
const SCRIPT = HTML.slice(HTML.indexOf('// iOS standalone detection')).split('</script>')[0];

function phone({ flag, standalone = true, dvh = true, touch = 5 }) {
  const listeners = {};
  const css = {};
  const classes = new Set();
  const window = {
    navigator: { standalone, maxTouchPoints: touch }, innerWidth: 402, innerHeight: 812,
    addEventListener: (type, cb) => (listeners[type] ||= []).push(cb),
  };
  const CSS = { supports: (_property, value) => dvh && value === '100dvh' };
  window.CSS = CSS;
  const document = { documentElement: {
    classList: { add: (name) => classes.add(name) },
    style: { setProperty: (name, value) => { css[name] = value; } },
  } };
  assert.ok(SCRIPT.includes(SWITCH));
  vm.runInNewContext(SCRIPT.replace(SWITCH, String(flag)), { window, document, CSS });
  return {
    classes,
    reads(width, height, event = 'resize') {
      window.innerWidth = width;
      window.innerHeight = height;
      (listeners[event] || []).forEach((cb) => cb({}));
      return css['--app-height'];
    },
    get height() { return css['--app-height']; },
  };
}

describe('page height of the installed app', () => {
  it('flag off: today, one reading that is too tall stays', () => {
    const p = phone({ flag: false });
    assert.equal(p.height, '812px');
    p.reads(402, 874);
    assert.equal(p.reads(402, 812), '874px', 'the fault of 2026-12-23');
    assert.equal(p.reads(402, 443), '874px', 'the keyboard does not clear it');
    assert.equal(p.reads(402, 812, 'pageshow'), '874px');
  });

  it('flag off: today, a keyboard does not shrink the page', () => {
    const p = phone({ flag: false });
    assert.equal(p.reads(402, 443), '812px');
    assert.equal(p.reads(402, 812), '812px');
  });

  it('on a computer: a window that gets shorter takes the page along, with the flag off', () => {
    const mac = phone({ flag: false, touch: 0 });
    const seen = [[1440, 900], [1440, 780], [1440, 860]].map((reading) => mac.reads(...reading));
    assert.deepEqual([...new Set([mac.height, ...seen])], ['100dvh']);
  });

  it('flag on: nothing is stored, whatever the window says', () => {
    const p = phone({ flag: true });
    const seen = [[402, 874], [402, 812], [402, 443], [402, 427], [122, 245], [812, 402], [402, 812, 'pageshow']]
      .map((reading) => p.reads(...reading));
    assert.deepEqual([...new Set([p.height, ...seen])], ['100dvh']);
    assert.ok(p.classes.has('ios-standalone'));
  });

  it('flag on, but no dvh in this browser: today\'s way', () => {
    const p = phone({ flag: true, dvh: false });
    assert.equal(p.height, '812px');
    assert.equal(p.reads(402, 443), '812px');
  });

  it('a browser tab gets neither', () => {
    for (const flag of [false, true]) {
      const p = phone({ flag, standalone: false });
      assert.equal(p.height, undefined);
      assert.equal(p.classes.size, 0);
    }
  });
});
