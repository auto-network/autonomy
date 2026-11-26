// auto-vqd76: Organization settings → Hosts, from the accepted design
// 3ccb4b19. One card per host with its label, one status word, three meters
// and its VM count; opening a card offers Remove from organization, which
// signs a ledger revoke of the host's own claim (L4) with the operator's root.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import * as ledgerEvent from '../static/js/ceremony/ledger-event.js';
import * as primitives from '../static/js/ceremony/primitives.js';
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const MEMBERSHIP = readFileSync(new URL('../static/js/org-membership.js', import.meta.url), 'utf8');
const HOSTS = readFileSync(new URL('../static/js/org-hosts.js', import.meta.url), 'utf8');
const METER = readFileSync(new URL('../static/js/lib/meter.js', import.meta.url), 'utf8');
const GENESIS = 'ab'.repeat(32);
const SJC3_CLAIM = 'e3'.repeat(32);
const SJC4_CLAIM = 'e4'.repeat(32);
const RES = { cpus: 128, load_1m: 0.49, ram_total_gb: 125.6, ram_free_gb: 87.9, disk_total_gb: 1612, disk_free_gb: 1611.9 };
const host = (label, claim_id, extra) => ({ label, claim_id, state: 'ready', since: null, check: null,
  reason: null, resources: RES, vms: 2, ...extra });

function reply(status, body) { return { ok: status < 400, status, json: async () => body }; }
const tick = () => new Promise(resolve => setTimeout(resolve, 5));
async function until(predicate) {
  for (let i = 0; i < 200 && !predicate(); i++) await tick();
  assert.ok(predicate(), 'condition reached');
}

async function setup(t, hostsReplies) {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const window = dom.window;
  const screens = {};
  const events = [];
  const replies = hostsReplies.slice();
  window.AutonomyOrgSettings = {
    register: definition => { screens[definition.id] = definition; },
    subscreen: () => {}, endSubscreen: () => {},
  };
  window.machineColor = () => '#3987e5';
  window.AutonomyMembershipTestHooks = {
    openRoot: (opts) => { events.push(['unlock', opts.title]); return { seed: new Uint8Array(32).fill(7) }; },
    ledgerModules: [ledgerEvent, primitives],
  };
  window.fetch = async (url, options = {}) => {
    const method = options.method || 'GET';
    const body = options.body ? JSON.parse(options.body) : null;
    events.push([method, url, body]);
    if (url === '/api/orgs/boatlore/hosts') return reply(200, { hosts: replies.length > 1 ? replies.shift() : replies[0] });
    if (url === '/api/orgs/boatlore/membership') return reply(200, { founded: true, genesis_id: GENESIS });
    if (url === '/api/orgs') return reply(200, { orgs: [{ org: { slug: 'boatlore' }, identity: { payload: { name: 'Boatlore' } } }] });
    if (url === '/api/network/ledger/heads?org=boatlore') return reply(200, { heads: ['aa'.repeat(32)] });
    if (url === '/api/network/ledger/revoke') return reply(200, { ok: true, revoke_id: 'r1' });
    throw new Error('Unexpected request ' + method + ' ' + url);
  };
  window.eval(METER);
  window.eval(MEMBERSHIP);
  window.eval(HOSTS);
  const screen = screens.hosts;
  const root = await screen.render('boatlore');
  window.document.body.append(root);
  return { window, root, events, screen };
}
const card = (root, label) => root.querySelector('[data-host="' + label + '"]');
const word = (root, label) => root.querySelector('[data-testid="host-status-' + label + '"]');

test('the Hosts screen follows Membership in the settings rail', async (t) => {
  const { screen } = await setup(t, [[]]);
  assert.deepEqual([screen.id, screen.label, screen.windowTitle, screen.order], ['hosts', 'Hosts', 'Hosts', 40]);
});

test('one card per host: its label, one status word, its VM count and three meters', async (t) => {
  const { root } = await setup(t, [[
    host('SJC-3', SJC3_CLAIM),
    host('SJC-4', SJC4_CLAIM, { state: 'full', check: 'memory', vms: 1,
      resources: { ...RES, load_1m: 3.1, ram_free_gb: 9.2, disk_free_gb: 1470 } }),
  ]]);
  assert.deepEqual([...root.querySelectorAll('.host-card')].map(c => c.dataset.host), ['SJC-3', 'SJC-4']);
  assert.equal(word(root, 'SJC-3').textContent, 'Ready');
  assert.equal(word(root, 'SJC-3').className, 'mem-word good');
  assert.equal(word(root, 'SJC-4').textContent, 'Full · memory');
  assert.equal(word(root, 'SJC-4').className, 'mem-word warn');
  assert.equal(card(root, 'SJC-3').querySelector('.lmt-live').textContent, '2 VMs');
  assert.equal(card(root, 'SJC-4').querySelector('.lmt-live').textContent, '1 VM');
  const meters = [...card(root, 'SJC-4').querySelectorAll('.lmt-meter')].map(m => [
    m.querySelector('.lmt-meter-label').textContent, m.querySelector('.lmt-meter-value').textContent,
    m.querySelector('.lmt-track').className, m.querySelector('.lmt-fill').style.width]);
  assert.deepEqual(meters, [
    ['CPU', 'load 3.1 of 128 cores', 'lmt-track lmt-accent', '2%'],
    ['Memory', '9.2 GB free of 126 GB', 'lmt-track lmt-danger', '93%'],
    ['Disk', '1.4 TB free of 1.6 TB', 'lmt-track lmt-accent', '9%'],
  ]);
});

test('an offline host says since when, with empty meters and no VM count', async (t) => {
  const since = new Date(); since.setHours(14, 5, 0, 0);
  const { root } = await setup(t, [[
    host('SJC-4', SJC4_CLAIM, { state: 'offline', since: since.getTime() / 1000, resources: null, vms: null }),
    host('SJC-5', 'e5'.repeat(32), { state: 'offline', since: null, resources: null, vms: null }),
  ]]);
  assert.equal(word(root, 'SJC-4').textContent, 'Offline since 14:05');
  assert.equal(word(root, 'SJC-4').className, 'mem-word bad');
  assert.equal(word(root, 'SJC-5').textContent, 'Offline');
  const c = card(root, 'SJC-4');
  assert.equal(c.querySelector('.lmt-live'), null);
  assert.deepEqual([...c.querySelectorAll('.lmt-meter-value')].map(v => v.textContent), ['—', '—', '—']);
  assert.equal(c.querySelector('.lmt-fill'), null);
  assert.equal(c.querySelector('.lmt-track').className, 'lmt-track lmt-none');
});

test('a host not serving says why when its card is opened', async (t) => {
  const { root } = await setup(t, [[
    host('SJC-4', SJC4_CLAIM, { state: 'not_serving', reason: 'membership-proof-unavailable', vms: 0 }),
  ]]);
  assert.equal(word(root, 'SJC-4').textContent, 'Not serving');
  assert.equal(card(root, 'SJC-4').querySelector('.mem-detail'), null);
  card(root, 'SJC-4').querySelector('.host-open').click();
  assert.equal(card(root, 'SJC-4').querySelector('.host-open').getAttribute('aria-expanded'), 'true');
  assert.equal(card(root, 'SJC-4').querySelector('.host-reason').textContent,
    "This host's membership could not be proved.");
});

test('an organization without hosts says so', async (t) => {
  const { root } = await setup(t, [[]]);
  assert.equal(root.querySelector('[data-testid="hosts-empty"]').textContent, 'This organization has no hosts.');
  assert.equal(root.querySelector('[data-testid="hosts"]'), null);
});

test('Remove asks to confirm, and Cancel leaves the host', async (t) => {
  const { root, events } = await setup(t, [[host('SJC-3', SJC3_CLAIM)]]);
  card(root, 'SJC-3').querySelector('.host-open').click();
  root.querySelector('[data-testid="host-remove-SJC-3"]').click();
  assert.equal(root.querySelector('.sf-confirm span').textContent, 'Remove SJC-3 from Boatlore');
  root.querySelector('.sf-confirm .mem-secondary').click();
  assert.equal(root.querySelector('.sf-confirm'), null);
  assert.ok(root.querySelector('[data-testid="host-remove-SJC-3"]'));
  assert.equal(events.filter(e => e[1] === '/api/network/ledger/revoke').length, 0);
});

test('Remove signs a revoke targeting the host\'s own claim with the root, then the list reloads', async (t) => {
  const { root, events } = await setup(t, [[host('SJC-3', SJC3_CLAIM), host('SJC-4', SJC4_CLAIM)],
                                            [host('SJC-4', SJC4_CLAIM)]]);
  card(root, 'SJC-3').querySelector('.host-open').click();
  root.querySelector('[data-testid="host-remove-SJC-3"]').click();
  root.querySelector('[data-testid="host-remove-confirm-SJC-3"]').click();
  await until(() => events.filter(e => e[1] === '/api/orgs/boatlore/hosts').length === 2);
  assert.deepEqual(events.find(e => e[0] === 'unlock'), ['unlock', 'Remove SJC-3 from Boatlore']);
  const posts = events.filter(e => e[1] === '/api/network/ledger/revoke');
  assert.equal(posts.length, 1);
  assert.equal(posts[0][2].org, 'boatlore');
  const event = JSON.parse(posts[0][2].event);
  assert.deepEqual(event.payload, { type: 'revoke', target_event: SJC3_CLAIM });
  assert.deepEqual(event.parents, ['aa'.repeat(32)]);
  // Signed by the root's persona in this organization.
  const persona = await ledgerEvent.derivePersona(new Uint8Array(32).fill(7), GENESIS);
  assert.equal(event.author_key, persona.publicHex);
  // After the revoke is accepted the screen reads the list again (the
  // fixture's second reply); what it renders is that reply.
  const reads = events.map(e => e[1]).filter(u => u === '/api/network/ledger/revoke' || u === '/api/orgs/boatlore/hosts');
  assert.deepEqual(reads, ['/api/orgs/boatlore/hosts', '/api/network/ledger/revoke', '/api/orgs/boatlore/hosts']);
});
