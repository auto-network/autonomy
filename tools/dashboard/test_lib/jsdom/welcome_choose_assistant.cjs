// Choose your assistant (operator, 2026-12-03): Get started scans this
// computer, shows what it found as choices, and imports ONLY the one the
// person picks before starting the first session. Nothing is imported by
// the scan, and nothing found offers the assistants to sign in to.
const fs=require('node:fs');
const assert=require('node:assert/strict');
const script=fs.readFileSync(require('node:path').resolve(__dirname,'../../static/js/pages/welcome.js'),'utf8');

async function main(){
  const calls=[];let navigated=null;
  const state={scan:null,importUsable:null};
  const sandbox={
    window:{addEventListener(){},dispatchEvent(){}},
    document:{addEventListener(){},visibilityState:'visible',documentElement:{classList:{add(){},remove(){},contains(){return false;}}}},
    location:{search:'',hash:'',hostname:'localhost',host:'localhost',assign(url){navigated=url;},replace(){}},
    localStorage:(()=>{const m=new Map();return{getItem:k=>m.has(k)?m.get(k):null,setItem:(k,v)=>m.set(k,String(v)),removeItem:k=>m.delete(k),clear:()=>m.clear()};})(),
    navigator:{clipboard:null},
    URLSearchParams,
    Event:class{constructor(n){this.type=n;}},
    setInterval,clearInterval,setTimeout,clearTimeout,
    fetch:async(url,options={})=>{
      calls.push({url,method:options.method||'GET',body:options.body?JSON.parse(options.body):null});
      const json=async(v)=>v;
      if(url==='/api/plugins/getting_started/harnesses')return{ok:true,json:()=>json(state.scan)};
      if(url==='/api/plugins/getting_started/harnesses/import'){
        const pick=JSON.parse(options.body).harness;
        return{ok:true,json:()=>json({harnesses:[],usable:state.importUsable||[pick]})};
      }
      if(url==='/api/session/create'){
        if(state.createFails)return{ok:false,status:500,json:()=>json({error:'no room'})};
        if(state.createNeedsSignin)return{ok:false,status:503,json:()=>json({error:'No assistant is signed in on this computer yet.',needs:'assistant-sign-in'})};
        return{ok:true,status:202,json:()=>json({tmux_name:'auto-1203-000001',pending:true})};
      }
      if(url==='/api/onboarding/state'&&options.method==='POST'){
        if(state.onboardingStatus)return{ok:false,status:state.onboardingStatus,json:()=>json({})};
        return{ok:true,json:()=>json({ok:true})};
      }
      if(url==='/api/plugins/getting_started/signin'){
        if(state.signinStatus)return{ok:false,status:state.signinStatus,json:()=>json({error:'busy'})};
        state.view={id:'s1',harness:JSON.parse(options.body).harness,state:'starting',link:null,code:null,needs_paste:false,account:null,detail:null};
        return{ok:true,json:()=>json(state.view)};
      }
      if(url==='/api/plugins/getting_started/signin/s1')return{ok:true,json:()=>json(state.view)};
      if(url==='/api/plugins/getting_started/signin/s1/paste'){
        state.view={...state.view,state:'waiting',needs_paste:false};return{ok:true,json:()=>json(state.view)};
      }
      if(url==='/api/plugins/getting_started/signin/s1/cancel'){state.view={...state.view,state:'cancelled'};return{ok:true,json:()=>json({ok:true})};}
      if(url==='/api/session/auto-1203-000001'){
        state.sessionGets=(state.sessionGets||0)+1;
        if(state.sessionGone)return{ok:false,status:404,json:()=>json({error:'not found'})};
        if(state.sessionThrow)throw new Error('network');
        const v=state.sessionView||{state:'ACTIVE',start_failure:null};
        return{ok:true,status:200,json:()=>json({session_id:'auto-1203-000001',is_live:v.state!=='FAILED'&&v.state!=='ENDED',...v})};
      }
      if(url==='/api/session-images'){
        if(state.imagesThrow)throw new Error('network');
        if(!state.images)return{ok:false,status:404,json:()=>json({})};
        return{ok:true,status:200,json:()=>json(state.images)};
      }
      if(url==='/api/session-images/try'&&state.tryUnavailable){state.images={state:'failed',started_at:null,step:null,reason:'Nothing is preparing them.',error_end:null,next_try_at:null,tries:3};return{ok:false,status:503,json:()=>json(state.images)};}
      if(url==='/api/session-images/try'){state.images={state:'building',started_at:'2026-12-23T08:00:00Z',step:null,reason:null,error_end:null,next_try_at:null,tries:1};return{ok:true,status:202,json:()=>json(state.images)};}
      throw new Error('unexpected fetch '+url);
    },
  };
  const factory=new Function(...Object.keys(sandbox),script+'\nreturn welcomeApp;')(...Object.values(sandbox));

  // 1. Two sign-ins found, one usable: the sheet opens on them with the
  //    usable one picked, and the scan imported nothing.
  state.scan={harnesses:[
    {harness:'claude',found:true,usable:true,account:'maya@example.com',where:'this computer'},
    {harness:'codex',found:true,usable:false,account:'maya@example.com',where:'this computer'},
    {harness:'grok',found:false,usable:false}],usable:['claude'],home:'/Users/maya'};
  const app=factory();
  await app.goToWorkspace();
  assert.equal(app.assistantOpen,true);
  assert.equal(app.assistantMode,'found');
  assert.equal(app.assistantPick,'claude');
  assert.deepEqual(app.assistantFound().map(h=>h.harness),['claude','codex']);
  assert.equal(app.assistantWhere(app.assistantFound()[1]),'Found on this computer · needs signing in again');
  assert.equal(calls.filter(c=>c.url.endsWith('/import')).length,0);
  assert.equal(navigated,null);
  // 2. Use: only the chosen one is imported; the sheet closes back to the
  //    step list with everything checked, and Launch your first session
  //    starts the session on it (operator, Mac run 5).
  await app.useAssistant();
  const imports=calls.filter(c=>c.url.endsWith('/import'));
  assert.deepEqual(imports.map(c=>c.body),[{harness:'claude'}]);
  assert.equal(app.assistantOpen,false);
  assert.equal(app.assistantReady,'claude');
  assert.equal(navigated,null);
  await app.launchFirstSession();
  assert.deepEqual(calls.find(c=>c.url==='/api/session/create').body,{project:'getting-started',harness:'claude'});
  assert.equal(navigated,'/session/auto-1203-000001');

  // 3. A pick the import cannot use stays on the sheet with the reason.
  navigated=null;state.importUsable=[];
  const app2=factory();
  await app2.goToWorkspace();
  await app2.useAssistant();
  assert.match(app2.assistantError,/could not be used/);
  assert.equal(navigated,null);
  assert.equal(app2.assistantOpen,true);
  state.importUsable=null;

  // 4. Nothing found: the assistants to sign in to.
  state.scan={harnesses:[{harness:'claude',found:false,usable:false},{harness:'codex',found:false,usable:false}],usable:[],home:'/Users/maya'};
  const app3=factory();
  await app3.goToWorkspace();
  assert.equal(app3.assistantMode,'setup');
  state.scan={harnesses:[{harness:'claude',found:true,usable:true,account:'maya@example.com',where:'this computer'}],usable:['claude']};
  await app3.scanAssistants();
  app3.assistantMode='found';
  // 5. Set up a different one, and Back.
  app3.assistantSetUp();assert.equal(app3.assistantMode,'setup');
  app3.assistantBack();assert.equal(app3.assistantMode,'found');
  app3.assistantBack();assert.equal(app3.assistantOpen,false);
  // 6. The in-dashboard sign-in (Claude): start, the link with a paste
  //    field, paste, connected, then the session starts on that harness.
  navigated=null;
  const app4=factory();
  state.scan={harnesses:[],usable:[]};
  await app4.goToWorkspace();
  app4.assistantPick='claude';
  await app4.startSignin();
  assert.deepEqual(calls.filter(c=>c.url==='/api/plugins/getting_started/signin').pop().body,{harness:'claude',purpose:'onboarding'});
  assert.equal(app4.signin.state,'starting');
  assert.ok(app4.signinTimer);
  state.view={...state.view,state:'link',link:'https://claude.ai/oauth/authorize?x',needs_paste:true};
  await app4.pollSignin();
  assert.equal(app4.signin.needs_paste,true);
  app4.signinPaste='  sk-ant-oat01-abc  ';
  await app4.pasteSignin();
  assert.deepEqual(calls.filter(c=>c.url.endsWith('/paste')).pop().body,{code:'sk-ant-oat01-abc'});
  assert.equal(app4.signin.state,'waiting');
  state.view={...state.view,state:'connected',account:'maya@example.com'};
  await app4.pollSignin();
  assert.equal(app4.signinTimer,null);                 // stops watching once over
  // Connected is not a screen: back to the step list, ready to launch.
  assert.equal(app4.signin,null);
  assert.equal(app4.assistantOpen,false);
  assert.equal(app4.assistantReady,'claude');
  navigated=null;
  const importsBefore=calls.filter(c=>c.url.endsWith('/import')).length;
  await app4.launchFirstSession();
  assert.equal(calls.filter(c=>c.url.endsWith('/import')).length,importsBefore);   // already imported
  assert.deepEqual(calls.filter(c=>c.url==='/api/session/create').pop().body,{project:'getting-started',harness:'claude'});
  assert.equal(navigated,'/session/auto-1203-000001');
  // 7. Back during a sign-in cancels it; nothing is left half-connected.
  const app5=factory();
  await app5.goToWorkspace();
  app5.assistantPick='codex';
  await app5.startSignin();
  app5.assistantBack();
  await new Promise(r=>setTimeout(r,0));
  assert.equal(app5.signin,null);
  assert.equal(calls.filter(c=>c.url.endsWith('/cancel')).length,1);
  assert.equal(app5.assistantOpen,true);               // back to the cards, not out
  // 8. Too many in progress is said plainly.
  state.signinStatus=429;
  await app5.startSignin();
  assert.match(app5.assistantError,/already running/);
  state.signinStatus=null;
  // 9. Getting started records the finished onboarding once the session
  //    exists, so the Welcome page stops opening by itself; a failed start
  //    leaves onboarding open (review, 2026-12-23).
  const finished=calls.filter(c=>c.url==='/api/onboarding/state'&&c.method==='POST'&&c.body&&c.body.finished);
  assert.ok(finished.length>=1);
  const createdAt=calls.findIndex(c=>c.url==='/api/session/create');
  const finishedAt=calls.findIndex(c=>c.url==='/api/onboarding/state'&&c.method==='POST'&&c.body&&c.body.finished);
  assert.ok(createdAt>=0&&finishedAt>createdAt,'finished after the session exists');
  state.createFails=true;
  const appF=factory();appF.assistantReady='claude';
  const before=calls.filter(c=>c.body&&c.body.finished).length;
  await appF.launchFirstSession();
  assert.match(appF.startError,/no room/);
  assert.equal(calls.filter(c=>c.body&&c.body.finished).length,before,'a failed start records nothing');
  state.createFails=false;
  // 10. "Just me for now" resolves step 4 without an organization.
  const app6=factory();
  app6.hasIdentity=true;app6.reach={recorded:true,mode:'local',origin:'http://localhost'};app6.hasRecovery=true;app6.passkeysForHost=1;
  app6.vaultRemote='seen';
  assert.equal(app6.step,4);
  await app6.justMe();
  assert.equal(app6.step,5);
  assert.deepEqual(calls.filter(c=>c.url==='/api/onboarding/state'&&c.method==='POST').pop().body,{org_step:'skipped'});
  assert.equal(app6.orgSkipNote,'');
  state.onboardingStatus=500;
  const app7=factory();
  await app7.justMe();
  assert.equal(app7.orgSkipped,true);
  assert.match(app7.orgSkipNote,/could not be saved/);
  state.onboardingStatus=null;
  // 11. The line about keeping the sign-in is the operator's own sentence.
  const app8=factory();
  assert.equal(app8.assistantKeepLine(),'Your sign-in is kept in a secure vault on your own machine.');
  // 12. The splash before step 1 shows once per address; Get started goes
  //     straight to step 1 (the identity overlay).
  const app9=factory();
  assert.equal(app9.splashSeen,false);
  let opened=0;sandbox.window.AutonomyOnboarding={open:()=>{opened+=1;}};
  app9.getStarted();
  assert.equal(app9.splashSeen,true);
  assert.equal(opened,1);
  delete sandbox.window.AutonomyOnboarding;
  // 13. Your vault follows Secure your account (operator, 2026-12-04); the
  //     question only on the Autonomy Network.
  const appV=factory();
  appV.hasIdentity=true;appV.hasRecovery=true;appV.passkeysForHost=1;appV.stayHere=true;
  appV.reach={recorded:true,mode:'local',origin:'http://localhost'};
  // This computer only (operator, choice A): the explanation, no question.
  assert.equal(appV.showVault(),true);
  assert.equal(appV.vaultAsks(),false);
  assert.equal(appV.vaultOnTailnet(),false);
  assert.equal(appV.stepTotal(),6);
  appV.reach={recorded:true,mode:'autonomy',origin:'https://home.maya-0123456789abcdef0123.serve.auto.network'};
  appV.reachStatus=appV.reach;
  appV.hasRecovery=false;
  assert.equal(appV.step,3);                           // Secure your account comes first
  appV.hasRecovery=true;
  assert.equal(appV.step,'vault');
  assert.equal(appV.stepCount(),'Step 4 of 6');
  assert.equal(appV.displayNo(3),3);
  assert.equal(appV.displayNo('vault'),4);
  assert.equal(appV.displayNo(5),6);
  // The question is asked only once a restart obeys it (review,
  // 2026-12-23): until then the Autonomy Network path explains and stores
  // nothing, like the others.
  assert.equal(appV.vaultAsks(),false);
  const postsV=calls.filter(c=>c.url==='/api/onboarding/state'&&c.method==='POST').length;
  appV.vaultContinue();
  assert.equal(calls.filter(c=>c.url==='/api/onboarding/state'&&c.method==='POST').length,postsV);
  assert.equal(appV.vaultRemote,'seen');
  assert.equal(appV.step,4);
  assert.equal(appV.stepCount(),'Step 5 of 6');
  assert.doesNotMatch(appV.vaultSummary(),/Waits for you/);
  // The assistant sheet counts like every other step (Step 6 of 6).
  appV.hasOrg=true;
  assert.equal(appV.stepCount(),'Step 6 of 6');
  // "Recovery code saved." only when it was really read.
  appV.recoveryRead=false;appV.passkeysForHost=0;
  assert.equal(appV.secureDoneLine(),'Your account is set up.');
  appV.recoveryRead=true;
  assert.equal(appV.secureDoneLine(),'Recovery code saved.');
  appV.passkeysForHost=1;
  assert.equal(appV.secureDoneLine(),'Recovery code saved, and a passkey for this address.');
  // On a Tailnet the vault step explains and moves on: no question, nothing
  // POSTed, remembered for this address.
  const appT=factory();
  appT.hasIdentity=true;appT.hasRecovery=true;appT.passkeysForHost=1;appT.stayHere=true;
  appT.reach={recorded:true,mode:'tailscale',origin:'https://desktop.tail1234.ts.net:8080'};appT.reachStatus=appT.reach;
  assert.equal(appT.step,'vault');
  assert.equal(appT.vaultAsks(),false);
  assert.equal(appT.stepCount(),'Step 4 of 6');
  const postsBefore=calls.filter(c=>c.url==='/api/onboarding/state'&&c.method==='POST').length;
  appT.vaultContinue();
  assert.equal(appT.vaultRemote,'seen');
  assert.equal(appT.step,4);
  assert.equal(calls.filter(c=>c.url==='/api/onboarding/state'&&c.method==='POST').length,postsBefore);
  // A device setting up from elsewhere isn't "this computer".
  sandbox.location.hostname='localhost';
  const appH=factory();appH.userName='Maya Chen';
  assert.equal(appH.youLine(),'You\u2019re Maya Chen on this computer.');
  assert.equal(appH.hereOnlyLabel(),'This computer only');
  assert.equal(appH.hereOnlyLine(),'Only this machine can open Autonomy. You can change this later.');
  sandbox.location.hostname='192.168.1.20';
  assert.equal(appH.youLine(),'You\u2019re Maya Chen on the computer it runs on.');
  assert.equal(appH.hereOnlyLabel(),'Only the computer it runs on');
  // The line follows the label: from a phone, 'this machine' would be the phone.
  assert.equal(appH.hereOnlyLine(),'Only the computer Autonomy runs on can open it. You can change this later.');
  // Copy says what happened.
  appH.signin={code:'ABCD-1234'};
  sandbox.navigator.clipboard={writeText:async()=>{}};
  appH.copySigninCode();await new Promise(r=>setTimeout(r,0));
  assert.equal(appH.signinCopied,'Copied');
  sandbox.navigator.clipboard={writeText:async()=>{throw new Error('denied');}};
  appH.copySigninCode();await new Promise(r=>setTimeout(r,0));
  assert.match(appH.signinCopied,/Couldn\u2019t copy, select it instead/);
  // Session images on a new machine (auto-g5pi0): step 6 says so before the
  // launch, and the launch waits for them.
  const appI=factory();appI.assistantReady='codex';
  await appI.loadImages();
  assert.equal(appI.images,null);                   // no route here: launch as before
  assert.equal(appI.imagesReady(),true);
  state.images={state:'building',started_at:'2026-12-23T08:00:00Z',step:null,reason:null,error_end:null,next_try_at:null,tries:1};
  await appI.loadImages();clearTimeout(appI.imagesTimer);
  assert.equal(appI.imagesReady(),false);
  const createsBefore=calls.filter(c=>c.url==='/api/session/create').length;
  await appI.launchFirstSession();
  assert.equal(calls.filter(c=>c.url==='/api/session/create').length,createsBefore,'no launch while building');
  // A lost reply in the middle of building: it keeps asking.
  state.imagesThrow=true;
  await appI.loadImages();
  assert.ok(appI.imagesTimer,'asked again after a lost reply');clearTimeout(appI.imagesTimer);
  assert.equal(appI.images.state,'building');
  state.imagesThrow=false;
  state.images={state:'failed',started_at:null,step:'31/47',reason:'The network was not reachable.',error_end:'...',next_try_at:'2026-12-23T08:05:00Z',tries:1};
  await appI.loadImages();clearTimeout(appI.imagesTimer);
  assert.match(appI.imagesNextTry(),/^It tries again by itself at /);
  state.images={...state.images,next_try_at:null,tries:3};
  await appI.loadImages();
  assert.equal(appI.imagesNextTry(),'');
  await appI.tryImagesNow();clearTimeout(appI.imagesTimer);
  assert.ok(calls.some(c=>c.url==='/api/session-images/try'&&c.method==='POST'));
  assert.equal(appI.images.state,'building');
  // Nothing is preparing them: Try now answers 503 and says it couldn't start.
  state.tryUnavailable=true;
  await appI.tryImagesNow();clearTimeout(appI.imagesTimer);
  assert.equal(appI.imagesTryNote,'That couldn\u2019t be started.');
  assert.equal(appI.images.reason,'Nothing is preparing them.');
  state.tryUnavailable=false;
  state.images={state:'ready',started_at:null,step:null,reason:null,error_end:null,next_try_at:null,tries:0};
  await appI.loadImages();
  assert.equal(appI.imagesReady(),true);
  assert.equal(appI.imagesTimer,null,'no more asking once ready');
  // The way out: finished, then the dashboard.
  const appO=factory();appO.images={state:'failed',next_try_at:null};
  navigated=null;
  await appO.goOnWithoutSession();
  assert.equal(navigated,'/summary');
  assert.ok(calls.filter(c=>c.url==='/api/onboarding/state'&&c.body&&c.body.finished).length>=1);
  state.images=null;
  // /welcome?assistant=1 opens the sheet again after setup, and is no invitation.
  sandbox.location.search='?assistant=1';
  state.scan={harnesses:[],home:'/home/maya'};
  const appA=factory();appA.$root={dataset:{}};
  appA.refresh=async function(){this.hasIdentity=true;};
  await appA.init();
  await new Promise(r=>setTimeout(r,20));
  assert.equal(appA.invited,false);
  assert.equal(appA.assistantOpen,true);
  // During onboarding (no data-setup=done) Back stays on the page.
  navigated=null;appA.assistantBack();
  assert.equal(navigated,null);
  // After setup (data-setup=done): Back and a finished sign-in lead to the front page.
  const appB=factory();appB.$root={dataset:{setup:'done'}};appB.refresh=async function(){this.hasIdentity=true;};
  await appB.init();await new Promise(r=>setTimeout(r,20));
  assert.equal(appB.assistantReturn,true);
  navigated=null;appB.assistantBack();
  assert.equal(navigated,'/summary');
  navigated=null;appB.assistantConnected('claude');
  assert.equal(navigated,'/summary');
  // /welcome?start=1 (the front page's Start a session): chosen -> it starts.
  sandbox.location.search='?start=1';
  state.sessionView={state:'ACTIVE',start_failure:null};
  const appSt=factory();appSt.$root={dataset:{setup:'done'}};appSt.refresh=async function(){this.hasIdentity=true;};
  await appSt.init();await new Promise(r=>setTimeout(r,20));
  assert.equal(appSt.assistantOpen,true);assert.equal(appSt.invited,false);
  const createsSt=calls.filter(c=>c.url==='/api/session/create').length;navigated=null;
  appSt.assistantConnected('claude');await new Promise(r=>setTimeout(r,30));
  assert.equal(calls.filter(c=>c.url==='/api/session/create').length,createsSt+1);
  assert.equal(navigated,'/session/auto-1203-000001');
  navigated=null;const appSt2=factory();appSt2.$root={dataset:{setup:'done'}};appSt2.refresh=async function(){this.hasIdentity=true;};
  await appSt2.init();await new Promise(r=>setTimeout(r,20));appSt2.assistantBack();
  assert.equal(navigated,'/summary');
  state.sessionView=null;
  // start=1 while the images are prepared: no create yet; ready -> exactly one.
  sandbox.location.search='?start=1';
  state.images={state:'building',started_at:'2026-12-23T12:00:00Z',step:null,reason:null,error_end:null,next_try_at:null,tries:1};
  state.sessionView={state:'ACTIVE',start_failure:null};
  const appW=factory();appW.$root={dataset:{setup:'done'}};appW.refresh=async function(){this.hasIdentity=true;};
  await appW.init();await new Promise(r=>setTimeout(r,20));
  const cW=calls.filter(c=>c.url==='/api/session/create').length;
  appW.assistantConnected('claude');await new Promise(r=>setTimeout(r,30));clearTimeout(appW.imagesTimer);
  assert.equal(appW.launchWhenReady,true);
  assert.equal(calls.filter(c=>c.url==='/api/session/create').length,cW,'no create while building');
  state.images={state:'ready',started_at:null,step:null,reason:null,error_end:null,next_try_at:null,tries:0};
  await appW.loadImages();await new Promise(r=>setTimeout(r,30));
  assert.equal(calls.filter(c=>c.url==='/api/session/create').length,cW+1,'exactly one create once ready');
  // the operator's own /welcome after set-up records no finish
  const fW=calls.filter(c=>c.body&&c.body.finished).length;
  assert.equal(appW.setupOpen,false);
  await appW.recordFinished();
  assert.equal(calls.filter(c=>c.body&&c.body.finished).length,fW);
  state.images=null;state.sessionView=null;
  sandbox.location.search='';
  // A launch that needs a sign-in reopens the sheet with its sentence.
  state.createNeedsSignin=true;
  const appN=factory();appN.assistantReady='codex';
  await appN.launchFirstSession();
  assert.equal(appN.assistantOpen,true);
  assert.equal(appN.assistantReady,'');
  assert.equal(appN.assistantError,'No assistant is signed in on this computer yet.');
  assert.equal(appN.startError,'');
  state.createNeedsSignin=false;
  // Step 6 waits for the first session to RUN before set-up counts as
  // finished (review B), against the real shape of GET /api/session/<name>.
  const finishes=()=>calls.filter(c=>c.url==='/api/onboarding/state'&&c.body&&c.body.finished).length;
  const fresh=()=>{const a=factory();a.assistantReady='claude';return a;};
  // still starting: no finish, no navigation; then it runs
  state.sessionView={state:'LAUNCHING',start_failure:null};navigated=null;
  let fb=finishes();const appS=fresh();
  await appS.launchFirstSession();clearTimeout(appS.firstTimer);
  assert.equal(finishes(),fb);assert.equal(navigated,null);assert.equal(appS.startBusy,true);
  assert.deepEqual(JSON.parse(sandbox.localStorage.getItem('autonomy.welcome.firstSession:localhost')),{name:'auto-1203-000001',harness:'claude'});
  state.sessionView={state:'STOPPING',start_failure:null};
  await appS.watchFirstSession('auto-1203-000001');clearTimeout(appS.firstTimer);
  assert.equal(finishes(),fb,'STOPPING is not yet');
  appS.firstSession.since=Date.now()-61000;
  await appS.watchFirstSession('auto-1203-000001');clearTimeout(appS.firstTimer);
  assert.equal(appS.firstSlow,true);
  state.sessionView={state:'ACTIVE',start_failure:null};
  await appS.watchFirstSession('auto-1203-000001');
  assert.equal(finishes(),fb+1);assert.equal(navigated,'/session/auto-1203-000001');
  assert.equal(sandbox.localStorage.getItem('autonomy.welcome.firstSession:localhost'),null);
  // a reload while starting: the same session, on step 6, with its assistant;
  // then it fails and Try again starts exactly one with that assistant
  state.sessionView={state:'LAUNCHING',start_failure:null};
  sandbox.localStorage.setItem('autonomy.welcome.firstSession:localhost',JSON.stringify({name:'auto-1203-000001',harness:'codex'}));
  const createsNow=calls.filter(c=>c.url==='/api/session/create').length;
  const appR=factory();appR.$root={dataset:{}};
  appR.refresh=async function(){Object.assign(this,{hasIdentity:true,userName:'Maya Chen',
    reach:{recorded:true,mode:'local',origin:'http://localhost'},hasRecovery:true,recoveryRead:true,passkeysForHost:1,
    vaultRemote:'seen',orgSkipped:true});};
  await appR.init();await new Promise(r=>setTimeout(r,20));clearTimeout(appR.firstTimer);
  assert.equal(appR.firstSession.name,'auto-1203-000001');
  assert.equal(appR.step,5,'the reload lands on step 6 (Software updates, where these lines stand)');
  assert.equal(appR.assistantReady,'codex');
  assert.equal(calls.filter(c=>c.url==='/api/session/create').length,createsNow,'no second start');
  state.sessionView={state:'FAILED',start_failure:{reason:'The session\u2019s folder could not be prepared.',needs:null}};
  await appR.watchFirstSession('auto-1203-000001');
  assert.equal(appR.firstFailure,'The session\u2019s folder could not be prepared.');
  state.sessionView={state:'LAUNCHING',start_failure:null};
  await appR.retryFirstSession();clearTimeout(appR.firstTimer);
  const creates=calls.filter(c=>c.url==='/api/session/create');
  assert.equal(creates.length,createsNow+1,'exactly one start');
  assert.deepEqual(creates[creates.length-1].body,{project:'getting-started',harness:'codex'});
  assert.equal(appR.firstSlow,false,'a new try is not slow');
  appR.forgetFirstSession();
  // ended before it could be opened: its sentence and the ways out
  state.sessionView={state:'ENDED',start_failure:null};
  const appE=fresh();
  await appE.launchFirstSession();
  assert.equal(appE.firstFailure,'Your first session ended before it opened.');
  assert.equal(appE.startBusy,false);
  // no answers: after ten the way out stands there
  state.sessionGone=false;
  const appM=fresh();state.sessionView={state:'LAUNCHING',start_failure:null};
  await appM.launchFirstSession();clearTimeout(appM.firstTimer);
  appM.firstSession.misses=9;state.sessionThrow=true;
  await appM.watchFirstSession('auto-1203-000001');clearTimeout(appM.firstTimer);
  assert.equal(appM.firstSlow,true);state.sessionThrow=false;appM.forgetFirstSession();
  // start_failure without state (f6a18c7c9 live, the state field not yet): as before
  state.sessionView={start_failure:null};fb=finishes();navigated=null;
  const appP=fresh();
  await appP.launchFirstSession();
  assert.equal(finishes(),fb+1);assert.equal(navigated,'/session/auto-1203-000001');
  // failed for want of a sign-in: the sheet again, its sentence, no finish
  state.sessionView={state:'FAILED',start_failure:{reason:'No assistant is signed in on this computer yet.',needs:'assistant-sign-in'}};
  fb=finishes();navigated=null;const appF2=fresh();
  await appF2.launchFirstSession();
  assert.equal(appF2.assistantOpen,true);assert.equal(appF2.assistantError,'No assistant is signed in on this computer yet.');
  assert.equal(finishes(),fb);assert.equal(navigated,null);
  // failed for another reason: its sentence, Try again, the way out
  state.sessionView={state:'FAILED',start_failure:{reason:'The session\u2019s folder could not be prepared.',needs:null}};
  const appF3=fresh();
  await appF3.launchFirstSession();
  assert.equal(appF3.firstFailure,'The session\u2019s folder could not be prepared.');
  assert.equal(appF3.startBusy,false);assert.equal(finishes(),fb);
  await appF3.goOnWithoutSession();
  assert.equal(finishes(),fb+1);assert.equal(navigated,'/summary');
  // gone
  state.sessionGone=true;const appG=fresh();
  await appG.launchFirstSession();
  assert.match(appG.startError,/gone/);state.sessionGone=false;
  // a dashboard without state/start_failure: as before
  state.sessionView={};fb=finishes();navigated=null;
  const appOld=fresh();
  await appOld.launchFirstSession();
  assert.equal(finishes(),fb+1);assert.equal(navigated,'/session/auto-1203-000001');
  state.sessionView=null;
  console.log('PASS: choose your assistant: scan without import, pick, import only the pick, in-dashboard sign-in, back cancels');
}
main().then(()=>process.exit(0)).catch(e=>{console.error(e);process.exit(1);});
