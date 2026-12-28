/* The front page's microphone in real Chromium: the served page and dictate.js
 * inside a frame, over the app's real voice store. Words are injected into the
 * store; no microphone is opened, so this proves nothing about speech itself. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const run = require('util').promisify(require('child_process').execFile);
const page = path.resolve(__dirname, '../../page'), dash = path.resolve(__dirname, '../../../..');
const read = f => fs.readFileSync(f, 'utf8');
const ask = (id, s) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: {kind: 'session', ref: s},
  options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const fixture = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library',
  updated_at: '2026-12-22T22:00:00Z', topics: [
    {id: 'a', label: 'Lending', title: 'Lending', now: '', source: {kind: 'session', ref: 's1@alpha'}, asks: [ask('q1', 's1@alpha')]},
    {id: 'b', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's2@beta'}, asks: [ask('q2', 's2@beta')]}]}]};
const inner = '<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(fixture)
  + ';window.sent=[];window.SUMMARY_TRANSPORT={message:m=>window.failNext?(window.failNext=0,Promise.reject(1)):(sent.push(m),Promise.resolve()),answer:m=>(sent.push(m),Promise.resolve())};</script>'
  + require('./served.cjs').page;
const outer = `<!doctype html><script>window.Autonomy={_activePluginId:'summary',plugins:[],voiceSurfaces:[{id:'summary',voice:{live_transcript:true,replace_caption:true,replace_controls:true}}]};</script>
  <script src="/voice-store.js"></script><script defer src="/alpine.js"></script><iframe id="f" src="/inner" style="width:390px;height:760px;border:0"></iframe>`;
const vendor = path.join(dash, 'static/vendor'), alpine = fs.readdirSync(vendor).find(f => /^alpine-.*\.js$/.test(f));
const server = http.createServer((q, r) => {
  const js = {'/voice-store.js': path.join(dash, 'static/js/lib/voice-store.js'), '/alpine.js': path.join(vendor, alpine)}[q.url];
  r.setHeader('Content-Type', js ? 'application/javascript' : 'text/html; charset=utf-8');
  r.end(js ? read(js) : q.url === '/inner' ? inner : outer);
});
const session = 'front-page-voice-' + process.pid;
const browser = async (...a) => (await run('agent-browser', ['--session', session, ...a], {timeout: 40000, maxBuffer: 2e6})).stdout;
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  await browser('set', 'viewport', '390', '844');
  await browser('open', '--new', 'http://127.0.0.1:' + server.address().port + '/');
  // one evaluation may take thirty seconds: it is begun here, and its result fetched
  await browser('eval', `window.GOT='';(async()=>{
    const wait=(ms=30)=>new Promise(r=>setTimeout(r,ms)), F=document.getElementById('f'), out={};
    for(let n=0;n<100&&!(window.Alpine&&Alpine.store('voice')&&F.contentWindow.SUMMARY_VIEW);n++)await wait(50);
    Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_above'&&!!window.ROW});
    const v=Alpine.store('voice'),W=F.contentWindow,D=W.document,say=()=>D.querySelector('.say .ed'),mic=b=>b.querySelector('.mic');
    for(let n=0;n<60&&!say().classList.contains('can-talk');n++)await wait(50);
    const r=mic(say()).getBoundingClientRect();out.bigEnough=r.width>=48&&r.height>=48;
    out.fits=D.documentElement.scrollWidth<=390;
    // nothing is listening: it listens for the session this box writes to; the box's microphone is the only one
    say().value='Typed first.';mic(say()).click();await wait();
    out.bindsToTheBox=v.boundSessionId==='s1@alpha'&&v.micMode==='listening';
    out.capsuleAway=v.surfaceClaim.controls==='plugin'&&v.surfaceClaim.pluginId==='summary';
    out.capsuleCannotSend=(v.setBufferText('hello'),await v.sendBuffer())===false&&v.openSheet()===false;
    await wait();out.liveText=say().value==='Typed first. hello';
    v.setBufferText('hello there');await wait();out.rewrites=say().value==='Typed first. hello there';
    v.captureStatus='live';v.transportStatus='flowing';await wait(260);
    out.saysListening=say().classList.contains('talking')&&!say().classList.contains('waiting')&&/Listening/.test(mic(say()).getAttribute('aria-label'));
    v.connState='reconnecting';await wait(260);out.saysReconnecting=say().classList.contains('waiting')&&say().value.endsWith('hello there');v.connState='ok';
    // pausing waits for the words still on their way, and ends what it started
    mic(say()).click();await wait(100);v.setBufferText('hello there friend');await wait(800);
    out.keepsTheTail=say().value==='Typed first. hello there friend';
    out.endsWhatItStarted=!v.boundSessionId&&!v.surfaceClaim&&!say().classList.contains('talking');
    out.nothingSent=W.sent.length===0;
    // a capsule the person had already bound keeps its session
    v.bindSession('mine');v.setMicMode('muted');mic(say()).click();await wait();out.keepsTheirBinding=v.boundSessionId==='mine';
    v.setBufferText('again');await wait();
    // typing pauses, and later words never overwrite it
    say().box.focus();D.execCommand('insertText',false,'!');await wait();out.typingPausesAtOnce=v.micMode==='muted'&&!v.surfaceClaim;v.setBufferText('must not land');await wait();
    out.editPauses=v.micMode==='muted'&&!v.surfaceClaim&&say().value.includes('friend again')&&!say().value.includes('must not');
    // another section: the words stay with the session they were begun for, and it stops listening only when it is told to
    say().value='';mic(say()).click();await wait();v.setBufferText('about lending');await wait();
    [...D.querySelectorAll('.topics button')].find(b=>b.dataset.id==='b').focus();
    D.querySelector('.topics button[data-id=a]').dispatchEvent(new W.KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}));await wait(200);
    v.setBufferText('about lending');await wait();out.sectionChange=say().value==='about lending'&&!!v.surfaceClaim&&!!D.querySelector('.whose_')&&say().to()==='s1@alpha';
    D.querySelector('.topics button[data-id=b]').dispatchEvent(new W.KeyboardEvent('keydown',{key:'ArrowLeft',bubbles:true}));await wait(200);
    out.wordsKept=say().value==='about lending'&&!D.querySelector('.whose_');mic(say()).click();await wait(900);
    // sending takes the newest words, stops, and a failed send keeps them
    mic(say()).click();await wait();v.setBufferText('today');await wait();W.failNext=1;D.querySelector('.say .send').click();await wait(60);
    out.failedSendKeeps=say().value==='about lending today'&&!v.surfaceClaim;
    D.querySelector('.say .send').click();await wait(60);
    out.sendsOnce=W.sent.length===1&&W.sent[0].text==='about lending today'&&W.sent[0].to.ref==='s1@alpha'&&say().value==='';
    // listening goes on over another section, for the session it was begun for, also before a word was said (OD-136)
    {const to=k=>{D.querySelector('.topics button[data-id='+(k==='b'?'a':'b')+']').dispatchEvent(new W.KeyboardEvent('keydown',{key:k==='b'?'ArrowRight':'ArrowLeft',bubbles:true}));return wait(300)},whose=()=>(D.querySelector('.whose_')||{}).textContent||'',on=()=>say().classList.contains('talking');
    mic(say()).click();await wait();await to('b');out.listensOnWithoutWords=on()&&!!v.surfaceClaim&&say().to()==='s1@alpha'&&whose().startsWith('To ');
    v.connState='reconnecting';await wait(300);const kept=on()&&say().to()==='s1@alpha';v.connState='ok';await wait(300);out.aReconnectChangesNothing=kept&&on()&&say().to()==='s1@alpha'&&whose().startsWith('To ');
    v.setMicMode('muted');await wait(400);out.endedByItselfItStaysTheirs=!on()&&!v.surfaceClaim&&say().to()==='s1@alpha'&&whose().startsWith('To ');
    mic(say()).click();await wait();v.setBufferText('for the first');await wait();D.querySelector('.say .send').click();await wait(200);{const m=W.sent.pop();out.theNextTapGoesToThem=m.text==='for the first'&&m.to.ref==='s1@alpha'&&W.sent.length===1}
    out.thenItIsTheOneOnTheScreen=say().to()==='s2@beta'&&!whose();
    await to('a');mic(say()).click();await wait();await to('b');mic(say()).click();await wait(900);out.theirOwnPauseLetsGo=!on()&&say().to()==='s2@beta'&&!whose();
    mic(say()).click();await wait();v.setBufferText('for the second');await wait();D.querySelector('.say .send').click();await wait(200);{const m=W.sent.pop();out.andOnAgainItGoesWhereTheBoxSays=m.text==='for the second'&&m.to.ref==='s2@beta'}
    await to('a');mic(say()).click();await wait();await to('b');v.setMicMode('muted');await wait(400);await to('a');await to('b');out.backWithThemItLetsGo=say().to()==='s2@beta'&&!whose();
    await to('a');mic(say()).click();await wait();await to('b');document.dispatchEvent(new CustomEvent('app:navigating'));window.dispatchEvent(new CustomEvent('app:navigating'));await wait(100);out.leavingMutesOverAnotherSectionToo=!v.surfaceClaim&&v.micMode==='muted'&&!on();await to('a')
    // an answer of another session arrives under the card while they dictate to the card's
    const said=l=>{const s=JSON.parse(JSON.stringify(W.SUMMARY_VIEW.state()));s.orgs[0].messages=l;s.orgs[0].updated_at='m'+l.length+Math.random();W.SUMMARY_VIEW.replace(s);return wait(1300)},at=new Date().toISOString();
    mic(say()).click();await wait();const old=['for the first','about lending today'].map((text,i)=>({id:'msg:old'+i,place:{kind:'gone',ref:''},to:{ref:'s1@alpha',label:'x'},text,at,updated_at:at,seen_at:at,state:'delivered'}));       // what was sent to the card before is no longer there
    await said([...old,{id:'msg:9',place:{kind:'section',ref:'a',about:''},to:{ref:'s2@beta',label:'Desk'},text:'Open?',at,state:'replied',updated_at:at,seen_at:at,reply:{text:'On Saturday.',at}}]);
    v.setBufferText('to the first one');await wait();out.anAnswerArrivingUnderTheCardChangesNobody=on()&&!!v.surfaceClaim&&say().to()==='s1@alpha'&&say().value==='to the first one'&&/On Saturday/.test(D.querySelector('.say .th').innerText)&&whose().startsWith('To ');
    D.querySelector('.say .send').click();await wait(300);{const m=W.sent.pop();out.andItGoesToTheOneItWasBegunFor=m.text==='to the first one'&&m.to.ref==='s1@alpha'&&m.ask==='q1'}
    await said([]);await wait(200)}
    // a message that didn't go out comes back while they already dictate the next one: nothing is laid into the box, the microphone stays on (every box)
    for(const [where,box] of [['card',say],['conversation',()=>D.querySelector('.ct .ed')]]){const was=W.SUMMARY_TRANSPORT.message;if(where==='conversation'){W.CardTalk.open('q1');for(let n=0;n<40&&!(box()&&box().classList.contains('can-talk'));n++)await wait(50)}
      W.SUMMARY_TRANSPORT.message=()=>new Promise((y,n)=>{W.NO=n});mic(box()).click();await wait();v.setBufferText('First message');await wait();box().querySelector('.send').click();await wait(150);
      mic(box()).click();await wait();v.setBufferText('The second one');await wait();W.NO(new Error('HTTP 404'));await wait(400);v.setBufferText('The second one goes on for a while');await wait(60);
      out[where+': refused while they dictate the next one, it goes on']=box().value==='The second one goes on for a while'&&box().classList.contains('talking')&&!!v.surfaceClaim;
      W.SUMMARY_TRANSPORT.message=was;box().querySelector('.send').click();await wait(200);const m=W.sent.pop();await wait(1300);out[where+': sent, and then the first one stands there']=m.text==='The second one goes on for a while'&&box().value==='First message';box().value='';if(where==='conversation'){W.CardTalk.close();await wait(300)}}
    // a photo is still on its way while they dictate the next message: nothing they say is lost, whether it gets there or not
    {const T=W.SUMMARY_TRANSPORT,add=async n=>{T.upload=(ref,f)=>new Promise((y,x)=>{W.UP={ok:()=>y({name:f.name,path:'/x',rel_path:'x',mime:f.type,size:1,session:ref}),no:()=>x(new Error('no'))}});say().strip();const d=new W.DataTransfer();d.items.add(new W.File(['x'],n,{type:'image/png'}));const i=say().querySelector('input');i.files=d.files;i.dispatchEvent(new W.Event('change'));await wait(60)};
      say().value='';await wait();await add('a.png');mic(say()).click();await wait();v.setBufferText('With a photo');await wait();D.querySelector('.say .send').click();await wait(150);mic(say()).click();await wait();v.setBufferText('The next one');await wait();W.UP.ok();await wait(300);v.setBufferText('The next one goes on');await wait(60);
      const m=W.sent.pop();out.aPhotoArrivesWhileTheyDictate=m.text==='With a photo'&&m.files.length===1&&say().value==='The next one goes on'&&say().classList.contains('talking')&&!!v.surfaceClaim;D.querySelector('.say .send').click();await wait(200);out.andTheNextOneIsWhole=W.sent.pop().text==='The next one goes on';
      await add('b.png');say().value='Does not arrive';await wait();D.querySelector('.say .send').click();await wait(150);mic(say()).click();await wait();v.setBufferText('Spoken');await wait();W.UP.no();await wait(300);v.setBufferText('Spoken meanwhile');await wait(60);
      out.aPhotoFailsWhileTheyDictate=say().value==='Spoken meanwhile'&&say().classList.contains('talking')&&!!v.surfaceClaim&&/comes back when this box is free/.test(D.querySelector('.toast').textContent);D.querySelector('.say .send').click();await wait(200);const n=W.sent.pop();await wait(1300);
      out.thenWordsAndPhotoStandThere=n.text==='Spoken meanwhile'&&!(n.files&&n.files.length)&&say().value==='Does not arrive'&&say().querySelectorAll('.strip span').length===1;say().querySelector('.strip button').click();say().value='';delete T.upload;say().strip();await wait(100)}
    // begun below, taken over by the card's conversation, stopped there, back: nothing listens, so what comes back stands in the box below
    say().value='';mic(say()).click();await wait();W.CardTalk.open('q1');for(let n=0;n<40&&!(D.querySelector('.ct .ed')&&D.querySelector('.ct .ed').classList.contains('can-talk'));n++)await wait(50);await wait(200);if(W.SUMMARY_VOICE.listening())mic(D.querySelector('.ct .ed')).click();await wait(900);D.querySelector('.ct-back').click();await wait(400);
    const deaf=!W.SUMMARY_VOICE.listening();W.SUMMARY_VIEW.giveBack('talk:q1','Back again');await wait(1400);out.nothingListensSoWhatComesBackIsThere=deaf&&say().value==='Back again';say().value='';await wait(100);
    // the only sign of listening is its microphone: covering it stops it, here or in the app around the page
    for(const [name,doc,css] of [['page',D,'position:fixed;inset:0;z-index:99999'],['app',document,'position:fixed;inset:0;z-index:99999']]){
      say().value='';mic(say()).click();await wait();v.setBufferText('covered');await wait();
      const over=doc.createElement('div');over.style.cssText=css;doc.body.append(over);await wait(500);over.remove();await wait(900);
      out['briefly covered by the '+name]=!!v.surfaceClaim;
      doc.body.append(over);await wait(1500);over.remove();
      out['covered by the '+name]=!v.surfaceClaim&&v.micMode==='muted'&&v.boundSessionId==='mine'&&say().value==='covered';
    }
    // the app's menu and the dimmed layer under it stop nothing, however long they are open
    for(const id of ['app-menu','sidebar-overlay']){
      say().value='';mic(say()).click();await wait();v.setBufferText('menu');await wait();
      const over=document.createElement('div');over.id=id;over.style.cssText='position:fixed;inset:0;z-index:99999';document.body.append(over);await wait(1800);
      out['still listening under #'+id]=!!v.surfaceClaim&&v.micMode==='listening';over.remove();
      mic(say()).click();await wait(900);
    }
    say().value='';
    // pausing elsewhere in the app, clearing there, losing the connection
    mic(say()).click();await wait();v.setBufferText('one');await wait();v.setMicMode('muted');await wait(260);out.capsulePause=!v.surfaceClaim&&say().value==='one';
    say().value='';mic(say()).click();await wait();v.setBufferText('two');await wait();v.clearBuffer('clear');await wait();out.clearKeeps=!v.surfaceClaim&&say().value==='two';
    say().value='';mic(say()).click();await wait();v.setBufferText('three');await wait();v.connState='disconnected';await wait(260);out.dropKeeps=!v.surfaceClaim&&say().value==='three'&&/kept/.test(D.querySelector('.toast').textContent);v.connState='ok';
    // another surface's microphone is left alone
    say().value='';mic(say()).click();await wait();const other=Autonomy.voice.claimSurface({controls:'plugin'});v.setMicMode('listening');v.setBufferText('theirs');await wait(260);
    out.leavesOthers=v.micMode==='listening'&&v.bufferText==='theirs'&&!!v.surfaceClaim&&say().value===''&&!W.SUMMARY_VOICE.listening();
    mic(say()).click();await wait();out.waitsItsTurn=/Something else/.test(D.querySelector('.toast').textContent);other.release();v.clearBuffer('clear');
    // a question's full screen
    D.querySelector('.card').dispatchEvent(new W.KeyboardEvent('keydown',{key:'Enter',bubbles:true}));await wait(500);
    const foot=()=>D.querySelector('.foot .ed');mic(foot()).click();await wait();v.setBufferText('only if it can be undone');await wait();
    out.fullScreen=foot().value==='only if it can be undone';
    W.SUMMARY_VIEW.work('nope',{});D.querySelector('.foot .send').click();await wait(100);
    out.answers=W.sent.length===2&&W.sent[1].option==='own-words'&&W.sent[1].text==='only if it can be undone';
    // talking about a card beside it: the same microphone, and the words are a message about the card, never its answer
    await wait(900);W.sent.length=0;const open=async()=>{W.CardTalk.open('q1');for(let n=0;n<40&&!(D.querySelector('.ct .ed')&&D.querySelector('.ct .ed').classList.contains('can-talk'));n++)await wait(50)},ct=()=>D.querySelector('.ct .ed');
    await open();{const q=mic(ct()).getBoundingClientRect();out.talkHasAMicrophone=q.width>=44&&q.height>=44&&D.elementFromPoint(q.left+q.width/2,q.top+q.height/2).closest('.mic')===mic(ct())}
    out.talkOpensQuietly=!v.surfaceClaim&&v.micMode!=='listening'&&!D.activeElement.closest('.ed');
    mic(ct()).click();await wait();W.SUMMARY_VIEW.again();await wait(1500);out.aRedrawBehindItKeepsListening=ct().classList.contains('talking')&&!say().classList.contains('talking')&&!!v.surfaceClaim;        // before a word is there: after it, the box beneath holds its own
    v.setBufferText('what happens to old loans');await wait();v.captureStatus='live';v.transportStatus='flowing';await wait(1500);out.talkHears=ct().value==='what happens to old loans'&&ct().classList.contains('talking');
    {const s=JSON.parse(JSON.stringify(W.SUMMARY_VIEW.state()));s.orgs[0].topics[0].asks[0].talk={lines:[{id:'say:s1@t/1',who:'them',text:'Nine are out now.',at:new Date().toISOString(),n:1}],seen_key:'say:s1@t:card/q1',seen_at:null};s.orgs[0].updated_at='z';W.SUMMARY_VIEW.replace(s);await wait(600);v.setBufferText('what happens to old loans then');await wait()}
    out.aLineArrivingKeepsListening=/Nine are out/.test(D.querySelector('.ct .now_').textContent)&&ct().value==='what happens to old loans then'&&ct().classList.contains('talking')&&!!v.surfaceClaim;
    D.querySelector('.ct .send').click();await wait(150);out.talkSendsAMessage=W.sent.length===1&&W.sent[0].text==='what happens to old loans then'&&W.sent[0].ask==='q1'&&!W.sent[0].option&&ct().value===''&&!v.surfaceClaim;
    mic(ct()).click();await wait();v.setBufferText('and one more');await wait();D.querySelector('.ct-back').click();await wait(400);out.leavingTheTalkStops=!v.surfaceClaim&&v.micMode==='muted'&&!D.querySelector('.ct');
    await open();out.theTalkKeepsUnsentWords=ct().value==='and one more';ct().value='';W.CardTalk.close();await wait(1300);
    // a document over the page: the same microphone, and the words go to who answers for the document
    const S=(id,start,end,t)=>({id,start,end,lead:false,spans:[{t}]}),text={note:'n1',org:'o',version:1,title:'T',lines:[],suggestions:[],said:[],writer:{ref:'w@alpha',label:'The keeper'},
      blocks:[{id:'0',kind:'paragraph',level:0,marker:'',sentences:[S('0.0',0,14,'Lock the door.'),S('0.1',15,30,'Sweep the room.')]}]},posts=[],real=W.fetch;
    W.fetch=(u,o)=>/api.summary.document/.test(u)?Promise.resolve(new W.Response(JSON.stringify(o&&o.body?(posts.push([u,JSON.parse(o.body)]),{id:'m1',delivered:true}):text),{status:200})):real.call(W,u,o);
    D.dispatchEvent(new W.KeyboardEvent('keydown',{key:'Escape',bubbles:true}));await wait(500);say().value='';W.DocumentView.open({note:'n1'});for(let n=0;n<40&&!D.querySelector('.dv-tray .ed');n++)await wait(50);await wait(500);
    const pick=i=>{const e=D.querySelectorAll('.dv-s')[i],q=e.getClientRects()[0],o={bubbles:true,button:0,pointerId:1,clientX:q.left+20,clientY:q.top+8};e.dispatchEvent(new W.PointerEvent('pointerdown',o));e.dispatchEvent(new W.PointerEvent('pointerup',o))},ed=()=>D.querySelector('.dv-tray .ed');
    {const a=()=>D.querySelector('.dv-any .ed');out.wholeDocumentCanTalk=a().classList.contains('can-talk')&&mic(a()).getBoundingClientRect().width>=44;mic(a()).click();await wait();v.setBufferText('is it too long');await wait();
     out.wholeDocumentHears=a().value==='is it too long'&&a().classList.contains('talking')&&D.querySelector('.dv-done').offsetWidth===0;a().querySelector('.send').click();await wait(150);const p=posts.filter(p=>p[0].endsWith('/say')).pop();
     out.wholeDocumentSends=!!p&&p[1].everything===true&&p[1].text==='is it too long'&&p[1].start===undefined&&a().value===''&&!v.surfaceClaim;posts.length=0;
     window.ROW=true;for(let n=0;n<60&&!a().classList.contains('row_');n++)await wait(50);const seen=q=>a().querySelector(q).offsetWidth>0;out.wholeDocumentRestsWithTheMicrophoneAlone=a().classList.contains('row_')&&seen('.mic')&&!seen('.keys')&&!seen('.pic')&&!seen('.send');
     a().querySelector('.name_').click();await wait();out.andATapOnItsWordsTypes=a().classList.contains('typing')&&D.activeElement===a().box&&seen('.keys')&&seen('.send');D.activeElement.blur();await wait();window.ROW=false;for(let n=0;n<60&&a().classList.contains('row_');n++)await wait(50)}
    pick(0);await wait(700);out.documentCanTalk=ed().classList.contains('can-talk')&&mic(ed()).getBoundingClientRect().width>=44;
    mic(ed()).click();await wait();v.setBufferText('say which');await wait();out.documentHears=ed().value==='say which'&&ed().classList.contains('talking');
    pick(1);await wait(1600);v.setBufferText('say which room');await wait();out.choosingAnotherSentenceKeepsListening=ed().value==='say which room'&&!!v.surfaceClaim&&D.querySelector('.dv-s.sel').textContent==='Sweep the room.';
    D.querySelector('.dv-tray .send').click();await wait(100);const said=posts.filter(p=>p[0].endsWith('/say'));out.documentSends=said.length===1&&said[0][1].text==='say which room'&&said[0][1].start===15&&ed().value===''&&!v.surfaceClaim;
    mic(ed()).click();await wait();v.setBufferText('and then');await wait();D.querySelector('.dv-done').click();await wait(900);out.leavingADocumentStops=!v.surfaceClaim&&v.micMode==='muted'&&!D.querySelector('.dv');
    W.DocumentView.open({note:'n1'});for(let n=0;n<40&&!D.querySelector('.dv-tray .ed');n++)await wait(50);out.documentKeepsUnsentWords=ed().value==='and then';ed().value='';W.DocumentView.close();await wait(500);W.fetch=real;
    // another organization comes in with a section and a card of the same names: the dictation goes on, and its words stay and go where they were begun
    await wait(500);W.eval(${JSON.stringify(read(path.join(page, 'orgs.js')))});W.sent.length=0;{const copy=()=>JSON.parse(JSON.stringify(W.SUMMARY_VIEW.state())),g=W.SummaryOrgs.make(),key=()=>say().key_(),was=key();g.take(copy());
    say().value='';mic(say()).click();await wait();v.setBufferText('water the beds');await wait();
    const s=copy(),twin=JSON.parse(JSON.stringify(s.orgs[0]));twin.id='p';twin.name='Orchard';twin.updated_at='z2';s.orgs[0].updated_at='z2';s.orgs.unshift(twin);W.SUMMARY_VIEW.replace(g.take(s));await wait(1300);v.setBufferText('water the beds on Sunday');await wait(300);
    out.aTwinArrivingKeepsListening=say().value==='water the beds on Sunday'&&say().classList.contains('talking')&&!!v.surfaceClaim&&key()===was;
    v.setMicMode('muted');await wait(1600);W.SUMMARY_VIEW.again();await wait(600);out.itsWordsStay=say().value==='water the beds on Sunday'&&key()===was&&!D.querySelector('.whose_');
    D.querySelector('.say .send').click();await wait(1700);out.andGoWhereTheyWereBegun=W.sent.length===1&&W.sent[0].org==='o'&&W.sent[0].text==='water the beds on Sunday'&&W.SUMMARY_VIEW.state().orgs.length===2&&key()===was}
    // leaving the page in the app
    await wait(500);const box=say();box.value='';mic(box).click();await wait();v.setBufferText('on my way out');await wait();
    window.dispatchEvent(new Event('app:navigating'));await wait();out.leaving=!v.surfaceClaim&&v.micMode==='muted'&&box.value==='on my way out';
    window.stored=localStorage.getItem('autonomy.frontPage.drafts')||'';out.keptOnDevice=stored.includes('on my way out');
    F.contentWindow.location.reload();await wait(200);for(let n=0;n<60&&!(F.contentWindow.SUMMARY_VIEW&&F.contentDocument.querySelector('.say .ed'));n++)await wait(50);
    out.afterReload=F.contentDocument.querySelector('.say .ed').value==='on my way out';
    Autonomy.voiceSurfaces=[];const say2=F.contentDocument.querySelector('.say .ed');for(let n=0;n<40&&!say2.classList.contains('can-talk');n++)await wait(50);
    mic(say2).click();await wait();out.needsTheGrant=!v.surfaceClaim&&v.micMode==='muted';
    return out;})().then(o=>{GOT=JSON.stringify(o)},e=>{GOT=JSON.stringify({error:String(e&&e.stack||e)})});0`);
  let got = '';
  for (let n = 0; n < 60 && !got; n++) { await new Promise(r => setTimeout(r, 1000)); got = JSON.parse(await browser('eval', 'GOT')); }
  const out = JSON.parse(got || '{"error":"it did not finish within a minute"}');
  const failed = Object.entries(out).filter(([, ok]) => ok !== true);
  assert.deepEqual(failed, [], JSON.stringify(out));
  console.log('PASS front page dictation (' + Object.keys(out).length + ' checks)');
})().catch(e => { console.error(e); process.exitCode = 1; })
  .finally(async () => { try { await browser('close'); } catch (_) {} server.close(); });
