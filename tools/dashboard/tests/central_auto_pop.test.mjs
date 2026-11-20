// A waiting approval opens by itself, one at a time, each at most once per tab.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import vm from 'node:vm';

function surface() {
  const store = new Map();
  const window = {sessionStorage: {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v)}};
  vm.runInNewContext(fs.readFileSync(new URL('../static/js/components/central-attention.js', import.meta.url), 'utf8'), {window});
  const ui = window.centralAttentionSurface();
  const opened = [];
  ui.openItem = async item => { opened.push(item.id); ui._sharedApprovalItem = item; return true; };
  return {ui, opened};
}
const approval = (id, state = 'needs_attention', rendererId = 'approval.jira_write.review') =>
  ({id, type: 'approval', attentionState: state, rendererId});
const settle = () => new Promise(r => setTimeout(r, 0));

test('the first waiting approval opens, and the next opens when it closes', async () => {
  const {ui, opened} = surface();
  ui.items = [approval('a'), approval('done', 'resolved'), approval('b')];
  ui.popNextApproval();
  await settle();
  assert.deepEqual(opened, ['a']);
  ui.popNextApproval();               // a dialog is open: nothing else pops
  await settle();
  assert.deepEqual(opened, ['a']);
  ui._sharedApprovalItem = null;       // the operator closes it undecided
  ui.popNextApproval();
  await settle();
  assert.deepEqual(opened, ['a', 'b']);
  ui._sharedApprovalItem = null;
  ui.popNextApproval();               // a was closed undecided: it never pops again
  await settle();
  assert.deepEqual(opened, ['a', 'b']);
});

test('a link to one approval holds the queue', async () => {
  const {ui, opened} = surface();
  ui.items = [approval('a')];
  ui._holdPop = true;
  ui.popNextApproval();
  await settle();
  assert.deepEqual(opened, []);
});

test('a kind still on the legacy panel never pops; the shared one behind it does', async () => {
  const {ui, opened} = surface();
  ui.items = [approval('legacy', 'needs_attention', 'approval.not_migrated.review'), approval('jira')];
  ui.popNextApproval();
  await settle();
  assert.deepEqual(opened, ['jira']);
});

// Postmortem 2026-10-08: a commit signature (from SJC or here) never popped
// after it moved to Central. It pops into the commit review layer, and the
// next waiting approval pops when that review closes.
test('a waiting commit signature pops, and the next pops when its review closes', async () => {
  const {ui, opened} = surface();
  ui.items = [approval('sign-1', 'needs_attention', 'approval.commit_sign.review'), approval('jira')];
  ui.popNextApproval();
  await settle();
  assert.deepEqual(opened, ['sign-1']);
  ui.popNextApproval();                  // its review is open: nothing else pops
  await settle();
  assert.deepEqual(opened, ['sign-1']);
  ui._onCommitSignClosed({detail: {id: 'other'}});   // some other review closing: still held
  await settle();
  assert.deepEqual(opened, ['sign-1']);
  ui._onCommitSignClosed({detail: {id: 'sign-1'}});  // the layer closed it
  await settle();
  assert.deepEqual(opened, ['sign-1', 'jira']);
});

// 2026-11-20, live on Home: 'Review approval' on an org_invite card (a
// session asking to invite a host, auto-yhsbs.10) went to the legacy panel,
// whose dialog never showed: its review was not registered as shared.
test('an org_invite approval opens in its shared review, as org_create does', async () => {
  const {ui, opened} = surface();
  ui.items = [approval('invite', 'needs_attention', 'approval.org_invite.review')];
  ui.popNextApproval();
  await settle();
  assert.deepEqual(opened, ['invite']);
});
