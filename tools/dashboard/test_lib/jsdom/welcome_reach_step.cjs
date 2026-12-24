// The welcome page's "Reach this dashboard from anywhere" step (auto-1zjk8):
// the state machine of welcomeApp() against the remote-access API, with the
// production script and stubbed fetch/location. Every transition is an API
// result; no inference, no free text but the label.
const fs=require('node:fs');
const assert=require('node:assert/strict');
const script=fs.readFileSync(require('node:path').resolve(__dirname,'../../static/js/pages/welcome.js'),'utf8');
const settle=()=>new Promise(r=>setTimeout(r,0));
const wait=(ms)=>new Promise(r=>setTimeout(r,ms));

async function main(){
  const calls=[];let navigated=null;
  const unrecorded=()=>({mode:null,origin:null,recorded:false,bound_label:null,tailnet_origin:'https://desktop.tail1234.ts.net:8080',default_machine:'macbook-air'});
  const state={status:unrecorded(),labelChecks:{},publish:null,handoff:null,onboarding:{}};
  const sandbox={
    window:{addEventListener(){},dispatchEvent(){}},
    document:{addEventListener(){},querySelector(){return null;},visibilityState:'visible',documentElement:{classList:{add(){},remove(){},contains(){return false;}}}},
    location:{search:'',hash:'',assign(url){navigated=url;},replace(){}},
    URLSearchParams,
    localStorage:(()=>{const m=new Map();return{getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),removeItem:k=>m.delete(k),_m:m};})(),
    Event:class{constructor(n){this.type=n;}},
    setInterval,clearInterval,setTimeout,clearTimeout,
    fetch:async(url,options={})=>{
      calls.push({url,method:options.method||'GET',body:options.body?JSON.parse(options.body):null});
      const json=async(v)=>v;
      if(url==='/api/identity/status')return{ok:true,json:()=>json({personal_identity:{display_name:'Alice'}})};
      if(url==='/api/orgs')return{ok:true,json:()=>json({orgs:[]})};
      // The set-up's record on the dashboard: 'Go on here' keeps the address waited for there.
      if(url==='/api/onboarding/state'){
        if(options.method==='POST'){const b=JSON.parse(options.body);if('address_waiting' in b){if(b.address_waiting)state.onboarding.address_waiting=b.address_waiting;else delete state.onboarding.address_waiting;}}
        return{ok:true,json:()=>json({ok:true,state:{...state.onboarding}})};
      }
      // What is recorded, at once; the full answer below it.
      if(url==='/api/network/remote-access/status?stored=1')return{ok:true,json:()=>json({ok:true,status:{recorded:!!(state.status&&state.status.recorded),mode:state.status&&state.status.mode,origin:state.status&&state.status.origin}})};
      if(url==='/api/network/remote-access/status')return{ok:true,json:()=>json({ok:true,status:state.status})};
      if(url.startsWith('/api/network/remote-access/label/check?app_label=')){
        const label=decodeURIComponent(url.split('=')[1]);
        return{ok:true,json:()=>json({ok:true,app_label:{label,ok:!/[^a-z0-9-]/.test(label),code:/[^a-z0-9-]/.test(label)?'invalid_app_label':''}})};
      }
      if(url.startsWith('/api/network/remote-access/label/check?label=')){
        const label=decodeURIComponent(url.split('=')[1]);
        return{ok:true,json:()=>json({ok:true,label:state.labelChecks[label]||{ok:true,label,code:'',against:'',reason:'',bound:false}})};
      }
      if(url==='/api/network/registration-choice'){
        if(state.registered===undefined)throw new Error('unexpected fetch '+url);
        return{ok:true,json:()=>json({ok:true,registry:!!state.registered,choice:state.registered?'opted_in':null,bound:false})};
      }
      if(url.startsWith('/api/network/remote-access/name')){
        if(state.names===undefined)throw new Error('unexpected fetch '+url);
        const q=url.split('?name=')[1];
        if(q===undefined)return{ok:true,json:()=>json(state.names)};
        const name=decodeURIComponent(q);
        return{ok:true,json:()=>json((state.nameAnswers&&state.nameAnswers[name])||{name,domain:'serve.auto.network',state:'free',reason:null,mine:null})};
      }
      if(url==='/api/network/guides')return{ok:!state.guidesHttp,status:state.guidesHttp||200,json:()=>json({ok:!state.guidesHttp})};
      if(url==='/api/network/remote-access/handoff'){
        if(state.handoff)return state.handoff();
        return{ok:true,status:200,json:()=>json({ok:true,url:'https://dashboard.alice-0123456789abcdef0123.serve.auto.network/oauth2/handoff#t=one-time'})};
      }
      if(url==='/api/network/remote-access/publish'){
        const body=JSON.parse(options.body);
        if(state.publish)return state.publish(body);
        const row={mode:body.mode,origin:body.mode==='autonomy'?'https://dashboard.alice-0123456789abcdef0123.serve.auto.network':(body.origin||'http://localhost'),published_at:'2026-09-27T18:00:00.000Z'};
        if(body.mode==='autonomy'){row.reservation_id='11111111-1111-4111-8111-111111111111';row.publisher='personal';row.app_label='dashboard';}
        state.status={...row,recorded:true,route_state:'Unavailable',certificate:'pending',advertised:false,gate:'pending',enrollment:'closed',failed_stage:'certificate'};
        return{ok:true,json:()=>json({ok:true,remote_access:row})};
      }
      throw new Error('unexpected fetch '+url);
    },
  };
  const guides=()=>calls.filter(c=>c.url==='/api/network/guides'&&c.body).map(c=>c.body);
  const factory=new Function(...Object.keys(sandbox),script+'\nreturn welcomeApp;')(...Object.values(sandbox));
  const app=factory();
  app.$root={dataset:{}};
  await app.init();
  await settle(); await settle();   // the full status answer comes behind the page, as in a browser
  // 1. identity done, nothing recorded: Reach your dashboard is current and
  //    NOTHING is preselected (the option that registers is chosen knowingly,
  //    graph://dcdba7fe-3f8); the status carried what the question needs.
  assert.equal(app.step,2);
  assert.equal(app.stepCount(),'Step 2 of 6');
  assert.equal(app.reachChoice,'');
  assert.equal(app.reachCanSubmit(),false);
  assert.equal(app.reachLabelBound,'');
  assert.equal(app.reachOrigin,'https://desktop.tail1234.ts.net:8080');       // prefilled from the certificate
  assert.equal(calls.filter(c=>c.url.includes('/label/check?label=')).length,0);
  // The address's first piece names this computer, prefilled from it.
  assert.equal(app.reachMachine,'macbook-air');
  await wait(300);
  assert.equal(app.reachMachineCheck.ok,true);
  app.reachChoice='autonomy';
  assert.equal(app.reachCanSubmit(),true);                     // no label is fine (random name)
  assert.equal(app.reachSubmitText(),'Continue');
  // 2. the label question: a look-alike is refused with its reason, a good one is available
  state.labelChecks['aut0n0my']={ok:false,label:'aut0n0my',code:'platform_name',against:'autonomy',reason:'That reads as "autonomy", which belongs to the platform.',bound:false};
  app.reachLabel='aut0n0my';app.checkReachLabel();await wait(300);
  assert.equal(app.reachCanSubmit(),false);
  assert.match(app.reachLabelText(),/belongs to the platform/);
  app.reachLabel='boat-lore';app.checkReachLabel();await wait(300);
  assert.equal(app.reachCanSubmit(),true);
  assert.equal(app.reachLabelText(),'Available');
  app.reachMachine='Mac Book';app.checkReachMachine();await wait(300);
  assert.equal(app.reachCanSubmit(),false);
  assert.match(app.reachMachineText(),/letters, digits and hyphens/);
  app.reachMachine='macbook-air';app.checkReachMachine();await wait(300);
  assert.equal(app.reachCanSubmit(),true);
  // 3. publish: one POST with the mode and the label; the browser is not on
  //    the new address yet, so Reach your dashboard stays current while it
  //    sets up, visibly working, the address on its own line.
  // (Registering comes first; its script answers yes here. Without that
  // script the step waits for it, never goes on unregistered.)
  sandbox.window.AutonomyRegistry={offer:async()=>'chosen'};
  await app.submitReach();
  delete sandbox.window.AutonomyRegistry;
  const publish=calls.find(c=>c.url==='/api/network/remote-access/publish');
  assert.deepEqual(publish.body,{mode:'autonomy',label:'boat-lore',app_label:'macbook-air'});
  // Nothing is asked or fetched for the guides; they come with Autonomy.
  assert.deepEqual(guides(),[]);
  assert.equal(app.reach.recorded,true);
  assert.equal(app.step,2);
  assert.equal(app.reachSummary(),'https://dashboard.alice-0123456789abcdef0123.serve.auto.network');
  assert.deepEqual(app.reachOriginParts(),['https://dashboard.','alice-0123\u20260123.','serve.','auto.','network']);
  assert.equal(app.reachStateLine(),'Getting a security certificate');   // no tunnel field: reads as up
  state.status={...state.status,tunnel:'connecting'};app.reachStatus=state.status;
  assert.equal(app.reachStateLine(),'Opening the encrypted tunnel');
  state.status={...state.status,tunnel:'up',certificate_waiting_for:'tunnel'};app.reachStatus=state.status;
  assert.equal(app.reachStateLine(),'Getting a security certificate');   // the step above shows the tunnel
  state.status={...state.status,certificate_waiting_for:null,certificate_attempts:3,certificate_next_attempt_at:null};app.reachStatus=state.status;
  assert.equal(app.reachStateLine(),'Getting a security certificate');   // no counting
  state.status={...state.status,certificate_next_attempt_at:Date.UTC(2026,11,3,18,41)/1000};app.reachStatus=state.status;
  assert.equal(app.reachStateLine(),'Getting a security certificate');
  assert.equal(app.reachWorking(),true);
  // The checklist keeps every step (Mac run 5): finished steps stay, the
  // active one is last, and the next appears only when it starts.
  state.status={...state.status,tunnel:'connecting',certificate:'pending',certificate_attempts:0,certificate_next_attempt_at:null,certificate_waiting_for:null};app.reachStatus=state.status;
  assert.deepEqual(app.reachPhases().map(r=>[r.id,r.state]),[['tunnel','active']]);
  state.status={...state.status,tunnel:'up',certificate:'retrying',certificate_attempts:3};app.reachStatus=state.status;
  assert.deepEqual(app.reachPhases().map(r=>[r.id,r.state]),[['tunnel','done'],['certificate','active']]);
  assert.equal(app.reachPhases()[1].detail,'Trying again');             // a try running: no time, no count
  const later=new Date(Date.now()+600000);
  state.status={...state.status,certificate_next_attempt_at:later.getTime()/1000};app.reachStatus=state.status;
  assert.deepEqual(app.reachPhases().map(r=>[r.id,r.state]),[['tunnel','done'],['certificate','retry']]);   // the ring stands still
  assert.match(app.reachPhases()[1].detail,/^Trying again at \d/);
  state.status={...state.status,certificate_next_attempt_at:null};app.reachStatus=state.status;
  assert.equal(app.reachPhases()[1].label,'Getting a security certificate');
  state.status={...state.status,certificate:'ok',advertised:false};app.reachStatus=state.status;
  assert.deepEqual(app.reachPhases().map(r=>[r.id,r.state]),[['tunnel','done'],['certificate','done'],['publish','active']]);
  assert.equal(app.reachPhases()[2].label,'Putting your address online');
  // The status's own phases list wins when present.
  state.status={...state.status,phases:[{id:'tunnel',state:'done'},{id:'certificate',state:'done'},{id:'publish',state:'done'},{id:'gate',state:'active',detail:'starting'}]};app.reachStatus=state.status;
  assert.deepEqual(app.reachPhases().map(r=>[r.id,r.state,r.detail]),[['tunnel','done',''],['certificate','done',''],['publish','done',''],['gate','active','starting']]);
  delete state.status.phases;
  state.status={...state.status,certificate:'pending',certificate_attempts:0,advertised:false};app.reachStatus=state.status;
  assert.equal(app.reachErrorLine(),'');
  await settle();
  // 4. certificate ok + advertised but gate pending -> polling STOPS (that
  //    state waits on the passkey helper, not on time) and Check again is offered
  state.status={...state.status,certificate:'ok',advertised:true,failed_stage:null};
  await app.pollReach();
  assert.equal(app.reachStateLine(),'Starting the passkey check');
  assert.equal(app.reachProgress().map(r=>r.tone).join(','),'ok,ok,ok,');
  assert.equal(app.reachTimer,null);
  assert.equal(app.reachPollingStopped,true);
  // 4b. a retried certificate is still "Setting up", never an error (M6)
  const retry={...state.status,certificate:'retrying',advertised:false};
  app.reachStatus=retry;
  assert.equal(app.reachErrorLine(),'');
  assert.match(app.reachStateLine(),/^Getting a security certificate/);
  app.reachStatus=state.status;
  // 5. Gate up, but the gateway still loading: nothing is offered yet
  //    (Windows run 10). Once live, the move is ANNOUNCED in a dialog with a
  //    countdown; only Go now (or the countdown's end) asks for the one-time
  //    sign-in link and goes, and Stay here cancels it.
  state.status={...state.status,gate:'up',gateway_state:'loading'};
  app.checkReachAgain();await settle();await settle();
  assert.equal(navigated,null);
  assert.equal(app.handoffReady(),false);
  state.status={...state.status,gateway_state:'healthy'};
  app.checkReachAgain();await settle();await settle();
  assert.equal(navigated,null);
  assert.equal(app.handoffReady(),true);
  assert.equal(app.handoffSeconds,5);
  assert.equal(app.reachTimer,null);
  assert.equal(calls.filter(c=>c.url.endsWith('/handoff')).length,0);   // not minted on open
  app.stayOnThisAddress();
  assert.equal(app.handoffTimer,null);
  assert.equal(app.handoffReady(),false);
  assert.equal(app.reachLiveElsewhere(),true);                         // "Open your new dashboard" stays
  // a refusal keeps the person here with the reason
  state.handoff=async()=>({ok:false,status:409,json:async()=>({ok:false,error:'not_published'})});
  await app.goToFinal();
  assert.equal(navigated,null);
  assert.match(app.handoffError,/isn.t ready yet/);
  // an expired sign-in on this computer asks for it again, then comes back
  state.handoff=async()=>({ok:false,status:401,json:async()=>({ok:false,error:'authentication_required'})});
  await app.goToFinal();
  assert.equal(navigated,'/unlock?next=%2Fwelcome');
  navigated=null;
  // each click mints a fresh link and goes
  state.handoff=null;
  await app.goToFinal();
  assert.equal(navigated,'https://dashboard.alice-0123456789abcdef0123.serve.auto.network/oauth2/handoff#t=one-time');
  assert.equal(calls.filter(c=>c.url.endsWith('/handoff')&&c.method==='POST').length,3);
  // 5b. destroy() clears every timer
  app.reachTimer=setInterval(()=>{},60000);app.handoffTimer=setInterval(()=>{},60000);app.destroy();
  assert.equal(app.reachTimer,null);
  // 6. errors are exact and the step stays current
  const app2=factory();app2.$root={dataset:{}};state.status=unrecorded();
  await app2.init();
  state.publish=async(body)=>({ok:false,status:409,json:async()=>({ok:false,error:'dashboard_container_unavailable'})});
  app2.reachChoice='local';
  await app2.submitReach();
  assert.match(app2.reachError,/not running as a node container/);
  assert.equal(app2.step,2);
  // 7. Tailscale needs an origin and then goes to it (announced); Local only
  //    stays here and moves on to Secure your account / Create an organization.
  state.publish=null;
  app2.reachChoice='tailscale';app2.reachOrigin='';assert.equal(app2.reachCanSubmit(),false);
  app2.reachOrigin='https://desktop.tail1234.ts.net:8080';assert.equal(app2.reachCanSubmit(),true);
  await app2.submitReach();
  assert.deepEqual(calls[calls.length-1].body,{mode:'tailscale',origin:'https://desktop.tail1234.ts.net:8080'});
  assert.equal(app2.step,2);
  assert.equal(app2.handoffReady(),true);
  navigated=null;await app2.goToFinal();
  assert.equal(navigated,'https://desktop.tail1234.ts.net:8080/welcome');   // no sign-in link on this path
  app2.stayOnThisAddress();
  assert.equal(app2.reachSummary(),'https://desktop.tail1234.ts.net:8080');
  const app3=factory();app3.$root={dataset:{}};state.status=unrecorded();
  await app3.init();app3.reachChoice='local';await app3.submitReach();
  assert.deepEqual(calls[calls.length-1].body,{mode:'local'});
  assert.equal(app3.handoffReady(),false);
  assert.equal(app3.step,'vault');      // Your vault comes next on every path (explanation only here)
  app3.vaultContinue();
  assert.equal(app3.step,4);            // no passkey ceremony in this sandbox; no organization yet
  // 8. The Autonomy Network is the registration opt-in (auto-4xz33): its one
  //    entry point is offered first; declining publishes nothing and leaves
  //    the step on Local only with no error, choosing goes on to publish.
  const offers=[];let answer='declined';
  sandbox.window.AutonomyRegistry={offer:async(opts)=>{offers.push(opts);return answer;}};
  const app4=factory();app4.$root={dataset:{}};state.status=unrecorded();
  await app4.init();
  await wait(300);                                    // the computer-name check
  const before=calls.length;
  app4.reachChoice='autonomy';await app4.submitReach();
  assert.deepEqual(offers,[{reason:'reach'}]);
  assert.equal(calls.slice(before).filter(c=>c.url==='/api/network/remote-access/publish').length,0);
  assert.equal(app4.reachChoice,'local');assert.equal(app4.reachError,'');assert.equal(app4.reachBusy,false);
  answer='chosen';app4.reachChoice='autonomy';await app4.submitReach();
  const published=calls.filter(c=>c.url==='/api/network/remote-access/publish');
  assert.deepEqual(published[published.length-1].body,{mode:'autonomy',app_label:'macbook-air'});
  if(app4.reachTimer){clearInterval(app4.reachTimer);app4.reachTimer=null;}
  delete sandbox.window.AutonomyRegistry;

  // On no choice does Reach send anything about the guides.
  for(const mode of ['local','tailscale']){
    calls.length=0;state.guidesHttp=0;state.publish=null;state.status=unrecorded();
    const own=factory();own.$root={dataset:{}};own.reach=null;
    own.reachChoice=mode;own.reachOrigin='https://desktop.tail1234.ts.net';
    await own.submitReach();
    assert.deepEqual(guides(),[],mode);
    assert.equal(own.reach?.recorded,true);
    own.destroy?.();
  }
  // Go on here: offered from the start of setting up, not only when live;
  // the weekly limit says so plainly, without "two minutes"; the choice
  // holds across a reload (review, 2026-12-23).
  {
    sandbox.localStorage._m.clear();
    const g=factory();g.$root={dataset:{}};
    g.reach={mode:'autonomy',origin:'https://dashboard.alice-0123456789abcdef0123.serve.auto.network',recorded:true};
    g.hasIdentity=true;
    // Go on here only once the address has taken a minute (from the
    // server's published_at, so a reload keeps it), at the weekly limit at once.
    g.reachStatus={...g.reach,certificate:'pending',advertised:false,gate:'pending',published_at:new Date(Date.now()-20000).toISOString()};
    assert.equal(g.step,2);
    assert.equal(g.reachCanGoOnHere(),false);                       // 20 s in: only the steps
    g.reachStatus={...g.reachStatus,published_at:null};
    assert.equal(g.reachCanGoOnHere(),false);                       // unknown start: counted from now
    g.reachSeenAt=Date.now()-61000;
    assert.equal(g.reachCanGoOnHere(),true);                        // a minute after this page saw it: offered
    g.reachSeenAt=0;
    g.reachStatus={...g.reachStatus,published_at:new Date(Date.now()-61000).toISOString()};
    assert.equal(g.reachCanGoOnHere(),true);                        // past the minute
    assert.equal(g.reachWaitLine(),'');
    const tomorrow=new Date();tomorrow.setDate(tomorrow.getDate()+1);tomorrow.setHours(9,30,0,0);
    g.reachStatus={...g.reachStatus,certificate:'retrying',certificate_attempts:3,certificate_waiting_for:'weekly_limit',certificate_next_attempt_at:tomorrow.getTime()/1000};
    const pub=g.reachStatus.published_at;g.reachStatus={...g.reachStatus,published_at:new Date().toISOString()};
    assert.equal(g.reachCanGoOnHere(),true);                        // the weekly limit: at once
    g.reachStatus={...g.reachStatus,published_at:pub};
    assert.equal(g.reachRetryLine(g.reachStatus),'');                 // the weekly limit says it in full
    // No time of a next try: with many waiting it isn't theirs.
    assert.equal(g.reachWaitLine(),'It can take some days. It comes by itself.');
    g.reachStatus={...g.reachStatus,certificate_next_attempt_at:null};
    assert.equal(g.reachWaitLine(),'It can take some days. It comes by itself.');
    g.reachStatus={...g.reachStatus,certificate_waiting_for:'tunnel'};
    assert.equal(g.reachWaitLine(),'');   // another wait keeps the general line
    g.stayOnThisAddress();
    assert.notEqual(g.step,2);
    assert.equal(g.reachCanGoOnHere(),false);
    const again=factory();again.$root={dataset:{}};
    await again.init();
    again.reach={...g.reach};again.reachStatus=null;
    assert.equal(again.staying(),true);            // the same address, after a reload
    assert.equal(again.reachAwayFromFinal(),false);
    again.reach={...g.reach,origin:'https://dashboard.other-0123456789abcdef0123.serve.auto.network'};
    assert.equal(again.staying(),false);           // a later, different address asks again
    assert.equal(state.onboarding.address_waiting,g.reach.origin);   // kept on the dashboard, not in the browser
    sandbox.localStorage._m.clear();state.onboarding={};
  }
  // ?return=summary: opened from the front page's set-up card; once the open
  // step is done, back to the front page. Only that one word; never an
  // invitation.
  for(const [search,back] of [['?return=summary',true],['?return=https://evil.example',false]]){
    sandbox.location.search=search;navigated=null;state.status=unrecorded();
    const r=factory();r.$root={dataset:{}};
    const watchers=[];r.$watch=(key,fn)=>{if(key==='step')watchers.push(fn);};
    await r.init();
    assert.equal(r.invited,false,search);   // 'return' alone is no invitation
    assert.equal(r.returnToFront,back,search);
    assert.equal(r.returnFrom,2,search);
    r.reach={mode:'local',origin:'http://localhost',recorded:true};
    watchers.forEach(fn=>fn());
    assert.equal(navigated,back?'/summary':null,search);
    r.destroy?.();
  }
  sandbox.location.search='';
  // A name of one's own (operator, 2026-12-23): asked only once registered;
  // chosen before publishing; refused -> today's kind of address in one tap.
  {
    // Before registering the server can't be asked: 'unknown'.
    state.names={domain:'serve.auto.network',state:'unknown',mine:null};
    state.nameAnswers={maya:{name:'maya',domain:'serve.auto.network',state:'refused',reason:'short',mine:null}};
    state.status=unrecorded();state.publish=null;calls.length=0;
    const n=factory();n.$root={dataset:{}};await n.init();
    assert.equal(n.namesMode(),false);
    let offered=0;sandbox.window.AutonomyRegistry={offer:async()=>{offered+=1;
      state.names={domain:'serve.auto.network',state:'ready',mine:null};return 'chosen';}};
    n.reachChoice='autonomy';
    n.checkReachMachine();await wait(300);                  // the prefilled computer's name, checked
    await n.submitReach();                                   // registers, then asks for a name
    assert.equal(offered,1);
    assert.equal(n.namesMode(),true);
    assert.equal(calls.filter(c=>c.url==='/api/network/remote-access/publish').length,0);
    n.reachName='maya';n.checkReachName();await wait(300);
    assert.equal(n.reachNameText(),'At least six characters.');
    assert.equal(n.reachCanSubmit(),false);
    n.reachName='maya12';n.checkReachName();await wait(300);
    assert.equal(n.reachNameText(),'Free.');
    assert.equal(n.reachNameAddress(),'macbook-air.maya12.serve.auto.network');
    state.publish=async()=>({ok:false,status:409,json:async()=>({ok:false,error:'name_taken'})});
    await n.submitReach();
    assert.equal(offered,1);                                 // not asked twice
    const tried=calls.filter(c=>c.url==='/api/network/remote-access/publish');
    assert.deepEqual(tried[tried.length-1].body,{mode:'autonomy',app_label:'macbook-air',name:'maya12'});
    assert.equal(n.reachNameFailed,true);
    assert.equal(n.reachError,'Somebody took that name a moment ago. Choose another, or go on without one.');
    state.publish=null;
    await n.useTodaysAddress();
    const again=calls.filter(c=>c.url==='/api/network/remote-access/publish');
    assert.deepEqual(again[again.length-1].body,{mode:'autonomy',app_label:'macbook-air'});   // today's kind, no name
    assert.equal(n.reach.recorded,true);
    if(n.reachTimer){clearInterval(n.reachTimer);n.reachTimer=null;}
    delete sandbox.window.AutonomyRegistry;
    // 'unknown' is asked again by itself before it's said; Continue waits.
    {
      let asked=0;const keep=state.nameAnswers;
      state.nameAnswers=new Proxy({}, {get:(o,k)=>k==='slow12'?(++asked<3?{name:'slow12',domain:'serve.auto.network',state:'unknown',reason:null,mine:null}:{name:'slow12',domain:'serve.auto.network',state:'free',reason:null,mine:null}):undefined});
      const r=factory();r.$root={dataset:{}};r.names={domain:'serve.auto.network',mine:null};r.reachNameRetryMs=[20,20];
      r.reachChoice='autonomy';r.reachName='slow12';r.checkReachName();
      await wait(270);assert.equal(r.reachCanSubmit(),false);           // still asking
      assert.equal(r.reachNameAddress(),'');                            // no address before it's theirs
      await wait(100);assert.equal(asked,3);assert.equal(r.reachNameText(),'Free.');
      state.nameAnswers=keep;
    }
    // A server that doesn't give names out: straight on with today's kind.
    state.names={domain:'serve.auto.network',state:'unknown',mine:null};state.status=unrecorded();calls.length=0;
    const u=factory();u.$root={dataset:{}};await u.init();
    u.reachChoice='autonomy';u.checkReachMachine();await wait(300);
    sandbox.window.AutonomyRegistry={offer:async()=>'chosen'};await u.submitReach();delete sandbox.window.AutonomyRegistry;
    assert.equal(u.namesMode(),false);
    assert.equal(calls.filter(c=>c.url==='/api/network/remote-access/publish').length,1);
    if(u.reachTimer){clearInterval(u.reachTimer);u.reachTimer=null;}
    // Their name from another computer stands filled in.
    state.registered=true;state.names={domain:'serve.auto.network',state:'ready',mine:'maya12'};state.status=unrecorded();
    const h=factory();h.$root={dataset:{}};await h.init();await wait(50);
    assert.equal(h.reachName,'maya12');assert.equal(h.reachNameText(),'This is your name.');
    // Registered, page closed before choosing, back again: the choice stands
    // there, and the registration isn't offered a second time.
    state.names={domain:'serve.auto.network',state:'ready',mine:null};state.status=unrecorded();calls.length=0;
    let again2=0;sandbox.window.AutonomyRegistry={offer:async()=>{again2+=1;return 'chosen';}};
    const b=factory();b.$root={dataset:{}};await b.init();await wait(50);
    b.reachChoice='autonomy';assert.equal(b.namesMode(),true);
    b.reachName='maya12';b.checkReachName();b.checkReachMachine();await wait(300);
    await b.submitReach();
    assert.equal(again2,0);
    assert.equal(calls.filter(c=>c.url==='/api/network/remote-access/publish').length,1);
    if(b.reachTimer){clearInterval(b.reachTimer);b.reachTimer=null;}
    delete sandbox.window.AutonomyRegistry;
    // Not registered (or declined): nothing about names is asked on arrival,
    // so no connection to auto.network is started before the yes.
    state.registered=false;state.names={domain:'serve.auto.network',state:'ready',mine:null};calls.length=0;
    const x=factory();x.$root={dataset:{}};await x.init();await wait(50);
    assert.equal(calls.some(c=>c.url.startsWith('/api/network/remote-access/name')),false);
    assert.equal(x.namesMode(),false);
    delete state.registered;delete state.names;delete state.nameAnswers;
  }
  console.log('PASS: welcome reach step: choices, label check, publish, status-driven landing, errors, registration opt-in');
}
main().then(()=>process.exit(0)).catch(e=>{console.error(e);process.exit(1);});
