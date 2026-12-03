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
    document:{addEventListener(){},visibilityState:'visible'},
    location:{search:'',hash:'',assign(url){navigated=url;},replace(){}},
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
      if(url==='/api/session/create')return{ok:true,json:()=>json({tmux_name:'auto-1203-000001'})};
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
  // 2. Use: only the chosen one is imported, then the session starts on it.
  await app.useAssistant();
  const imports=calls.filter(c=>c.url.endsWith('/import'));
  assert.deepEqual(imports.map(c=>c.body),[{harness:'claude'}]);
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

  // 4. Nothing found: the assistants to sign in to; Check again re-scans
  //    and returns to the found choices once a sign-in appears.
  state.scan={harnesses:[{harness:'claude',found:false,usable:false},{harness:'codex',found:false,usable:false}],usable:[],home:'/Users/maya'};
  const app3=factory();
  await app3.goToWorkspace();
  assert.equal(app3.assistantMode,'setup');
  app3.assistantPick='claude';
  await app3.assistantCheckAgain();
  assert.match(app3.assistantError,/No Claude Code sign-in was found/);
  state.scan={harnesses:[{harness:'claude',found:true,usable:true,account:'maya@example.com',where:'this computer'}],usable:['claude']};
  await app3.assistantCheckAgain();
  assert.equal(app3.assistantMode,'found');
  // 5. Set up a different one, and Back.
  app3.assistantSetUp();assert.equal(app3.assistantMode,'setup');
  app3.assistantBack();assert.equal(app3.assistantMode,'found');
  app3.assistantBack();assert.equal(app3.assistantOpen,false);
  console.log('PASS: choose your assistant: scan without import, pick, import only the pick, setup, back');
}
main().then(()=>process.exit(0)).catch(e=>{console.error(e);process.exit(1);});
