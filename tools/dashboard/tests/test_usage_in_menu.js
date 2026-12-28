/**
 * What is used of each plan, at the foot of the menu (js/usage-in-menu.js).
 * Run: node --test tools/dashboard/tests/test_usage_in_menu.js
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs'), path = require('path'), vm = require('vm');
const ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const read = (p) => fs.readFileSync(path.join(ROOT, 'tools/dashboard', p), 'utf8');
const box = { window: {} };
vm.runInNewContext(read('static/js/usage-in-menu.js'), box);
const { shown, html } = box.window.UsageInMenu;
const NOW = 1798056000, H = 3600, D = 86400;
const week = (used, resets = NOW + 4 * D) => ({ used_percent: used, resets_at: resets, window_minutes: 10080 });
const five = (used, resets = NOW + 2 * H) => ({ used_percent: used, resets_at: resets, window_minutes: 300 });
const plan = (name, windows, harness = 'claude') => ({ payload: { harness, identity_label: 'org 0000', alias: name, windows } });
const router = (left, balance = 50, of = 10) => ({ payload: { harness: 'openrouter', spend: { limit: of, limit_remaining: left, balance } } });
const rows = (...m) => JSON.parse(JSON.stringify(shown(m, NOW).rows)).map((r) => [r.name, r.left]);

describe('what a plan is called', () => {
  const w = { long: week(33) };
  it('the name its owner gave, else the provider’s; never the internal one', () => {
    const given = { payload: { harness: 'claude', identity_label: 'org 1a2b3c4d', alias: 'Work', windows: w } };
    const none = { payload: { harness: 'codex', identity_label: 'org 9f8e7d6c', windows: w } };
    assert.deepEqual(rows(given, none), [['Work', 67], ['Codex', 67]]);
    assert.ok(!/org [0-9a-f]{8}/.test(html([given, none], NOW, '/tokens')));
  });
});

describe('what shows', () => {
  it('a plan with only a weekly limit is no fault', () => {
    assert.deepEqual(rows(plan('Work', { long: week(33) })), [['Work', 67]]);
    const out = html([plan('Work', { long: week(33) })], NOW, '/tokens');
    assert.ok(!/No reading|5h|--/.test(out)); assert.match(out, /33%<span> used<\/span>.*width:33%/);
  });
  it('the limit that runs out first counts, and only a short one says when', () => {
    const s = shown([plan('Work', { short: five(88), long: week(33) }), plan('Personal', { short: five(10), long: week(25) })], NOW).rows;
    assert.deepEqual([s[0].left, s[0].soon, s[1].left, s[1].soon], [12, NOW + 2 * H, 75, null]);
  });
  it('what is low stands first, the others keep their places', () => {
    assert.deepEqual(rows(plan('B', { long: week(10) }), plan('A', { long: week(20) }), plan('C', { long: week(80) })), [['C', 20], ['A', 80], ['B', 90]]);
    assert.deepEqual(rows(plan('B', { long: week(10) }), plan('X', { long: week(5) }, 'codex'), plan('A', { long: week(20) })), [['A', 80], ['B', 90], ['X', 95]]);
  });
  it('OpenRouter only when it is low, in dollars, by what ends first', () => {
    const work = plan('Work', { long: week(33) });
    assert.deepEqual(rows(work, router(8.4)), [['Work', 67]]);
    assert.deepEqual(rows(work, router(2.79)), [['OpenRouter', 28], ['Work', 67]]);
    assert.match(html([work, router(2.79)], NOW, '/tokens'), /<b>\$7\.21<span> used<\/span><\/b><span class="ug-rail"><i style="width:72%">/);
    const low = html([router(9, 0.4)], NOW, '/tokens');      // the balance ends first: of that nobody can say how much it was
    assert.match(low, /<b>\$0\.40<span> left/); assert.ok(!low.includes('ug-rail'));
    assert.deepEqual(rows(work, { payload: { harness: 'openrouter' } }), [['Work', 67]]);
  });
  it('no plan is kept back without a word: a fourth is counted', () => {
    const four = ['A', 'B', 'C', 'D'].map((n) => plan(n, { long: week(10) }));
    assert.equal(shown(four, NOW).more, 1);
    const out = html(four, NOW, '/tokens');
    assert.match(out, /ug-wide" aria-hidden="true">1 more/); assert.match(out, /ug-narrow" aria-hidden="true">2 more/); assert.match(out, /aria-label="[^"]*, 1 more"/);
  });
  it('a reading about a week that is over is no reading, and none is not zero', () => {
    const old = plan('Work', { long: week(95, NOW - 60) }), none = plan('Personal', {}), good = plan('Third', { long: week(40) });
    assert.deepEqual(rows(old, none, good), [['Third', 60], ['Personal', null], ['Work', null]]);
    assert.match(html([old, good], NOW, '/tokens'), /is-none"><b>No reading<\/b>/);
    assert.deepEqual(rows(plan('Work', { long: week(null) })), []);
  });
});

describe('the way to Tokens', () => {
  it('all of it is one link, and says what it shows', () => {
    const out = html([plan('Work', { long: week(33) })], NOW, '/tokens');
    assert.match(out, /^<div class="ug"><a class="ug-all" href="\/tokens" onclick="closeSidebar\(\)" aria-label="Open Tokens\. Work 33% used">/);
    assert.equal(out.match(/<a /g).length, 1);
    assert.ok(html(['A', 'B', 'C', 'D'].map((n) => plan(n, { long: week(10) })), NOW, '/tokens').endsWith('more</small></a></div>'));
  });
  it('without a reading its name is still the way there', () => assert.match(html([], NOW, '/tokens'), /<b class="ug-name">Tokens<\/b><\/span><\/a>/));
  it('while Tokens is switched off it is no link, and with nothing to say nothing', () => {
    assert.ok(!html([plan('Work', { long: week(33) })], NOW, '').includes('<a '));
    assert.equal(html([], NOW, ''), '');
  });
  it('a name is text, never markup', () => assert.ok(!html([plan('<img src=x>', { long: week(1) })], NOW, '/tokens').includes('<img')));
});

describe('in the app', () => {
  it('fills the place the menu keeps, and nothing of the old gauges is left', () => {
    const app = read('static/app.js'), base = read('templates/base.html');
    assert.match(app, /harnessUsage\.innerHTML = window\.UsageInMenu\.html\(/);
    assert.match(base, /<div id="harness-usage"><\/div>/); assert.match(base, /js\/usage-in-menu\.js/);
    for (const text of [app, base]) assert.ok(!text.includes('harness-strip'));
  });
});
