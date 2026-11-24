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

test('a kind with no registered review never pops; the shared one behind it does', async () => {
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

// auto-jhf3a: there is no generic review panel. An approval Central cannot
// show -- its review is not registered, or the feed could not read its result
// (review_unavailable) -- opens nothing, fetches nothing, and its tile says so
// in the same words for both.
const CANNOT_SHOW = "This approval can't be shown here";
const RESTART_REQUIRED = 'Restart required: updated UI pending';
// A bounded wait on observable state: up to 250 turns of the event loop.
async function until(fn, what) {
  for (let n = 0; n < 250 && !fn(); n++) await new Promise(r => setImmediate(r));
  assert.ok(fn(), what);
}
function liveSurface(feed, {listed = []} = {}) {
  const store = new Map();
  const fetched = [];
  const window = {sessionStorage: {getItem: k => store.get(k) ?? null, setItem: (k, v) => store.set(k, v)},
    dispatchEvent: () => true, CustomEvent: class { constructor(type) { this.type = type; } }};
  const fetch = async url => {
    fetched.push(String(url));
    return {ok: true, status: 200, json: async () => feed};
  };
  // *listed* adds renderer ids to SHARED_REVIEWS, as a kind registered there
  // without a dialog case of its own.
  const source = fs.readFileSync(new URL('../static/js/components/central-attention.js', import.meta.url), 'utf8')
    .replace("const SHARED_REVIEWS = new Set([", "const SHARED_REVIEWS = new Set([" + listed.map(id => `'${id}', `).join(''));
  vm.runInNewContext(source, {window, fetch, setTimeout, clearTimeout});
  return {ui: window.centralAttentionSurface(), fetched};
}
const row = (id, rendererId, extra = {}) => ({
  attention_id: id, application: {scope: 'organizations', label: 'Organizations', icon_ref: ''},
  category: 'approvals', participant_role: 'recipient', attention_state: 'needs_attention',
  title: 'Approval requested', summary: '', counterparty_ref: null, occurred_at: 100,
  open: {mode: 'registered_renderer', renderer_id: rendererId}, ...extra});

test('an approval whose review this page does not have opens nothing and says to restart', async () => {
  const {ui, fetched} = liveSurface({});
  const item = approval('unregistered', 'needs_attention', 'approval.not_migrated.review');
  assert.equal(await ui.openItem(item), false);
  assert.equal(item.statusLabel, RESTART_REQUIRED);
  assert.deepEqual(fetched, []);
});

test('the list already says to restart for a kind this page does not have, before any tap', async () => {
  const feed = {items: [row('newer', 'approval.landed_after_this_page_loaded.review'),
    row('known', 'approval.org_invite.review')], counts: {total_needs_attention: 2}};
  const {ui} = liveSurface(feed);
  ui.openItem = async item => { ui._sharedApprovalItem = item; return true; };
  await ui.refresh();
  assert.equal(ui.items.find(item => item.id === 'newer').statusLabel, RESTART_REQUIRED);
  assert.notEqual(ui.items.find(item => item.id === 'known').statusLabel, RESTART_REQUIRED);
});

test('an item the feed could not read is labelled the same, never pops, and the next one does', async () => {
  const feed = {items: [row('unreadable', 'approval.org_invite.review', {review_unavailable: true}),
    row('readable', 'approval.org_invite.review')], counts: {total_needs_attention: 2}};
  const {ui, fetched} = liveSurface(feed);
  const opened = [];
  ui.openItem = async item => { opened.push(item.id); ui._sharedApprovalItem = item; return true; };
  await ui.refresh();
  // The auto-pop pass has settled once the one item it may open is open; the
  // dialog slot then holds it, so nothing else can pop after.
  await until(() => opened.length > 0 && ui._sharedApprovalItem, 'the auto-pop pass opened nothing');
  const unreadable = ui.items.find(item => item.id === 'unreadable');
  assert.equal(unreadable.statusLabel, CANNOT_SHOW);
  assert.notEqual(ui.items.find(item => item.id === 'readable').statusLabel, CANNOT_SHOW);
  assert.deepEqual(opened, ['readable']);
  assert.deepEqual(fetched, ['/api/attention/items']);
});

test('a listed review with no dialog of its own is not opened as Dashboard access', async () => {
  const listed = row('listed', 'approval.listed_uncased.review');
  const {ui} = liveSurface({item: listed, review: {renderer_id: 'approval.listed_uncased.review',
    safe_review: {}, actions: ['granted', 'declined']}}, {listed: ['approval.listed_uncased.review']});
  const dashboard = [];
  ui.openDashboardApproval = async item => { dashboard.push(item.id); };
  ui.items = [{...approval('listed', 'needs_attention', 'approval.listed_uncased.review'),
    ...{attentionState: 'needs_attention', title: 'Approval requested', summary: ''}}];
  const item = ui.items[0];
  assert.equal(await ui.openItem(item), false);
  assert.deepEqual(dashboard, []);
  assert.equal(item.statusLabel, CANNOT_SHOW);
});
