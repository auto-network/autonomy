// Several organizations on the front page: what the server names alike is kept apart, and what goes out says whose it is.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { make, move } = createRequire(import.meta.url)('../plugins/summary/page/orgs.js');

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

test('words begun under "Other work" before are still there', () => {
  const g = make(), s = g.take(state(org('acorn', [desk(), other()]), org('birch', [desk(), other()])));
  const d = { 't:birch/other-work': 'one', 's:status:other-work': 'two', 'sent 12.1 t:acorn/other-work': 'three', 'q:s@a:1': 'four' }; move(d, s); move(d, s);
  assert.deepEqual(d, { 't:birch/other-work~birch': 'one', 's:status:other-work~acorn': 'two', 'sent 12.1 t:acorn/other-work~acorn': 'three', 'q:s@a:1': 'four' });
});
