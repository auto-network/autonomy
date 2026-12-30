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

// A request stays on the computer that answered the newcomer: the dialog shows
// it on every computer of the inviter, and approves it where it lies.
test('a request on the person\'s other computer is shown here and approved there', async (t) => {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const window = dom.window;
  let page;
  const HOME = 'a'.repeat(64);
  const posts = [];
  let admitted = false;
  let asked = null;
  window.AutonomyOrgSettings = { register: definition => { page = definition; } };
  window.AutonomyMembershipTestHooks = {
    openRoot: (said) => { asked = said; return { seed: new Uint8Array(32).fill(7), rootPub: 'root-pub' }; },
    claim: {
      signClaimApproval: async () => ({ approval: 'signed' }),
      signAdmission: async () => ({ wire: 'admission-wire' }),
      submitAdmission: async ({ context }) => {
        await context.transport.fetch('/api/network/ledger/admission', { method: 'POST', headers: { 'X-Graph-Org': 'boatlore' } });
        admitted = true;
        return { status: 'admitted' };
      },
    },
    securedLayer: { reconcileAudiences: async () => {} },
  };
  const theirs = { ...CLAIM, introduction: { display_name: 'Sam' }, submitted_at: Date.now() };
  window.fetch = async (url, options = {}) => {
    if (options.method === 'POST') posts.push([url, options.headers['X-Autonomy-Machine']]);
    if (url === '/api/orgs/boatlore/membership') return reply(200, { ...VIEW, pending_claims: [] });
    if (url === '/api/orgs/boatlore/join-requests/elsewhere') {
      return reply(200, { machines: [
        { machine_pub: HOME, label: 'Home', reachable: true, genesis_id: 'genesis-1', requests: admitted ? [] : [theirs] },
        { machine_pub: 'b'.repeat(64), label: 'Laptop', reachable: false, genesis_id: null, requests: [] },
        { machine_pub: 'd'.repeat(64), label: 'd'.repeat(12), reachable: false, genesis_id: null, requests: [] },
        { machine_pub: 'e'.repeat(64), label: 'e'.repeat(12), reachable: false, genesis_id: null, requests: [] },
        { machine_pub: 'c'.repeat(64), label: 'Old', reachable: true, genesis_id: 'another', requests: [{ ...theirs, claim_key: 'x' }] },
      ] });
    }
    if (url === '/api/network/ledger/claim/ck/approval') return reply(200, { status: 'ready', admission: { parents: [] } });
    if (url === '/api/network/ledger/admission') return reply(200, {});
    if (url === '/api/orgs') return reply(200, { orgs: [] });
    throw new Error('Unexpected request ' + (options.method || 'GET') + ' ' + url);
  };
  window.eval(URL_SOURCE);
  window.eval(SOURCE);
  const root = await page.render('boatlore');
  window.document.body.append(root);
  const until = async (ok) => { for (let i = 0; i < 200 && !ok(); i++) await new Promise(r => setTimeout(r, 5)); assert.ok(ok(), root.textContent); };
  // The page opens on it by itself, once.
  await until(() => root.querySelectorAll('[data-claim]').length === 1);
  assert.match(root.querySelector('[data-claim]').textContent, /Sam/);
  // Approved from anywhere, so where it lies isn't said: at a laptop's width
  // the line was cut off just there. A computer that's silent has its own line.
  assert.doesNotMatch(root.querySelector('[data-claim]').textContent, /Home/);
  // One without a name is never called by its id.
  assert.deepEqual([...root.querySelectorAll('[data-silent-machine]')].map(p => p.textContent), [
    'Laptop isn’t connected. A request may be waiting there. Turn it on and sign in to Autonomy.',
    'Another of your computers isn’t connected. A request may be waiting there. Turn it on and sign in to Autonomy.']);
  assert.doesNotMatch(root.textContent, /dddddddddddd|eeeeeeeeeeee/);
  assert.equal(page.count().text, 1);
  assert.match(root.textContent, /To turn somebody down, deactivate the invitation they came with./);
  // What the newcomer gets is said before the tap and once more in the dialog.
  const gets = root.querySelector('[data-what-they-get]').textContent;
  assert.equal(gets, 'They get a copy of this organization\u2019s notes with their files, its documents, workspaces and settings. What\u2019s said in a session stays with the person who started it.');
  root.querySelector('[data-action="approve"]').click();
  await until(() => /· Approved/.test(root.textContent));
  assert.equal(asked.detail, gets);
  assert.deepEqual(posts, [['/api/network/ledger/claim/ck/approval', HOME], ['/api/network/ledger/admission', HOME]]);
});

// This computer can know events the one holding the request hasn't heard of:
// nothing it signs or sends names them.
test('an approval names no ledger position, the admission only the other computer\'s', async () => {
  const claim = await import('../static/js/ceremony/claim.js');
  const at = (heads) => ({ transport: { fetch: async () => {} }, orgSlug: 'boatlore',
    genesisId: '1'.repeat(64), heads, maxHlc: [1, 0] });
  const ahead = at(['a'.repeat(64)]), theirs = at(['b'.repeat(64)]);
  const seed = () => new Uint8Array(32).fill(7);
  const who = { inviteRef: '2'.repeat(64), personaPub: '3'.repeat(64) };
  const here = await claim.signClaimApproval({ context: ahead, personalRootSeed: seed(), ...who });
  const there = await claim.signClaimApproval({ context: theirs, personalRootSeed: seed(), ...who });
  assert.deepEqual(here, there);
  assert.deepEqual(Object.keys(here).sort(), ['key', 'sig']);
  const { event } = await claim.signAdmission({ context: ahead, personalRootSeed: seed(),
    admission: { claim: 'wire', approvals: [here], parents: theirs.heads } });
  assert.deepEqual(event.parents, theirs.heads);
});

// Something is written on the computer that holds the request between its
// answer and the admission: asked again in the same unlock, at most twice.
for (const [stale, ends] of [[2, 'admitted'], [9, 'said']]) {
  test(`the ledger moves on ${stale} times while letting somebody in: ${ends}`, async (t) => {
    const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
    t.after(() => dom.window.close());
    const window = dom.window;
    let page, unlocks = 0, approvals = 0, admissions = 0, done = false;
    window.AutonomyOrgSettings = { register: definition => { page = definition; } };
    window.AutonomyMembershipTestHooks = {
      openRoot: () => { unlocks += 1; return { seed: new Uint8Array(32).fill(7), rootPub: 'root-pub' }; },
      claim: {
        signClaimApproval: async () => ({ approval: 'signed' }),
        signAdmission: async ({ admission, personalRootSeed }) => { assert.equal(personalRootSeed[0], 7); return { wire: String(admission.parents) }; },
        submitAdmission: async ({ wire }) => {
          admissions += 1;
          assert.equal(wire, 'head-' + admissions); // over the newest answer
          if (admissions <= stale) throw Object.assign(new Error('admission submit failed with 409: {}'), { body: { status: 'rejected', reason: 'stale-heads' } });
          done = true;
          return { status: 'admitted' };
        },
      },
      securedLayer: { reconcileAudiences: async () => {} },
    };
    window.fetch = async (url) => {
      if (url === '/api/orgs/boatlore/membership') return reply(200, { ...VIEW, pending_claims: done ? [] : [{ ...CLAIM, ready: approvals > 0 }] });
      if (url.endsWith('/join-requests/elsewhere')) return reply(200, { machines: [] });
      if (url.endsWith('/claim/ck/approval')) { approvals += 1; return reply(200, { status: 'ready', admission: { parents: ['head-' + approvals] } }); }
      if (url === '/api/orgs') return reply(200, { orgs: [] });
      throw new Error('Unexpected request ' + url);
    };
    window.eval(URL_SOURCE);
    window.eval(SOURCE);
    const root = await page.render('boatlore');
    window.document.body.append(root);
    const until = async (ok) => { for (let i = 0; i < 200 && !ok(); i++) await new Promise(r => setTimeout(r, 5)); assert.ok(ok(), root.textContent); };
    root.querySelector('[data-action="approve"]').click();
    if (ends === 'admitted') await until(() => done && !root.querySelector('[data-claim]'));
    else {
      await until(() => /Something else changed there just now. Approve again./.test(root.textContent));
      // Approved but not in: the button is still there to do it.
      const again = await page.render('boatlore');
      assert.match(again.textContent, /Approved, but not let in yet/);
      assert.ok(again.querySelector('[data-action="approve"]'));
    }
    assert.deepEqual([unlocks, approvals, admissions], [1, 3, 3]);
  });
}

// A count on the Membership entry, before anybody
// opens it, of the requests on ALL their computers.
test('the Membership entry counts the requests waiting on every computer', async (t) => {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const window = dom.window;
  window.matchMedia = () => ({ matches: false });
  const theirs = { ...CLAIM, claim_key: 'other', persona_pub: 'q'.repeat(64) };
  window.fetch = async (url) => {
    if (url === '/api/orgs/boatlore/membership') return reply(200, VIEW);
    if (url === '/api/orgs/boatlore/join-requests/elsewhere') {
      return reply(200, { machines: [{ machine_pub: 'a', label: 'Home', reachable: true, genesis_id: 'genesis-1', requests: [CLAIM, theirs] }] });
    }
    return reply(200, {});
  };
  window.eval(readFileSync(new URL('../static/js/org-settings.js', import.meta.url), 'utf8'));
  window.eval(URL_SOURCE);
  window.eval(SOURCE);
  window.AutonomyOrgSettings.open('boatlore');
  const badge = () => window.document.querySelector('[data-testid="orgset-count-membership"]');
  for (let i = 0; i < 200 && badge().textContent !== '2'; i++) await new Promise(r => setTimeout(r, 5));
  assert.equal(badge().textContent, '2');
  assert.match(badge().className, /orgset-count-blocking/);
  assert.notEqual(window.document.querySelector('[data-testid="orgset-rail-membership"]').getAttribute('aria-current'), 'true');
});
