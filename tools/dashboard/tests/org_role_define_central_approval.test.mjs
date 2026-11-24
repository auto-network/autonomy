// auto-1gcbp: org_role_define's review in Central. Approve unlocks, signs the
// role with the organization root through the one role ceremony (defineRole)
// pinned to the frozen version, and only then records the Grant; a decline
// signs nothing.
import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openOrgRoleDefineCentralApproval, removesSentence} from '../static/js/components/org-role-define-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
setCachedConfirmDelayForTest(1);
const {JSDOM} = createRequire(import.meta.url)('jsdom');
const review = {title: 'Define a role', requester_label: 'auto-1124-125053 · Role repair',
  org: 'ember', org_name: 'Ember Network', name: 'auditor', version: 1, base_version: null,
  scopes: [{scope: 'link:read', label: 'Read share links'},
    {scope: 'storage:state:advance:ab', label: 'storage:state:advance:ab'}],
  claim_requires: 'admin-ack', approver_threshold: 2, removes: [], scope_set: ['link:read']};
const versionReview = {...review, title: 'New role version', name: 'reviewer', version: 3, base_version: 2,
  scope_set: ['link:publish'], scopes: [{scope: 'link:publish', label: 'Publish share links'}],
  removes: [{scope: 'link:revoke', label: 'Revoke share links'}]};
const item = (extra = {}, actions = ['granted', 'declined']) => ({id: 'C', actions, safeReview: {...review, ...extra}});
let dom, order, ceremony, roles, result;
const q = s => document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick = () => new Promise(r => setTimeout(r, 10));
async function until(fn) { for (let n = 0; n < 250 && !fn(); n++) await tick(); assert.ok(fn(), q('#error')?.textContent); }

test.beforeEach(() => {
  dom = new JSDOM('<body></body>', {url: 'https://example.test'});
  global.window = dom.window; global.document = dom.window.document;
  window.matchMedia = () => ({matches: false});
  window.Element.prototype.getAnimations = () => []; window.Element.prototype.animate = () => ({cancel() {}});
  order = [];
  roles = [{name: 'owner', version: 1}, {name: 'reviewer', version: 2}];
  result = null;
  global.fetch = async (url, options) => {
    const reply = body => ({ok: true, status: 200, json: async () => body});
    if (String(url) === '/api/orgs/ember/membership') return reply({role_defs: roles, members: []});
    if (String(url).startsWith('/api/session/')) return reply({project: 'autonomy-developer', session_id: 'auto-1124-125053'});
    if (options?.method === 'POST') {
      const b = JSON.parse(options.body); order.push('decision:' + b.outcome);
      return reply({resolution: {outcome: b.outcome}});
    }
    return reply({review: {application_result: result}});
  };
  ceremony = {
    openRoot: async () => { order.push('openRoot'); ceremony.seed = new Uint8Array(32).fill(5); return {seed: ceremony.seed}; },
    defineRole: async args => { order.push('define'); ceremony.defined = {...args, scopeSet: [...args.scopeSet]}; return {eventId: 'e1', version: args.version}; },
  };
});
test.afterEach(() => { document.querySelector('[data-testid=approval-dialog]')?.remove(); dom.window.close(); });

test('the review names the organization, the role, what it can do and how people join', async () => {
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  const shown = q('#fields').textContent;
  assert.match(shown, /Ember Network/); assert.match(shown, /Auditor/);
  assert.match(shown, /Read share links/);
  assert.match(shown, /After approval \(2 approvers\)/);
  assert.equal(q('#title').textContent, 'Define a role');
  assert.deepEqual(order, [], 'opening the review decides and signs nothing');
});

test('approve unlocks, defines the role pinned to version 1, then records the Grant', async () => {
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  q('#primary').click();
  await until(() => order.includes('decision:granted'));
  assert.deepEqual(order, ['openRoot', 'define', 'decision:granted']);
  const d = ceremony.defined;
  assert.deepEqual([d.org, d.name, d.scopeSet, d.claimRequires, d.approverThreshold, d.version],
    ['ember', 'auditor', ['link:read'], 'admin-ack', 2, 1]);
  assert.equal(ceremony.seed.every(byte => byte === 0), true, 'the opened root is zeroed');
});

test('a new version shows what it removes in the Members screen words and signs current + 1', async () => {
  await openOrgRoleDefineCentralApproval(item(versionReview), {ceremony});
  assert.equal(q('#title').textContent, 'New role version');
  assert.match(q('#fields').textContent, /Reviewer · version 3/);
  assert.match(q('#fields').textContent, /Removes\s*Revoke share links/);
  assert.match(q('#effect').textContent,
    /Removing revoke share links from everyone who holds Reviewer\. Storage records this as a contraction\./);
  q('#primary').click();
  await until(() => order.includes('decision:granted'));
  assert.equal(ceremony.defined.version, 3);
});

test('removesSentence is empty when nothing is removed', () => {
  assert.equal(removesSentence('reviewer', []), '');
});

test('a role defined since the request was filed is never overwritten', async () => {
  roles.push({name: 'auditor', version: 1});
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  q('#primary').click();
  await until(() => /was defined since this request/.test(q('#result-copy')?.textContent || ''));
  assert.deepEqual(order, ['openRoot'], 'nothing signed, nothing decided');
});

test('a new version whose base moved on fails rather than overwrites', async () => {
  roles = [{name: 'reviewer', version: 3}];
  await openOrgRoleDefineCentralApproval(item(versionReview), {ceremony});
  q('#primary').click();
  await until(() => /changed since this request/.test(q('#result-copy')?.textContent || ''));
  assert.deepEqual(order, ['openRoot']);
});

test('an unlock cancelled after Approve records nothing', async () => {
  ceremony.openRoot = async () => { order.push('openRoot'); return null; };
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  q('#primary').click();
  await until(() => order.includes('openRoot') && q('#primary').textContent.trim() === 'Approve');
  assert.deepEqual(order, ['openRoot']);
});

test('a definition the organization refuses is not granted, and its reason is shown', async () => {
  ceremony.defineRole = async () => { order.push('define'); const e = new Error('refused'); e.reason = 'role-define-overreach'; throw e; };
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  q('#primary').click();
  await until(() => /role-define-overreach/.test(q('#result-copy')?.textContent || ''));
  assert.deepEqual(order, ['openRoot', 'define']);
});

test('a decline records the decline and signs nothing', async () => {
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  q('#secondary').click(); q('#primary').click();
  await until(() => q('#result-title').textContent === 'Request declined');
  assert.deepEqual(order, ['decision:declined']);
});

test('an undecided request whose version is already on the ledger records the Grant without signing', async () => {
  result = {state: 'defined'};
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  assert.equal(q('#primary').disabled, false);
  assert.match(q('#effect').textContent, /already on the ledger/);
  q('#primary').click();
  await until(() => order.includes('decision:granted'));
  assert.deepEqual(order, ['decision:granted'], 'no unlock, no second signature');
});

test('a superseded request cannot be approved, only declined', async () => {
  result = {state: 'superseded'};
  await openOrgRoleDefineCentralApproval(item(), {ceremony});
  assert.equal(q('#primary').disabled, true);
  assert.match(q('#review-unavailable').textContent, /changed since the request/);
  q('#secondary').click(); q('#primary').click();
  await until(() => q('#result-title').textContent === 'Request declined');
  assert.deepEqual(order, ['decision:declined']);
});
