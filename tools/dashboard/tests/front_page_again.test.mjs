// What the person does on the front page is sent until the server has it: with one number, in order, and given up in the end.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { make, number, hold } = createRequire(import.meta.url)('../plugins/summary/page/again.js');

const settle = async () => { for (let i = 0; i < 12; i++) await Promise.resolve(); };
/* a clock that only moves when told, and a server whose answers are given one by one */
function world(answers = [], says = {}) {
  let t = 1766500000000, timers = [];
  const calls = [];
  const w = {
    calls, open: [], reply: answers,
    again: null,
    async pass(ms) {
      const end = t + ms;
      for (;;) {
        await settle();
        const due = timers.filter(x => x.at <= end).sort((a, b) => a.at - b.at)[0];
        if (!due) break;
        timers = timers.filter(x => x !== due); t = Math.max(t, due.at); due.f();
      }
      t = end; await settle();
    },
  };
  w.again = make({
    now: () => t,
    later: (f, ms) => { const x = { at: t + ms, f }; timers.push(x); return () => { timers = timers.filter(y => y !== x); }; },
    fetch: (path, init) => { const body = JSON.parse(init.body), a = typeof w.reply === 'function' ? w.reply(path) : w.reply.length ? w.reply.shift() : 200; calls.push({ path, body, at: t });
      if (a === 'never') return new Promise((_y, no) => init.signal.addEventListener('abort', () => no(new Error('aborted'))));
      if (a === 'held') return new Promise(y => w.open.push(() => y({ ok: true, status: 200, json: async () => ({ of: body.n }) })));
      return a === 0 ? Promise.reject(new TypeError('Failed to fetch')) : Promise.resolve({ ok: a < 300, status: a, json: async () => ({ ...(a === 503 ? says : {}), of: body.n }) }); },
  });
  w.send = (what, key = what, keep = 3600e3, hinge = false) => { const r = { what }; w.again.send('/' + what, { what }, key, keep, hinge).then(d => { r.ok = d; }, e => { r.no = e.message; r.why = e.why; }); return r; };
  return w;
}

test('a number is valid for the server and never the same', () => {
  const l = Array.from({ length: 500 }, () => number(1766500000000));
  assert.equal(new Set(l).size, 500); l.forEach(n => assert.match(n, /^[A-Za-z0-9._-]{12,64}$/));
});

test('when all is well it is sent once, at once, with its number', async () => {
  const w = world(), r = w.send('message'); await settle();
  assert.equal(w.calls.length, 1); assert.equal(r.ok.of, w.calls[0].body.n); assert.equal(w.again.waiting(), 0);
});

for (const [why, first] of [['no connection', 0], ['a restart', 503], ['a gateway', 502], ['no reply', 'never']]) test(`after ${why} the same thing goes again, with the same number`, async () => {
  const w = world([first, first, 200]), r = w.send('message'); await w.pass(60e3);
  assert.equal(w.calls.length, 3); assert.equal(new Set(w.calls.map(c => c.body.n)).size, 1); assert.ok(r.ok);
});

test('a refusal is told at once and nothing is tried again', async () => {
  for (const status of [400, 403, 404, 409]) { const w = world([status]), r = w.send('answer'); await w.pass(60e3); assert.deepEqual([w.calls.length, r.no], [1, 'HTTP ' + status]); }
});

test('a server that fails at this one thing gets three tries, and does not hold up the rest', async () => {
  const w = world(p => p === '/answer' ? 500 : 200), bad = w.send('answer', 'a'), good = w.send('message', 'b'), after = w.send('revert', 'a'); await w.pass(10e3);
  assert.equal(bad.no, 'HTTP 500'); assert.ok(good.ok && after.ok); assert.equal(w.calls.filter(c => c.path === '/answer').length, 3);
});

for (const what of ['never', 408, 429]) test(`one thing the server does not answer (${what}) holds up its own card and nobody else`, async () => {
  const w = world(p => p === '/hang' ? what : 200), hang = w.send('hang', 'a'), behind = w.send('revert', 'a', 50e3); await w.pass(30e3);
  const at = w.calls[0].at, message = w.send('message', 'b'); await w.pass(70e3); const dismiss = w.send('dismiss', 'c', 50e3); await w.pass(50e3);
  const when = p => w.calls.filter(c => c.path === p).map(c => c.at - at);
  assert.ok(message.ok && when('/message')[0] <= 31e3, 'the other message: ' + when('/message')); assert.ok(dismiss.ok && when('/dismiss')[0] <= 101e3); assert.deepEqual([when('/message').length, when('/dismiss').length], [1, 1]);
  assert.equal(behind.no, 'late'); assert.equal(when('/revert').length, 0);
  await w.pass(3600e3); assert.equal(hang.no, 'late'); assert.ok(when('/hang').length < 260, 'it is not hammered: ' + when('/hang').length); assert.equal(w.again.waiting(), 0);
});

test('a server that was away and then swallows one thing still lets the others through', async () => {
  let away = true; const w = world(p => away ? 0 : p === '/hang' ? 'never' : 200), hang = w.send('hang', 'a'), other = w.send('message', 'b'); await w.pass(30e3); away = false; await w.pass(40e3);
  assert.ok(other.ok && !hang.ok);
});

test('what concerns one card goes in its order, also when all is well', async () => {
  const w = world(['held']), a = w.send('answer', 'card'), b = w.send('revert', 'card'), other = w.send('message', 'else'); await settle();
  assert.deepEqual(w.calls.map(c => c.path), ['/answer', '/message']); assert.ok(other.ok && !a.ok && !b.ok);
  w.open[0](); await settle();
  assert.deepEqual(w.calls.map(c => c.path), ['/answer', '/message', '/revert']); assert.ok(a.ok && b.ok);
});

test('away for a minute: only the oldest knocks, then all arrive once, in the order they were done', async () => {
  const w = world(Array(200).fill(0)), l = [w.send('message', 'm')]; await w.pass(3e3); l.push(w.send('answer', 'c')); await w.pass(3e3); l.push(w.send('dismiss', 'd', 3600e3)); await w.pass(60e3);
  const knocks = w.calls.length; assert.deepEqual([...new Set(w.calls.map(c => c.path))], ['/message']); assert.ok(knocks <= 12, 'a server that is away is not hammered: ' + knocks);
  w.reply.length = 0; await w.pass(16e3);
  assert.deepEqual(w.calls.slice(knocks).map(c => c.path), ['/message', '/answer', '/dismiss']); assert.ok(l.every(x => x.ok));
});

test('the connection is back: it goes at once, not after the pause', async () => {
  const w = world(Array(8).fill(0)), r = w.send('message'); await w.pass(40e3); const n = w.calls.length, at = w.calls[n - 1].at; w.reply.length = 0; await w.pass(1e3); assert.ok(!r.ok);
  w.again.now(); await settle(); assert.ok(r.ok); assert.equal(w.calls.length, n + 1); assert.ok(at < w.calls[n].at);
  w.again.now(); await settle(); assert.equal(w.calls.length, n + 1);
});

test('it is given up after its time, and what comes after it still goes', async () => {
  const w = world(Array(500).fill(0)), short = w.send('dismiss', 'd', 50e3), long = w.send('message', 'm'); await w.pass(90e3);
  assert.equal(short.no, 'late'); assert.ok(!long.ok && !long.no); w.reply.length = 0; await w.pass(16e3); assert.ok(long.ok); assert.equal(w.again.waiting(), 0);
});

test('one that waits behind another is given up in its own time, and never goes after that', async () => {
  const w = world(Array(500).fill(0)), m = w.send('message', 'm'), d = w.send('dismiss', 'd', 50e3); await w.pass(55e3);
  assert.equal(d.no, 'late'); const n = w.calls.length; w.reply.length = 0; await w.pass(30e3); assert.ok(m.ok); assert.ok(!w.calls.slice(n).some(c => c.path === '/dismiss'));
});

const HOUR = 3600e3, SOON = 50e3;
test('yes, taken back, no, and two minutes without a connection: all three arrive, in order', async () => {
  let away = true; const w = world(() => away ? 0 : 200), yes = w.send('yes', 'k', HOUR); await w.pass(5e3); const back = w.send('revert', 'k', SOON, true); await w.pass(3e3); const no = w.send('no', 'k', HOUR);
  await w.pass(112e3); assert.ok(!back.no, 'the taking back is still tried'); away = false; await w.pass(20e3);
  assert.deepEqual(w.calls.slice(-3).map(c => c.path), ['/yes', '/revert', '/no']); assert.ok(yes.ok && back.ok && no.ok);
});

test('the yes had arrived: the taking back lives as long as the no behind it', async () => {
  const w = world(() => 0), back = w.send('revert', 'k', SOON, true); await w.pass(30e3); const no = w.send('no', 'k', HOUR); await w.pass(600e3); assert.ok(!back.no && !no.no);
  await w.pass(HOUR); assert.equal(back.no, 'late'); assert.ok(no.no); assert.ok(!w.calls.some(c => c.path === '/no'), 'the no never went on its own');
});

test('a taking back with nothing that depends on it is given up in its own time', async () => {
  const w = world(() => 0), back = w.send('revert', 'k', SOON, true); await w.pass(49e3); assert.ok(!back.no); await w.pass(2e3); assert.equal(back.no, 'late'); assert.equal(w.again.waiting(), 0);
});

test('when the taking back is refused, what stands behind it does not go', async () => {
  const w = world(p => p === '/revert' ? 404 : 200), back = w.send('revert', 'k', SOON, true), no = w.send('no', 'k', HOUR), other = w.send('no', 'else', HOUR); await w.pass(1e3);
  assert.deepEqual([back.no, no.no], ['HTTP 404', 'behind']); assert.ok(other.ok); assert.equal(w.calls.filter(c => c.path === '/no').length, 1);
});

test('yes, taken back, dismissed: the dismissal is given up in its time and the taking back is not', async () => {
  let away = true; const w = world(() => away ? 0 : 200); w.send('yes', 'k', HOUR); const back = w.send('revert', 'k', SOON, true), gone = w.send('dismiss', 'k', SOON); await w.pass(60e3); assert.equal(gone.no, 'late'); assert.ok(!back.no);
  away = false; await w.pass(20e3); assert.deepEqual(w.calls.slice(-2).map(c => c.path), ['/yes', '/revert']); assert.ok(back.ok); assert.ok(!w.calls.some(c => c.path === '/dismiss'));
});

test('a late reply to a try that was given up changes nothing', async () => {
  const w = world(['held', 200]), r = w.send('message'); await w.pass(30e3); assert.ok(r.ok); const n = w.calls.length; w.open[0](); await w.pass(60e3); assert.equal(w.calls.length, n);
});

const state = (...asks) => ({ orgs: [{ id: 'o', topics: [{ id: 't', asks }] }] }), ids = s => s.orgs[0].topics.flatMap(t => t.asks).map(a => a.id + (a.answer ? '=' + a.answer.label : '')).join();
test('what is under way stays on its card, and only that', () => {
  const h = hold(), yes = { label: 'Yes' }; h.tap('q', yes, { id: 'q', ask: 'Old?' }, { id: 't' }, { id: 'o' });
  const s = state({ id: 'q', ask: 'New?' }, { id: 'r', answer: { label: 'No' } }); h.over(s, h.asking()); assert.equal(ids(s), 'q=Yes,r=No'); assert.equal(s.orgs[0].topics[0].asks[0].ask, 'New?'); assert.equal(s.orgs[0].topics[0].asks[0].answer, yes);
  h.tap('q', null); const back = state({ id: 'q', answer: { label: 'Yes' } }); h.over(back, h.asking()); assert.equal(ids(back), 'q', 'taken back');
  h.settle('q', null, false); const before = state({ id: 'q', answer: { label: 'Yes' } }); h.over(before, h.asking()); assert.equal(ids(before), 'q', 'one of two is still under way');
  const asked = h.asking(); h.settle('q', null, false); const old = state({ id: 'q', answer: { label: 'Yes' } }); h.over(old, asked); assert.equal(ids(old), 'q', 'asked for before it was settled');
  const now = state({ id: 'q', answer: { label: 'Maybe' } }); h.over(now, h.asking()); assert.equal(ids(now), 'q=Maybe'); assert.ok(!h.held());
});
test('a question that goes meanwhile stays until theirs is settled, and then it is said', () => {
  const h = hold(); h.tap('q', { label: 'Yes' }, { id: 'q' }, { id: 't' }, { id: 'o' });
  const s = state({ id: 'r' }); assert.deepEqual(h.over(s, 0), []); assert.deepEqual(h.over(s, 0), []); assert.equal(ids(s), 'r,q=Yes', 'once, also when the same state comes twice'); assert.deepEqual(h.gone('q'), { org: 'o', topic: 't' });
  const none = { orgs: [{ id: 'o', topics: [{ id: 'other', asks: [] }] }] }; h.over(none, 0); assert.equal(ids(none), 'q=Yes', 'also without its section');
  h.settle('q', { label: 'Yes' }, false); assert.deepEqual(h.over(state({ id: 'r' }), h.asking()).map(g => g.id + '=' + g.answer.label), ['q=Yes']); assert.deepEqual(h.over(state(), h.asking()), []);
});
test('given up or refused: the card is free at once', () => {
  const h = hold(); h.tap('q', { label: 'Yes' }, { id: 'q' }, { id: 't' }, { id: 'o' }); h.settle('q', null, true); assert.ok(!h.held('q')); const s = state({ id: 'q' }); h.over(s, 0); assert.equal(ids(s), 'q');
});
test('only the reply to the last thing they did may change the card', () => {
  const h = hold(), one = h.tap('q', null, { id: 'q' }, { id: 't' }, { id: 'o' }), two = h.tap('q', null); assert.ok(!h.last('q', one) && h.last('q', two)); h.settle('q', null, true); h.settle('q', null, true); assert.ok(h.last('q', one));
});

test('a server that says why it can\'t (a locked vault): held, the reason known, no order lost, and with the reason in the end', async () => {
  let locked = true; const w = world(() => locked ? 503 : 200, { status: 'locked' });
  const a = w.send('answer', 'a'), back = w.send('revert', 'a', 50e3, true), m = w.send('message', 'b'); await w.pass(10e3);
  assert.equal(w.again.why(), 'locked'); assert.ok(w.calls.some(c => c.path === '/message'), 'it holds up only its own card'); assert.ok(!w.calls.some(c => c.path === '/revert'));
  await w.pass(1800e3); assert.ok(w.calls.length < 260, 'not hammered: ' + w.calls.length); assert.ok(!a.no && !m.no);
  locked = false; await w.pass(16e3); assert.ok(a.ok && back.ok && m.ok); assert.equal(w.again.why(), ''); assert.equal(w.calls.filter(c => c.path === '/revert').length, 1);
  locked = true; const late = w.send('answer', 'c'); await w.pass(3601e3); assert.equal(late.no, 'late'); assert.equal(late.why, 'locked');
});

test('a server that is merely away has given no reason', async () => {
  const w = world(Array(500).fill(503)), d = w.send('dismiss', 'd', 50e3); await w.pass(20e3); assert.equal(w.again.why(), ''); await w.pass(40e3); assert.deepEqual([d.no, d.why], ['late', undefined]);
});

test('a reason that is over is not said any more', async () => {
  let r = 503; const w = world(() => r, { status: 'locked' }), m = w.send('message'); await w.pass(5e3); assert.equal(w.again.why(), 'locked'); r = 0; await w.pass(30e3); assert.equal(w.again.why(), ''); r = 200; await w.pass(20e3); assert.ok(m.ok);
});

test('the reason is that of the thing itself, or of what it waits behind; another one\'s is not', async () => {
  const w = world(p => p === '/locked' ? 503 : 'never', { status: 'locked' }), n = i => '1766500000000.' + i + '.abcdef', send = (p, key, i, hinge) => w.again.send('/' + p, { n: n(i) }, key, 3600e3, hinge).catch(() => {});
  send('locked', 'a', 1); send('revert', 'a', 2, true); send('slow', 'b', 3); await w.pass(8e3);
  assert.deepEqual([1, 2, 3, 9].map(i => w.again.why(n(i))), ['locked', 'locked', '', '']); assert.equal(w.again.why(), 'locked');
});
