import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openServePublishCentralApproval, servePublishReviewState, servePublishFacts} from '../static/js/components/serve-publish-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
// The 1.5s green-Authorize cancel window is exercised in approval_dialog.test.mjs.
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
let dom,calls,result;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let n=0;n<250&&!fn();n++)await tick();assert.ok(fn(),q('#result-title')?.textContent+' / '+q('#result-copy')?.textContent);}
const review={title:'Publish a link',detail:'',requester_label:'auto-1016-120000 · Demo app',machine_label:'Home',
  org:'acme',session:'auto-1016-120000',app_label:'demo',port:8000,access_mode:'public',
  hostname:'demo.jeremy-0123456789abcdef0123.serve.auto.network',origin:'https://demo.jeremy-0123456789abcdef0123.serve.auto.network',change:'create'};
const repoint={...review,change:'repoint',current_target:{kind:'session',session_id:'auto-1015-090000',machine_id:'aa',port:8000,access_mode:'personal'}};
const item=(safeReview=review,actions=['granted','declined'])=>({id:'C',actions,safeReview});
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  calls=[];result={state:'pending',machine_label:'Home'};
  global.fetch=async(url,options)=>{
    calls.push({url:String(url),options});
    const reply=body=>({ok:true,status:200,json:async()=>body});
    if(String(url).startsWith('/api/session/'))return reply({project:'acme-claude',session_id:'auto-1016-120000',org:{name:'Acme'}});
    if(options?.method==='POST'){const b=JSON.parse(options.body);return reply({resolution:{outcome:b.outcome}});}
    return reply({review:{application_result:result}});
  };
});
test.afterEach(()=>{document.querySelector('[data-testid=approval-dialog]')?.remove();dom.window.close();});
const posts=()=>calls.filter(c=>c.options?.method==='POST').map(c=>JSON.parse(c.options.body));

test('the review shows the address, the target, the access and that it is new',async()=>{
  await openServePublishCentralApproval(item());
  assert.equal(q('#title').textContent,'Publish this link?');
  assert.equal(q('#requester-kind').textContent,'Requested by');
  assert.equal(q('#requester-name').textContent,'auto-1016-120000 · Demo app');
  assert.equal(q('#requester-link').getAttribute('href'),'/session/acme-claude/auto-1016-120000');
  assert.equal(q('#requester-byline').textContent,'acme-claude');
  assert.match(q('#facts').textContent,/Addresshttps:\/\/demo\.jeremy-0123456789abcdef0123\.serve\.auto\.network/);
  assert.match(q('#facts').textContent,/Points atauto-1016-120000 · port 8000/);
  assert.match(q('#facts').textContent,/AccessPublic \(anyone with the address\)/);
  assert.match(q('#facts').textContent,/CurrentlyNot published/);
  assert.match(q('#consequence').textContent,/Anyone who knows the address/);
  assert.equal(q('#auth').hidden,true);
});

test('a re-point names where the link points today',async()=>{
  await openServePublishCentralApproval(item(repoint));
  assert.equal(q('#title').textContent,'Re-point this link?');
  assert.match(q('#facts').textContent,/Currently points atauto-1015-090000 · port 8000 · Only you \(personal passkey\)/);
  assert.deepEqual(servePublishFacts({...review,access_mode:'oidc',change:'widen'})[2],['Access','Organization members (OIDC)']);
  assert.deepEqual(servePublishFacts({...review,reserved:true})[3],['Currently','Name reserved, bound to nothing']);
});

test('allowing grants with an empty decision',async()=>{
  await openServePublishCentralApproval(item());q('#primary').click();
  await until(()=>q('#result-title').textContent==='Link approved');
  assert.deepEqual(posts(),[{outcome:'granted',decision:{}}]);
});

test('decline records a decline with an empty decision',async()=>{
  await openServePublishCentralApproval(item());q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{outcome:'declined',decision:{}}]);
});

test('elsewhere and publication states say so and offer no decision',async()=>{
  result={state:'elsewhere',machine_label:'Office NUC'};
  await openServePublishCentralApproval(item());
  assert.equal(q('#primary').disabled,true);
  assert.match(q('#review-unavailable').textContent,/Approved; Office NUC publishes it\./);
  assert.equal(servePublishReviewState({state:'awaiting_publication'},[],review).unavailable,'Approved; publishing.');
  assert.equal(servePublishReviewState({state:'applied',origin:'https://demo.example'},[],review).unavailable,'Published: https://demo.example.');
  assert.equal(servePublishReviewState({state:'failed',reason:'the link no longer points where it did'},[],review).unavailable,'Not published: the link no longer points where it did.');
  assert.equal(servePublishReviewState({state:'unknown'},[],review).unavailable,'Not published: publishing was interrupted.');
  assert.equal(servePublishReviewState(null,[],review).unavailable,'This request is no longer available.');
});
