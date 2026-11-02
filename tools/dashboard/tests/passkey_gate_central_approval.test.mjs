import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openPasskeyGateCentralApproval, passkeyReviewState, passkeyReview} from '../static/js/components/passkey-gate-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
// A first-use gate passkey (passkey_gate_enrollment): the operator sees where
// and from what it was registered, and the decision carries nothing.
let dom,calls,result;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let n=0;n<250&&!fn();n++)await tick();assert.ok(fn(),q('#result-title')?.textContent);}
const review={title:'Trust a new passkey',detail:'',host:'mirror.alice-x.serve.auto.network',
  user_agent:'Mozilla/5.0 (iPhone) Safari',match_code:'123 456',machine_label:'Home'};
const item=(actions=['granted','declined'])=>({id:'P',actions,safeReview:review});
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  calls=[];result={state:'pending'};
  global.fetch=async(url,options)=>{
    calls.push({url:String(url),options});
    const reply=body=>({ok:true,status:200,json:async()=>body});
    if(options?.method==='POST'){const b=JSON.parse(options.body);return reply({resolution:{outcome:b.outcome}});}
    return reply({review:{application_result:result}});
  };
});
test.afterEach(()=>{document.querySelector('[data-testid=approval-dialog]')?.remove();dom.window.close();});
const posts=()=>calls.filter(c=>c.options?.method==='POST').map(c=>JSON.parse(c.options.body));

test('the review names the address, the device and the match code',async()=>{
  await openPasskeyGateCentralApproval(item());
  const text=q('#review').textContent;
  assert.match(text,/mirror\.alice-x\.serve\.auto\.network/);assert.match(text,/123 456/);assert.match(text,/iPhone/);
});

test('approve records a Grant with an empty decision',async()=>{
  await openPasskeyGateCentralApproval(item());q('#primary').click();
  await until(()=>q('#result-title').textContent==='Passkey trusted');
  assert.deepEqual(posts(),[{outcome:'granted',decision:{}}]);
});

test('decline records a decline with an empty decision',async()=>{
  await openPasskeyGateCentralApproval(item());q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{outcome:'declined',decision:{}}]);
});

test('a passkey already trusted or gone offers no decision',async()=>{
  result={state:'trusted'};
  await openPasskeyGateCentralApproval(item());
  assert.equal(q('#primary').disabled,true);
  assert.match(q('#review-unavailable').textContent,/This passkey is trusted\./);
  assert.equal(passkeyReviewState({state:'gone'},['granted']),'This passkey is no longer waiting.');
  assert.equal(passkeyReviewState({state:'pending'},['granted']),'');
});

test('the member name from the server reaches the Account field',async()=>{
  const {review}=passkeyReview({host:'h.example',user_agent:'iPhone',match_code:'1',account_name:'Rowan Testerson'});
  assert.deepEqual(review.fields.find(f=>f.label==='Account'),{label:'Account',value:'Rowan Testerson'});
  assert.equal(passkeyReview({host:'h.example'}).review.fields.some(f=>f.label==='Account'),false);
});
