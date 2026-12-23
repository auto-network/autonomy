import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openOrgCreateCentralApproval, orgCreateReviewState} from '../static/js/components/org-create-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
// The 1.5s green-Authorize cancel window is exercised in approval_dialog.test.mjs.
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
let mayRegister,dom,calls,result,order,ceremony,afterGrant,existsHere;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let n=0;n<250&&!fn();n++)await tick();assert.ok(fn(),q('#result-title')?.textContent+' / '+q('#error')?.textContent);}
const ORG_ID='0190a1b2-c3d4-7e5f-8a9b-0c1d2e3f4a5b';
const review={title:'Create an organization',detail:'',requester_label:'auto-1014-021716 · Idea board',
  name:'Ember',slug:'ember',type:'shared',org_id:ORG_ID,identity:{name:'Ember',color:'#2D7DD2'}};
const item=(actions=['granted','declined'])=>({id:'C',actions,safeReview:review});
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  mayRegister=true;window.AutonomyRegistry={saidYes:async()=>mayRegister};
  calls=[];order=[];result=null;afterGrant={state:'awaiting'};existsHere=false;
  global.fetch=async(url,options)=>{
    calls.push({url:String(url),options});
    const reply=body=>({ok:true,status:200,json:async()=>body});
    if(String(url).startsWith('/api/session/'))return reply({project:'personal-idea-board',session_id:'auto-1014-021716'});
    if(String(url).startsWith('/api/orgs/'))return existsHere?reply({org:{slug:'ember'}}):{ok:false,status:404,json:async()=>({error:'not found'})};
    if(options?.method==='POST'){const b=JSON.parse(options.body);order.push('decision:'+b.outcome);if(b.outcome==='granted')result=afterGrant;return reply({resolution:{outcome:b.outcome}});}
    return reply({review:{application_result:result}});
  };
  ceremony={
    createOrganization:async(args)=>{
      order.push('create');ceremony.args=args;
      await args.openRoot({});
      return {org:{id:ORG_ID,slug:'ember'},founded:{},setup:null};
    },
    openRoot:async(args)=>{order.push('openRoot');ceremony.rootArgs=args;return {seed:new Uint8Array(32)};},
  };
});
test.afterEach(()=>{document.querySelector('[data-testid=approval-dialog]')?.remove();dom.window.close();});
const posts=()=>calls.filter(c=>c.options?.method==='POST').map(c=>JSON.parse(c.options.body));

test('the requested name reaches the Name field',async()=>{
  await openOrgCreateCentralApproval(item(),{ceremony});
  assert.equal(q('#requester-name').textContent,'auto-1014-021716 · Idea board');
  assert.equal(q('#requester-link').getAttribute('href'),'/session/personal-idea-board/auto-1014-021716');
  assert.equal(q('#fields .value').textContent,'Ember');
  assert.deepEqual(order,[],'opening the review decides and creates nothing');
});

test('authorize records the Grant first, then runs the one creation path with the frozen request',async()=>{
  await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
  await until(()=>!q('#result').hidden&&!q('.result-mark').classList.contains('working'));
  assert.equal(q('.result-mark').classList.contains('failed'),false);
  assert.deepEqual(order,['openRoot','decision:granted','create']);
  assert.deepEqual(posts(),[{outcome:'granted',decision:{}}]);
  const a=ceremony.args;
  assert.equal(a.slug,'ember');assert.equal(a.type,'shared');assert.equal(a.orgId,ORG_ID);
  assert.deepEqual(a.identity,{name:'Ember',color:'#2D7DD2'});
  assert.equal(a.approvalId,'C');
});

test('a creation that fails after the Grant is shown to the operator',async()=>{
  let fail=true;const create=ceremony.createOrganization;
  ceremony.createOrganization=async(args)=>{if(fail){order.push('create-failed');throw new Error('registry unreachable');}return create(args);};
  await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
  await until(()=>/registry unreachable/.test(q('#result-copy')?.textContent||''));
  assert.deepEqual(order,['openRoot','decision:granted','create-failed']);
});

test('a Grant recorded first on another machine creates nothing here',async()=>{
  afterGrant={state:'elsewhere'};
  await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
  await until(()=>/another machine/.test(q('#result-copy')?.textContent||''));
  assert.deepEqual(order,['openRoot','decision:granted']);
});

// Live, 2026-11-20 (the org_invite dialog, whose order this one shares): a
// Grant recorded before an unlock the operator closed left a resolved
// approval with nothing done. The unlock now comes first.
test('an unlock cancelled after Approve records nothing and creates nothing',async()=>{
  ceremony.openRoot=async()=>{order.push('openRoot');return null;};
  await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
  // Settled: the unlock was attempted and the dialog is back at its primary label.
  await until(()=>order.includes('openRoot')&&q('#primary').textContent.trim()==='Approve');
  assert.deepEqual(order,['openRoot']);
  assert.deepEqual(posts(),[]);
});

test('an approval granted elsewhere offers nothing to authorize',async()=>{
  result={state:'elsewhere'};
  await openOrgCreateCentralApproval(item([]),{ceremony});
  assert.equal(q('#primary').disabled,true);
  assert.match(q('#review-unavailable').textContent,/another machine/);
});

test('a name taken on this machine is said before deciding, and can only be declined',async()=>{
  existsHere=true;
  await openOrgCreateCentralApproval(item(),{ceremony});
  assert.equal(q('#primary').disabled,true);
  assert.match(q('#review-unavailable').textContent,/already exists on this machine/);
  q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{outcome:'declined',decision:{}}]);
});

test('decline records a decline and creates nothing',async()=>{
  await openOrgCreateCentralApproval(item(),{ceremony});q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{outcome:'declined',decision:{}}]);
  assert.ok(!order.includes('create'));
});

test('states: founded is final, granted-but-not-founded can be created again',async()=>{
  assert.equal(orgCreateReviewState({state:'founded'},[],null).unavailable,'Created.');
  assert.equal(orgCreateReviewState({state:'awaiting'},[],{outcome:'granted'}).unavailable,'');
  assert.equal(orgCreateReviewState(null,[],{outcome:'declined'}).unavailable,'This request is no longer available.');
  assert.equal(orgCreateReviewState(null,['granted','declined'],null).unavailable,'');
  result={state:'founded'};
  await openOrgCreateCentralApproval(item([]),{ceremony});
  assert.equal(q('#primary').disabled,true);
});

// auto-awyxd (c): every step that did not finish is named, and a founding
// that registered but stopped is resumed by the next Authorize with the root
// that registered it.
test('a founding that stopped after registration names what was done and what failed, and resumes',async()=>{
  const kept={done:new Set(['registry','store'])};
  let attempt=0;const create=ceremony.createOrganization;
  ceremony.createOrganization=async(args)=>{
    attempt+=1;ceremony.resumes=(ceremony.resumes||[]).concat([args.resume||null]);
    if(attempt===1){const e=new Error('sealed-key: disk');e.founding=kept;
      e.progress={succeeded:['registry','store'],failed:{step:'sealed-key',error:'sealed-key: disk'}};throw e;}
    return create(args);
  };
  await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
  await until(()=>/stopped at sealed-key: disk/.test(q('#result-copy')?.textContent||''));
  assert.match(q('#result-copy').textContent,/Done: registry, store/);
  document.querySelector('[data-testid=approval-dialog]')?.remove();
  result={state:'awaiting'};
  await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
  await until(()=>!q('#result').hidden&&!q('.result-mark').classList.contains('working'));
  assert.deepEqual(ceremony.resumes,[null,kept]);
});

test('set-up steps that did not finish after a complete founding are named',async()=>{
  ceremony.createOrganization=async(args)=>{await args.openRoot({});
    return {org:{id:ORG_ID,slug:'ember'},founded:{},
      setup:{ready:false,failed:[{org:'ember',step:'serve-cert',error:'refused'}]}};};
  await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
  await until(()=>/serve-cert \(refused\)/.test(q('#result-copy')?.textContent||''));
  assert.match(q('#result-copy').textContent,/Organization created, but these set-up steps did not finish/);
});

test('it is registered as well only for someone who said yes before',async()=>{
  for(const yes of [true,false]){
    mayRegister=yes;
    await openOrgCreateCentralApproval(item(),{ceremony});q('#primary').click();
    await until(()=>ceremony.args);
    assert.equal(ceremony.args.register,yes);ceremony.args=null;
    document.querySelector('[data-testid=approval-dialog]')?.remove();result=null;
  }
});
