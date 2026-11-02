// auto-r2lpw.18: an owner removes a member from the Membership screen.
// "Remove from organization" (owners only) opens a full-screen remove view;
// "Review and remove" opens the shared approval, whose one root unlock signs
// the ledger revoke of the member's claim and then runs the secured-layer
// auto-189ri cycleAudience for each affected audience, with the same open root. Approved design 213d8a4c.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import * as ledgerEvent from '../static/js/ceremony/ledger-event.js';
import * as primitives from '../static/js/ceremony/primitives.js';
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const SOURCE = readFileSync(new URL('../static/js/org-membership.js', import.meta.url), 'utf8');
const plain = value => JSON.parse(JSON.stringify(value));
const GENESIS = 'ab'.repeat(32);
const ME = '7c'.repeat(32);
const SAM = 'c5'.repeat(32);
const SAM_CLAIM = 'e1'.repeat(32);
const member = (persona, display_name, roles, extra = {}) => ({
  persona, display_name, roles, sponsor: ME, current_key: persona, claim_id: persona === SAM ? SAM_CLAIM : 'f0'.repeat(32),
  removable_by_viewer: persona !== ME, ...extra,
});
const VIEW = (overrides = {}) => ({
  founded: true, genesis_id: GENESIS, org_uuid: 'org-uuid-1', heads: [],
  viewer_persona: ME, viewer_may_remove: true,
  members: [member(ME, 'Jeremy', ['owner']), member(SAM, 'Sam', ['member'])],
  invites: [], pending_claims: [],
  role_defs: [{ name: 'owner', scope_set: ['*'], claim_requires: 'self', version: 1 }],
  ...overrides,
});
// The secured layer before the removal: the organization audience and group
// G1 include both the remover and Sam; G2 does not include the remover; G3
// includes both but has no generation yet. Only the first two are cycled.
const AVERY = 'a1'.repeat(32);
const audience = (audience_id, personas, generations) => ({
  audience_id, members: personas.map(persona => ({ persona, recipient: 'r-' + persona.slice(0, 4) })), generations,
});
const SECURED_LAYER = {
  genesis_id: GENESIS, heads: ['aa'.repeat(32)],
  audiences: [
    audience(GENESIS, [ME, SAM, AVERY], [{ gen_id: 'g0', wraps: [] }]),
    audience('11'.repeat(32), [ME, SAM], [{ gen_id: 'g1', wraps: [] }]),
    audience('22'.repeat(32), [SAM, AVERY], [{ gen_id: 'g2', wraps: [] }]),
    audience('33'.repeat(32), [ME, SAM], []),
  ],
};
const ORPHAN_TEXT = 'Some secrets can be opened only by Sam. If you remove them first, no one else will be able to open those secrets. Ask Sam to give a colleague access before removing them.';

let window, page, events, dialog, settings, opened;

function reply(status, body) {
  return { ok: status < 400, status, json: async () => body };
}
const tick = () => new Promise(resolve => setTimeout(resolve, 5));
async function until(predicate) {
  for (let i = 0; i < 200 && !predicate(); i++) await tick();
  assert.ok(predicate(), 'condition reached');
}

async function setup(t, { view = VIEW(), removal = { orphans_if_removed: false }, revoke = reply(200, { ok: true, revoke_id: 'r1' }), securedLayerState = SECURED_LAYER } = {}) {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  window = dom.window;
  events = [];
  dialog = null;
  opened = null;
  settings = [];
  window.AutonomyOrgSettings = {
    register: definition => { page = definition; },
    subscreen: options => { settings.push(['subscreen', options.title, options.backLabel]); settings.onBack = options.onBack; },
    endSubscreen: () => settings.push(['end']),
  };
  window.AutonomyMembershipTestHooks = {
    openRoot: () => { events.push('unlock'); opened = { seed: new Uint8Array(32).fill(7) }; return opened; },
    approvalDialog: { openApprovalDialog: options => { dialog = options; return {}; } },
    ledgerModules: [ledgerEvent, primitives],
    securedLayer: {
      cycleAudience: args => { events.push(['cycle', args.audienceId, args.org, args.seed[0]]); return { gen_id: 'g', generation: 2 }; },
      adoptSecuredRows: args => { events.push(['adopt', args.org, args.seed[0]]); return 1; },
    },
  };
  window.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    const body = options.body ? JSON.parse(options.body) : null;
    events.push([method, url, body]);
    if (url === '/api/orgs/boatlore/membership') return reply(200, view);
    if (url === '/api/orgs/boatlore/membership/members/' + SAM + '/removal') return reply(200, { view: removal });
    if (url === '/api/orgs') return reply(200, { orgs: [{ org: { slug: 'boatlore' }, identity: { payload: { name: 'Boatlore', favicon: '' } } }] });
    if (url === '/api/network/ledger/heads?org=boatlore') return reply(200, { heads: ['aa'.repeat(32)] });
    if (url === '/api/network/ledger/revoke') return revoke;
    if (url === '/api/vault/secured-layer?org=boatlore') return reply(200, securedLayerState);
    throw new Error('Unexpected request ' + method + ' ' + url);
  };
  window.eval(SOURCE);
  const root = await page.render('boatlore');
  window.document.body.append(root);
  return root;
}

function expand(root, persona) {
  root.querySelector('[data-member="' + persona + '"]').click();
}
async function openRemove(root) {
  expand(root, SAM);
  root.querySelector('[data-action="open-remove"]').click();
  await until(() => !root.querySelector('[data-action="review-remove"]').disabled);
}
async function review(root, reason) {
  await openRemove(root);
  if (reason != null) {
    const box = root.querySelector('#mem-remove-reason');
    box.value = reason;
    box.dispatchEvent(new window.Event('input'));
  }
  root.querySelector('[data-action="review-remove"]').click();
  await until(() => dialog);
}
const posted = () => events.filter(event => event[1] === '/api/network/ledger/revoke');

test('only an owner sees Remove from organization, and never on their own row', async (t) => {
  let root = await setup(t);
  expand(root, SAM);
  assert.equal(root.querySelector('[data-action="open-remove"]').textContent, 'Remove from organization');
  expand(root, SAM);
  expand(root, ME);
  assert.equal(root.querySelector('[data-action="open-remove"]'), null, 'not on the viewer');

  root = await setup(t, { view: VIEW({ viewer_may_remove: false }) });
  expand(root, SAM);
  assert.ok(root.querySelector('.mem-detail'));
  assert.equal(root.querySelector('[data-action="open-remove"]'), null);
});

test('an owner sees no Remove on a member the ledger would not let them revoke', async (t) => {
  const root = await setup(t, { view: VIEW({ members: [
    member(ME, 'Jeremy', ['owner']), member(SAM, 'Sam', ['member'], { removable_by_viewer: false }),
  ] }) });
  expand(root, SAM);
  assert.ok(root.querySelector('.mem-detail'));
  assert.equal(root.querySelector('[data-action="open-remove"]'), null);
});

test('the remove view takes the whole dialog body, and back restores the members', async (t) => {
  const root = await setup(t);
  await openRemove(root);
  assert.deepEqual(plain(settings.slice(0, 1)), [['subscreen', 'Remove member', 'Back to members']]);
  assert.ok(root.querySelector('[data-testid="remove-member"]'));
  assert.equal(root.querySelector('[data-testid="membership-members"]'), null);
  assert.equal(root.querySelector('.mem-tabs'), null);
  assert.equal(root.querySelector('h3').textContent, 'Remove Sam from Boatlore');
  settings.onBack();
  assert.equal(root.querySelector('[data-testid="remove-member"]'), null);
  assert.ok(root.querySelector('[data-testid="membership-members"]'));
  assert.deepEqual(plain(settings.at(-1)), ['end']);
});

test('the fixed orphan warning shows exactly when orphans_if_removed is true', async (t) => {
  let root = await setup(t, { removal: { orphans_if_removed: true } });
  await openRemove(root);
  const warning = root.querySelector('[data-testid="remove-orphan-warning"]');
  assert.ok(warning);
  assert.equal(warning.textContent, ORPHAN_TEXT);
  assert.equal(warning.getAttribute('role'), 'alert');

  root = await setup(t, { removal: { orphans_if_removed: false } });
  await openRemove(root);
  assert.equal(root.querySelector('[data-testid="remove-orphan-warning"]'), null);
  assert.ok(!root.textContent.includes('Some secrets'));
});

test('the approval reviews the member and the reason, nothing else', async (t) => {
  const root = await setup(t);
  await review(root, '  left the team ');
  assert.deepEqual(plain(dialog.review), {
    kind: 'operation',
    title: 'Remove Sam from Boatlore',
    intro: 'Approving removes Sam from Boatlore. Nothing changes until you approve.',
    organization: { name: 'Boatlore', image: '' },
    target: { type: 'Member', name: 'Sam', byline: 'Member' },
    facts: [['Reason', 'left the team']],
    requester: { kind: 'Requested from', name: 'Membership · Members', byline: 'This screen, by you' },
  });
  assert.equal(dialog.result.copy, 'Sam was removed from Boatlore.');
  assert.ok(!names().includes('unlock'), 'nothing is unlocked before Authorize');
  assert.equal(posted().length, 0);
});

const names = () => events.map(event => (typeof event === 'string' ? event : event[0]));

test('one unlock signs the revoke of the claim, then cycles with the same open root', async (t) => {
  const root = await setup(t);
  await review(root, 'left the team');
  await dialog.authorize({});
  assert.equal(names().filter(name => name === 'unlock').length, 1);
  const outcome = await dialog.execute();
  assert.equal(outcome.execution.ok, true);

  const [[, , body]] = posted();
  assert.equal(body.org, 'boatlore');
  const event = JSON.parse(body.event);
  assert.deepEqual(event.payload, { type: 'revoke', target_event: SAM_CLAIM, reason: 'left the team' });
  const persona = await ledgerEvent.derivePersona(new Uint8Array(32).fill(7), GENESIS);
  assert.equal(event.author_key, persona.publicHex, 'signed by the remover persona');

  const order = events.map(e => (typeof e === 'string' ? e : e[0] === 'cycle' ? 'cycle' : e[1]));
  assert.ok(order.indexOf('/api/vault/secured-layer?org=boatlore') < order.indexOf('/api/network/ledger/revoke'),
    'the affected audiences are read before the revoke');
  assert.ok(order.indexOf('/api/network/ledger/revoke') < order.indexOf('cycle'), order.join(' | '));
  const cycles = events.filter(e => e[0] === 'cycle').map(plain);
  assert.deepEqual(cycles, [['cycle', GENESIS, 'boatlore', 7], ['cycle', '11'.repeat(32), 'boatlore', 7]],
    'exactly the audiences with a generation that held both the remover and Sam, in the same unlock');
  // Then Sam's secured rows in the remover's private groups are adopted under
  // the cycled layers, with the same open root (auto-99oc2).
  assert.deepEqual(events.filter(e => e[0] === 'adopt').map(plain), [['adopt', 'boatlore', 7]]);
  assert.ok(events.findIndex(e => e[0] === 'adopt') > events.findLastIndex(e => e[0] === 'cycle'));
  assert.ok(opened.seed === null || opened.seed.every(byte => byte === 0), 'the root is zeroed after');

  dialog.onClose();
  await until(() => root.querySelector('[data-testid="member-removed"]'));
  assert.equal(root.querySelector('[data-testid="member-removed"] p').textContent, 'Sam was removed from Boatlore.');
  assert.deepEqual(plain(settings.at(-1)), ['end']);
});

test('a failed adoption after the revoke is the removal\'s error, not a silent success (auto-99oc2)', async (t) => {
  const root = await setup(t);
  window.AutonomyMembershipTestHooks.securedLayer.adoptSecuredRows = () => { throw new Error('adoption refused'); };
  await review(root);
  await dialog.authorize({});
  await assert.rejects(dialog.execute(), /adoption refused/);
  assert.equal(posted().length, 1, 'the revoke itself was signed and posted');
  assert.ok(opened.seed === null || opened.seed.every(byte => byte === 0), 'the root is zeroed after');
});

test('no reason given sends a revoke without one', async (t) => {
  const root = await setup(t);
  await review(root);
  assert.deepEqual(plain(dialog.review.facts), []);
  await dialog.authorize({});
  await dialog.execute();
  assert.deepEqual(JSON.parse(posted()[0][2].event).payload, { type: 'revoke', target_event: SAM_CLAIM });
});

test('a cancelled unlock changes nothing', async (t) => {
  const root = await setup(t);
  await review(root);
  window.AutonomyMembershipTestHooks.openRoot = () => null;
  await assert.rejects(dialog.authorize({}), /Approval cancelled/);
  dialog.onClose();
  assert.equal(posted().length, 0);
  assert.ok(!events.some(e => e[0] === 'cycle'));
  assert.equal(root.querySelector('.mem-once').textContent, 'Nothing changed. Sam is still a member.');
  assert.ok(root.querySelector('[data-testid="remove-member"]'), 'back on the remove view');
});

test('a removal the ledger refuses says nothing changed and does not cycle', async (t) => {
  const root = await setup(t, { revoke: reply(403, { ok: false, error: 'revocation refused: revoke-unauthorized' }) });
  await review(root);
  await dialog.authorize({});
  await assert.rejects(dialog.execute(), /revoke-unauthorized/);
  assert.ok(!events.some(e => e[0] === 'cycle'));
  dialog.onClose();
  assert.equal(root.querySelector('.mem-once').textContent,
    'Sam was not removed: revocation refused: revoke-unauthorized. Nothing changed.');
});

test('a failed cycle of one audience does not stop the next: the next audience gets a new generation', async (t) => {
  // The real secured-layer ceremony (auto-189ri) against a dashboard whose
  // generation write fails for the first audience only.
  const layer = await import('../static/js/ceremony/secured-layer.js');
  const { deriveOrgPersonaClassRecipient } = await import('../static/js/ceremony/root-anchor.js');
  const recipient = async n => (await deriveOrgPersonaClassRecipient(new Uint8Array(32).fill(n))).publicKeyHex;
  const FIRST = '11'.repeat(32);
  const SECOND = '44'.repeat(32);
  const members = [{ persona: ME, recipient: await recipient(1) }, { persona: SAM, recipient: await recipient(2) }];
  const state = { genesis_id: GENESIS, heads: ['aa'.repeat(32)], audiences: [
    { audience_id: FIRST, members, generations: [{ gen_id: 'g1', wraps: [] }] },
    { audience_id: SECOND, members, generations: [{ gen_id: 'g2', wraps: [] }] },
  ] };
  const signer = (await ledgerEvent.derivePersona(new Uint8Array(32).fill(7), GENESIS)).publicHex;
  const stored = [];
  const realFetch = globalThis.fetch;
  t.after(() => { globalThis.fetch = realFetch; });
  globalThis.fetch = async (url, options = {}) => {
    const body = options.body ? JSON.parse(options.body) : null;
    if (url === '/api/vault/secured-layer?org=boatlore') return reply(200, state);
    if (url === '/api/vault/secured-layer/boatlore/generation' && body.record) {
      if (body.record.class_id === FIRST) return reply(500, { error: 'store failed' });
      return reply(200, { setting_id: 's1', sign: {
        org: GENESIS, set_id: 'autonomy.org.vault.class-generation',
        key: body.record.class_id + ':' + body.record.gen_id, schema_revision: 1,
        publication_state: 'raw', deprecated: false, successor_id: null,
        payload: body.record, signed_at: 1, signing_key: signer, witness: null } });
    }
    if (url === '/api/vault/secured-layer/boatlore/generation') { stored.push(body.setting_id); return reply(200, { setting_id: body.setting_id }); }
    if (url === '/api/vault/private-adopt/boatlore') return reply(200, { genesis_id: GENESIS, rows: [] });
    throw new Error('Unexpected request ' + url);
  };
  const root = await setup(t, { securedLayerState: state });
  window.AutonomyMembershipTestHooks.securedLayer = layer;
  await review(root);
  await dialog.authorize({});
  const outcome = await dialog.execute();
  assert.equal(outcome.execution.ok, true);
  assert.deepEqual(stored, ['s1'], 'the second audience has a newly stored generation after the first failed');
});

test('once the revoke is accepted the removal succeeded, even if the cycle step fails', async (t) => {
  const root = await setup(t);
  window.AutonomyMembershipTestHooks.securedLayer = { cycleAudience: () => { events.push(['cycle']); throw new Error('cycle broke'); },
    adoptSecuredRows: () => 0 };
  await review(root);
  await dialog.authorize({});
  const outcome = await dialog.execute();
  assert.equal(outcome.execution.ok, true);
  assert.equal(posted().length, 1);
  assert.ok(events.some(e => e[0] === 'cycle'), 'the cycle step ran');
  dialog.onClose();
  await until(() => root.querySelector('[data-testid="member-removed"]'));
  assert.equal(root.querySelector('[data-testid="member-removed"] p').textContent, 'Sam was removed from Boatlore.');
  assert.ok(!root.textContent.includes('Nothing changed'));
});
