import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openSharedFolderCommitCentralApproval, sharedFolderCommitFacts, megabytes} from '../static/js/components/shared-folder-commit-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
let dom,calls;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let n=0;n<250&&!fn();n++)await tick();assert.ok(fn(),q('#result-title')?.textContent);}
const review={title:'Commit a large change to a shared folder',requester_label:'auto-1105-120000 · Librarian',
  org:'acme',folder:'librarian-db',session:'auto-1105-120000',commit_id:'c-1',parent_generation:4,new_generation:5,
  commit_bytes:431000000,limit_bytes:100000000,folder_bytes:4000000000,changed_files:3,deleted_files:1,
  files:['graph.db','a.txt','b.txt']};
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

test('the facts are the measured size against the limit, the generations and the files',()=>{
  assert.equal(megabytes(431000000),'431.0 MB');
  const facts=Object.fromEntries(sharedFolderCommitFacts(review));
  assert.equal(facts.Folder,'librarian-db');
  assert.equal(facts.Generation,'4 → 5');
  assert.equal(facts.Sends,'431.0 MB (limit 100.0 MB)');
  assert.equal(facts['Files changed'],'3 · 1 removed');
  assert.equal(facts.Changed,'graph.db, a.txt, b.txt');
});

test('granting posts an empty decision',async()=>{
  await openSharedFolderCommitCentralApproval(item());
  assert.match(q('#facts').textContent,/Sends431\.0 MB \(limit 100\.0 MB\)/);
  q('#primary').click();
  await until(()=>q('#result-title').textContent==='Commit approved');
  assert.deepEqual(posts(),[{outcome:'granted',decision:{}}]);
});

test('declining posts declined',async()=>{
  await openSharedFolderCommitCentralApproval(item());q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{outcome:'declined',decision:{}}]);
});
