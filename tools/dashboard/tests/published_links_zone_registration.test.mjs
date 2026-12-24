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
