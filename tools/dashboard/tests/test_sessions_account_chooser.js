/**
 * Sessions page: the account step of the + launch menu (auto-k784w, design
 * eb841687). After the workspace (and machine), the accounts its harness can
 * launch under, the launcher's own pick first; skipped when there is nothing
 * to choose between. The chosen account rides the create request.
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const { SESSIONS_HTML, makeSessionsPage } = require('./sessions_page_harness');

// The page runs in its own vm context; compare its values as plain JSON.
const plain = (v) => JSON.parse(JSON.stringify(v));

class CustomEvent {
  constructor(type, init) { this.type = type; this.detail = (init || {}).detail; }
}

const HOME = { machine_pub: 'a1', label: 'home', local: true, reachable: true, state: 'reachable' };
const SJC = { machine_pub: 'b1', label: 'sjc-2', local: false, reachable: true, state: 'reachable' };
const OPUS = { id: 'autonomy-developer-opus', name: 'Developer (Opus)', harness: 'claude',
  graph_project: 'autonomy', org: { slug: 'autonomy' } };

function account(over) {
  return Object.assign({ account_id: 'c-1', harness: 'claude', alias: 'gmail', email: 'a@x',
    source: 'personal', launchable: true, exhausted: false, recommended: false, usage: null }, over);
}

const PREFERRED = account({ account_id: 'c-2', alias: 'gmail', recommended: true });
const OTHER = account({ account_id: 'c-1', alias: 'auto-network' });

function page(accounts, targets) {
  const launched = [];
  const p = makeSessionsPage({ CustomEvent });
  p.__window.addEventListener('create-terminal', (e) => launched.push(e.detail));
  p.launchTargetsState = 'ready';
  p.launchTargetsOrg = 'autonomy';     // read for the workspace's organization (auto-q8gyj)
  p.launchTargets = targets || [HOME];
  p.launchAccounts = { claude: accounts };
  p.launchAccountsState = { claude: 'ready' };
  return { p, launched };
}

describe('account chooser', () => {
  it('opens after the workspace when there is more than one account, the preferred first', () => {
    const { p, launched } = page([PREFERRED, OTHER]);
    assert.equal(p.pickWorkspace(OPUS), false);
    assert.equal(p.launchPanel, 'accounts');
    assert.deepEqual(plain(p.launchAccountChoices().map((a) => a.alias)), ['gmail', 'auto-network']);
    assert.equal(launched.length, 0);

    assert.equal(p.launchWithAccount(OTHER), true);
    assert.deepEqual(plain(launched), [{ project: OPUS.id, account: 'c-1' }]);
    assert.equal(p.launchPanel, 'workspaces');
    assert.equal(p.launchWorkspace, null);
  });

  it('is skipped with one account, and the launcher picks', () => {
    const { p, launched } = page([PREFERRED]);
    assert.equal(p.pickWorkspace(OPUS), true);
    assert.deepEqual(plain(launched), [{ project: OPUS.id }]);
  });

  it('is skipped when the list was never fetched or could not be read', () => {
    const { p, launched } = page([PREFERRED, OTHER]);
    p.launchAccountsState = {};
    assert.equal(p.pickWorkspace(OPUS), true);
    p.launchAccountsState = { claude: 'failed' };
    assert.equal(p.pickWorkspace(OPUS), true);
    assert.deepEqual(plain(launched), [{ project: OPUS.id }, { project: OPUS.id }]);
  });

  it('offers only the harness\'s launchable accounts, personal or shared by the workspace\'s org', () => {
    const shared = account({ account_id: 'o-1', alias: 'team', source: 'autonomy' });
    const { p, launched } = page([
      PREFERRED, OTHER, shared,
      account({ account_id: 'x-1', source: 'anchore' }),
      account({ account_id: 'x-2', launchable: false }),
      account({ account_id: 'x-3', harness: 'codex' }),
    ]);
    p.pickWorkspace(OPUS);
    assert.deepEqual(plain(p.launchAccountChoices().map((a) => a.account_id)), ['c-2', 'c-1', 'o-1']);
    p.launchWithAccount(shared);
    assert.deepEqual(plain(launched), [{ project: OPUS.id, account: 'o-1', accountOrg: 'autonomy' }]);
  });

  it('never launches on a used-up account', () => {
    const spent = account({ account_id: 'c-3', exhausted: true });
    const { p, launched } = page([PREFERRED, spent]);
    p.pickWorkspace(OPUS);
    assert.equal(p.launchWithAccount(spent), false);
    assert.equal(p.launchPanel, 'accounts');
    assert.equal(launched.length, 0);
  });

  it('follows the machine step and launches there with the chosen account', () => {
    const { p, launched } = page([PREFERRED, OTHER], [HOME, SJC]);
    assert.equal(p.pickWorkspace(OPUS), false);
    assert.equal(p.launchPanel, 'machines');
    assert.equal(p.launchOn(SJC), false);
    assert.equal(p.launchPanel, 'accounts');
    assert.equal(p.launchTargetLabel(), 'sjc-2');
    p.accountBack();
    assert.equal(p.launchPanel, 'machines');
    p.launchOn(SJC);
    p.launchWithAccount(PREFERRED);
    assert.deepEqual(plain(launched), [{ project: OPUS.id, machine: 'b1', machineLabel: 'sjc-2', account: 'c-2' }]);
  });

  it('waits for a list still loading, and launches by itself when it holds one account', async () => {
    const closes = [];
    let answer;
    const p = makeSessionsPage({
      CustomEvent,
      fetch: () => new Promise((resolve) => { answer = resolve; }),
    });
    const launched = [];
    p.__window.addEventListener('create-terminal', (e) => launched.push(e.detail));
    p.__window.addEventListener('launch-menu-close', () => closes.push(true));
    p.launchTargetsState = 'ready';
    p.launchTargetsOrg = 'autonomy';
    p.launchTargets = [HOME];
    const pending = p._fetchAccountsFor('claude');
    assert.equal(p.pickWorkspace(OPUS), false);
    assert.equal(p.launchPanel, 'accounts');
    assert.equal(p.launchAccountsLoading(), true);
    answer({ ok: true, json: async () => ({ accounts: [PREFERRED] }) });
    await pending;
    assert.deepEqual(plain(launched), [{ project: OPUS.id }]);
    assert.equal(closes.length, 1);
    assert.equal(p.launchPanel, 'workspaces');
  });

  it('gives up on a list that never answers and launches with the launcher\'s pick', async () => {
    const closes = [];
    const p = makeSessionsPage({
      CustomEvent, AbortController,
      fetch: (_url, init) => new Promise((_resolve, reject) => {
        init.signal.addEventListener('abort', () => reject(new Error('aborted')));
      }),
    });
    const launched = [];
    p.__window.addEventListener('create-terminal', (e) => launched.push(e.detail));
    p.__window.addEventListener('launch-menu-close', () => closes.push(true));
    p.launchAccountsTimeoutMs = 20;
    p.launchTargetsState = 'ready';
    p.launchTargetsOrg = 'autonomy';
    p.launchTargets = [HOME];
    const pending = p._fetchAccountsFor('claude');
    assert.equal(p.pickWorkspace(OPUS), false);
    await pending;
    assert.equal(p.launchAccountsState.claude, 'failed');
    assert.deepEqual(plain(launched), [{ project: OPUS.id }]);
    assert.equal(closes.length, 1);
  });

  it('states each window\'s use, its reset, the reading\'s age and when it is used up', () => {
    const { p } = page([]);
    p.launchNow = 1000000;
    const read = new Date((1000000 - 4 * 60) * 1000).toISOString();
    const a = account({ usage: { as_of: read,
      short: { used_percent: 18.4, resets_at: 1000000 + 2 * 3600 + 13 * 60 },
      long: { used_percent: 100, resets_at: 1000000 + 3 * 86400 + 4 * 3600 } } });
    const ws = p.accountWindows(a);
    assert.deepEqual(plain(ws.map((w) => [w.label, w.used])), [['5-hour', 18], ['7-day', 100]]);
    assert.equal(p.accountWindowText(ws[0]), '18% used · resets in 2h 13m');
    assert.equal(p.accountReadingAge(a), 'Read 4 min ago');
    assert.equal(p.accountExhaustedText(a), 'Used up · resets in 3d 4h');
    p.launchNow += 20 * 60;
    assert.equal(p.accountReadingAge(a), 'Stale · read 24 min ago');
  });

  it('the + menu has the account panel and sends the account with the create', () => {
    const html = fs.readFileSync(SESSIONS_HTML, 'utf8');
    assert.match(html, /data-testid="launch-account-chooser"/);
    assert.match(html, /launch-menu-close\.window="open = false"/);
    const js = fs.readFileSync(SESSIONS_HTML.replace('templates/pages/sessions.html',
      'static/js/pages/sessions.js'), 'utf8');
    assert.match(js, /body\.account = detail\.account/);
    assert.match(js, /body\.account_org = detail\.accountOrg/);
  });
});
