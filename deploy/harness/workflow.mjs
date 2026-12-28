// Organization invitation scenario; shared environment and UI driver in ui-harness.mjs.
import {randomBytes} from 'node:crypto';
import {spawnSync} from 'node:child_process';
import {writeFileSync} from 'node:fs';
import {createWorkflow} from './ui-harness.mjs';
import {orgVaultSteps} from './org-vault-steps.mjs';
const onboardingOnly=process.argv.includes('--onboarding-only');
// --org-vault: the organization vault proofs (org-vault-steps.mjs) on this scenario.
const orgVault=process.argv.includes('--org-vault');
// --reach=autonomy: a diagnostic onboarding run that chooses the Autonomy Network
// in step 2 and records what the product reports for the personal publication
// (connector, certificate, gateway) once its own polling stops. The simulation's
// relay issues no certificate, so the run ends there; it exists to witness the
// personal connector behind a live publication (Windows run 5, 2026-09-27).
const reachMode=(process.argv.find(arg=>arg.startsWith('--reach='))||'--reach=local').slice('--reach='.length);
createWorkflow({orgVault,scope:onboardingOnly?'identity-and-organization-onboarding':'membership',output:process.argv.slice(2).find(arg=>!arg.startsWith('--'))}).runScenario(({browser,js,action,waitFor,waitValue,lockAndUnlock,memberRows,click,textOf,setPersonalProfile,openOrganizationSettings,save,withStep,evidence,directory,run,output,alicePort,bobPort,relayOrigin,compose,openFirstTime,onboardToOrganization,finishSetup,openOrganizationScreen})=>{
  const vault=orgVault?orgVaultSteps({browser,js,action,waitFor,click,save,withStep,compose,evidence,alicePort,bobPort,openOrganizationScreen}):null;
  withStep('alice','open alice home',()=>{openFirstTime('alice',alicePort);browser('alice','set','viewport','1280','900');});
  withStep('alice','save fresh start',()=>save('alice','fresh-start',browser('alice','snapshot','-i')));
  // The browser's first page after a cold start can outlast one evaluation's
  // bound; the browser tool's own element wait, twice at most.
  const alicePassword=withStep('alice','create alice password',()=>randomBytes(24).toString('base64url'));
  const aliceStep=(label,fn)=>withStep('alice',label,fn);
  // Step 2, reach this dashboard from anywhere (auto-1zjk8): the simulation's relay
  // issues no certificates, so it records Local only; the Autonomy Network path is
  // the Windows walkthrough's on a real node. Every transition is the product's own.
  if(reachMode==='autonomy'){
    onboardToOrganization('alice',{name:'Alice',password:alicePassword,stopAtReach:true},aliceStep);
    withStep('alice','choose autonomy reach',()=>click('alice','[data-testid="welcome-reach-autonomy"]'));
    withStep('alice','choose a free address',()=>click('alice','[data-testid="welcome-home-kind-continue"]'));
    // With more than one domain the next screen asks which; the first will do.
    withStep('alice','choose a domain',()=>js('alice',`(async()=>{for(let i=0;i<200;i++){const d=document.querySelector('[data-testid="welcome-home-domains"] button');if(d){d.click();return true;}if(document.querySelector('[data-testid="welcome-reach-name"]'))return true;await new Promise(r=>setTimeout(r,50));}throw new Error('UI timeout: a domain or a name');})()`));
    withStep('alice','publish on the autonomy network',()=>action('alice','[data-testid="welcome-reach-submit"]',{},'[data-testid="welcome-reach-progress"]','[data-testid="welcome-reach-error"]',30000));
    // The product polls its own status and stops (Check again appears) on a
    // failed certificate, on the advertised route, or on the live origin. One
    // browser evaluation is bounded at 40 s, so the wait is resumed, not polled.
    withStep('alice','reach polling stops',()=>{let last;for(let i=0;i<8;i++){try{return waitFor('alice','[data-testid="welcome-reach-check"], [data-testid="welcome-reach-done"]','[data-testid="welcome-reach-error"]',35000);}catch(error){last=error;if(!/UI timeout/.test(error.message))throw error;}}throw last;});
    // Two serving-watchdog periods (20 s each) after the product's own polling
    // stops, so a connector the watchdog would start has had its chance.
    withStep('alice','two watchdog periods',()=>spawnSync('sleep',['45']));
    withStep('alice','save reach-autonomy',()=>save('alice','reach-autonomy',{snapshot:browser('alice','snapshot','-i'),
      progress:js('alice',`Array.from(document.querySelectorAll('[data-testid="welcome-reach-progress"] li')).map(e=>e.className+' '+e.textContent.trim())`),
      status:js('alice',`(async()=>{const status=await (await fetch('/api/network/remote-access/status',{cache:'no-store'})).json();const links=await (await fetch('/api/network/published-links',{headers:{'X-Graph-Org':'personal'}})).json();const gateway=await (await fetch('/api/network/service-gateway',{headers:{'X-Graph-Org':'personal'}})).json().catch(()=>null);return {status,links,gateway};})()`)}));
    // The connector's own log and working directory, from inside the node:
    // "launched" with no control listener is a connector that died or never
    // got as far as its listener, and only its log says which.
    withStep('alice','save connector log',()=>{const listing=compose('exec','-T','alice','sh','-c','ls -la /app/data/network/ /run/autonomy-keycache/ 2>&1; for f in /app/data/network/serve-*.log; do echo "== $f"; tail -n 60 "$f"; done 2>&1');evidence.connectorLog=listing;writeFileSync(output+'/connector.log',listing);});
    withStep('alice','personal connector runs behind the publication',()=>{const st=evidence.checkpoints.at(-1).details.status.status.status;evidence.reachStatus=st;if(!st.connector||!st.connector.running)throw new Error('personal connector not running: '+JSON.stringify(st.connector));const stage=(st.stages||[]).find(s=>s.name==='connector');if(stage&&!stage.ok)throw new Error('connector stage not ok: '+stage.detail);});
    evidence.status='passed';
    return;
  }
  // The name, This computer only, Three ways back in, Your vault, then the
  // organization step.
  const reachSummary=onboardToOrganization('alice',{name:'Alice',password:alicePassword},aliceStep);
  withStep('alice','save alice-onboarded',()=>save('alice','alice-onboarded',browser('alice','snapshot','-i')));
  withStep('alice','reach summary names this machine',()=>{if(!/^https?:\/\/(localhost|127\.0\.0\.1)/.test(reachSummary))throw new Error('reach summary is not the local origin: '+reachSummary);evidence.reachSummary=reachSummary;});
  withStep('alice','save alice personal profile',()=>setPersonalProfile('alice','Alice','Organization founder',directory+'fixtures/alice-photo.png'));
  withStep('alice','start org create',()=>action('alice','[data-testid="welcome-create"]',{},'#create-org-name'));
  withStep('alice','submit org name',()=>action('alice','#create-org-submit',{'#create-org-name':'Simulation Organization'},'.or-in-bare','#create-org-error'));
  // A connected organization closes its screen at once and the set-up moves
  // on to Software updates; only a failed registration stays, saying so.
  withStep('alice','confirm org creation',()=>action('alice','.or-ok',{'.or-in-bare':alicePassword},'[data-testid="welcome-software-updates"], [data-testid="create-org-unregistered"], [data-testid="welcome-steps-continue"]','#create-org-error',30000));
  // Alice chose "This computer only" and said yes to nothing: the organization
  // is founded on her machine alone (auto-za800) and no failure is shown.
  withStep('alice','organization founded, no failure shown',()=>{const failed=js('alice',`(()=>{const e=document.querySelector('[data-testid="create-org-unregistered"]');return e&&e.getClientRects().length?e.textContent.trim():''})()`);if(failed)throw new Error('creating the organization reported a failure: '+failed);});
  withStep('alice','the organization is not registered',()=>{const status=js('alice',"fetch('/api/network/binding?org=simulation-organization').then(r=>r.status)");if(status!==404)throw new Error('the organization was registered without a yes: '+status);});
  withStep('alice','the dashboard lists the organization',()=>{
    const orgId=js('alice',"fetch('/api/orgs').then(r=>r.json()).then(j=>{const list=Array.isArray(j)?j:(j.orgs||[]);const hit=list.map(o=>o.org||o).find(o=>o.slug==='simulation-organization');return hit?hit.id:null})");
    if(!orgId)throw new Error('the dashboard lists no organization with slug simulation-organization');
    evidence.organizationId=orgId;
  });
  withStep('alice','save organization-created-and-founded',()=>save('alice','organization-created-and-founded',browser('alice','snapshot','-i')));
  if(onboardingOnly){
    withStep('alice','finish onboarding',()=>waitFor('alice','[data-testid="welcome-open-workspace"]','#create-org-error'));
    withStep('alice','save onboarding-complete',()=>save('alice','onboarding-complete',browser('alice','snapshot','-i')));
    // Step 3 starts the first session in Getting Started and lands on it
    // (design of record graph://5f2f5a49-00d v11 §10.6).
    withStep('alice','go to your workspace',()=>browser('alice','click','[data-testid="welcome-open-workspace"]'));
    // The click navigates; the browser tool waits for the URL change itself
    // (no in-page wait survives a navigation, and the harness record allows
    // no polling loop). A refusal shows on the welcome page instead.
    withStep('alice','first session page',()=>{
      try{browser('alice','wait','--url','**/session/**');}
      catch(error){
        const refusal=js('alice',`(()=>{const e=document.querySelector('[data-testid="welcome-start-error"]');return e&&e.textContent.trim()||'';})()`);
        throw new Error(refusal||String(error));
      }
      return waitFor('alice','[data-testid="session-header"]','.sv-error, [data-testid="session-error"]',20000);});
    withStep('alice','save getting-started-session',()=>save('alice','getting-started-session',{
      snapshot:browser('alice','snapshot','-i'),
      session:js('alice',`(async()=>{const name=location.pathname.split('/').pop();const s=await (await fetch('/api/session/'+name)).json();return {path:location.pathname,tmux_name:name,project:s.project||s.session&&s.session.project||null,startup_state:s.startup_state||s.session&&s.session.startup_state||null,raw:JSON.stringify(s).slice(0,600)};})()`)}));
    evidence.status='passed';
  }else{
    withStep('alice','finish the set-up without a session',()=>finishSetup('alice'));
    withStep('alice','open organization settings',()=>openOrganizationSettings('alice'));
    withStep('alice','open membership rail',()=>openOrganizationScreen('alice','membership','[data-testid="membership-members"]'));
    withStep('alice','open invites tab',()=>action('alice','button[data-tab="invites"]',{},'[data-action="open-mint"]'));
    withStep('alice','open mint form',()=>action('alice','[data-action="open-mint"]',{},'[data-action="mint"]'));
    // The first invitation asks to register, before anything is signed; the
    // yes registers Alice and the organization in one unlock.
    withStep('alice','the invitation offers to register',()=>action('alice','[data-action="mint"]',{'[data-mint-label]':'Bob invitation'},'[data-testid="registry-offer-register"]','.mem-error'));
    withStep('alice','register',()=>action('alice','[data-testid="registry-offer-register"]',{},'.or-in-bare'));
    // One approval (auto-xvqxz): the dialog opens before anything is signed,
    // and its single unlock signs the invitation and publishes its link.
    withStep('alice','registered, the review follows',()=>action('alice','.or-ok',{'.or-in-bare':alicePassword},'[data-testid="approval-dialog"]','[data-testid="registry-offer-detail"], .mem-error',45000));
    withStep('alice','show approval password',()=>action('alice','#primary',{},'#password','.mem-error'));
    withStep('alice','submit approval password',()=>action('alice','.verify',{'#password':alicePassword},'#result[aria-busy="false"] #result-title','.mem-error, #error:not([hidden])'));
    const publicationResult=js('alice',`document.querySelector('[data-testid="approval-dialog"]').shadowRoot.querySelector('#result-title').textContent`);
    if(publicationResult!=='Invitation published')throw new Error('Invitation approval failed: '+js('alice',`document.querySelector('[data-testid="approval-dialog"]').shadowRoot.querySelector('#error').textContent||document.querySelector('[data-testid="approval-dialog"]').shadowRoot.querySelector('#result-copy').textContent`));
    withStep('alice','show invitation code',()=>action('alice','#primary',{},'.mem-link-code','.mem-error'));
    const invitation=textOf('alice','.mem-link-code');
    withStep('alice','finish mint',()=>action('alice','[data-action="finish-mint"]',{},'[data-invite] [data-action="copy"]','.mem-error'));
    // The published link stays displayable: Invitations copies the same link.
    const listed=withStep('alice','copy invitation from the list',()=>js('alice',`(async()=>{let copied=null;Object.defineProperty(navigator,'clipboard',{configurable:true,value:{writeText:async t=>{copied=t;}}});document.querySelector('[data-invite] [data-action="copy"]').click();for(let i=0;i<50&&copied===null;i++)await new Promise(r=>setTimeout(r,20));return copied;})()`));
    if(listed!==invitation)throw new Error('Invitations copies a different link than the one shown at publish: '+listed);
    withStep('alice','save invitation-published',()=>save('alice','invitation-published',browser('alice','snapshot','-i')));
    if(vault)vault.beforeInvite(alicePassword);

    withStep('bob','open bob home',()=>{openFirstTime('bob',bobPort);browser('bob','set','viewport','1280','900');});
    const bobPassword=withStep('bob','create bob password',()=>randomBytes(24).toString('base64url'));
    onboardToOrganization('bob',{name:'Bob',password:bobPassword},(label,fn)=>withStep('bob',label,fn));
    withStep('bob','save bob personal profile',()=>setPersonalProfile('bob','Bob','Joining member'));
    // The welcome rail renders inside the dashboard shell after its fragment
    // loads; observe the control before operating it.
    withStep('bob','wait welcome join',()=>waitFor('bob','[data-testid="welcome-join"]','#onboarding-error, .mem-error'));
    // Clicked on the element: the browser tool clicks a place, and here that
    // place has been "Just me for now" while the page was still settling.
    withStep('bob','open invite input',()=>click('bob','[data-testid="welcome-join"]'));
    withStep('bob','wait invite input',()=>waitFor('bob','[data-testid="invite-input"]','#paste-hint'));
    withStep('bob','submit invite code',()=>action('bob','[data-testid="invite-next"]',{'[data-testid="invite-input"]':invitation},'[data-testid="invite-accept"]','#paste-hint'));
    withStep('bob','save invitation-previewed',()=>save('bob','invitation-previewed',browser('bob','snapshot','-i')));
    withStep('bob','accept invite',()=>action('bob','[data-testid="invite-accept"]',{},'.or-in-bare','#accept-hint'));
    withStep('bob','submit bob password',()=>action('bob','.or-ok',{'.or-in-bare':bobPassword},'#waiting-block:not(.hidden)','#accept-hint'));
    withStep('bob','save join-request-sent',()=>save('bob','join-request-sent',browser('bob','snapshot','-i')));

    withStep('alice','wait for claim',()=>waitFor('alice','[data-claim]','.mem-error'));
    withStep('alice','save join-request-received',()=>save('alice','join-request-received',browser('alice','snapshot','-i')));
    withStep('alice','approve invite claim',()=>action('alice','[data-claim] [data-action="approve"]',{},'.or-in-bare','.mem-error'));
    // The approval prompt itself: the root-unlock dialog, captured before any
    // factor is entered so no secret can appear in the evidence.
    withStep('alice','save approval-prompt',()=>save('alice','approval-prompt',browser('alice','snapshot','-i')));
    // Approval admits Bob in the same ceremony (auto-qrmlg.3): the approver
    // signs the admission event and publishes the membership checkpoint, so
    // the join request leaves the list and the member count becomes two.
    withStep('alice','confirm claim with password',()=>action('alice','.or-ok',{'.or-in-bare':alicePassword},'button[data-tab="members"]','.mem-error'));
    withStep('alice','observe bob admitted',()=>waitValue('alice','button[data-tab="members"] sup','2','textContent',20000));
    withStep('alice','save join-request-approved',()=>save('alice','join-request-approved',browser('alice','snapshot','-i')));
    // Bob's join page learns of the admission, and (the approval having come
    // after the held root expired) asks for the root once more to finish
    // setting this machine up for the organization: the sign-in phases scoped
    // to the joined organization mint its org keys here, not at a later
    // sign-in. The set-up line reports the product's own verdict.
    // The page says nothing when the set-up of this machine succeeds, so its
    // requests are counted: they have begun, and none is left open.
    withStep('bob','watch the set-up requests',()=>js('bob',`(()=>{
      const real=window.fetch,seen=window.__setup={prepared:false,open:0,quietSince:Date.now()};
      window.fetch=function(input,init){
        if(String(input&&input.url||input).includes('/api/identity/unlock/preparation'))seen.prepared=true;
        seen.open++;
        return real.call(window,input,init).finally(()=>{seen.open--;seen.quietSince=Date.now();});};
      return true;})()`));
    withStep('bob','done screen',()=>action('bob','.or-ok',{'.or-in-bare':bobPassword},'#done-block:not(.hidden)','#accept-hint'));
    withStep('bob','wait machine set up',()=>js('bob',`(async()=>{
      const end=Date.now()+25000,seen=window.__setup;
      while(!(seen.prepared&&!seen.open&&Date.now()-seen.quietSince>2000)){
        if(Date.now()>end)throw new Error('UI timeout: the set-up of this machine did not finish');
        await new Promise(r=>setTimeout(r,100));}
      const line=document.querySelector('#setup-line').textContent.trim();
      if(line||!document.querySelector('#finish-now-row').classList.contains('hidden'))throw new Error('this machine was not set up: '+line);
      return true;})()`));
    withStep('bob','save invitation-complete',()=>save('bob','invitation-complete',browser('bob','snapshot','-i')));

    // ---- After admission (punch list 34–35): Bob's organization must be usable
    // on his own machine, both member directories must list both people, and
    // one organization change made on Alice must be observed on Bob. Every
    // step is a visible product control; a missing element is the finding.
    withStep('bob','open dashboard from admitted screen',()=>browser('bob','click','[data-testid="invite-open-dashboard"]'));
    withStep('bob','wait dashboard home',()=>waitFor('bob','[data-testid="identity-trigger"]','#accept-hint'));
    evidence.bobHomeAfterAdmission=js('bob','location.pathname');
    withStep('bob','open organization settings',()=>openOrganizationSettings('bob'));
    withStep('bob','save bob-organization-opened',()=>save('bob','bob-organization-opened',browser('bob','snapshot','-i')));
    withStep('bob','open membership rail',()=>openOrganizationScreen('bob','membership','[data-testid="membership-members"]'));
    withStep('bob','wait member directory',()=>waitFor('bob','[data-member]','.mem-error'));
    evidence.bobMembers=memberRows('bob');
    withStep('bob','save bob-member-directory',()=>save('bob','bob-member-directory',browser('bob','snapshot','-i')));
    withStep('alice','open members tab',()=>browser('alice','click','button[data-tab="members"]'));
    withStep('alice','wait member directory',()=>waitFor('alice','[data-member]','.mem-error'));
    evidence.aliceMembers=memberRows('alice');
    withStep('alice','save alice-member-directory',()=>save('alice','alice-member-directory',browser('alice','snapshot','-i')));
    // No further sign-on: Alice's approval published the checkpoint that
    // includes Bob, and Bob's join window minted his org keys. If the change
    // below does not reach Bob, that is the finding.
    // One organization change on Alice, observed on Bob through the same screen.
    // Alice is still on the member directory in the profile sheet; its Back
    // leads to the organization's card and the Charter row.
    withStep('alice','open charter',()=>openOrganizationScreen('alice','charter','#ch-byline','.mem-error'));
    withStep('alice','save charter byline',()=>action('alice','[data-action="save"]',{'#ch-byline':'Synced from Alice'},'#ch-byline','.mem-error'));
    withStep('alice','wait charter saved',()=>waitValue('alice','[data-action="save"]','Saved'));
    withStep('alice','save alice-charter-saved',()=>save('alice','alice-charter-saved',browser('alice','snapshot','-i')));
    const syncStarted=Date.now();
    // Bob is still in his organization settings dialog as well.
    // Convergence is observed by re-opening the charter screen (which reads
    // the organization's current row) a bounded number of times; each look
    // is a product action plus an observer, never a sleep.
    withStep('bob','observe synced byline',()=>{
      let lastError=null;
      for(let attempt=0;attempt<8;attempt++){
        try{
          openOrganizationScreen('bob','membership','[data-testid="membership-members"]','.mem-error');
          openOrganizationScreen('bob','charter','#ch-byline','.mem-error');
          waitValue('bob','#ch-byline','Synced from Alice','value',10000);
          evidence.syncAttempts=attempt+1;
          return true;
        }catch(error){lastError=error;}
      }
      throw lastError;
    });
    evidence.syncObservedMs=Date.now()-syncStarted;
    withStep('bob','save bob-charter-synced',()=>save('bob','bob-charter-synced',browser('bob','snapshot','-i')));
    // The bootstrap seeds names only; Alice's photo must reach Bob's listing
    // through the same organization sync the charter just proved (operator
    // ruling 2026-09-13: no photos in the install material). The photo is an
    // attachment in the org store: the row replicates, the bytes follow by
    // content hash, and Bob's dashboard serves them at /api/attachment/<id>.
    // The proof is the image LOADING (naturalWidth > 0), not the tag existing.
    withStep('bob','reopen member directory after sync',()=>openOrganizationScreen('bob','membership','[data-testid="membership-members"]','.mem-error'));
    withStep('bob','observe alice photo synced',()=>waitFor('bob','[data-member] .mem-avatar img[src^="/api/attachment/"]','.mem-error'));
    withStep('bob','observe alice photo served',()=>{
      js('bob',`new Promise((resolve,reject)=>{
        const selector='[data-member] .mem-avatar img[src^="/api/attachment/"]';
        const observer=new MutationObserver(probe);
        const timer=setTimeout(()=>finish(new Error('synced member photo never loaded from /api/attachment')),25000);
        function finish(error){clearTimeout(timer);observer.disconnect();document.removeEventListener('load',probe,true);error?reject(error):resolve(true);}
        function probe(){if(Array.from(document.querySelectorAll(selector)).some(i=>i.getClientRects().length&&i.complete&&i.naturalWidth>0))finish();}
        document.addEventListener('load',probe,true);
        observer.observe(document,{subtree:true,childList:true,attributes:true});
        probe();
      })`);
    });
    evidence.bobMembersAfterSync=memberRows('bob');
    evidence.bobPhotosAfterSync=js('bob',`Array.from(document.querySelectorAll('[data-member] .mem-avatar img[src^="/api/attachment/"]')).filter(i=>i.complete&&i.naturalWidth>0).length`);
    withStep('bob','save bob-member-directory-synced',()=>save('bob','bob-member-directory-synced',browser('bob','snapshot','-i')));
    if(vault)vault.afterAdmission(alicePassword,bobPassword);
    evidence.status='passed';
  }
});
