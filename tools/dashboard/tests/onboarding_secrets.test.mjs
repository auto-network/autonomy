/* Member onboarding's secrets step (bead auto-9ynrc.2): the approved design
 * 6367bccc rendered by vendored Alpine in jsdom, against a fetch stub that
 * follows the server contract (Central vault_seal raised by the operator,
 * the deposit route's kind check, the grant naming the deposited row).
 *
 *   node --test tools/dashboard/tests/onboarding_secrets.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const here = path.dirname(fileURLToPath(import.meta.url));
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const ANCHORE = { slug: 'anchore', name: 'Anchore', initial: 'A', color: '#0EA5E9' };
const AUTONOMY = { slug: 'autonomy', name: 'Autonomy', initial: 'A', color: '#6C63FF' };
const LIBRARY = { slug: 'library', name: 'Library', initial: 'L', color: '#7A5CC8' };
const DONE_ORG = { slug: 'done', name: 'Done', initial: 'D', color: '#111111' };

function def(name, scope, onboard, extra = {}) {
  return { key: name, payload: {
    title: 'Title of ' + name, description: 'About ' + name + ': https://github.com/settings/keys',
    kind: 'ssh-private-key', scope, tier: 'audited', access: 'session', onboard, ...extra,
  } };
}
const REGISTRIES = {
  anchore: [
    def('github.token', 'member', true, { kind: 'github-token', access: 'dashboard' }),
    def('git.ssh-key', 'member', true),
    def('git.gpg-signing-key', 'member', true, { kind: 'gpg-private-key', tier: 'secured' }),
    def('anthropic.personal-key', 'member', false, { kind: 'password' }),
    def('scaleharness.ssh-key', 'organization', true, { tier: 'secured' }),
    def('pagerduty.token', 'organization', false, { kind: 'password' }),
  ],
  library: [
    def('github.token', 'member', true, { kind: 'github-token' }),
    def('door.code', 'member', false, { kind: 'password' }),
    def('till.code', 'organization', false, { kind: 'password' }),
  ],
  autonomy: [def('anthropic.org-key', 'organization', true, { kind: 'password' })],
  done: [def('only.one', 'member', true)],
};
const VAULT = {
  'autonomy.vault.audited': [{ key: 'anchore:github.token', payload: null }, { key: 'done:only.one', payload: null }],
  'autonomy.vault.secured': [],
};
VAULT['autonomy.vault.audited'].push({ key: 'library:github.token', payload: null });

let dom, calls, depositReply, approvalReply, decisionReply, nextApproval, mod;

function reply(status, body) {
  return { ok: status < 400, status, json: async () => body };
}

async function router(url, options = {}) {
  const body = options.body ? JSON.parse(options.body) : undefined;
  calls.push({ url, method: options.method || 'GET', headers: options.headers || {}, body });
  const settings = url.match(/^\/api\/graph\/settings\/([^/?]+)$/);
  if (settings && settings[1] === 'autonomy.vault.definition') {
    return reply(200, { members: REGISTRIES[options.headers['X-Graph-Org']] || [] });
  }
  if (settings && VAULT[settings[1]]) return reply(200, { members: VAULT[settings[1]] });
  if (url === '/api/approvals') return approvalReply();
  if (url.startsWith('/api/vault/deposit/')) return depositReply(url, body);
  if (url.endsWith('/approval-decision')) return decisionReply(body);
  throw new Error('unexpected ' + url);
}

const tick = () => new Promise((r) => setTimeout(r, 5));
async function until(fn, what) {
  for (let i = 0; i < 200 && !fn(); i += 1) await tick();
  assert.ok(fn(), 'expected ' + what);
}
const q = (s) => document.querySelector(s);
const t = (id) => q(`[data-testid="${id}"]`);

test.beforeEach(async () => {
  dom = new JSDOM('<!doctype html><html><body></body></html>', {
    url: 'https://localhost/', pretendToBeVisual: true, runScripts: 'dangerously',
  });
  global.window = dom.window;
  global.document = dom.window.document;
  global.CustomEvent = dom.window.CustomEvent;
  global.FileReader = dom.window.FileReader;
  calls = [];
  nextApproval = 0;
  depositReply = (url) => reply(201, { setting_id: 'row-' + url.split('/').pop() });
  approvalReply = () => reply(200, { id: 'central-seal-' + (++nextApproval) });
  decisionReply = (body) => reply(200, { resolution: { outcome: body.outcome } });
  dom.window.fetch = router;
  mod = await import('../static/js/onboarding-secrets.js');
  dom.window.eval(fs.readFileSync(
    path.join(here, '..', 'static', 'vendor', 'alpine-3.15.12.min.js'), 'utf8'));
});
test.afterEach(() => dom.window.close());

// Mounted as network-onboarding.js openSecrets() mounts it.
async function mount(entry) {
  dom.window.Alpine.data('onboardingSecrets', () => mod.onboardingSecrets(entry, mod.createServer(entry.org, router)));
  const overlay = document.createElement('div');
  overlay.id = 'network-onboarding';
  overlay.innerHTML = mod.SECRETS_MARKUP;
  document.body.appendChild(overlay);
  await until(() => t('secrets-title'), 'the secrets screen');
}

// Alpine re-enables Store in an effect after the input event.
async function type(name, value) {
  const el = t('secret-value-' + name);
  el.value = value;
  el.dispatchEvent(new dom.window.Event('input'));
  await tick();
}

async function anchore() {
  const [entry] = await mod.loadOrgSecrets([ANCHORE], router);
  calls = [];
  await mount(entry);
  return entry;
}

test('only member-scope, onboard-true definitions are requested', () => {
  const registry = REGISTRIES.anchore.map((m) => ({ ...m.payload, name: m.key }));
  assert.deepEqual(mod.requestedDefinitions(registry).map((d) => d.name),
    ['github.token', 'git.ssh-key', 'git.gpg-signing-key']);
});

test('orgs are covered when they ask for a secret the member has not provided', async () => {
  const queue = await mod.loadOrgSecrets([ANCHORE, AUTONOMY, DONE_ORG], router);
  // autonomy defines only organization-scope secrets; done's one is provided.
  assert.deepEqual(queue.map((e) => e.org.slug), ['anchore']);
  assert.deepEqual(queue[0].provided, ['github.token']);
  const definitionReads = calls.filter((c) => c.url === '/api/graph/settings/autonomy.vault.definition');
  assert.deepEqual(definitionReads.map((c) => c.headers['X-Graph-Org']), ['anchore', 'autonomy', 'done']);
  // The vault sets are listed without naming a key: metadata only.
  assert.ok(calls.some((c) => c.url === '/api/graph/settings/autonomy.vault.audited'));
  assert.ok(calls.some((c) => c.url === '/api/graph/settings/autonomy.vault.secured'));
});

test('the screen lists the requested secrets and never an organization secret', async () => {
  await anchore();
  assert.equal(t('secrets-title').textContent, 'Your secrets for Anchore');
  const rows = [...document.querySelectorAll('[data-testid^="secret-row-"]')];
  assert.deepEqual(rows.map((r) => [r.dataset.testid, r.dataset.status]), [
    ['secret-row-github.token', 'stored'],
    ['secret-row-git.ssh-key', 'pending'],
    ['secret-row-git.gpg-signing-key', 'pending'],
  ]);
  const text = document.body.textContent;
  for (const name of ['scaleharness.ssh-key', 'pagerduty.token', 'anthropic.personal-key']) {
    assert.ok(!text.includes('Title of ' + name), name + ' is not shown');
  }
  // The first unprovided secret is open, its description's link clickable.
  assert.ok(t('secret-entry-git.ssh-key'));
  assert.equal(q('[data-testid="secret-entry-git.ssh-key"] a').href, 'https://github.com/settings/keys');
  assert.match(q('[data-testid="secret-entry-git.ssh-key"] a').className, /break-all/);
  // Release wording is vault-seal-approval.js releaseLabel(tier).
  assert.equal(q('[data-testid="secret-entry-git.ssh-key"] dl').children[3].textContent,
    'Unattended, to authorized sessions');
  assert.equal(t('secrets-count').firstElementChild.textContent, '1 of 3 stored');
});

test('Store raises the operator vault_seal, deposits, and grants naming only the row', async () => {
  await anchore();
  await type('git.ssh-key', 'KEY-VALUE');
  t('secret-store-git.ssh-key').click();
  await until(() => t('secret-row-git.ssh-key').dataset.status === 'stored', 'stored');
  const posts = calls.filter((c) => c.method === 'POST');
  assert.deepEqual(posts.map((c) => [c.url, c.headers['X-Graph-Org'], c.body]), [
    ['/api/approvals', 'anchore', { kind: 'vault_seal', request: { definition: 'git.ssh-key' } }],
    ['/api/vault/deposit/central-seal-1', undefined, { value: 'KEY-VALUE' }],
    ['/api/attention/items/central-seal-1/approval-decision', undefined,
      { outcome: 'granted', decision: { setting_id: 'row-central-seal-1' } }],
  ]);
  assert.equal(t('secrets-count').firstElementChild.textContent, '2 of 3 stored');
  // The next pending secret opens; the stored one cannot be reopened.
  await until(() => t('secret-entry-git.gpg-signing-key'), 'next entry');
});

test('a refused value shows the reason, stores nothing, and a retry reuses the request', async () => {
  let refuse = true;
  depositReply = (url) => (refuse
    ? reply(400, { error: 'This key is protected by a passphrase.' })
    : reply(201, { setting_id: 'row-' + url.split('/').pop() }));
  await anchore();
  await type('git.ssh-key', 'ENCRYPTED');
  t('secret-store-git.ssh-key').click();
  await until(() => t('secret-error-git.ssh-key')?.textContent, 'error');
  assert.equal(t('secret-error-git.ssh-key').textContent, 'This key is protected by a passphrase.');
  assert.equal(t('secret-row-git.ssh-key').dataset.status, 'pending');
  assert.ok(!calls.some((c) => c.url.endsWith('/approval-decision')));
  refuse = false;
  await type('git.ssh-key', 'GOOD');
  t('secret-store-git.ssh-key').click();
  await until(() => t('secret-row-git.ssh-key').dataset.status === 'stored', 'stored');
  assert.equal(calls.filter((c) => c.url === '/api/approvals').length, 1);
});

test('Later declines a request a refused value left open', async () => {
  depositReply = () => reply(400, { error: 'This is not an SSH private key.' });
  await anchore();
  await type('git.ssh-key', 'nope');
  t('secret-store-git.ssh-key').click();
  await until(() => t('secret-error-git.ssh-key')?.textContent, 'error');
  t('secret-later-git.ssh-key').click();
  await until(() => t('secret-row-git.ssh-key').dataset.status === 'later', 'later');
  const decisions = calls.filter((c) => c.url.endsWith('/approval-decision'));
  assert.deepEqual(decisions.map((c) => [c.url, c.body]), [
    ['/api/attention/items/central-seal-1/approval-decision', { outcome: 'declined', decision: {} }],
  ]);
});

test('leaving the rest for later shows the summary, and Continue ends the step', async () => {
  await anchore();
  t('secrets-primary').click();
  await until(() => t('secrets-summary'), 'summary');
  assert.equal(q('[data-testid="secrets-summary"] h1').textContent, '1 of 3 secrets stored');
  assert.ok(t('summary-provide-git.ssh-key'));
  let done = 0;
  dom.window.addEventListener('onboarding-secrets:done', () => { done += 1; });
  t('secrets-continue').click();
  assert.equal(done, 1);
  // Nothing was raised for secrets left for later.
  assert.ok(!calls.some((c) => c.url === '/api/approvals'));
});

test('a refused request shows the server\'s own reason', async () => {
  approvalReply = () => reply(400, { error: 'invalid_request', detail: "'git.ssh-key' has no definition in this organization's registry" });
  await anchore();
  await type('git.ssh-key', 'KEY');
  t('secret-store-git.ssh-key').click();
  await until(() => t('secret-error-git.ssh-key')?.textContent, 'error');
  assert.equal(t('secret-error-git.ssh-key').textContent,
    "'git.ssh-key' has no definition in this organization's registry");
  assert.ok(!calls.some((c) => c.url.startsWith('/api/vault/deposit/')));
});

test('a decline the server refuses is surfaced, not ignored', async () => {
  depositReply = () => reply(400, { error: 'the value is not an SSH private key' });
  decisionReply = () => reply(503, { error: 'unavailable' });
  await anchore();
  await type('git.ssh-key', 'nope');
  t('secret-store-git.ssh-key').click();
  await until(() => t('secret-error-git.ssh-key')?.textContent, 'error');
  t('secret-later-git.ssh-key').click();
  const c = dom.window.Alpine.$data(t('onboarding-secrets'));
  await until(() => c.errors['git.ssh-key'] === 'unavailable', 'decline error');
});

// ── one secret by name: a session that didn't start for want of it ──

const HIDDEN = 'door.code';   // member scope, onboard false

test('one named secret is asked for though onboarding leaves it out', async () => {
  const entry = await mod.loadOneSecret(LIBRARY, HIDDEN, router);
  assert.ok(calls.every((c) => c.method === 'GET'));
  await mount(entry);
  const rows = [...document.querySelectorAll('[data-testid^="secret-row-"]')].map((r) => r.dataset.testid);
  assert.deepEqual(rows, ['secret-row-' + HIDDEN]);
  assert.ok(t('secret-value-' + HIDDEN), 'its field is open');
  assert.doesNotMatch(document.body.textContent, /asks each member|leave any of them|every definition/);
  await type(HIDDEN, 'hunter2');
  t('secret-store-' + HIDDEN).click();
  await until(() => t('secret-row-' + HIDDEN).dataset.status === 'stored', 'it to be stored');
  const raised = calls.find((c) => c.url === '/api/approvals');
  assert.deepEqual([raised.headers['X-Graph-Org'], raised.body.request], ['library', { definition: HIDDEN }]);
  const done = [];
  window.addEventListener('onboarding-secrets:done', (e) => { done.push(e.detail.stored); });
  assert.equal(t('secrets-primary').textContent.trim(), 'Done');
  assert.match(t('secrets-primary').className, /bg-indigo-600/);
  t('secrets-primary').click();
  assert.deepEqual(done, ['library:' + HIDDEN], 'no summary of one, and what was stored');
});

test('leaving the one secret declines a request a refused value left open', async () => {
  depositReply = () => reply(400, { detail: 'That is not a password.' });
  await mount(await mod.loadOneSecret(LIBRARY, HIDDEN, router));
  await type(HIDDEN, 'x');
  t('secret-store-' + HIDDEN).click();
  await until(() => t('secret-error-' + HIDDEN).textContent, 'the refusal');
  const done = [];
  window.addEventListener('onboarding-secrets:done', (e) => { done.push(e.detail.stored); });
  assert.equal(t('secrets-primary').textContent.trim(), 'Not now');
  assert.doesNotMatch(t('secrets-primary').className, /bg-indigo-600/, 'Store is the thing to do');
  t('secrets-primary').click();
  await until(() => calls.some((c) => c.url.endsWith('/approval-decision') && c.body.outcome === 'declined'), 'the decline');
  assert.deepEqual(done, ['']);
});

test('one that is there already shows as stored, and no member is asked for an organization\'s', async () => {
  await mount(await mod.loadOneSecret(LIBRARY, 'github.token', router));
  assert.equal(t('secret-row-github.token').dataset.status, 'stored');
  await assert.rejects(mod.loadOneSecret(LIBRARY, 'till.code', router), /Library/);
  await assert.rejects(mod.loadOneSecret(LIBRARY, 'nowhere', router), /Library/);
});
