import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');
import { mintPasswordArmor } from '../static/js/ceremony/root-factor-policy.js';
import { bytesToHex } from '../static/js/ceremony/primitives.js';
let dom, instance, factory, centralFactory, requests, signs, state, signouts, armor, rootPub, publicKey;
const q = selector => selector==='[data-testid=approval-dialog]'?document.querySelector(selector):document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(selector);
const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
async function until(fn) { for (let i = 0; i < 300 && !fn(); i++) await wait(10); assert.ok(fn(), 'expected visible state: '+q('#error')?.textContent+' / '+q('#result-title')?.textContent); }
function reply(data) { return { ok: true, json: async () => data }; }
test.before(async () => {
  const root = await crypto.subtle.generateKey('Ed25519', true, ['sign', 'verify']);
  publicKey = root.publicKey;
  const seed = new Uint8Array(await crypto.subtle.exportKey('pkcs8', root.privateKey)).slice(-32);
  rootPub = bytesToHex(new Uint8Array(await crypto.subtle.exportKey('raw', root.publicKey)));
  armor = await mintPasswordArmor({ rootSeed: seed, rootPub, password: 'pw', factorId: 'pw', iterations: 10000 }); seed.fill(0);
});
test.beforeEach(async () => {
  dom = new JSDOM('<body></body>', { url: 'https://example.test' });
  global.window = dom.window; global.document = dom.window.document;
  window.matchMedia = () => ({ matches: false });
  window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  window.HTMLCanvasElement.prototype.getContext = () => null;
  global.Alpine = { data: (_name, value) => { factory = value; } };
  requests = []; signs = []; signouts = 0;
  state = { signedIn: true, orgs: [{ org: 'org-uuid', live: true }] };
  window.AutonomyNetworkSession = {
    ready: async () => {}, state: () => state,
    signOnWithRootSeed: async () => { state = { signedIn: true, orgs: [{ org: 'org-uuid', live: true }] }; },
    signOut: async () => { signouts++; },
    _internals: { canonicalJson: JSON.stringify, bytesToHex },
  };
  window.AutonomyNetworkSigner = { signRegistryRequest: async (...args) => { signs.push(args); return { signed: 'existing-envelope' }; } };
  global.fetch = async (url, options) => {
    requests.push({ url, options });
    if (url === '/api/session/requester') return reply({ project: 'workspace', session_id: 'requester' });
    if (url === '/api/identity/status') return reply({ passkeys: [] });
    if (url === '/api/identity/personal') return reply({ armored_private_key: armor, root_pub: rootPub });
    if (url === '/api/identity/factor-policy') return reply({ armor_version: 3, factors: [{ factor_id: 'pw', label: 'Password' }] });
    if (url.endsWith('/decision')) return reply({ ok: true });
    if (url.endsWith('?wait=20')) return reply({ result: { execution: { ok: true } } });
    throw Error('Unexpected request ' + url);
  };
  await import('../static/js/pages/worktrees.js?test=' + Math.random());
  document.dispatchEvent(new window.Event('alpine:init'));
  instance = factory({});
});
test.afterEach(() => { instance?._sharedApprovalDialog?.dispose(); dom.window.close(); });
async function verifyPassword() {
  await until(() => q('#auth')?.hidden === false && !q('input[type=password]').disabled);
  const input = q('input[type=password]'); input.value = 'pw'; input.dispatchEvent(new window.Event('input'));
  q('.verify').click();
}
// null: not confirmed; here: stored on this machine; elsewhere: a session on
// another machine stores its own grant when the decision reaches it.
const DASHBOARD_RESULTS = { unconfirmed: null, here: { execution: { ok: true } },
  elsewhere: { approved: true, state: 'elsewhere' } };
for (const [label, result] of Object.entries(DASHBOARD_RESULTS)) {
  const applied = result !== null;
  test('Central exact grant signing and application result=' + label, async () => {
    await import('../static/js/components/central-attention.js?test=' + Math.random());
    centralFactory ||= window.centralAttentionSurface;
    instance = centralFactory(); instance.refresh = async () => {};
    const rootFetch = global.fetch;
    let decision;
    global.fetch = async (url, options) => {
      if (url.endsWith('/approval-decision')) {
        decision = JSON.parse(options.body); return reply({ resolution: { outcome: 'granted' } });
      }
      if (url.startsWith('/api/attention/items/')) return reply({ review: { application_result: result } });
      return rootFetch(url, options);
    };
    const grant = { v: 1, nonce: 'fixed-server-nonce', grantee: 'frozen-scope-bound-requester-hash', scope: ['dashboard'], expires_at: 1900000000 };
    await instance.openDashboardApproval({ id: 'attention-1', requester: {href:'/session/workspace/requester',byline:'Workspace'}, safeReview: { grant, requester_label: 'Release', expires_at: grant.expires_at }, actions: ['granted', 'declined'] });
    assert.equal(q('#requester-link').getAttribute('href'),'/session/workspace/requester');
    // The requesting session's label reaches the Session field.
    assert.match(q('#fields').textContent, /SessionRelease/);
    q('#primary').click(); await verifyPassword();
    await until(() => !q('#result').hidden && !q('.result-mark').classList.contains('working'));
    assert.equal(q('.result-mark').classList.contains('failed'), !applied);
    assert.deepEqual(decision.decision.grant, grant);
    assert.equal(decision.outcome, 'granted');
    const input = new TextEncoder().encode('autonomy.identity.dashboard-access-grant.v1\n' + JSON.stringify(grant));
    assert.equal(await crypto.subtle.verify('Ed25519', publicKey, Buffer.from(decision.decision.signature, 'hex'), input), true);
  });
}

test('Central exact-ID opener ignores a session switch during either review read', async () => {
  await import('../static/js/components/central-attention.js?test=' + Math.random());
  for(const deferredRead of [1,2]) {
    instance = (centralFactory || window.centralAttentionSurface)();
    let current = true, reads = 0, finish, opened = 0;
    instance.openDashboardApproval = async () => {opened++};
    const payload={item:{attention_id:'recipient-1',category:'approvals',application:{scope:'dashboard'},
      attention_state:'needs_attention',open:{renderer_id:'approval.dashboard_access.review'}},
      review:{safe_review:{},actions:['granted']}};
    global.fetch=async url=>{
      assert.equal(url,'/api/attention/items/recipient-1');
      if(++reads===deferredRead) await new Promise(resolve=>finish=resolve);
      return reply(payload);
    };
    const opening=instance.openApprovalById('recipient-1',{isCurrent:()=>current});
    await until(()=>!!finish); current=false;finish();
    assert.equal(await opening,false);assert.equal(opened,0);
  }
});

