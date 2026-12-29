// auto-yp8ne: Organization settings → Network, from the design da8ea4ad
// without paying. What the relay answers is shown as it is, a day before the
// counting began isn't "nothing", and no answer is never a zero.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const NETWORK = readFileSync(new URL('../static/js/org-network.js', import.meta.url), 'utf8');
const BARS = readFileSync(new URL('../static/js/lib/day-bars.js', import.meta.url), 'utf8');
const at = text => Date.parse(text + 'T00:00:00Z') / 1000;
const usage = extra => ({ today: at('2027-01-04'), counted_since: at('2026-12-26'), granted: false,
  rate_bytes: 8 * 1048576, days: [
    { day: at('2026-12-30'), page: 9e9, link: 9e9, machine: 9e9 },
    { day: at('2027-01-02'), page: 1e9, link: 2.5e9, machine: 40e9 },
    { day: at('2027-01-04'), page: 0, link: 0, machine: 3e6 }], ...extra });

async function open(t, ...answers) {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const { window } = dom, asked = [];
  let screen;
  window.AutonomyOrgSettings = { register: definition => { screen = definition; } };
  window.fetch = async url => {
    asked.push(url);
    const answer = answers.length > 1 ? answers.shift() : answers[0];
    return { ok: answer !== null, json: async () => answer };
  };
  window.eval(BARS);
  window.eval(NETWORK);
  const root = await screen.render('garden & co');
  return { root, asked, window, text: () => root.textContent };
}
const ok = u => ({ state: 'ok', relay: 'relay.garden.example', usage: u });

test('this month by day, without the month before, and its kinds', async t => {
  const { root, asked, text, window } = await open(t, ok(usage()));
  assert.deepEqual(asked, ['/api/orgs/garden%20%26%20co/network-usage?days=31']);
  assert.match(text(), /relay\.garden\.example.*Connected.*Standard.*Up to 8 MB\/s.*Free.*Used this month/);
  assert.equal(root.querySelector('[data-testid=net-total]').textContent, '44 GB');
  const bars = [...root.querySelectorAll('.net-bar')];
  assert.deepEqual(bars.map(b => b.getAttribute('aria-label')),
    ['Jan 1, 0 MB', 'Jan 2, 44 GB', 'Jan 3, 0 MB', 'Jan 4, 3 MB']);
  assert.equal(bars[1].firstChild.style.height, '100%');
  assert.deepEqual([...root.querySelectorAll('.net-kv')].map(r => [...r.children].map(c => c.textContent)),
    [['Sync and sessions', '40 GB'], ['Shared links', '2.5 GB'], ['Pages and dashboards from outside', '1 GB']]);
  bars[1].dispatchEvent(new window.Event('focus'));
  assert.equal(root.querySelector('[aria-live]').textContent, 'Jan 2, 44 GB');
  assert.doesNotMatch(text(), /\$|capacity|per TB/);
});

test('a month in which the counting began says since when', async t => {
  const { root, text } = await open(t, ok(usage({ today: at('2026-12-31') })));
  assert.match(text(), /Used since Dec 26/);
  assert.equal(root.querySelectorAll('.net-bar').length, 6);
});

test('one day alone is a total without a chart', async t => {
  const { root, text } = await open(t, ok(usage({ today: at('2026-12-26'),
    days: [{ day: at('2026-12-26'), page: 0, link: 0, machine: 5e9 }] })));
  assert.match(text(), /Used since Dec 26.*5 GB.*Sync and sessions/);
  assert.equal(root.querySelectorAll('.net-bar').length, 0);
});

test('nothing sent yet is a zero, and a grant is its own speed', async t => {
  const { root, text } = await open(t, ok(usage({ days: [], granted: true, rate_bytes: 64 * 1048576 })));
  assert.equal(root.querySelector('[data-testid=net-total]').textContent, '0 MB');
  assert.match(text(), /Premium.*Up to 64 MB\/s/);
  assert.doesNotMatch(text(), /Free|NaN/);
});

for (const [state, says] of [['unknown', /Usage not reported/], ['unreachable', /Network not responding/], ['refused', /unavailable on this computer/],
  ['unsigned', /Usage unavailable. Sign in again/]]) {
  test(`a relay that gives no numbers is named and never a zero: ${state}`, async t => {
    const { root, text } = await open(t, { state, relay: 'relay.garden.example', usage: null });
    assert.match(text(), /relay\.garden\.example/);
    assert.match(text(), says);
    assert.doesNotMatch(text(), /0 MB|Connected/);
    assert.equal(root.querySelector('button') === null, state === 'unknown');
  });
}

test('trying again shows the numbers', async t => {
  const { root, text } = await open(t, { state: 'unreachable', relay: 'r.example', usage: null }, ok(usage()));
  root.querySelector('button').click();
  await new Promise(done => setTimeout(done, 5));
  assert.match(text(), /Connected.*44 GB/);
});

test('an organization on no network says so', async t => {
  const { text } = await open(t, { state: 'none', relay: null, usage: null });
  assert.equal(text(), "This organization isn't on a network.");
});

test('a dashboard that refuses is an error, not an empty screen', async t => {
  await assert.rejects(open(t, null), /couldn't be read/);
});
