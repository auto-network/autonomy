import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openOrgJoinCentralApproval} from '../static/js/components/org-join-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
// Somebody asks to join (org_join_request): Central says who and leads to the
// members page; nothing is decided here.
let dom,calls,state,opened,closed;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
async function until(fn){for(let n=0;n<250&&!fn();n++)await new Promise(r=>setTimeout(r,10));assert.ok(fn());}
const item=()=>({id:'J',actions:['granted','declined'],safeReview:{name:'Sam',
  organization_name:'Boatlore Club',invited_by:'Alice',role:'member'}});
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  calls=[];opened=[];closed=0;state='waiting';
  window.AutonomyOrgSettings={open:(...a)=>opened.push(a)};
  global.fetch=async(url,options)=>{calls.push(options?.method||'GET');return{ok:true,status:200,json:async()=>({review:{application_result:state?{state,organization:'our-boats'}:null}})};};
});
test.afterEach(()=>{document.querySelector('[data-testid=approval-dialog]')?.remove();dom.window.close();});

test('it says who asks and who invited them',async()=>{
  await openOrgJoinCentralApproval(item());
  const text=q('#review').textContent+q('#title')?.textContent;
  for(const word of [/Sam wants to join/,/Boatlore Club/,/Alice/,/Member/])assert.match(text,word);
  assert.equal(q('#primary').textContent,'Look at it');
  // Carol was invited BY Alice; the request is Carol's own.
  assert.match(q('#review').textContent.replace(/\s+/g,' '),/Invited by ?Alice/);
  assert.match(q('#review').textContent.replace(/\s+/g,' '),/Requested by ?Sam/);
});

test('looking at it opens the members page under this computer\'s own name for it, and decides nothing',async()=>{
  await openOrgJoinCentralApproval(item(),{onClose:()=>{closed+=1;}});
  q('#primary').click();
  await until(()=>opened.length===1);
  assert.deepEqual(opened[0],['our-boats',{screen:'membership'}]);
  assert.equal(document.querySelector('[data-testid=approval-dialog]'),null);
  assert.equal(closed,1);
  assert.deepEqual(calls,['GET']);
});

test('a request settled elsewhere says so',async()=>{
  state='settled';
  await openOrgJoinCentralApproval(item());
  assert.equal(q('#primary').disabled,true);
  assert.match(q('#review-unavailable').textContent,/This request is settled\./);
});

test('an organization this computer does not have yet is named, not opened',async()=>{
  state='not-here';
  await openOrgJoinCentralApproval(item());
  assert.equal(q('#primary').disabled,true);
  assert.match(q('#review-unavailable').textContent,/This organization isn't on this computer yet\./);
});

test('without an answer about where it lies there is nothing to press',async()=>{
  state=null;
  await openOrgJoinCentralApproval(item());
  assert.equal(q('#primary').disabled,true);
  assert.match(q('#review-unavailable').textContent,/can't be opened right now\. Look on the organization's members page\./);
});
