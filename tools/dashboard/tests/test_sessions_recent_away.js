/** Recent Sessions while the dashboard gives no answer: the list keeps loading
 * and is asked for again as long as the page is shown. An answer ends that. */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const { makeSessionsPage } = require('./sessions_page_harness');

const says = (status, body) => async () => ({ ok: status < 400, status, json: async () => {
  if (body instanceof Error) throw body;
  return body;
} });
const gone = async () => { throw new TypeError('Failed to fetch'); };
const ROWS = [{ id: 's1', tmux_session: 's1', session_type: 'container', project: 'desk', title: 'Oil the drills' }];

/** The page, opened while its request for the list gets *answer*. */
async function opened(answer) {
  const w = { answer, asked: 0, shown: true, timers: [] };
  const p = makeSessionsPage({
    CustomEvent: class { constructor(type, init) { this.type = type; this.detail = (init || {}).detail; } },
    fetch: (url) => {
      if (!url.startsWith('/api/dao/recent_sessions')) return Promise.reject(new TypeError('Failed to fetch'));
      w.asked += 1;
      return w.answer();
    },
    setTimeout: (f, ms) => w.timers.push({ f, ms }), clearTimeout: (n) => { if (n) w.timers[n - 1] = null; },
    setInterval: () => 0, clearInterval() {},
    console: { ...console, warn() {}, error() {} },
  });
  p.__document.querySelector = (q) => (w.shown && q.includes('recent-sessions-section') ? {} : null);
  Object.assign(p.__window, { ensureSessionMessages() {}, requestAnimationFrame: (f) => f() });
  p.__stores.sessions = {};
  p.$watch = () => {};
  p.$nextTick = (f) => f && f();
  w.settle = () => new Promise((done) => setTimeout(done, 5));
  w.again = async () => { const due = w.timers.filter((t) => t && t.ms === 3000); w.timers = []; due.forEach((t) => t.f()); await w.settle(); };
  p.init();
  await w.settle();
  return { p, w };
}

describe('recent sessions while the dashboard is away', () => {
  for (const [name, away] of [['no answer', gone], ['a proxy answering for it', says(503)],
    ['an answer that broke off', says(200, new TypeError('network error'))]]) {
    it(`${name}: it goes on loading, asks again, and fills itself`, async () => {
      const { p, w } = await opened(away);
      assert.deepEqual([w.asked, p.recentLoading, p.recentError], [1, true, '']);
      await w.again();
      assert.deepEqual([w.asked, p.recentLoading, p.recentError], [2, true, '']);
      w.answer = says(200, ROWS);
      await w.again();
      assert.deepEqual([w.asked, p.recentLoading, p.recentError], [3, false, '']);
      assert.equal(p.recent[0].label, 'Oil the drills');
      await w.again();
      assert.equal(w.asked, 3);
    });
  }

  it('an error it answers with is shown and not asked for again', async () => {
    for (const [answer, words] of [[says(500), 'history request failed (500)'],
      [says(200, new SyntaxError('Unexpected token <')), 'Could not load history']]) {
      const { p, w } = await opened(answer);
      assert.deepEqual([p.recentLoading, p.recentError], [false, words]);
      await w.again();
      assert.equal(w.asked, 1);
    }
  });

  it('nothing is asked once the page is left', async () => {
    const { w } = await opened(gone);
    w.shown = false;
    await w.again(); await w.again();
    assert.equal(w.asked, 1);
  });
});
