import test from 'node:test';
import assert from 'node:assert/strict';
import {createRequire} from 'node:module';
import {openVaultSealApproval, releaseLabel} from '../static/js/components/vault-seal-approval.js';
const {JSDOM}=createRequire(import.meta.url)('jsdom');
let dom,calls,resolved,closed,dialog,depositStatus,depositBody;
const q=s=>document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(s);
const tick=()=>new Promise(r=>setTimeout(r,10));
async function until(fn){for(let i=0;i<200&&!fn();i++)await tick();assert.ok(fn(),'expected state; error='+q('#error')?.textContent+' result='+q('#result-title')?.textContent);}
const item=()=>({id:'central-vault-seal-1',actions:['granted','declined'],
  safeReview:{approval_id:'central-vault-seal-1',name:'github.token',key:'autonomy:github.token',tier:'audited',
    tier_label:'Released unattended to authorized sessions',detail:'Personal access token for pushing release tags from CI.',
    requester_label:'auto-real · Release pipeline',replace:false},
  requester:{href:'/session/autonomy-developer/auto-real',byline:'autonomy-developer'}});
test.beforeEach(()=>{
  dom=new JSDOM('<body></body>',{url:'https://example.test'});global.window=dom.window;global.document=dom.window.document;
  window.matchMedia=()=>({matches:false});window.Element.prototype.getAnimations=()=>[];window.Element.prototype.animate=()=>({cancel(){}});
  calls=[];resolved=0;closed=0;depositStatus=201;depositBody={setting_id:'row-abc123',set_id:'autonomy.vault.audited',key:'autonomy:github.token',tier:'audited',name:'github.token'};
  global.fetch=async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;calls.push([url,options?.method||'GET',body]);
    if(url.startsWith('/api/vault/deposit/'))return {ok:depositStatus<400,status:depositStatus,json:async()=>depositStatus<400?depositBody:{error:'The vault is locked and must be warmed by the operator.'}};
    if(url.endsWith('/approval-decision'))return {ok:true,status:200,json:async()=>({resolution:{outcome:body.outcome}})};
    if(url==='/api/attention/items/central-vault-seal-1')return {ok:true,status:200,json:async()=>({review:{application_result:{approved:true,execution:{ok:true,setting_id:'row-abc123'}}}})};
    throw new Error('unexpected '+url);
  };
});
test.afterEach(()=>{dialog?.dispose();dom.window.close();});
async function open(overrides={},items=[]){dialog=await openVaultSealApproval({...item(),...overrides},{onResolved(){resolved++},onClose(){closed++},items});}
test('release labels name the tier in operator words',()=>{
  assert.equal(releaseLabel('audited'),'Unattended, to authorized sessions');
  assert.match(releaseLabel('secured'),/your approval/);
});
test('review shows the ask, the destination, and a masked secret field that gates approval',async()=>{
  await open();
  assert.equal(q('#title').textContent,'Vault a secret?');
  assert.equal(q('#intro').textContent,'Personal access token for pushing release tags from CI.');
  assert.equal(q('#resource').textContent,'github.token');
  assert.match(q('#resource-detail').textContent,/Stored as autonomy:github.token/);
  assert.match(q('#facts').textContent,/Unattended, to authorized sessions/);
  assert.equal(q('#requester-link').getAttribute('href'),'/session/autonomy-developer/auto-real');
  assert.equal(q('#secret-entry').hidden,false);
  assert.equal(q('#secret-label-text').textContent,'Secret value');
  assert.ok(q('#secret-value').classList.contains('masked'));
  assert.equal(q('#primary').disabled,true);
  q('#secret-value').value='ghp_secret';q('#secret-value').dispatchEvent(new window.Event('input'));
  assert.equal(q('#primary').disabled,false);
  q('#secret-show').checked=true;q('#secret-show').dispatchEvent(new window.Event('change'));
  assert.equal(q('#secret-value').classList.contains('masked'),false);
  // Nothing was posted by rendering alone.
  assert.equal(calls.length,0);
});
test('approving deposits the value first, then commits a decision that names only the row',async()=>{
  await open();
  q('#secret-value').value='ghp_secret';q('#secret-value').dispatchEvent(new window.Event('input'));
  q('#primary').click();
  await until(()=>q('#result-title')?.textContent==='Secret vaulted');
  const posts=calls.filter(([,m])=>m==='POST');
  assert.equal(posts.length,2);
  assert.deepEqual(posts[0],['/api/vault/deposit/central-vault-seal-1','POST',{value:'ghp_secret'}]);
  assert.deepEqual(posts[1],['/api/attention/items/central-vault-seal-1/approval-decision','POST',{outcome:'granted',decision:{setting_id:'row-abc123'}}]);
  assert.equal(JSON.stringify(posts[1][2]).includes('ghp_secret'),false);
  assert.equal(resolved,1);
  assert.equal(q('#secret-value').value,'');
  assert.match(q('#receipt').textContent,/github.token/);
});
test('a refused deposit surfaces the vault message, keeps the typed value for retry, and commits nothing',async()=>{
  depositStatus=423;
  await open();
  q('#secret-value').value='ghp_secret';q('#secret-value').dispatchEvent(new window.Event('input'));
  q('#primary').click();
  await until(()=>q('#error')?.hidden===false);
  assert.match(q('#error').textContent,/vault is locked/);
  assert.equal(calls.filter(([u])=>u.endsWith('/approval-decision')).length,0);
  assert.equal(q('#secret-value').value,'ghp_secret');
  assert.equal(q('#secret-value').disabled,false);
  assert.equal(resolved,0);
});
test('declining posts an empty decline and never touches the deposit route',async()=>{
  await open();
  q('#secondary').click();
  q('#primary').click();
  await until(()=>q('#result-title')?.textContent==='Request declined');
  const posts=calls.filter(([,m])=>m==='POST');
  assert.deepEqual(posts,[['/api/attention/items/central-vault-seal-1/approval-decision','POST',{outcome:'declined',decision:{}}]]);
  assert.equal(resolved,1);
});
test('a request with no grant action or no approval id renders unavailable',async()=>{
  await open({actions:['declined']});
  assert.equal(q('#review-unavailable').hidden,false);
  assert.equal(q('#primary').disabled,true);
});

test('https links in the description open in a new tab, built as nodes from untrusted text (auto-1z8lf)',async()=>{
  const detail='Create it at https://github.com/settings/personal-access-tokens/new?name=ci&target_name=blindhash. '+
    'Not http://plain.test nor javascript:alert(1) <img src=x onerror="window.pwned=1">';
  await open({safeReview:{...item().safeReview,detail}});
  await until(()=>q('#intro')?.textContent);
  const links=[...q('#intro').querySelectorAll('a')];
  assert.equal(links.length,1);
  assert.equal(links[0].href,'https://github.com/settings/personal-access-tokens/new?name=ci&target_name=blindhash');
  assert.equal(links[0].textContent,'https://github.com/settings/personal-access-tokens/new?name=ci&target_name=blindhash');
  assert.equal(links[0].target,'_blank');
  assert.equal(links[0].rel,'noopener noreferrer');
  assert.equal(q('#intro').textContent,detail);          // every character kept, as text
  assert.equal(q('#intro').querySelector('img'),null);   // markup in the text is never parsed
  assert.equal(window.pwned,undefined);
});

test('linkifyInto keeps punctuation around a link as text, and a bare scheme stays text',async()=>{
  const {linkifyInto}=await import('../static/js/components/approval-experiment.js');
  const el=document.createElement('p');
  linkifyInto(el,'a https://x.test/p, then (https://y.test/q) and https://');
  assert.deepEqual([...el.querySelectorAll('a')].map(a=>[a.textContent,a.href]),
    [['https://x.test/p','https://x.test/p'],['https://y.test/q','https://y.test/q']]);
  assert.equal(el.textContent,'a https://x.test/p, then (https://y.test/q) and https://');
});

test('a link whose text could disguise its destination stays plain text',async()=>{
  const {linkifyInto}=await import('../static/js/components/approval-experiment.js');
  const el=document.createElement('p');
  const text='lookalike https://gіthub.com/settings/tokens, userinfo https://github.com@evil.test/x, '+
    'real https://github.com/settings/tokens';
  linkifyInto(el,text);
  assert.deepEqual([...el.querySelectorAll('a')].map(a=>a.href),['https://github.com/settings/tokens']);
  assert.equal(el.textContent,text);
});

test('a browser sign-in secret names the site and that only the broker reads it (personal-p26)',async()=>{
  const browser=item();browser.safeReview={...browser.safeReview,name:'kabc',key:'autonomy:kabc',
    presentation:{kind:'browser_sign_in',origin:'https://github.com:443',frame:'https://auth.github.com:443',
      field:'password',workspaces:['autonomy-developer-opus','anchore-dev']}};
  await open(browser);
  const text=document.querySelector('[data-testid=approval-dialog]').shadowRoot.textContent;
  assert.equal(q('#title').textContent,'Add password for github.com?');
  assert.equal(q('#resource').textContent,'github.com');
  assert.match(q('#facts').textContent,/Sitehttps:\/\/github.com:443 \(form on https:\/\/auth.github.com:443\)/);
  assert.match(q('#facts').textContent,/Used byautonomy-developer-opus, anchore-dev/);
  assert.match(q('#facts').textContent,/Used forTyped into this site's sign-in form by the browser broker only/);
  assert.equal(q('#technical').open,false);
  assert.match(q('#technical').textContent,/Vault keyautonomy:kabc/);
  assert.match(q('#consequence').textContent,/No session ever receives it/);
  assert.equal(q('#secret-label-text').textContent,'Password');
  assert.doesNotMatch(text,/Unattended, to authorized sessions|learns only that it exists/);
});

test('a waiting username request for the same site joins the password dialog; each is sealed and approved through its own request',async()=>{
  const p=f=>({kind:'browser_sign_in',origin:'https://github.com:443',frame:null,field:f,workspaces:['autonomy-developer-opus']});
  const pw=item();pw.safeReview={...pw.safeReview,name:'kpw',key:'autonomy:kpw',presentation:p('password')};
  const realFetch=global.fetch;
  global.fetch=async(url,options)=>url==='/api/attention/items/central-user'
    ?(calls.push([url,'GET']),{ok:true,status:200,json:async()=>({review:{safe_review:{approval_id:'central-user',presentation:p('username')}}})})
    :realFetch(url,options);
  await open(pw,[{id:'central-user',rendererId:'approval.vault_seal.review',attentionState:'needs_attention'}]);
  assert.equal(q('#title').textContent,'Add username and password for github.com?');
  assert.equal(q('#secret-label-2').textContent,'Username');
  q('#secret-value').value='hunter2';q('#secret-value').dispatchEvent(new window.Event('input'));
  assert.equal(q('#primary').disabled,true);
  q('#secret-value-2').value='octocat';q('#secret-value-2').dispatchEvent(new window.Event('input'));
  q('#primary').click();
  await until(()=>q('#result-title')?.textContent==='Sign-in added');
  const posts=calls.filter(c=>c[1]==='POST').map(c=>[c[0],c[2]]);
  assert.deepEqual(posts.slice(0,3),[
    ['/api/vault/deposit/central-vault-seal-1',{value:'hunter2'}],
    ['/api/vault/deposit/central-user',{value:'octocat'}],
    ['/api/attention/items/central-user/approval-decision',{outcome:'granted',decision:{setting_id:'row-abc123'}}],
  ]);
  assert.deepEqual(posts[3],['/api/attention/items/central-vault-seal-1/approval-decision',{outcome:'granted',decision:{setting_id:'row-abc123'}}]);
});

test('a waiting request for another form or other workspaces does not join the dialog',async()=>{
  const p=(f,w)=>({kind:'browser_sign_in',origin:'https://github.com:443',frame:null,field:f,workspaces:w});
  const pw=item();pw.safeReview={...pw.safeReview,presentation:p('password',['autonomy-developer-opus'])};
  const realFetch=global.fetch;
  global.fetch=async(url,options)=>url==='/api/attention/items/central-user'
    ?{ok:true,status:200,json:async()=>({review:{safe_review:{approval_id:'central-user',presentation:p('username',['autonomy-developer-opus','anchore-dev'])}}})}
    :realFetch(url,options);
  await open(pw,[{id:'central-user',rendererId:'approval.vault_seal.review',attentionState:'needs_attention'}]);
  assert.equal(q('#title').textContent,'Add password for github.com?');
  assert.equal(q('#secret-2').hidden,true);
});

test('a defined name shows its definition title and a clickable fork-token link (auto-9ynrc.1)',async()=>{
  const link='https://github.com/settings/personal-access-tokens/new?name=autonomy-fork&expires_in=365&contents=write&workflows=write';
  const detail=`A fine-grained token owned by your own GitHub account; your dashboard pushes branches to your fork with it. Create it at ${link} and set Repository access to only your fork.`;
  await open({safeReview:{...item().safeReview,title:'GitHub token for your fork',detail}});
  await until(()=>q('#intro')?.textContent);
  assert.equal(q('#title').textContent,'GitHub token for your fork?');
  const links=[...q('#intro').querySelectorAll('a')];
  assert.equal(links.length,1);
  assert.equal(links[0].href,link);
  assert.match(links[0].href,/contents=write/);
  assert.match(links[0].href,/workflows=write/);
});
test('a secret-group request signs the group record and its ledger event in one unlock, and the decision names only the event (auto-bwfsh)',async()=>{
  const admin='a'.repeat(64),genesis='c'.repeat(64),eventId='e'.repeat(64);
  const group={op:'charter',org:'acme',name:'Ops',description:'the ops keys',admins:[admin],members:[]};
  let unlocks=0;
  global.fetch=async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;calls.push([url,options?.method||'GET',body]);
    if(url.startsWith('/api/vault/deposit/'))return {ok:true,status:body.event?201:202,json:async()=>body.event?{event_id:eventId,op:'charter'}:{sign_group:{...group,genesis_id:genesis}}};
    if(url==='/api/network/ledger/heads?org=acme')return {ok:true,status:200,json:async()=>({heads:['d'.repeat(64)]})};
    if(url.endsWith('/approval-decision'))return {ok:true,status:200,json:async()=>({resolution:{outcome:body.outcome}})};
    if(url==='/api/attention/items/central-vault-seal-1')return {ok:true,status:200,json:async()=>({review:{application_result:{approved:true,execution:{ok:true,event_id:eventId}}}})};
    throw new Error('unexpected '+url);
  };
  const ceremony={openRoot:async()=>{unlocks++;return {seed:new Uint8Array(32).fill(7)};}};
  dialog=await openVaultSealApproval({...item(),safeReview:{approval_id:'central-vault-seal-1',name:'Ops',
    title:'Charter secret group Ops',detail:'the ops keys',requester_label:'auto-real',sign_only:true,group}},
    {onResolved(){resolved++},onClose(){closed++},items:[],ceremony});
  assert.equal(q('#title').textContent,'Create the Ops group in acme?');
  q('#primary').click();
  await until(()=>q('#result-title')?.textContent==='Ops created');
  const posts=calls.filter(([,m])=>m==='POST');
  assert.deepEqual(posts[0],['/api/vault/deposit/central-vault-seal-1','POST',{}]);
  const event=JSON.parse(posts[1][2].event);
  assert.equal(event.payload.type,'group.charter');
  assert.equal(event.payload.record.name,'Ops');
  assert.match(event.payload.record.signature,/^[0-9a-f]{128}$/);
  assert.equal(event.author_key,event.payload.record.author);
  assert.deepEqual(event.parents,['d'.repeat(64)]);
  assert.deepEqual(posts[2],['/api/attention/items/central-vault-seal-1/approval-decision','POST',{outcome:'granted',decision:{event_id:eventId}}]);
  assert.equal(unlocks,1);
});
test('a group add wraps the newcomer into the group\'s secured layer in the same unlock (auto-189ri)',async()=>{
  const layer=await import('../static/js/ceremony/secured-layer.js');
  const { createRootAnchorEnvelope, deriveOrgPersonaClassRecipient, orgPersonaAnchorId } = await import('../static/js/ceremony/root-anchor.js');
  const { derivePersona, importDerivedPersonaKey } = await import('../static/js/ceremony/ledger-event.js');
  const { importEd25519RootSigningKey } = await import('../static/js/ceremony/primitives.js');
  const genesis='c'.repeat(64),group='9'.repeat(64),eventId='e'.repeat(64);
  const seed=new Uint8Array(32).fill(7);
  const persona=(await derivePersona(new Uint8Array(seed),genesis)).publicHex;
  const anchorSeed=new Uint8Array(32).fill(70);
  const anchor=await createRootAnchorEnvelope({seed:new Uint8Array(seed),signingKey:await importEd25519RootSigningKey(new Uint8Array(seed)),
    rootPub:(await importDerivedPersonaKey(new Uint8Array(seed))).publicHex},{anchorId:orgPersonaAnchorId(genesis,0),anchorSeed:new Uint8Array(anchorSeed)});
  const mine=(await deriveOrgPersonaClassRecipient(anchorSeed)).publicKeyHex;
  const newcomer={persona:'b'.repeat(64),recipient:(await deriveOrgPersonaClassRecipient(new Uint8Array(32).fill(71))).publicKeyHex};
  const generation=await layer.mintGeneration({classId:group,frontier:['h0'],recipients:[{persona,recipient:mine}]});
  const frozen={op:'add',org:'acme',group_id:group,name:'Ops',subject:newcomer.persona};
  const stored=[];
  global.fetch=async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;calls.push([url,options?.method||'GET',body]);
    if(url.startsWith('/api/vault/deposit/'))return {ok:true,status:body.event?201:202,json:async()=>body.event?{event_id:eventId,op:'add'}:{sign_group:{...frozen,genesis_id:genesis}}};
    if(url==='/api/network/ledger/heads?org=acme')return {ok:true,status:200,json:async()=>({heads:['d'.repeat(64)]})};
    if(url==='/api/vault/secured-layer?org=acme')return {ok:true,status:200,json:async()=>({genesis_id:genesis,heads:['h1'],audiences:[{audience_id:group,
      members:[{persona,recipient:mine},newcomer],generations:[generation]}]})};
    if(url==='/api/identity/vault-anchors')return {ok:true,status:200,json:async()=>({org_persona_anchors:[anchor]})};
    if(url==='/api/vault/secured-layer/acme/generation'){
      if(body.record){stored.push(body.record);return {ok:true,status:202,json:async()=>({setting_id:'s1',sign:{org:genesis,set_id:'autonomy.org.vault.class-generation',
        key:group+':'+body.record.gen_id,schema_revision:1,publication_state:'raw',deprecated:false,successor_id:null,payload:body.record,signed_at:1,signing_key:persona,witness:null}})};}
      return {ok:true,status:201,json:async()=>({setting_id:'s1'})};
    }
    if(url.endsWith('/approval-decision'))return {ok:true,status:200,json:async()=>({resolution:{outcome:body.outcome}})};
    if(url==='/api/attention/items/central-vault-seal-1')return {ok:true,status:200,json:async()=>({review:{application_result:{approved:true,execution:{ok:true,event_id:eventId}}}})};
    throw new Error('unexpected '+url);
  };
  const ceremony={openRoot:async()=>({seed:new Uint8Array(seed)})};
  dialog=await openVaultSealApproval({...item(),safeReview:{approval_id:'central-vault-seal-1',name:'Ops',
    title:'Add a member to secret group Ops',detail:'',requester_label:'auto-real',sign_only:true,group:frozen}},
    {onResolved(){resolved++},onClose(){closed++},items:[],ceremony});
  q('#primary').click();
  await until(()=>q('#result-title')?.textContent==='bbbbbbbb… added to Ops');
  const [row]=stored;
  assert.equal(row.gen_id,generation.gen_id);
  assert.deepEqual(row.wraps.map(w=>w.factor_id).sort(),[persona,newcomer.persona].sort());
});
test('an organization secured deposit ensures the audience\'s secured layer before the value is sent (auto-r2lpw.10)',async()=>{
  const genesis='c'.repeat(64);
  const order=[];let unlocks=0;
  global.fetch=async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;calls.push([url,options?.method||'GET',body]);order.push((options?.method||'GET')+' '+url);
    if(url==='/api/vault/secured-layer?org=acme')return {ok:true,status:200,json:async()=>({genesis_id:genesis,heads:['h'],
      audiences:[{audience_id:genesis,members:[],generations:[{gen_id:'g1',wraps:[],class_id:genesis}]}]})};
    if(url.startsWith('/api/vault/deposit/'))return {ok:true,status:201,json:async()=>({setting_id:'row-1'})};
    if(url.endsWith('/approval-decision'))return {ok:true,status:200,json:async()=>({resolution:{outcome:body.outcome}})};
    if(url==='/api/attention/items/central-vault-seal-1')return {ok:true,status:200,json:async()=>({review:{application_result:{approved:true,execution:{ok:true,setting_id:'row-1'}}}})};
    throw new Error('unexpected '+url);
  };
  const seeds=[];
  const ceremony={openRoot:async()=>{unlocks++;const seed=new Uint8Array(32).fill(7);seeds.push(seed);return {seed};}};
  dialog=await openVaultSealApproval({...item(),safeReview:{...item().safeReview,name:'scale.ssh',key:'scale.ssh',
    tier:'secured',org:'acme',audience_id:genesis}},{onResolved(){resolved++},onClose(){closed++},items:[],ceremony});
  q('#secret-value').value='ssh-key';q('#secret-value').dispatchEvent(new window.Event('input'));
  q('#primary').click();
  await until(()=>q('#result-title')?.textContent==='Secret vaulted');
  const state=order.indexOf('GET /api/vault/secured-layer?org=acme');
  const deposit=order.findIndex(o=>o.startsWith('POST /api/vault/deposit/'));
  assert.ok(state>=0&&state<deposit,'the secured layer is ensured before the value is sent');
  assert.equal(unlocks,1);
  assert.ok(seeds[0].every(b=>b===0),'the root seed is zeroed after the deposit');
});
test('a failed secured-layer step still zeroes the root seed (auto-r2lpw.10)',async()=>{
  const seeds=[];
  global.fetch=async(url,options)=>{
    calls.push([url,options?.method||'GET']);
    if(url==='/api/vault/secured-layer?org=acme')return {ok:false,status:500,json:async()=>({error:'ledger unavailable'})};
    throw new Error('unexpected '+url);
  };
  const ceremony={openRoot:async()=>{const seed=new Uint8Array(32).fill(7);seeds.push(seed);return {seed};}};
  dialog=await openVaultSealApproval({...item(),safeReview:{...item().safeReview,name:'scale.ssh',key:'scale.ssh',
    tier:'secured',org:'acme',audience_id:'c'.repeat(64)}},{onResolved(){resolved++},onClose(){closed++},items:[],ceremony});
  q('#secret-value').value='ssh-key';q('#secret-value').dispatchEvent(new window.Event('input'));
  q('#primary').click();
  await until(()=>(q('#error')?.textContent||q('#result-title')?.textContent||'').length>0);
  assert.ok(!calls.some(([url])=>url.startsWith('/api/vault/deposit/')),'nothing was deposited');
  assert.equal(seeds.length,1);
  assert.ok(seeds[0].every(b=>b===0),'the root seed is zeroed after the failure');
});

test('an access change reads as one: the title states the action, the section below names the secret, no secret field (auto-7xl03)',async()=>{
  const change=item();change.safeReview={...change.safeReview,sign_only:true,
    access_change:{from:'all',to:'dashboard'}};
  await open(change);
  const text=document.querySelector('[data-testid=approval-dialog]').shadowRoot.textContent;
  assert.equal(q('#title').textContent,'Change who can read this secret?');
  assert.equal(q('#resource').textContent,'autonomy:github.token');
  assert.match(q('#facts').textContent,/Access nowAll: the dashboard and authorized sessions/);
  assert.match(q('#facts').textContent,/New accessDashboard only: never delivered into a session/);
  assert.match(q('#consequence').textContent,/The secret itself is not changed and is never shown/);
  assert.equal(q('#secret-label-text')?.offsetParent ?? null,null);
  assert.doesNotMatch(text,/Vault a secret|Sign this secret\?|Unattended, to authorized sessions/);
});

test('a session\'s secured secret ensures its audience\'s secured layer in the signature\'s unlock (auto-8xaro)',async()=>{
  const genesis='c'.repeat(64);
  const order=[];let unlocks=0;
  global.fetch=async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;calls.push([url,options?.method||'GET',body]);order.push((options?.method||'GET')+' '+url);
    if(url==='/api/vault/secured-layer?org=acme')return {ok:true,status:200,json:async()=>({genesis_id:genesis,heads:['h'],
      audiences:[{audience_id:genesis,members:[],generations:[{gen_id:'g1',wraps:[],class_id:genesis}]}]})};
    if(url.startsWith('/api/vault/deposit/'))return {ok:true,status:201,json:async()=>({setting_id:'row-1'})};
    if(url.endsWith('/approval-decision'))return {ok:true,status:200,json:async()=>({resolution:{outcome:body.outcome}})};
    if(url==='/api/attention/items/central-vault-seal-1')return {ok:true,status:200,json:async()=>({review:{application_result:{approved:true,execution:{ok:true,setting_id:'row-1'}}}})};
    throw new Error('unexpected '+url);
  };
  const seeds=[];
  const ceremony={openRoot:async()=>{unlocks++;const seed=new Uint8Array(32).fill(7);seeds.push(seed);return {seed};}};
  dialog=await openVaultSealApproval({...item(),safeReview:{...item().safeReview,name:'cosign-release-key',key:'cosign-release-key',
    tier:'secured',org:'acme',audience_id:genesis,sign_only:true}},{onResolved(){resolved++},onClose(){closed++},items:[],ceremony});
  q('#primary').click();
  await until(()=>resolved===1);
  const state=order.indexOf('GET /api/vault/secured-layer?org=acme');
  const deposit=order.findIndex(o=>o.startsWith('POST /api/vault/deposit/'));
  assert.ok(state>=0&&state<deposit,'the secured layer is ensured before the record is requested');
  assert.deepEqual(calls.find(([url])=>url.startsWith('/api/vault/deposit/'))[2],{},'the browser sends no value');
  assert.equal(unlocks,1);
  assert.ok(seeds[0].every(b=>b===0),'the root seed is zeroed after the signature');
});
// ── private groups (auto-99oc2): the deposit's ceremony, without the dialog ──
async function groupDeposit(frozen,{parents=[['1'.repeat(64)]],stale=0,layerFails=false,adoptFails=false}={}){
  const {depositWithSignature}=await import('../static/js/components/vault-seal-approval.js');
  const genesis='c'.repeat(64);let asked=0,unlocks=0;
  global.fetch=async(url,options)=>{
    const body=options?.body?JSON.parse(options.body):undefined;calls.push([url,options?.method||'GET',body]);
    if(url==='/api/vault/deposit/g1'){
      if(!body.event){const p=parents[Math.min(asked++,parents.length-1)];return {ok:true,status:202,json:async()=>({sign_group:{...frozen,genesis_id:genesis,parents:p}})};}
      if(stale-->0)return {ok:false,status:409,json:async()=>({error:'the organization or the group advanced; refresh and retry'})};
      return {ok:true,status:201,json:async()=>({event_id:'e'.repeat(64),op:frozen.op})};
    }
    if(url==='/api/network/ledger/heads?org=acme')return {ok:true,status:200,json:async()=>({heads:['d'.repeat(64)]})};
    if(url==='/api/vault/secured-layer?org=acme')return layerFails?{ok:false,status:500,json:async()=>({error:'secured layer unavailable'})}
      :{ok:true,status:200,json:async()=>({genesis_id:genesis,heads:[],audiences:[]})};
    if(url==='/api/vault/private-adopt/acme')return adoptFails?{ok:false,status:500,json:async()=>({error:'adoption refused'})}
      :{ok:true,status:200,json:async()=>({genesis_id:genesis,rows:[]})};
    throw new Error('unexpected '+url);
  };
  const seed=new Uint8Array(32).fill(7);
  const result=await depositWithSignature('/api/vault/deposit/g1',{},async()=>{unlocks++;return {seed};});
  const events=calls.filter(([u,,b])=>u==='/api/vault/deposit/g1'&&b?.event).map(([,,b])=>JSON.parse(b.event));
  return {result,events,unlocks,seed,after:calls.filter(([u])=>!u.startsWith('/api/vault/deposit/')).map(([u,m])=>m+' '+u)};
}
const PRIVATE_REMOVE={op:'remove',org:'acme',group_id:'9'.repeat(64),name:'Ops',subject:'b'.repeat(64),visibility:'private'};
test('a private group event is signed private at the parents the sign step handed out, never the ledger heads (auto-99oc2)',async()=>{
  const {events,after}=await groupDeposit({op:'charter',org:'acme',name:'Ops',description:'',admins:['a'.repeat(64)],members:[],visibility:'private'});
  assert.equal(events.length,1);
  assert.equal(events[0].payload.record.visibility,'private');
  assert.deepEqual(events[0].parents,['1'.repeat(64)]);
  assert.ok(!after.some(c=>c.includes('/api/network/ledger/heads')),'no ledger heads read for a private group');
});
test('stale parents (409) are the error: one signature, nothing cycled or adopted (auto-99oc2)',async()=>{
  await assert.rejects(groupDeposit(PRIVATE_REMOVE,{stale:1}),/advanced/);
  assert.equal(calls.filter(([u,,b])=>u==='/api/vault/deposit/g1'&&b?.event).length,1);
  assert.ok(!calls.some(([u])=>u.includes('secured-layer')||u.includes('private-adopt')));
});
test('a private group remove cycles the group\'s secured layer, then adopts, in the same unlock (R2, auto-99oc2)',async()=>{
  const {after,unlocks}=await groupDeposit(PRIVATE_REMOVE);
  assert.deepEqual(after,['GET /api/vault/secured-layer?org=acme','POST /api/vault/private-adopt/acme']);
  assert.equal(unlocks,1);
});
test('a private group remove whose secured-layer cycle fails is an error, not a success (auto-99oc2)',async()=>{
  await assert.rejects(groupDeposit(PRIVATE_REMOVE,{layerFails:true}),/secured layer unavailable/);
  assert.ok(!calls.some(([u])=>u.includes('private-adopt')),'nothing is adopted after a failed cycle');
});
test('a private group remove whose adoption fails is an error, not a success (auto-99oc2)',async()=>{
  await assert.rejects(groupDeposit(PRIVATE_REMOVE,{adoptFails:true}),/adoption refused/);
});
test('a public group remove neither cycles nor adopts (public path kept until B10)',async()=>{
  const {after}=await groupDeposit({...PRIVATE_REMOVE,visibility:'public'},{parents:[undefined]});
  assert.ok(!after.some(c=>c.includes('secured-layer')||c.includes('private-adopt')),after.join());
});
// ── the secret-group dialog (auto-13ed7): design c5fd4476, one test per state ──
const JEREMY='a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1a1',ROWAN='9f2c41ab7d0e5c36b18a4f29e07d3c51a6b8e2f4d9c07a1b35e6f8d2c4a9b0e1',
  STRANGER='a91f07c2e45b8d3a6c1f9e07b2d4a85c3e6f1b09d7a2c48e5b3f6a1d0c9e7b24';
const groupReview=group=>({approval_id:'central-vault-seal-1',name:group.name,title:'(unused)',detail:'',requester_label:'host-1020-220308 · Coordinator',
  sign_only:true,organization:{name:'Autonomy',image:''},viewer_persona:JEREMY,
  directory:{[JEREMY]:{display_name:'Jeremy'},[ROWAN]:{display_name:'Rowan Testerson'}},group});
const CHARTER={op:'charter',org:'autonomy',name:'release',description:'Release signing and publishing secrets',admins:[JEREMY],members:[JEREMY,STRANGER],visibility:'private'};
const ADD={op:'add',org:'autonomy',group_id:'9'.repeat(64),name:'release',subject:ROWAN,admins:[JEREMY],members:[JEREMY],visibility:'private'};
const REMOVE={...ADD,op:'remove',members:[JEREMY,ROWAN]};
async function openGroup(group){dialog=await openVaultSealApproval({...item(),safeReview:groupReview(group)},{onResolved(){resolved++},onClose(){closed++},items:[]});}
const people=()=>[...q('#people').querySelectorAll('.person')].map(p=>
  [p.querySelector('.person-name').textContent,...[...p.querySelectorAll('.chip')].map(c=>c.textContent)].join(' '));
function namesNotKeys(){
  const text=q('#review').textContent;
  assert.doesNotMatch(text,/[0-9a-f]{64}/,'no full persona key is shown');
  assert.equal(text.split('release').length-1,3,'the group is named in the title, the consequence and the authorize line only');
  assert.equal(q('.resource').hidden,true,'no separate group block repeats the name');
  assert.equal(q('#title .title-accent').textContent,'release','the group name is the accented part of the title');
  assert.equal(q('#people').closest('.sheet'),q('.sheet'),'the people list is the shared control\'s');
}
test('create: the title names the group and the organization, every member once by name (auto-13ed7)',async()=>{
  await openGroup(CHARTER);
  assert.equal(q('#title').textContent,'Create the release group in Autonomy?');
  assert.equal(q('#intro').textContent,'Only these members can open secrets stored for release. Admins can add or remove members.');
  assert.equal(q('#facts').textContent,'PurposeRelease signing and publishing secrets');
  assert.equal(q('#people .eyebrow').textContent,'Members');
  assert.deepEqual(people(),['Jeremy (you) Admin','a91f07c2…']);
  assert.equal(q('.person-detail').textContent,'Not in Autonomy’s member directory');
  assert.ok(q('.person-name.mono'),'an unmapped key shows in monospace');
  assert.equal(q('#org-name').textContent,'Autonomy');
  assert.equal(q('#consequence').textContent,'Authorize: your passkey signs this and it is recorded in Autonomy’s membership log. Only members can see that release exists.');
  assert.equal(q('#requester-name').textContent,'host-1020-220308 · Coordinator');
  namesNotKeys();
});
test('add: the newcomer by name, what they can open, and the members after (auto-13ed7)',async()=>{
  await openGroup(ADD);
  assert.equal(q('#title').textContent,'Add Rowan Testerson to the release group?');
  assert.equal(q('#intro').textContent,"Rowan will be able to open release's secrets, including ones stored before today.");
  assert.equal(q('#facts').hidden,true);
  assert.equal(q('#people .eyebrow').textContent,'Members after this');
  assert.deepEqual(people(),['Jeremy (you) Admin','Rowan Testerson New']);
  namesNotKeys();
});
test('remove: what the departing member loses and keeps, and the members after (auto-13ed7)',async()=>{
  await openGroup(REMOVE);
  assert.equal(q('#title').textContent,'Remove Rowan Testerson from the release group?');
  assert.equal(q('#intro').textContent,'Rowan will not be able to open anything stored in release after today. What Rowan could already open stays readable to them.');
  assert.deepEqual(people(),['Jeremy (you) Admin']);
  namesNotKeys();
});
test('the accent is the group\'s name even when a person\'s name contains it (auto-13ed7)',async()=>{
  dialog=await openVaultSealApproval({...item(),safeReview:{...groupReview(ADD),directory:{[ROWAN]:{display_name:'releasebot'}}}},{onResolved(){},onClose(){},items:[]});
  assert.equal(q('#title').textContent,'Add releasebot to the release group?');
  assert.equal(q('#title .title-accent').previousSibling.textContent,'Add releasebot to the ');
});
test('declined: the shared control declines and nothing is signed (auto-13ed7)',async()=>{
  await openGroup(ADD);
  q('#secondary').click();
  q('#primary').click();
  await until(()=>q('#result-title')?.textContent==='Request declined');
  assert.deepEqual(calls.filter(([,m])=>m==='POST'),[['/api/attention/items/central-vault-seal-1/approval-decision','POST',{outcome:'declined',decision:{}}]]);
  q('#primary').click();
  assert.equal(closed,1);
});
test('a request no longer available cannot be authorized: the shared control says so (auto-13ed7)',async()=>{
  dialog=await openVaultSealApproval({...item(),actions:['declined'],safeReview:groupReview(ADD)},{onResolved(){},onClose(){},items:[]});
  assert.equal(q('#primary').disabled,true);
  assert.equal(q('#review-unavailable').textContent,'This request is no longer available.');
});
