// auto-189ri: approving a join request runs the secured-layer reconcile in the
// same unlock, after the admission and before the root seed is zeroed
// (graph://52d41773-fb9 §7.2 flow 5).
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const SOURCE = readFileSync(new URL('../static/js/org-membership.js', import.meta.url), 'utf8');
const URL_SOURCE = readFileSync(new URL('../static/js/invitation-url.js', import.meta.url), 'utf8');
const CLAIM = { claim_key: 'ck', invite_ref: 'invite-1', persona_pub: 'p'.repeat(64) };
const VIEW = {
  founded: true, genesis_id: 'genesis-1', org_uuid: 'org-uuid-1', heads: [],
  members: [], invites: [], pending_claims: [CLAIM], viewer_persona: 'me',
  role_defs: [{ name: 'member', scope_set: [], claim_requires: 'admin-ack', version: 1 }],
};

const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });

test('an admission reconciles the secured layer in the same unlock, seed still open', async (t) => {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const window = dom.window;
  let page;
  const reconciled = [];
  window.AutonomyOrgSettings = { register: definition => { page = definition; } };
  window.AutonomyMembershipTestHooks = {
    openRoot: () => ({ seed: new Uint8Array(32).fill(7), rootPub: 'root-pub' }),
    claim: {
      signClaimApproval: async () => ({ approval: 'signed' }),
      signAdmission: async () => ({ wire: 'admission-wire' }),
      submitAdmission: async () => ({ status: 'admitted' }),
    },
    securedLayer: {
      reconcileAudiences: async ({ seed, org }) => { reconciled.push({ org, firstByte: seed[0] }); },
    },
  };
  window.fetch = async (url, options = {}) => {
    if (url === '/api/orgs/boatlore/membership') return reply(200, VIEW);
    if (url === '/api/orgs') return reply(200, { orgs: [] });
    if (url === '/api/network/ledger/claim/ck/approval') {
      return reply(200, { status: 'ready', admission: { parents: [] } });
    }
    throw new Error('Unexpected request ' + (options.method || 'GET') + ' ' + url);
  };
  window.eval(URL_SOURCE);
  window.eval(SOURCE);
  const root = await page.render('boatlore');
  window.document.body.append(root);
  root.querySelector('[data-tab="invites"]').click();
  root.querySelector('[data-action="approve"]').click();
  for (let i = 0; i < 200 && !reconciled.length; i++) await new Promise(r => setTimeout(r, 5));
  assert.deepEqual(JSON.parse(JSON.stringify(reconciled)), [{ org: 'boatlore', firstByte: 7 }]);
});
