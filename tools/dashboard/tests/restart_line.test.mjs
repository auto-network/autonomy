// "Restore services" restarts the serving connectors, one organization after
// another, and then arms them with the sign-on. A page on the public address
// comes through one of those connectors: it waits until the SERVER says the
// round is over for every organization, never for its own line alone.
import test from 'node:test';
import assert from 'node:assert/strict';
import { restoreAndWait, fetchWithin, restoreProblem, restoreLeftOut } from '../static/js/ceremony/signon-phases.js';
import { reasonWords } from '../static/js/ceremony/step-report.js';

const ok = (body) => ({ ok: true, json: async () => body });
const nap = async () => {};

function server(states) {
  const seen = [];
  const fetchImpl = async (url, opts = {}) => {
    if (opts.method === 'POST') { seen.push('POST'); throw new TypeError('Failed to fetch'); }   // the line is cut
    const next = states.shift();
    seen.push(next instanceof Error ? 'cut' : JSON.stringify(next));
    if (next instanceof Error) throw next;
    return ok(next);
  };
  return { fetchImpl, seen };
}

test('three organizations: the line comes back after the first, nothing is done before the third', async () => {
  const s = server([
    { running: false, generation: 4 },            // before the press
    new TypeError('Failed to fetch'),             // the page's own connector restarts
    { running: true, generation: 4 },             // back, but two more to go
    { running: true, generation: 4 },
    { running: false, generation: 5 },            // all three through
  ]);
  assert.equal((await restoreAndWait(s.fetchImpl, { sleep: nap })).outcome, 'done');
  assert.deepEqual(s.seen.slice(-1), ['{"running":false,"generation":5}']);
});

test('a restart the server never heard of says so', async () => {
  const s = server([{ running: false, generation: 4 }, { running: false, generation: 4 }]);
  assert.equal((await restoreAndWait(s.fetchImpl, { sleep: nap, lostAfterMs: 0 })).outcome, 'lost');
  assert.match(restoreProblem('lost'), /didn’t reach the dashboard/);
});

test('a dashboard that never answers again ends in time', async () => {
  const s = server([{ running: false, generation: 4 }, ...Array(5).fill(new TypeError('Failed to fetch'))]);
  assert.equal((await restoreAndWait(s.fetchImpl, { sleep: nap, timeoutMs: 0 })).outcome, 'timeout');
});

test('one of three that doesn\u2019t restart: the others are done, that one is named', async () => {
  const s = server([{ running: false, generation: 4 },
    { running: false, generation: 5, last: { ok: true, restarted: ['personal', 'b'], failed: [{ scope: 'a', error: 'owned-by-other-dashboard' }] } }]);
  const result = await restoreAndWait(s.fetchImpl, { sleep: nap });
  assert.equal(result.outcome, 'done');                          // the others get their keys
  const warn = console.warn; const logged = []; console.warn = (...a) => logged.push(a.join(' '));
  try {
    assert.equal(restoreLeftOut(result.failed, slug => slug === 'a' ? 'Harbor' : slug),
      'Harbor couldn’t be restarted.');                        // no internal code in the sentence
  } finally { console.warn = warn; }
  assert.deepEqual(logged, ['[restore] a owned-by-other-dashboard']);   // it goes to the log
});

test('none restarted, or the round broke: not done, and nothing is sent', async () => {
  const s = server([{ running: false, generation: 4 }, { running: false, generation: 5, last: { ok: false, restarted: [], failed: [{ scope: 'a', error: 'x' }] } }]);
  assert.equal((await restoreAndWait(s.fetchImpl, { sleep: nap })).outcome, 'failed');
  assert.match(restoreProblem('failed'), /didn’t work/);
});

test('a second press while a round runs waits for that round', async () => {
  const s = server([{ running: true, generation: 7 }, { running: false, generation: 8 }]);
  assert.equal((await restoreAndWait(s.fetchImpl, { sleep: nap })).outcome, 'done');
});

test('every request has an end of its own', async () => {
  const hangs = () => new Promise(() => {});
  await assert.rejects(fetchWithin(hangs, '/api/fleet/restore', {}, 20));
});

test('a reason that arrives as an object is put in words, never "[object Object]"', () => {
  assert.equal(reasonWords('anchor-race'), 'anchor-race');
  assert.equal(reasonWords({ error: 'serve-cert-missing' }), 'serve-cert-missing');
  assert.equal(reasonWords(new Error('connector-not-running')), 'connector-not-running');
  assert.equal(reasonWords({ ok: false }), 'unknown');
  assert.equal(reasonWords(undefined), 'unknown');
});
