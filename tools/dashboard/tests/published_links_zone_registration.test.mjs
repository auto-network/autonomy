import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import {createRequire} from 'node:module';
const {JSDOM} = createRequire(import.meta.url)('jsdom');
// A domain belongs to a registered organization: Verify asks for that first.
const SOURCE = fs.readFileSync(new URL('../static/js/published-links.js', import.meta.url), 'utf8');
let dom, page, claims, asked, listing;
const tick = () => new Promise((r) => setTimeout(r, 5));
const until = async (ready) => { for (let n = 0; n < 100 && !ready(); n++) await tick(); assert.ok(ready()); };
const reply = (status, body) => ({ok: status < 400, status, json: async () => body});
test.beforeEach(async () => {
  dom = new JSDOM('<body></body>', {url: 'https://example.test/'});
  global.window = dom.window; global.document = dom.window.document;
  claims = []; asked = []; listing = {zones: []};
  global.fetch = async (url, options = {}) => {
    if (url === '/api/network/serve-zones') { asked.push(JSON.parse(options.body)); return claims.shift()(); }
    return reply(200, listing);
  };
  window.AutonomyOrgSettings = {register: (p) => { page = p; }, close() {}};
  (0, eval)(SOURCE);
  document.body.append(await page.render('acme', {}));
});
test.afterEach(() => dom.window.close());

for (const [name, answer] of [['registered now', true], ['Not now', false], ['the question fails', null]]) {
  test(`a new domain asks for the registration first: ${name}`, async () => {
    const offers = [];
    window.AutonomyRegistry = {ensureOrganization: async (o) => {
      offers.push(o);
      assert.equal(asked.length, 0, 'before anything is claimed');
      if (answer === null) throw new Error('Try again in a moment.');
      return answer;
    }};
    claims.push(() => reply(200, {zone: {zone: 'new.example.com'}}));
    document.querySelector('[data-zone-add] [data-action="zone-add"]').click();
    document.querySelector('[data-zone-add] [data-field="zone"]').value = 'new.example.com';
    document.querySelector('[data-zone-add] [data-action="zone-claim"]').click();
    const said = () => document.querySelector('[data-zone-add] [data-role="status"]').textContent;
    await until(() => offers.length === 1 && !/Verifying/.test(said()));
    assert.deepEqual(offers, [{org: 'acme', reason: 'link'}]);
    assert.equal(asked.length, answer ? 1 : 0);
    if (answer === false) {
      assert.equal(said(), '');
      assert.equal(document.querySelector('[data-zone-add] [data-field="zone"]').value, 'new.example.com');
    }
    if (answer === null) assert.match(said(), /Try again in a moment/);
  });
}

const form = () => document.querySelector('[data-zone-add]');
const entries = () => [...form().querySelectorAll('[data-role="delegation"] [data-copy]')].map((b) => b.dataset.copy);
const type = (zone) => { const f = form().querySelector('[data-field="zone"]'); f.value = zone; f.dispatchEvent(new window.Event('input', {bubbles: true})); };

test('before the registration there is nothing to copy, then the true records at once', async () => {
  let registered;
  window.AutonomyRegistry = {ensureOrganization: () => new Promise((done) => { registered = done; })};
  claims.push(() => reply(422, {error: 'zone_unverified', detail: 'x does not delegate'}));
  form().querySelector('[data-action="zone-add"]').click();
  const nothing = () => {
    assert.deepEqual(entries(), []);
    assert.doesNotMatch(form().textContent, /organization id|\.ns1\.|\.ns2\./);
    assert.match(form().textContent, /Press Verify to get the two records for your DNS provider\./);
  };
  nothing();
  type('shed.example.com');
  nothing();
  form().querySelector('[data-action="zone-claim"]').click();
  await until(() => registered);
  listing = {zones: [], org_uuid: 'uuid-1'};
  registered(true);
  await until(() => /isn’t|not pointing/.test(form().querySelector('[data-role="status"]').textContent));
  assert.ok(entries().includes('uuid-1.ns1.auto.network') && entries().includes('uuid-1.ns2.auto.network'), entries().join());
  assert.equal(form().querySelector('[data-field="zone"]').value, 'shed.example.com');
  assert.doesNotMatch(form().querySelector('[data-role="status"]').textContent, /below|above/);
});

test('an id that can’t be read gives no records either', async () => {
  window.AutonomyRegistry = {ensureOrganization: async () => { listing = {zones: []}; return true; }};
  claims.push(() => reply(503, {error: 'serving_unavailable'}));
  form().querySelector('[data-action="zone-add"]').click();
  type('shed.example.com');
  form().querySelector('[data-action="zone-claim"]').click();
  await until(() => /not connected to the network/.test(form().textContent));
  assert.deepEqual(entries(), []);
  assert.match(form().textContent, /The records can’t be shown right now\. Try again in a minute\./);
});

test('the records can still be copied after the domain was typed', async () => {
  listing = {zones: [], org_uuid: 'uuid-1'};
  document.body.replaceChildren(await page.render('acme', {}));
  const copied = [];
  Object.defineProperty(globalThis, 'navigator', {configurable: true, value: {clipboard: {writeText: async (text) => { copied.push(text); }}}});
  form().querySelector('[data-action="zone-add"]').click();
  type('shed.example.com');
  for (const button of form().querySelectorAll('[data-role="delegation"] [data-copy]')) button.click();
  await tick();
  assert.deepEqual(copied, entries());
  assert.ok(copied.includes('uuid-1.ns1.auto.network'));
});

test('in one\'s own area it asks the same about the person', async () => {
  const offers = [];
  window.AutonomyRegistry = {ensureOrganization: async (o) => { offers.push(o); listing = {zones: [], org_uuid: 'uuid-1'}; return true; }};
  document.body.replaceChildren(await page.render('personal', {}));
  claims.push(() => reply(422, {error: 'zone_unverified', detail: 'x does not delegate'}));
  form().querySelector('[data-action="zone-add"]').click();
  type('shed.example.com');
  form().querySelector('[data-action="zone-claim"]').click();
  await until(() => /not pointing/.test(form().textContent));
  assert.deepEqual(offers, [{org: 'personal', reason: 'link'}]);
  assert.ok(entries().includes('uuid-1.ns1.auto.network'));
});
