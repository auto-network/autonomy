// auto-yhsbs.10: org_invite's review in Central. Authorize records the Grant
// first and then runs the Membership screen's own invite (mint bound to the
// host key, publish its join link); a decline mints nothing.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openOrgInviteCentralApproval} from '../static/js/components/org-invite-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
import {HOST_ROLE_DEFINITION} from '../static/js/ceremony/org-role.js';
setCachedConfirmDelayForTest(1);
const {JSDOM} = createRequire(import.meta.url)('jsdom');
const HOST_PUB = 'ab'.repeat(32);
const review = {title: 'Invite a host', requester_label: 'auto-1120-031500 · Host setup',
  org: 'ember', org_name: 'Ember Network', role: 'host', label: 'SJC-3',
  expiry_days: 365, org_uuid: 'org-uuid-1', genesis_id: '11'.repeat(32), invitee_pub: HOST_PUB};
const item = (actions = ['granted', 'declined'], extra = {}) => ({id: 'C', actions, safeReview: {...review, ...extra}});
let dom, order, ceremony, roles, members, result;
const q = s => document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick = () => new Promise(r => setTimeout(r, 10));
async function until(fn) { for (let n = 0; n < 250 && !fn(); n++) await tick(); assert.ok(fn(), q('#error')?.textContent); }

test.beforeEach(() => {
  dom = new JSDOM('<body></body>', {url: 'https://example.test'});
  global.window = dom.window; global.document = dom.window.document;
  window.matchMedia = () => ({matches: false});
  window.Element.prototype.getAnimations = () => []; window.Element.prototype.animate = () => ({cancel() {}});
  order = [];
  roles = [];
  members = [];
  result = null;
  global.fetch = async (url, options) => {
    const reply = body => ({ok: true, status: 200, json: async () => body});
    if (String(url) === '/api/orgs/ember/membership') return reply({role_defs: roles, members});
    if (String(url).startsWith('/api/session/')) return reply({project: 'autonomy-developer', session_id: 'auto-1120-031500'});
    if (options?.method === 'POST') {
      const b = JSON.parse(options.body); order.push('decision:' + b.outcome);
      return reply({resolution: {outcome: b.outcome}});
    }
    return reply({review: {application_result: result}});
  };
  ceremony = {
    mintOrgInvite: async () => { throw new Error('the shared invite mints, not the dialog'); },
    linkSigning: {},
    openRoot: async () => { order.push('openRoot'); return {seed: new Uint8Array(32).fill(5)}; },
    defineRole: async args => { order.push('define'); ceremony.defined = args; return {}; },
    hostRole: HOST_ROLE_DEFINITION,
    inviteLink: {
      prepareInviteLink: async args => { order.push('prepare'); ceremony.args = args; return {signed: {envelope: {}}, minted: {}}; },
      publishInviteLink: async () => { order.push('publish'); return {ok: true}; },
    },
  };
});
test.afterEach(() => { document.querySelector('[data-testid=approval-dialog]')?.remove(); dom.window.close(); });

test('authorize records the Grant, then one unlock mints the key-bound invitation and publishes its link', async () => {
  await openOrgInviteCentralApproval(item(), {ceremony});
  const shown = q('#fields').textContent;
  // The organization by its display name; the slug is only the ceremony's.
  assert.match(shown, /Ember Network/); assert.match(shown, /Host/); assert.match(shown, /SJC-3/);
  assert.deepEqual(order, [], 'opening the review decides and mints nothing');
  q('#primary').click();
  await until(() => order.includes('decision:granted'));
  assert.deepEqual(order, ['openRoot', 'prepare', 'publish', 'decision:granted']);
  const a = ceremony.args;
  assert.equal(a.invitePub, HOST_PUB); assert.equal(a.role, 'host'); assert.equal(a.org, 'ember');
  assert.equal(a.orgUuid, 'org-uuid-1'); assert.equal(a.genesisId, '11'.repeat(32));
  // auto-d5rtw: the review's 365 days reach the mint (and its link with it).
  assert.ok(Math.abs(a.expiry - (Date.now() + 365 * 86400000)) < 60000, String(a.expiry));
  assert.equal(a.opened.seed.every(byte => byte === 0), true, 'the opened root is zeroed');
  assert.equal(ceremony.defined, undefined, 'an organization with the Host role defines nothing');
});

test('an organization without the Host role gets the fixed definition first, in the same unlock', async () => {
  await openOrgInviteCentralApproval(item(undefined, {define_host_role: true}), {ceremony});
  assert.match(q('#fields').textContent, /Host role\s*Defined by this approval/);
  q('#primary').click();
  await until(() => order.includes('decision:granted'));
  assert.deepEqual(order, ['openRoot', 'define', 'prepare', 'publish', 'decision:granted']);
  const d = ceremony.defined;
  assert.deepEqual([d.org, d.name, d.scopeSet, d.claimRequires, d.contentGranting],
    ['ember', 'host', ['host:serve', 'settings:sign:autonomy.org.host-usage'], 'self', false]);
  assert.equal(d.personalRootSeed, ceremony.args.opened.seed, 'the one unlock signs both');
  assert.equal(d.version, 1, 'pinned: a role defined meanwhile fails it, never overwritten');
});

test('a Host role defined since the request was filed is left untouched', async () => {
  // The request froze define_host_role; the operator defined (or edited) the
  // role before approving. Approving defines nothing and still invites.
  roles = [{name: 'host', version: 2, scope_set: ['host:serve']}];
  await openOrgInviteCentralApproval(item(undefined, {define_host_role: true}), {ceremony});
  q('#primary').click();
  await until(() => order.includes('decision:granted'));
  assert.deepEqual(order, ['openRoot', 'prepare', 'publish', 'decision:granted']);
  assert.equal(ceremony.defined, undefined);
});

test('the review shows no form of the host key: neither the key nor its 8-character prefix', async () => {
  // The operator approves 'invite SJC-3 as a host'; the key is data the
  // session read, and no one can verify it by eye (the no-key ruling).
  await openOrgInviteCentralApproval(item(), {ceremony});
  const shown = document.querySelector('[data-testid=approval-dialog]').shadowRoot.textContent;
  assert.match(shown, /SJC-3/);
  assert.equal(shown.includes(HOST_PUB), false);
  assert.equal(shown.includes(HOST_PUB.slice(0, 8)), false);
});

test('an unlock cancelled after Approve records nothing: the approval stays pending', async () => {
  // Live, 2026-11-20 16:01: the operator closed the unlock, and a Grant
  // recorded before it left a resolved approval with no invitation.
  ceremony.openRoot = async () => { order.push('openRoot'); return null; };
  await openOrgInviteCentralApproval(item(), {ceremony});
  q('#primary').click();
  // Settled: the unlock was attempted and the dialog is back at Approve.
  await until(() => order.includes('openRoot') && q('#primary').textContent.trim() === 'Approve');
  assert.deepEqual(order, ['openRoot'], 'no decision is posted and nothing is minted');
});

test('a mint or publish that fails is not granted: the approval stays pending', async () => {
  // The operator's rule: a ceremony that does not complete is not granted.
  ceremony.inviteLink.publishInviteLink = async () => { order.push('publish-failed'); throw new Error('registry unreachable'); };
  await openOrgInviteCentralApproval(item(), {ceremony});
  q('#primary').click();
  await until(() => /registry unreachable/.test(q('#result-copy')?.textContent || ''));
  assert.deepEqual(order, ['openRoot', 'prepare', 'publish-failed']);
});

test('a decline records the decline and mints nothing', async () => {
  await openOrgInviteCentralApproval(item(), {ceremony});
  q('#secondary').click(); q('#primary').click();
  await until(() => q('#result-title').textContent === 'Request declined');
  assert.deepEqual(order, ['decision:declined']);
});

// auto-f7brg, live 2026-11-20 17:30: two SJC-3 approvals from the day before
// were never recorded granted, popped again after SJC-3 had joined, and were
// approved; the dialog minted a second, unusable invitation for each.
test('an approval reopened after its host has joined says so, mints nothing, and can be declined', async () => {
  result = {state: 'joined'};
  await openOrgInviteCentralApproval(item(), {ceremony});
  assert.equal(q('#primary').disabled, true);
  assert.match(q('#review-unavailable').textContent, /Already a host here/);
  assert.equal(q('#effect').hidden, true, 'no "joins when it claims" for a host that has joined');
  q('#secondary').click(); q('#primary').click();
  await until(() => q('#result-title').textContent === 'Request declined');
  assert.deepEqual(order, ['decision:declined'], 'nothing is minted');
});

test('a host that joins while the review is open is not invited again', async () => {
  await openOrgInviteCentralApproval(item(), {ceremony});
  members = [{persona: HOST_PUB, current_key: HOST_PUB}];   // joined meanwhile
  q('#primary').click();
  await until(() => /Already a host here/.test(q('#result-copy')?.textContent || ''));
  assert.deepEqual(order, ['openRoot'], 'no mint, no publish, no decision');
});
