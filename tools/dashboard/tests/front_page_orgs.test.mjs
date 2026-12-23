// Several organizations on the front page: what the server names alike is kept apart, and what goes out says whose it is.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { make } = createRequire(import.meta.url)('../plugins/summary/page/orgs.js');

const card = (id, more = {}) => ({ id, ask: 'Block it?', ...more });
const org = (id, topics, more = {}) => ({ id, name: id, updated_at: 'x', messages: [], topics, unattended: true, ...more });
const other = (...asks) => ({ id: 'other-work', label: 'Other work', now: '', asks }), desk = (...asks) => ({ id: 'p-desk', label: 'Desk', now: '', asks });
const state = (...orgs) => ({ version: 'x', orgs, selected: { org: orgs[0].id, topic: orgs[0].topics[0].id } });
const line = (id, trouble, now) => org(id, [{ id: 'quiet', label: 'All', title: now, now, asks: [] }], { trouble });
const ids = s => s.orgs.map(o => o.topics.map(t => [t.id, ...t.asks.map(a => a.id)]));

test('one organization: cards and sections keep their ids, so words begun on them stay; what goes out names it', () => {
  const g = make(), s = g.take(state(org('acorn', [desk(card('s@a:1'))])));
  assert.deepEqual(ids(s), [[['p-desk', 's@a:1']]]); assert.deepEqual(g.out({ ask: 's@a:1', option: 'y' }), { ask: 's@a:1', option: 'y', org: 'acorn' });
});

test('the same key in two organizations: two cards, and each answer goes to its own', () => {
  const g = make(), s = g.take(state(org('acorn', [desk(card('s@a:1')), other()]), org('birch', [desk(card('s@a:1'), card('s@a:2')), other()])));
  assert.equal(new Set(ids(s).flat(2)).size, ids(s).flat(2).length);
  for (const [i, name] of [[0, 'acorn'], [1, 'birch']]) {
    const [d, o] = s.orgs[i].topics, a = d.asks[0].id;
    assert.deepEqual(g.out({ ask: a, only: 'n' }), { ask: 's@a:1', only: 'n', org: name }); assert.equal(g.org(a), name);
    assert.deepEqual(g.out({ ask: 'status:' + o.id, at: 'x' }), { ask: 'status:other-work', at: 'x', org: name }); assert.deepEqual(g.out({ ask: 'asked:' + d.id }), { ask: 'asked:p-desk', org: name });
    assert.equal(g.out({ topic: d.id }).topic, 'p-desk');
  }
  assert.equal(s.orgs[1].topics[0].asks[1].id, 's@a:2');
});

test('what points at a card or a section still finds it', () => {
  const both = name => org(name, [desk(card('s@a:1')), { ...other(), progress: { items: [{ ask: 's@a:1' }] } }], { overview: { waiting: [{ ask: 's@a:1', topic: 'other-work' }] }, messages: [{ id: 'msg:' + name, place: { kind: 'card', ref: 's@a:1' } }, { id: 'msg:2' + name, place: { kind: 'section', ref: 'other-work' } }] });
  const g = make(), s = g.take({ ...state(both('acorn'), both('birch')), selected: { org: 'birch', topic: 'other-work' } }), o = s.orgs[1], a = o.topics[0].asks[0].id, t = o.topics[1].id;
  assert.deepEqual([o.overview.waiting[0].ask, o.overview.waiting[0].topic, o.messages[0].place.ref, o.messages[1].place.ref, o.topics[1].progress.items[0].ask, s.selected.topic], [a, t, a, t, a, t]);
  assert.deepEqual(g.out({ id: 'msg:birch' }), { id: 'msg:birch', org: 'birch' });
  assert.deepEqual(g.out({ text: 'Hi', ask: a, showing: { ask: a, revision: '2' } }), { text: 'Hi', ask: 's@a:1', org: 'birch', showing: { ask: 's@a:1', revision: '2' } });
});

test('a card that has left the page still goes to its organization; what nobody knows goes out as it is', () => {
  const g = make(); g.take(state(org('acorn', [desk(card('s@a:1'))]))); g.take(state(org('acorn', [desk()])));
  assert.equal(g.out({ ask: 's@a:1' }).org, 'acorn'); assert.deepEqual(g.out({ ask: 's@a:9' }), { ask: 's@a:9' }); assert.deepEqual(g.out({ ask: 's@a:1', org: 'birch' }).org, 'birch');
});

test('an organization that can\'t be read keeps what was last known, and says so; the others go on', () => {
  const g = make(), now = 'This organization can\'t be read right now.'; g.take(state(org('acorn', [desk(card('s@a:1'))]), org('birch', [desk(card('s@b:1'))])));
  for (let i = 0; i < 2; i++) { const s = g.take(state(line('acorn', 'unreadable', now), org('birch', [desk()])));
    assert.deepEqual([s.orgs[0].trouble, s.orgs[0].line, s.orgs[0].topics[0].asks.length], ['unreadable', now, 1]); assert.equal(s.orgs[1].line, undefined); assert.ok(s.orgs[0].topics.some(t => t.id === s.selected.topic)); }
  const back = g.take(state(org('acorn', [desk()]), org('birch', [desk()]))); assert.deepEqual([back.orgs[0].trouble, back.orgs[0].line, back.orgs[0].topics[0].asks.length], [undefined, undefined, 0]);
});

test('no list at all: every organization stays as it was; at a start without one there is only the line', () => {
  const none = () => state(line('', 'unreadable', 'It tries again by itself.')), fresh = make().take(none()); assert.deepEqual([fresh.orgs[0].id, fresh.orgs[0].line], ['', undefined]);
  const g = make(); g.take(state(org('acorn', [desk(card('s@a:1'))]), org('birch', [desk()])));
  for (let i = 0; i < 2; i++) { const s = g.take(none()); assert.deepEqual(s.orgs.map(o => [o.id, o.line]), [['acorn', 'It tries again by itself.'], ['birch', 'It tries again by itself.']]); }
});

test('one that isn\'t set up, or is not known here, is no memory of an earlier one', () => {
  const g = make(); g.take(state(org('acorn', [desk(card('s@a:1'))]))); const s = g.take(state(line('acorn', 'not known here', 'Not known.')));
  assert.deepEqual([s.orgs[0].line, s.orgs[0].topics[0].id], [undefined, 'quiet']);
});

const memory = (text = null) => ({ text, get() { return this.text; }, set(x) { this.text = x; } }), all = s => ids(s).flat(2);
test('an id never changes, whatever comes or goes elsewhere: words begun and a dictation hang on it', () => {
  const m = memory(), g = make(m), birch = () => org('birch', [desk(card('s@a:1')), other()]), acorn = () => org('acorn', [desk(card('s@a:1')), other()]);
  const alone = ids(g.take(state(birch())))[0]; assert.deepEqual(alone, [['p-desk', 's@a:1'], ['other-work']]);
  const s = g.take(state(acorn(), birch())); assert.deepEqual(ids(s)[1], alone); assert.equal(new Set(all(s)).size, all(s).length);        // the other one arrives, and comes first
  const its = ids(s)[0]; assert.deepEqual(ids(g.take(state(acorn())))[0], its); assert.deepEqual(ids(g.take(state(birch())))[0], alone);     // either of them goes
  assert.deepEqual(ids(g.take(state(birch(), acorn()))), [alone, its]);
  const later = make(memory(m.text)); assert.deepEqual(ids(later.take(state(acorn(), birch()))), [its, alone]);                                // the page is opened again
  assert.deepEqual([later.out({ ask: alone[0][1] }).org, later.out({ ask: its[0][1] }).org], ['birch', 'acorn']);
  const only = make(memory(m.text)); assert.deepEqual(ids(only.take(state(acorn())))[0], its);
});

test('closed, and the same name arrives meanwhile: the words are still with their own', () => {
  const m = memory(); make(m).take(state(org('birch', [desk(card('s@a:1'))]))); const s = make(memory(m.text)).take(state(org('acorn', [desk(card('s@a:1'))]), org('birch', [desk(card('s@a:1'))])));
  assert.deepEqual(ids(s)[1], [['p-desk', 's@a:1']]); assert.notEqual(ids(s)[0][0][1], 's@a:1');
});

test('the memory forgets what is long gone, stays small, and the page does without it', () => {
  let day = 20000; const m = memory(), g = make(m, () => day * 864e5); g.take(state(org('acorn', [desk(card('s@a:1'))]))); day += 61; g.take(state(org('acorn', [desk(card('s@a:2'))])));
  assert.deepEqual(Object.keys(JSON.parse(m.text)).sort(), ['as@a:2', 'tp-desk']);
  g.take(state(org('acorn', [desk(...Array.from({ length: 2500 }, (_x, i) => card('s@a:n' + i)))]))); assert.ok(Object.keys(JSON.parse(m.text)).length <= 2000);
  for (const broken of [memory('{no'), memory('null'), { get() { throw new Error('denied'); }, set() { throw new Error('denied'); } }, undefined]) assert.deepEqual(all(make(broken).take(state(org('acorn', [desk(card('s@a:1'))])))), ['p-desk', 's@a:1']);
});

test('two pages open at once: neither forgets what the other has seen first', () => {
  const m = memory(), one = make(m), two = make(m), acorn = (...c) => org('acorn', [desk(...c)]), birch = (...c) => org('birch', [desk(...c)]);
  one.take(state(birch(card('s@a:1')))); two.take(state(birch(card('s@a:1'))));
  one.take(state(birch(card('s@a:1'), card('s@a:2')))); two.take(state(birch(card('s@a:1'), card('s@a:3'))));
  for (const g of [one, two, make(m)]) { const s = g.take(state(acorn(card('s@a:2'), card('s@a:3')), birch(card('s@a:2'), card('s@a:3')))); assert.deepEqual(ids(s)[1], [['p-desk', 's@a:2', 's@a:3']]); assert.equal(new Set(all(s)).size, 6); }
});
