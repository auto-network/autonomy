import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openBranchFetchCentralApproval, branchFetchFacts} from '../static/js/components/branch-fetch-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
let dom,calls;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let n=0;n<250&&!fn();n++)await tick();assert.ok(fn(),q('#result-title')?.textContent);}
const review={title:'Read finished code from your other machines',requester_label:'auto-1105-120000 · Landing',
  org:'acme',repo:'autonomy',session:'auto-1105-120000'};
const item=(actions=['granted','declined'])=>({id:'C',actions,safeReview:review});
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  calls=[];
  global.fetch=async(url,options)=>{
    calls.push({url:String(url),options});
    const reply=body=>({ok:true,status:200,json:async()=>body});
    if(String(url).startsWith('/api/session/'))return reply({project:'acme-claude',session_id:'auto-1105-120000',org:{name:'Acme'}});
    if(options?.method==='POST'){const b=JSON.parse(options.body);return reply({resolution:{outcome:b.outcome}});}
    return reply({});
  };
});
test.afterEach(()=>{document.querySelector('[data-testid=approval-dialog]')?.remove();dom.window.close();});
const posts=()=>calls.filter(c=>c.options?.method==='POST').map(c=>JSON.parse(c.options.body));

test('the facts say what is read, that nothing changes, and when it ends',()=>{
  const facts=Object.fromEntries(branchFetchFacts(review));
  assert.equal(facts.Code,'autonomy');
  assert.match(facts.From,/acme/);
  assert.equal(facts['Can change it'],'No, read only');
  assert.match(facts.Ends,/With this session/);
});

test('granting posts an empty decision',async()=>{
  await openBranchFetchCentralApproval(item());
  q('#primary').click();
  await until(()=>q('#result-title').textContent==='Permission given');
  assert.deepEqual(posts(),[{outcome:'granted',decision:{}}]);
});

test('declining posts declined',async()=>{
  await openBranchFetchCentralApproval(item());q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{outcome:'declined',decision:{}}]);
});
