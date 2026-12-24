/** "Send to a session": every way it can fail is said in the window, and the next tap goes out. */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SRC = fs.readFileSync(path.join(__dirname, '../static/js/components/agent-actions.js'), 'utf8');

function open(answer) {
  const sent = [];
  const fetch = async (url, o) => {
    if (url !== '/api/agent-actions/dispatch') return { ok: true, json: async () => [] };
    sent.push(JSON.parse(o.body).target_session_name);
    return answer();
  };
  const window = { addEventListener() {}, location: { pathname: '/' } };
  vm.runInNewContext(SRC, { window, fetch, console, setTimeout, clearTimeout, document: { addEventListener() {}, getElementById() { return null; }, querySelector() { return null; } } });
  const c = window.agentActionsComponent();
  c.asset = { id: 'n1', type: 'note' };
  c.modalOpen = true;
  return { c, sent };
}
const status = (n) => async () => ({ ok: n === 200, status: n, json: async () => ({}) });

describe('send to a session', () => {
  for (const [how, answer, said] of [
    ['without a connection', async () => { throw new TypeError('Failed to fetch'); }, 'No answer. It may not have arrived.'],
    ['refused', status(500), 'Send failed (500)'],
    ['to a session that ended', status(404), 'session ended'],
  ]) {
    it(`${how}: says so, stays open and sends again on the next tap`, async () => {
      let now = answer;
      const { c, sent } = open(() => now());
      await c.sendToSession({ session_id: 's1' });
      assert.equal(c.lastError, said);
      assert.equal(c.modalOpen, true);
      now = status(200);
      await c.sendToSession({ session_id: 's1' });
      assert.deepEqual(sent, ['s1', 's1']);
      assert.equal(c.modalOpen, false);
      assert.equal(c.lastError, '');
    });
  }
  it('a key held down sends once', async () => {
    const { c, sent } = open(status(200));
    await Promise.all([c.sendToSession({ session_id: 's1' }), c.sendToSession({ session_id: 's1' })]);
    assert.deepEqual(sent, ['s1']);
  });
});
