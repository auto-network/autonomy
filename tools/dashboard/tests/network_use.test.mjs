// The page Network use: whether anybody uses it comes first and in words; what
// isn't known is said and never shown as zero.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const read = path => readFileSync(new URL(path, import.meta.url), 'utf8');
const BARS = read('../static/js/lib/day-bars.js'), PAGE = read('../plugins/network_use/page.js');
const at = text => Date.parse(text + 'T00:00:00Z') / 1000;
const day = (text, people, fresh) => ({ day: at(text), people, new: fresh, orgs: 1, joined: fresh, links: 2, pages: 3,
  bytes: 1.5e9, turned_away: 0 });
const use = extra => ({ today: at('2027-01-03'), counted_since: at('2027-01-01'), people_today: 12, orgs_today: 7,
  new_today: 5, new_since: at('2027-01-01'), new_since_then: 27, connected_now: 8, new_week: 27,
  new_week_before: null, turned_away_week: 0, room: { disk_pct: 40, mailbox_pct: 10 },
  days: [day('2027-01-01', 4, 4), day('2027-01-02', 0, 0), day('2027-01-03', 12, 5)], ...extra });
const parts = silent => ['The website', 'The registry', 'The relay'].map(name => ({ name, answers: name !== silent }));
const certificates = extra => ({ limit: 50, used: 19, free: 31, complete: true, waiting_at_most: 3, ...extra });

async function open(t, answer) {
  const dom = new JSDOM('<header></header><main></main>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const { window } = dom, root = window.document.querySelector('main');
  window.fetch = async () => ({ ok: answer !== null, status: 500, json: async () => answer });
  window.eval(BARS);
  window.eval(PAGE);
  const page = window.networkUsePage();
  page.$refs = { body: root };
  await page.init();
  return { root, window, text: root.textContent, lines: [...root.children].map(n => n.textContent) };
}

test('whether anybody uses it comes first, then that it works', async t => {
  const { lines } = await open(t, { state: 'ok', use: use(), parts: parts(), certificates: certificates() });
  assert.deepEqual(lines.slice(0, 6), [
    '12 people used the network today, 5 of them new.',
    '27 joined since Jan 1. 8 connected in this hour.',
    '27 joined in the last seven days.',
    'Organizations connected today: 7.',
    'Not counted: people who chose “This computer only”, people who only joined somebody’s organization, and us.',
    'The network is up.']);
});

test('one, nobody, and a thousand', async t => {
  const say = async extra => (await open(t, { state: 'ok', use: use(extra), parts: parts(), certificates: null })).lines;
  assert.equal((await say({ people_today: 1, new_today: 0 }))[0], '1 person used the network today.');
  assert.equal((await say({ people_today: 1, new_today: 1 }))[0], '1 person used the network today, for the first time.');
  assert.equal((await say({ people_today: 0, new_today: 0 }))[0], 'Nobody has used the network today yet.');
  const many = await say({ people_today: 1204, new_today: 1000, new_week_before: 40, connected_now: null });
  assert.equal(many[0], '1,204 people used the network today, 1,000 of them new.');
  assert.equal(many[1], '27 joined since Jan 1.');
  assert.equal(many[2], '27 joined in the last seven days, 40 in the seven before.');
});

test('a day is read by touch, in two shades with a key', async t => {
  const { root, window } = await open(t, { state: 'ok', use: use(), parts: parts(), certificates: null });
  const bars = [...root.querySelectorAll('.net-bar')];
  assert.deepEqual(bars.map(b => b.getAttribute('aria-label')),
    ['Jan 1: 4 people, 4 of them new', 'Jan 2: 0 people', 'Jan 3: 12 people, 5 of them new']);
  const heights = [...bars[2].children].map(i => [i.className, Math.round(parseFloat(i.style.height))]);
  assert.deepEqual(heights, [['second', 42], ['', 58]]);
  const said = () => root.querySelector('[data-testid=nu-day]').textContent;
  assert.equal(said(), 'Jan 3: 12 people, 5 of them new');         // today, before anything is touched
  bars[0].dispatchEvent(new window.Event('click'));
  assert.equal(said(), 'Jan 1: 4 people, 4 of them new');
  assert.match(root.textContent, /Were here before.*New that day/);
});

test('without an answer there is no number and no zero, but what answers is said', async t => {
  for (const state of ['older', 'signed_out', 'not_operator', 'refused', 'unreachable']) {
    const { text, root } = await open(t, { state, use: null, parts: parts('The relay'), certificates: certificates({ waiting_at_most: null }) });
    assert.match(text, /^No numbers just now/);
    assert.match(text, /Links and dashboards can't be reached from outside right now\./);
    assert.doesNotMatch(text, /The network is up|used the network|Waiting|Turned away/);
    assert.equal(root.querySelector('.net-bars'), null);
  }
  assert.match((await open(t, null)).text, /couldn't be read/);
});

test('room for new people, and the disk only when it fills up', async t => {
  const rows = async (c, extra) => [...(await open(t, { state: 'ok', use: use(extra), parts: parts(), certificates: c }))
    .root.querySelectorAll('.net-kv')].map(r => [...r.children].map(x => x.textContent));
  const calm = await rows(certificates({ waiting_at_most: 0 }));
  assert.deepEqual(calm.slice(0, 3), [['Certificates free this week', '31 of 50'],
    ['Waiting for a certificate', 'Nobody'], ['Turned away because it was full, this week', 'Nobody']]);
  assert.ok(!calm.some(r => /full$/.test(r[1])));
  const full = await rows(certificates({ free: 0 }), { turned_away_week: 9, room: { disk_pct: 88, mailbox_pct: 70 } });
  assert.deepEqual(full.slice(0, 5).map(r => r[1]), ['0 of 50', 'At most 3', '9 times', '88% full', '70% full']);
  assert.equal((await rows(null))[0][1], 'Not known just now');
  assert.equal((await rows(certificates({ complete: false })))[0][1], 'Not known just now');
});

test('the first day, and days without anybody, are words and no empty chart', async t => {
  const none = { people_today: 0, new_today: 0, orgs_today: 0, new_since_then: 0, connected_now: 0, new_week: 0 };
  for (const days of [[day('2027-01-01', 0, 0)], [day('2027-01-01', 0, 0), day('2027-01-02', 0, 0)], [day('2027-01-01', 3, 3)]]) {
    const { root, lines } = await open(t, { state: 'ok', use: use({ ...none, days }), parts: parts(), certificates: null });
    assert.equal(root.querySelector('.net-bars'), null);
    assert.deepEqual(lines.slice(1, 3), ['Not counted: people who chose “This computer only”, people who only joined somebody’s organization, and us.',
      'The network is up.']);
  }
});

test('no day counted yet shows no empty chart', async t => {
  const { root, lines } = await open(t, { state: 'ok', parts: parts(), certificates: certificates(),
    use: use({ days: [], people_today: 0, new_today: 0, new_since_then: 0, connected_now: null, new_week: 0 }) });
  assert.equal(lines[0], 'Nobody has used the network today yet.');
  assert.equal(root.querySelector('.net-bars'), null);
});

test('a silent part is said as what it means, and a dead line of our own is not blamed on the network', async t => {
  const all = ['The website', 'The registry', 'The relay', 'A name server', 'A name server'];
  const said = async (...silent) => [...(await open(t, { state: 'ok', use: use(), certificates: null,
    parts: all.map((name, i) => ({ name, answers: !silent.includes(i) })) })).root.querySelectorAll('.nu-bad')].map(n => n.textContent);
  assert.deepEqual(await said(), []);
  assert.deepEqual(await said(0), ["The website doesn't open right now."]);
  assert.deepEqual(await said(1, 2), ["New people can't register right now.",
    "Links and dashboards can't be reached from outside right now."]);
  assert.deepEqual(await said(4), ["One of the servers that look up addresses doesn't answer. The other one still does."]);
  assert.deepEqual(await said(3, 4), ["People's addresses can't be looked up right now."]);
  assert.match((await said(0, 1, 2, 3, 4)).join(), /^Nothing answers this computer\. Either/);
});

test('a part that could not be asked is neither up nor down', async t => {
  const all = ['The website', 'The registry', 'The relay', 'A name server', 'A name server'];
  const said = async (...answers) => { const { lines } = await open(t, { state: 'ok', use: use(), certificates: null,
    parts: all.map((name, i) => ({ name, answers: answers[i] })) }); return lines.slice(5, lines.indexOf('Day by day')); };
  const unsure = 'Not everything could be checked from this computer.';
  assert.deepEqual(await said(true, true, true, true, true), ['The network is up.']);
  assert.deepEqual(await said(true, true, true, null, null), [unsure]);
  assert.deepEqual(await said(null, null, null, null, null), [unsure]);
  assert.deepEqual(await said(true, false, true, true, null), ["New people can't register right now.", unsure]);
  assert.deepEqual(await said(true, true, true, false, null),
    ["One of the servers that look up addresses doesn't answer.", unsure]);
});
