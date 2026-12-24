import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openWorkspaceReachCentralApproval, workspaceReachWords, getsOf} from '../static/js/components/workspace-reach-central-approval.js';
import {setCachedConfirmDelayForTest} from '../static/js/components/approval-experiment.js';
setCachedConfirmDelayForTest(1);
const {JSDOM}=createRequire(import.meta.url)('jsdom');
let dom,calls;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const all=s=>[...document.querySelector('[data-testid=approval-dialog]').shadowRoot.querySelectorAll(s)];
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let n=0;n<250&&!fn();n++)await tick();assert.ok(fn(),q('#result-title')?.textContent);}
const goose={org:'acme',org_name:'Acme',workspace:'goose',name:'goose',has:['all-rights']};
const money={org:'personal',org_name:'Personal',workspace:'money',name:'Money',has:['network']};
const single={workspaces:[goose],first:false,machine:'SJC',machines:['Home']};
const list={workspaces:[money,goose],first:true,machine:'SJC',machines:['Home']};
const item=(review,actions=['granted','declined'])=>({id:'C',actions,safeReview:review});
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  calls=[];
  global.fetch=async(url,options)=>{calls.push({url:String(url),options});const b=options?.body?JSON.parse(options.body):{};
    return {ok:true,status:200,json:async()=>({resolution:{outcome:b.outcome}})};};
});
test.afterEach(()=>{document.querySelector('[data-testid=approval-dialog]')?.remove();dom.window.close();});
const posts=()=>calls.filter(c=>c.options?.method==='POST').map(c=>JSON.parse(c.options.body));

test('the words name the workspace, what it reaches, who gets there and where it counts',()=>{
  const w=workspaceReachWords(single);
  assert.equal(w.title,'May goose (Acme) have full rights on this computer?');
  assert.match(w.intro,/They can reach everything on this computer, your keys/);
  assert.equal(w.effect,'Any session of Acme that can start this workspace can use these rights. It counts for SJC and Home until these rights, its image or its start script change.');
  assert.doesNotMatch(workspaceReachWords({...single,machines:[]}).effect,/SJC|Home/);
  const network=workspaceReachWords({...single,workspaces:[money]});
  assert.doesNotMatch(network.title+network.intro,/full rights|your keys/);
  assert.match(network.intro,/network/);assert.equal(network.title,'May Money (Personal) have more rights on this computer?');
  assert.equal(getsOf({has:['all-rights','network','variable:TOKEN']}),'Docker of its own and this computer’s network and TOKEN');
});

const mail={org:'acme',org_name:'Acme',workspace:'@mailbox',name:'Mail',has:['mailbox:mail.password@imap.example.com:993','mailbox:mail.password@smtp.example.com:465']};
test('a key, a folder and mail servers are named one by one',async()=>{
  assert.equal(getsOf({has:['key:grok.api-key','folder:/srv/<b>files</b>']}),'One of your own keys: grok.api-key and the folder /srv/<b>files</b> of this computer');
  assert.equal(getsOf(mail),'imap.example.com, smtp.example.com, with the password mail.password');
  assert.equal(getsOf({...mail,has:['mailbox:this-computer@h.example:993','mailbox:this-computer@h.example:465']}),'h.example:993, h.example:465, with this computer’s own password');
  const w=workspaceReachWords({...single,workspaces:[mail]});
  assert.equal(w.title,'May the mail of Acme use these servers?');
  assert.equal(w.effect,'Until you allow it, no mail is read or sent there. It counts for SJC and Home until a server or the password’s name changes.');
  await openWorkspaceReachCentralApproval(item({...list,workspaces:[mail,{...goose,has:['folder:/srv/<b>files</b>']}]}));
  assert.deepEqual(all('#fields .field').map(f=>f.textContent),
    ['Acme','gooseThe folder /srv/<b>files</b> of this computer','The mail of Acmeimap.example.com, smtp.example.com, with the password mail.password']);
  assert.ok(all('#fields b').every(b=>b.textContent!=='files'));
  assert.match(q('#title').textContent,/^May these 2 keep their rights/);assert.match(q('#effect').textContent,/Mail you leave out waits/);
});

test('one workspace is allowed by its name',async()=>{
  await openWorkspaceReachCentralApproval(item(single));
  assert.equal(q('#fields input'),null);
  q('#primary').click();await until(()=>q('#result-title').textContent==='Allowed');
  assert.deepEqual(posts(),[{outcome:'granted',decision:{allowed:['acme:goose']}}]);
});

test('the list has a ticked box each, full rights first, and only the ticked ones are allowed',async()=>{
  await openWorkspaceReachCentralApproval(item(list));
  assert.match(q('#title').textContent,/May these 2 workspaces keep their rights on your computers\?/);
  const boxes=all('#fields input[type=checkbox]');
  assert.deepEqual(boxes.map(b=>b.checked),[true,true]);
  assert.deepEqual(all('#fields .field').map(f=>f.textContent),
    ['Sessions with Docker of their own can reach everything on these computers, your keys and other sessions’ files too.',
     'Acme','gooseDocker of its own','Personal','MoneyThis computer’s network']);
  assert.match(q('#effect').textContent,/can’t start sessions until you allow them.*own network also reach.*It counts for SJC and Home\.$/);
  const tickAll=on=>boxes.forEach(b=>{b.checked=on;b.onchange();});
  tickAll(false);assert.equal(q('#primary').disabled,true);tickAll(true);assert.equal(q('#primary').disabled,false);
  boxes[1].checked=false;boxes[1].onchange();
  q('#primary').click();await until(()=>q('#result-title').textContent==='Allowed');
  assert.deepEqual(posts(),[{outcome:'granted',decision:{allowed:['acme:goose']}}]);
});

test('the network is spoken of only when somebody has it, and one computer isn’t several',()=>{
  const w=workspaceReachWords({...list,workspaces:[goose,{...goose,workspace:'b'}],machines:[]});
  assert.doesNotMatch(w.effect,/network|counts/);assert.match(w.lead,/on this computer,/);assert.match(w.title,/your computer\?/);
});

test('a no is a no to all of them',async()=>{
  await openWorkspaceReachCentralApproval(item(list));q('#secondary').click();q('#primary').click();
  await until(()=>q('#result-title').textContent==='Request declined');
  assert.deepEqual(posts(),[{outcome:'declined',decision:{}}]);
});

test('a list longer than the screen says how many are below',async()=>{
  window.requestAnimationFrame=f=>f();
  const rect=window.Element.prototype.getBoundingClientRect;let edge=100,at=0;
  window.Element.prototype.getBoundingClientRect=function(){return {top:this.matches('.buttons')?edge:this.matches('input')?[50,150][at++%2]:0};};
  await openWorkspaceReachCentralApproval(item(list));
  assert.equal(q('.below').textContent,'1 more below');assert.equal(q('.below').hidden,false);
  edge=500;q('.sheet').onscroll();assert.equal(q('.below').hidden,true);
  window.Element.prototype.getBoundingClientRect=rect;
});

test('a computer nobody has named is said to be that, at the start of a line and within one',async()=>{
  await openWorkspaceReachCentralApproval(item({...single,machine:'an unnamed computer'}));
  assert.match(q('.sheet').textContent,/An unnamed computer/);
  assert.match(q('#effect').textContent,/It counts for an unnamed computer and Home/);
});
