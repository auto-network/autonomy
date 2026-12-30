// Personal Fleet scenario. Same harness, separate test from organization invites.
import {randomBytes} from 'node:crypto';
import {createWorkflow} from './ui-harness.mjs';

createWorkflow({scope:'personal-fleet',initialServices:['alice'],output:process.argv[2]})
.runScenario(({browser,js,action,waitFor,waitValue,click,textOf,save,withStep,evidence,alicePort,bobPort,launchFleetJoiner,readCopiedText,compose,openFirstTime,onboardToOrganization})=>{
  const password=randomBytes(24).toString('base64url');
  const noteTitle='Fleet synchronization proof';
  const noteBody='Created on the first dashboard for its second machine: '+randomBytes(12).toString('hex');
  const resultTitle=()=>js('alice',"document.querySelector('[data-testid=approval-dialog]').shadowRoot.querySelector('#result-title').textContent");
  withStep('alice','open first dashboard',()=>{
    openFirstTime('alice',alicePort);
    browser('alice','set','viewport','1280','900');
  });
  // The first set-up, up to the organization step.
  onboardToOrganization('alice',{name:'Alice',password},(label,fn)=>withStep('alice',label,fn));
  withStep('alice','open personal notes',()=>{
    browser('alice','open','https://localhost:'+alicePort+'/voice-notes');
    waitFor('alice','[data-testid="voice-notes-new"]');
  });
  withStep('alice','create synchronization note',()=>action('alice','[data-testid="voice-notes-new"]',{},'[data-testid="voice-notes-editor"]'));
  withStep('alice','save synchronization note',()=>action('alice','[data-testid="voice-notes-save"]',{
    '[aria-label="Note title"]':noteTitle,'[data-testid="voice-notes-editor"]':noteBody,
  },'.vn-note-row','.vn-status-line.is-error'));
  withStep('alice','observe saved note',()=>waitValue('alice','[data-testid="voice-notes-save"]','Saved'));
  save('alice','personal-note-created',browser('alice','snapshot','-i'));
  withStep('alice','open Fleet',()=>{
    browser('alice','open','https://localhost:'+alicePort+'/fleet');
    waitFor('alice','.invite-toggle');
  });
  // She chose "This computer only": an invitation needs auto.network, so it is
  // offered here, and what she asked for goes on once she has registered.
  withStep('alice','activate Fleet invitation, registering is offered',()=>action('alice','.invite-toggle',{},'[data-testid="registry-offer"]'));
  save('alice','registration-offered',browser('alice','snapshot','-i'));
  withStep('alice','register',()=>action('alice','[data-testid="registry-offer-register"]',{},'.or-in-bare'));
  withStep('alice','confirm registration, the invitation goes on',()=>action('alice','.or-ok',{'.or-in-bare':password},'[data-testid="approval-dialog"]','[data-testid="registry-offer-detail"]',60000));
  withStep('alice','authorize publication',()=>action('alice','#primary',{},'#password'));
  withStep('alice','sign publication',()=>action('alice','.verify',{'#password':password},'#result[aria-busy="false"] #result-title','#error:not([hidden])',30000));
  if(resultTitle()!=='Link published')throw new Error('Fleet invitation publication did not succeed');
  save('alice','fleet-link-published',browser('alice','snapshot','-i'));
  withStep('alice','close publication receipt',()=>action('alice','#primary',{},'.invite-toggle'));
  withStep('alice','observe invitation ready for signature',()=>waitValue('alice','.invitation-status','Ready to sign'));
  withStep('alice','sign Fleet invitation',()=>action('alice','.invite-toggle',{},'.or-in-bare'));
  withStep('alice','confirm invitation signature',()=>action('alice','.or-ok',{'.or-in-bare':password},'.invitation-status.good'));
  withStep('alice','copy install code',()=>browser('alice','find','role','button','click','--name','Copy install code'));
  const installCode=withStep('alice','read copied install code',()=>readCopiedText('alice'));
  withStep('bob','launch second dashboard with copied install code',()=>launchFleetJoiner(installCode));
  withStep('bob','observe comparison code',()=>{
    openFirstTime('bob',bobPort);
    browser('bob','set','viewport','1280','900');
    waitFor('bob','[data-testid="fleet-comparison-code"]');
  });
  const code=textOf('bob','[data-testid="fleet-comparison-code"]');
  save('bob','fleet-request-pending',browser('bob','snapshot','-i'));
  withStep('alice','open pending Fleet approval',()=>{
    // The approval may already stand open by itself on the first computer's
    // page; only otherwise is the waiting row tapped.
    const open=js('alice',"(()=>{const d=document.querySelector('[data-testid=approval-dialog]');return !!(d&&d.shadowRoot&&d.shadowRoot.querySelector('#fields .value.mono'))})()");
    if(!open){
      browser('alice','click','[data-row-kind="pending_admission"]');
      browser('alice','wait','--fn',"location.pathname==='/activity'");
    }
    waitFor('alice','#fields .value.mono');
  });
  const approvalCode=js('alice',"document.querySelector('[data-testid=approval-dialog]').shadowRoot.querySelector('#fields .value.mono').textContent.trim()");
  if(code.replaceAll(' ','')!==approvalCode.replaceAll(' ',''))throw new Error('Fleet comparison codes differ');
  withStep('alice','confirm matching code',()=>js('alice',"(()=>{const box=document.querySelector('[data-testid=approval-dialog]').shadowRoot.querySelector('#code-matches');if(!box.getClientRects().length||box.disabled)throw new Error('Code confirmation unavailable');box.click();return true})()"));
  withStep('alice','name and authorize machine',()=>action('alice','#primary',{'#machine-name':'Alice second dashboard'},'#password'));
  save('alice','fleet-authorization',browser('alice','snapshot','-i'));
  withStep('alice','approve machine',()=>action('alice','.verify',{'#password':password},'#result[aria-busy="false"] #result-title','#error:not([hidden])'));
  if(resultTitle()!=='Machine added')throw new Error('Fleet admission failed: '+resultTitle());
  save('alice','fleet-machine-added',browser('alice','snapshot','-i'));
  withStep('bob','observe approval',()=>waitFor('bob','[data-testid="welcome-fleet-approved"]'));
  withStep('bob','unlock joined dashboard',()=>{
    browser('bob','find','role','button','click','--name','Unlock to continue');
    browser('bob','wait','--fn',"location.pathname.startsWith('/unlock')");
    waitFor('bob','#unlock-password');
    browser('bob','fill','#unlock-password',password);
    browser('bob','click','#unlock-primary');
    browser('bob','wait','--fn',"!location.pathname.startsWith('/unlock') || !!document.querySelector('#unlock-error:not(.hidden)')?.textContent.trim()");
    const unlockError=js('bob',"document.querySelector('#unlock-error:not(.hidden)')?.textContent.trim()||''");
    if(unlockError)throw new Error(unlockError);
    waitFor('bob','[data-testid="welcome-fleet-sync"]');
  });
  withStep('bob','observe initial synchronization',()=>waitFor('bob','.fleet-sync-row.complete','.mem-error',30000));
  save('bob','fleet-initial-sync-complete',browser('bob','snapshot','-i'));
  withStep('bob','open synchronized personal notes',()=>{
    browser('bob','open','https://localhost:'+bobPort+'/voice-notes');
    waitFor('bob','.vn-note-row','.vn-status-line.is-error');
    // The newly unlocked machine offers its optional device passkey. Use
    // the same visible Not now action as the first dashboard's setup.
    action('bob','#onboarding-notnow',{},'.vn-note-row');
    action('bob','.vn-note-row',{},'[data-testid="voice-notes-editor"]');
    waitValue('bob','[aria-label="Note title"]',noteTitle,'value');
    waitValue('bob','[data-testid="voice-notes-editor"]',noteBody,'value');
  });
  save('bob','personal-note-synchronized',browser('bob','snapshot','-i'));
  evidence.note={title:noteTitle,exactBodyMatched:true};

  // ---- An organization created on the first machine reaches the second:
  // the one creation path adds it to the fleet org roster (personal sync),
  // the second machine materializes its store and pulls it, and its signed
  // identity row arrives with it -- no later edit, no invitation. Before
  // 2026-10-26 nothing wrote the roster and the identity row was unsigned,
  // so the second machine never saw the organization at all.
  const orgName='Fleet Organization';
  withStep('alice','open home to create an organization',()=>{
    browser('alice','open','https://localhost:'+alicePort+'/');
    waitFor('alice','[data-testid="welcome-create"]');
  });
  withStep('alice','start org create',()=>action('alice','[data-testid="welcome-create"]',{},'#create-org-name'));
  withStep('alice','submit org name',()=>action('alice','#create-org-submit',{'#create-org-name':orgName},'.or-in-bare','#create-org-error'));
  // A connected organization closes its screen at once and the set-up moves on.
  withStep('alice','confirm org creation',()=>action('alice','.or-ok',{'.or-in-bare':password},'[data-testid="welcome-software-updates"], [data-testid="create-org-unregistered"], [data-testid="welcome-steps-continue"]','#create-org-error',30000));
  save('alice','fleet-organization-created',browser('alice','snapshot','-i'));
  const created=withStep('alice','read the created organization',()=>js('alice',`(async()=>{
    const r=await fetch('/api/orgs');const j=await r.json();const list=(Array.isArray(j)?j:(j.orgs||[])).map(o=>o.org||o);
    const hit=list.find(o=>o.slug==='fleet-organization');if(!hit)throw new Error('no fleet-organization on the first machine');
    const d=await (await fetch('/api/orgs/fleet-organization')).json();
    return {id:hit.id,color:d.identity&&d.identity.payload&&d.identity.payload.color};})()`));
  withStep('bob','observe the organization on the second machine',()=>{
    let lastError=null;
    for(let attempt=0;attempt<24;attempt++){
      try{
        const seen=js('bob',`(async()=>{const r=await fetch('/api/orgs/fleet-organization');if(!r.ok)throw new Error('HTTP '+r.status);
          const d=await r.json();const p=d.identity&&d.identity.payload||{};
          return {id:d.org&&d.org.id,name:p.name,color:p.color};})()`);
        if(seen.id!==created.id)throw new Error('second machine holds '+JSON.stringify(seen.id)+', first created '+created.id);
        if(seen.name!==orgName||seen.color!==created.color)throw new Error('identity not yet on the second machine: '+JSON.stringify(seen));
        evidence.fleetOrganization={id:created.id,attempts:attempt+1};
        return true;
      }catch(error){lastError=error;}
      // The second dashboard's own sync cadence decides when it lands.
      js('bob','new Promise(r=>setTimeout(r,2500))');
    }
    throw lastError;
  });
  save('bob','fleet-organization-synchronized',browser('bob','snapshot','-i'));

  // ---- A note published on the first machine is read through the relay,
  // reaches the second machine by Fleet sync (its rows, its grant and its
  // channel key), and is served by the second machine once the first is
  // gone (operator order 2026-09-20). Every step is a product control or a
  // product API called from the operator's own signed-on browser session.
  const sharedBody='Shared over the relay from the first dashboard: '+randomBytes(8).toString('hex');
  const noteId=withStep('alice','create a graph note to share',()=>js('alice',`(async()=>{
    const form=new FormData();form.append('content',${JSON.stringify(sharedBody)});
    const r=await fetch('/api/graph/note',{method:'POST',headers:{'X-Graph-Org':'personal'},body:form});
    const body=await r.json();if(!r.ok)throw new Error('note create refused: '+JSON.stringify(body));
    return body.source_id||body.id;})()`));
  if(typeof noteId!=='string'||!noteId)throw new Error('graph note was not created');
  withStep('alice','open the note page',()=>{
    browser('alice','open','https://localhost:'+alicePort+'/graph/'+noteId+'?org=personal');
    waitFor('alice','[data-testid="asset-share-request"]','.design-presence-note.is-error');
  });
  // The share request opens the publish approval in place; it is authorized
  // and signed exactly like the Fleet invitation above.
  withStep('alice','request share by link',()=>action('alice','[data-testid="asset-share-request"]',{},'[data-testid="approval-dialog"]','.design-presence-note.is-error',15000));
  withStep('alice','authorize note publication',()=>action('alice','#primary',{},'#password'));
  withStep('alice','sign note publication',()=>action('alice','.verify',{'#password':password},'#result[aria-busy="false"] #result-title','#error:not([hidden])',30000));
  if(resultTitle()!=='Link published')throw new Error('Note publication did not succeed: '+resultTitle());
  save('alice','note-link-published',browser('alice','snapshot','-i'));
  withStep('alice','close note publication receipt',()=>action('alice','#primary',{},'[data-testid="asset-share-row"]','.design-presence-note.is-error',30000));
  // The link itself, from the product's own published-links record: the
  // canonical registry URL with the channel key in its fragment, which is
  // exactly what the share control copies and opens.
  const shareUrl=withStep('alice','read the published note link',()=>js('alice',`(async()=>{
    const r=await fetch('/api/network/published-links',{headers:{'X-Graph-Org':'personal'}});
    const j=await r.json();if(!r.ok)throw new Error('published links refused: '+JSON.stringify(j));
    const share=(j.shares||[]).find(s=>s.target_uuid===${JSON.stringify(noteId)});
    if(!share)throw new Error('the note is not among the published links: '+JSON.stringify(j.shares||[]).slice(0,300));
    return share.url;})()`));
  if(!/^https:\/\/.+\/l\/[0-9a-f]{32}#./.test(shareUrl))throw new Error('the published link is not a fragment-keyed share URL: '+String(shareUrl).slice(0,80));
  evidence.sharedNote={noteId,tokenPrefix:shareUrl.split('/l/')[1].slice(0,8)};
  // The viewer: a third browser, no session, only the link. The note body
  // arrives through the relay from whichever member the relay routed to and
  // renders inside the viewer page's frame.
  // The viewer page renders the note inside a sandboxed frame the page's own
  // script cannot read, so the note is observed the way a person sees it: in
  // the browser's accessibility snapshot of the whole page, frame included.
  const viewerSees=(person,timeoutMs)=>{
    const started=Date.now();let last='';
    while(Date.now()-started<timeoutMs){
      const snapshot=JSON.stringify(browser(person,'snapshot','-i'));
      if(snapshot.includes(sharedBody))return true;
      last=js(person,`Array.from(document.querySelectorAll('.error-view:not([hidden])')).map(e=>e.id).join(',')`);
      js(person,'new Promise(r=>setTimeout(r,500))');
    }
    throw new Error('viewer did not render the note'+(last?' ('+last+')':''));
  };
  withStep('viewer','open the note link through the relay',()=>{
    browser('viewer','open',shareUrl);
    browser('viewer','set','viewport','1000','800');
    viewerSees('viewer',30000);
  });
  save('viewer','note-served-through-relay',browser('viewer','snapshot','-i'));
  // Propagation: the second machine holds the note itself, not a copy the
  // viewer fetched: its own dashboard renders it from its own store.
  withStep('bob','observe the shared note synchronized',()=>{
    let lastError=null;
    for(let attempt=0;attempt<12;attempt++){
      try{
        const body=js('bob',`(async()=>{const r=await fetch('/api/graph/source/${noteId}',{headers:{'X-Graph-Org':'personal'}});if(!r.ok)throw new Error('HTTP '+r.status);const j=await r.json();return JSON.stringify(j);})()`);
        if(!String(body).includes(sharedBody))throw new Error('note not yet on the second machine');
        evidence.sharedNoteSyncAttempts=attempt+1;
        return true;
      }catch(error){lastError=error;}
      // One product action per look: the second dashboard's own pull cadence
      // decides when the row lands; nothing here nudges it.
      js('bob','new Promise(r=>setTimeout(r,2500))');
    }
    throw lastError;
  });
  withStep('bob','open the synchronized note page',()=>{
    browser('bob','open','https://localhost:'+bobPort+'/graph/'+noteId+'?org=personal');
    waitFor('bob','[data-testid="note-presence"]','.mem-error');
  });
  save('bob','shared-note-on-second-machine',browser('bob','snapshot','-i'));
  // Serving from both: with the publisher gone the relay must route the same
  // link to the second machine, which resolves the grant and the channel
  // key from its own synchronized store.
  withStep('alice','stop the publishing dashboard',()=>compose('stop','alice'));
  // The viewer page is already at the link's address; opening the same
  // address again is a same-document navigation (only the fragment could
  // change) and never reaches the relay. A reload loads the page again and
  // dials the relay again.
  withStep('viewer','reopen the note link with the publisher gone',()=>{
    let lastError=null;
    for(let attempt=0;attempt<8;attempt++){
      try{
        browser('viewer','reload');
        viewerSees('viewer',20000);
        evidence.servedByBobAttempts=attempt+1;
        return true;
      }catch(error){lastError=error;}
    }
    throw lastError;
  });
  save('viewer','note-served-by-second-machine',browser('viewer','snapshot','-i'));
  // The same health wait the run began with: the step ends when the
  // dashboard answers its health check, not when the container is started.
  withStep('alice','start the publishing dashboard again',()=>{
    compose('up','-d','--wait','--wait-timeout','150','alice');
    browser('alice','open','https://localhost:'+alicePort+'/api/ping');
  });
  evidence.sharedNote.servedByBothMachines=true;
  evidence.status='passed';
});
