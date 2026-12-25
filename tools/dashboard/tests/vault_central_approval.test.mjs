import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openVaultCentralApproval, vaultReviewState} from '../static/js/components/vault-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
// The 1.5s green-Authorize cancel window is exercised in approval_dialog.test.mjs.
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
let dom,calls,result,delivery;
const CEK='ab'.repeat(32);
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let n=0;n<300&&!fn();n++)await tick();assert.ok(fn());}
const item=(actions=['granted','declined'])=>({id:'attention-vault',actions,requester:{href:'/session/ws1/auto-1'},
  safeReview:{requester_label:'auto-1 · Signing a release',target:'autonomy:cosign-release-key',ttl_seconds:0,machine_label:'Home'}});
const opts={collect:async()=>({openers:[]}),openKey:async()=>CEK};
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  calls=[];result={state:'pending',machine_label:'Home'};
  delivery={status:200,body:{receipt:{release_id:'r1',delivery:'session-ramfs',path:'/run/secrets/cosign-release-key',ttl_seconds:0}}};
  global.fetch=async(url,options)=>{
    calls.push({url:String(url),options});
    const reply=(status,body)=>({ok:status<400,status,json:async()=>body});
    if(String(url).startsWith('/api/session/'))return reply(200,{project:'ws1',session_id:'auto-1',org:{name:'Autonomy Network',favicon:'/static/icon-192.png'}});
    if(String(url).endsWith('/vault-open-bootstrap'))return reply(200,{ceremony:{v:2},bundle:{generation:1}});
    if(String(url).endsWith('/vault-open-delivery'))return reply(delivery.status,delivery.body);
    if(options?.method==='POST'){const b=JSON.parse(options.body);return reply(200,{resolution:{outcome:b.outcome}});}
    return reply(200,{review:{application_result:result}});
  };
});
test.afterEach(()=>{document.querySelector('[data-testid=approval-dialog]')?.remove();dom.window.close();});
const posts=()=>calls.filter(c=>c.options?.method==='POST').map(c=>({url:c.url.replace('/api/attention/items/attention-vault',''),body:JSON.parse(c.options.body)}));

const field=label=>[...q('#fields').querySelectorAll('.field')].find(f=>f.querySelector('.label').textContent===label)?.querySelector('.value').textContent;

test('the secret, the session and the organization reach the fields, before any ceremony',async()=>{
  await openVaultCentralApproval(item(),opts);
  assert.equal(field('Secret'),'autonomy:cosign-release-key');
  assert.equal(field('Session'),'auto-1 · Signing a release');
  assert.equal(field('Organization'),'Autonomy Network');
  assert.ok(!calls.some(c=>c.url.endsWith('/vault-open-bootstrap')),'no ceremony material before Authorize');
});

test('the registry name of the secret is what the Secret field shows',async()=>{
  const named=item();named.safeReview={...named.safeReview,friendly_name:'Cosign release signing key'};
  await openVaultCentralApproval(named,opts);
  assert.equal(field('Secret'),'Cosign release signing key');
});

test('a lifetime reaches the effect sentence',async()=>{
  const timed=item();timed.safeReview={...timed.safeReview,ttl_seconds:7200};
  await openVaultCentralApproval(timed,opts);
  assert.match(q('#effect').textContent,/2 hours/);
});

test('Authorize records an empty Grant, then delivers the key once, and never puts the key in the decision',async()=>{
  await openVaultCentralApproval(item(),opts);
  q('#primary').click();
  await until(()=>!q('#result').hidden&&!q('.result-mark').classList.contains('working'));
  assert.deepEqual(posts(),[
    {url:'/approval-decision',body:{outcome:'granted',decision:{}}},
    {url:'/vault-open-delivery',body:{content_key:CEK}},
  ]);
  const decisionBody=calls.find(c=>c.url.endsWith('/approval-decision')).options.body;
  assert.ok(!decisionBody.includes(CEK));
});

test('requested on another machine: seals first, and the Grant carries only the sealed value',async()=>{
  result={state:'pending',machine_label:'Office NUC',seal:true};
  delivery={status:200,body:{sealed_value:'c2VhbGVk'}};
  await openVaultCentralApproval(item(),opts);
  assert.equal(q('#primary').disabled,false);
  q('#primary').click();
  await until(()=>!q('#result').hidden&&!q('.result-mark').classList.contains('working'));
  assert.deepEqual(posts(),[
    {url:'/vault-open-delivery',body:{content_key:CEK}},
    {url:'/approval-decision',body:{outcome:'granted',decision:{sealed_value:'c2VhbGVk'}}},
  ]);
  assert.ok(!calls.find(c=>c.url.endsWith('/approval-decision')).options.body.includes(CEK));
});

test('already approved: nothing to do on this machine',async()=>{
  result={state:'elsewhere',machine_label:'Office NUC'};
  await openVaultCentralApproval(item(),opts);
  assert.equal(q('#primary').disabled,true);
  assert.doesNotMatch(document.querySelector('[data-testid=approval-dialog]').shadowRoot.textContent,/Deliverable only from/);
});

test('awaiting delivery: Deliver repeats the ceremony and posts only the delivery',async()=>{
  result={state:'awaiting_delivery',machine_label:'Home'};
  await openVaultCentralApproval(item([]),opts);
  q('#primary').click();
  await until(()=>!q('#result').hidden&&!q('.result-mark').classList.contains('working'));
  assert.deepEqual(posts().map(p=>p.url),['/vault-open-delivery']);
});

test('a wrong key is reported in words and the Grant is not re-sent',async()=>{
  delivery={status:409,body:{error:'open_failed'}};
  await openVaultCentralApproval(item(),opts);
  q('#primary').click();
  await until(()=>q('#result-title').textContent==='Could not complete the request');
  assert.match(q('#result-copy').textContent,/could not be opened/);
  assert.equal(posts().filter(p=>p.url==='/approval-decision').length,1);
});

test('decline records a decline and opens nothing',async()=>{
  await openVaultCentralApproval(item(),opts);
  q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{url:'/approval-decision',body:{outcome:'declined',decision:{}}}]);
  assert.ok(!calls.some(c=>c.url.endsWith('/vault-open-bootstrap')));
});

test('state wording for every delivery state',()=>{
  assert.equal(vaultReviewState({state:'session_gone'},[]).unavailable,'Approved, but the session ended before delivery. It must ask again.');
  assert.equal(vaultReviewState({state:'delivery_failed'},[]).deliver,false);
  assert.equal(vaultReviewState(null,['granted']).unavailable,'');
  assert.equal(vaultReviewState(null,['declined']).unavailable,'This request is no longer available.');
});

test('for the shared browser no state says that a secret goes to the session',()=>{
  assert.equal(vaultReviewState({state:'delivered'},[],false,true).unavailable,'You allowed this already.');
  assert.equal(vaultReviewState({state:'delivered'},[]).unavailable,'The secret reached the session.');
  for(const state of ['delivered','delivery_failed','session_gone','elsewhere'])
    assert.doesNotMatch(vaultReviewState({state},[],false,true).unavailable,/secret/i,state);
});

test('a browser sign-in names the session, not a site or secret, and the session never receives it',async()=>{
  const browser=item();browser.safeReview={...browser.safeReview,target:'autonomy.vault.secured/S6f8NRUl',deliver_to:'browser',ttl_seconds:3600};
  await openVaultCentralApproval(browser,opts);
  const text=document.querySelector('[data-testid=approval-dialog]').shadowRoot.textContent;
  assert.equal(field('Session'),'auto-1 · Signing a release');
  assert.equal(field('Secret'),undefined);
  assert.equal(field('Site'),undefined);
  assert.doesNotMatch(text,/S6f8NRUl/);
  q('#primary').click();
  await until(()=>!q('#result').hidden&&!q('.result-mark').classList.contains('working'));
  assert.equal(q('.result-mark').classList.contains('failed'),false);
});

// auto-r2lpw.20: a dashboard-only audited secret, approved with a click.
const clickItem=()=>{const i=item();i.safeReview={...i.safeReview,mode:'click',friendly_name:'GitHub token'};return i;};
test('Approve on a click release grants with nothing and runs no ceremony',async()=>{
  let collected=0;
  await openVaultCentralApproval(clickItem(),{collect:async()=>{collected++;return {openers:[]};},
    openKey:async()=>CEK});
  q('#primary').click();
  await until(()=>!q('#result').hidden&&!q('.result-mark').classList.contains('working'));
  assert.deepEqual(posts(),[{url:'/approval-decision',body:{outcome:'granted',decision:{}}}]);
  assert.equal(collected,0);
  assert.ok(!calls.some(c=>/vault-open-(bootstrap|delivery)/.test(c.url)));
  assert.equal(q('.result-mark').classList.contains('failed'),false);
});

test('decline on a click release records a decline only',async()=>{
  await openVaultCentralApproval(clickItem(),opts);
  q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{url:'/approval-decision',body:{outcome:'declined',decision:{}}}]);
});
