// The changed-code indicator on cards for sessions on other machines: each
// machine's worktree rows arrive on `session:remote-worktrees`, named
// name@machine, and replace only that machine's rows -- a local push never
// erases a remote card's indicator, or the reverse (operator, 2026-10-08).
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const { makeSessionsPage } = require('./sessions_page_harness');

const SJC = 'b1'.repeat(32);
const OTHER = 'c1'.repeat(32);

describe('card worktree indicators across machines', () => {
  it('lights and clears a remote card live, without a page reload', () => {
    const p = makeSessionsPage();
    p._applyWorkspaceRows([{ session_name: 'auto-local', is_dirty: true, dirty_count: 1 }]);
    p._applyRemoteWorktrees({ machines: { [SJC]: [
      { session_name: 'auto-9@' + SJC, commits_ahead: 2 }] } });
    assert.equal(p._workspaceStatusByTmux['auto-9@' + SJC].commitsAhead, 2);
    assert.equal(p._workspaceStatusByTmux['auto-local'].dirtyCount, 1);

    p._applyWorkspaceRows([]);                                   // a local push
    assert.equal(p._workspaceStatusByTmux['auto-9@' + SJC].commitsAhead, 2,
      'the remote card keeps its indicator');
    p._applyRemoteWorktrees({ machines: { [OTHER]: [] } });      // another machine
    assert.equal(p._workspaceStatusByTmux['auto-9@' + SJC].commitsAhead, 2);
    p._applyRemoteWorktrees({ machines: { [SJC]: [], [OTHER]: [] } });
    assert.equal(p._workspaceStatusByTmux['auto-9@' + SJC], undefined,
      'a machine\'s rows replace its own');
  });
});
