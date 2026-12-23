/* The front page's text box as a microphone, in Chromium with real touches: the served page and dictate.js inside a frame,
 * over the app's own voice store and capture engine. The microphone is a real MediaStreamTrack from a silent oscillator, and
 * "off" is asked of that track. The transcription server is played by this test, so nothing here is about speech itself, nor
 * about the microphone of a real phone. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = path.resolve(__dirname, '../../page'), dash = path.resolve(__dirname, '../../../..');
const read = f => fs.readFileSync(f, 'utf8'), {open} = require('./touch.cjs');
const ask = (id, s) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: {kind: 'session', ref: s},
  options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const fixture = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library',
  updated_at: '2026-12-22T22:00:00Z', topics: [
    {id: 'a', label: 'Lending', title: 'Lending', now: '', source: {kind: 'session', ref: 's1@alpha'}, asks: [ask('q1', 's1@alpha')]},
    {id: 'b', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's2@beta'}, asks: [ask('q2', 's2@beta')]}]}]};
const inner = '<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(fixture)
  + ';window.sent=[];window.SUMMARY_TRANSPORT={message:m=>window.failNext?(window.failNext=0,Promise.reject(1)):(sent.push(m),Promise.resolve()),answer:m=>(sent.push(m),Promise.resolve())};</script><script>'
  + read(path.join(page, 'dictate.js')) + '</script>' + read(path.join(page, 'summary-view.html'));
const outer = `<!doctype html><meta name="viewport" content="width=device-width"><style>html,body{margin:0;height:100%;overflow:hidden}</style>
<script>
  window.Autonomy={_activePluginId:'summary',plugins:[],voiceSurfaces:[{id:'summary',voice:{live_transcript:true,replace_caption:true,replace_controls:true}}]};
  window.tracks=[];window.sockets=[];
  navigator.mediaDevices.getUserMedia=async()=>{const c=new AudioContext(),o=c.createOscillator(),g=c.createGain(),d=c.createMediaStreamDestination();g.gain.value=0;o.connect(g).connect(d);o.start();tracks.push(...d.stream.getTracks());return d.stream};
  window.WebSocket=class extends EventTarget{constructor(url){super();this.url=url;this.readyState=0;this.n=0;sockets.push(this);setTimeout(()=>{this.readyState=1;this.dispatchEvent(new Event('open'))},5)}
    in(f){this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(f)}))}
    send(d){if(typeof d==='string'){const m=JSON.parse(d);if(m.type==='start'||m.type==='unmute')this.in({type:'voice_state',connection_id:'c',fsm_state:'listening',upstream:'ready',epoch:0});return}
      this.in({type:'audio_flow',connection_id:'c',forwarded:++this.n})}
    close(){this.readyState=3;setTimeout(()=>this.dispatchEvent(new Event('close')),0)}};Object.assign(WebSocket,{CONNECTING:0,OPEN:1,CLOSING:2,CLOSED:3});
  window.hears=t=>{const w=sockets[sockets.length-1];if(w.readyState===1)w.in({type:'transcript',kind:'partial',text:t,epoch:0,ts_ms:1})};
  window.on=()=>tracks.filter(t=>t.readyState==='live').length;
  Object.defineProperty(window,'SUMMARY_VIEW',{get(){const f=document.getElementById('f');return window.Alpine&&Alpine.store('voice')&&f&&f.contentWindow.SUMMARY_VIEW}});
</script>
<script src="/voice-store.js"></script><script src="/voice-capture.js"></script><script defer src="/alpine.js"></script>
<iframe id="f" src="/inner" style="width:100%;height:100%;border:0;display:block"></iframe>`;
const vendor = path.join(dash, 'static/vendor'), alpine = fs.readdirSync(vendor).find(f => /^alpine-.*\.js$/.test(f)), lib = path.join(dash, 'static/js/lib');
const server = http.createServer((q, r) => {
  const u = q.url.split('?')[0], js = {'/voice-store.js': path.join(lib, 'voice-store.js'), '/voice-capture.js': path.join(lib, 'voice-capture.js'), '/alpine.js': path.join(vendor, alpine),
    '/static/js/lib/voice-smoke-worklet.js': path.join(lib, 'voice-smoke-worklet.js')}[u];
  r.setHeader('Content-Type', js ? 'application/javascript' : 'text/html; charset=utf-8');
  r.end(js ? read(js) : u === '/inner' ? inner : u === '/away' ? '<!doctype html>away' : outer);
});
const out = {}, LONG = 'The shed is open on Saturday from nine and the desk is full, so please ask Robin whether the second table can stand outside until noon, and tell the volunteers that the drills are checked before they go out again. ';
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const t = await open('front-page-voice-' + process.pid), url = 'http://127.0.0.1:' + server.address().port + '/';
  const js = code => t.js(`(async()=>{const F=document.getElementById('f'),W=F.contentWindow,D=F.contentDocument,v=Alpine.store('voice'),$=s=>D.querySelector(s),say=$('.say .ed'),wait=ms=>new Promise(r=>setTimeout(r,ms));${code}})()`);
  const until = async (code, ms = 3000) => { for (let i = 0; i < ms / 40; i++) { if (await js('return !!(' + code + ')')) return true; await t.wait(40); } return false; };
  const at = s => js(`const r=$(${JSON.stringify(s)}).getBoundingClientRect();return [r.left+r.width*.45,r.top+r.height/2]`);
  const tap = async s => { const [x, y] = await at(s); await t.touch('touchStart', x, y); await t.wait(30); await t.touch('touchEnd'); };
  const go = async (w = 402, h = 874) => { await t.go(url, w, h); await js(`Alpine.store('flags',{get:k=>k==='voice.client_enabled'})`); await until(`say.classList.contains('can-talk')`); };
  const listen = async (box = '.say .ed') => { await tap(box); const ok = await until(`on()===1&&v.effectiveState==='listening'&&$(${JSON.stringify(box)}).classList.contains('talking')&&!$(${JSON.stringify(box)}).classList.contains('waiting')`); if (!ok) throw new Error('never listened: ' + await js(`return JSON.stringify([on(),tracks.length,v.effectiveState,v.connState,v.actionRequiredReason,say.className,$('.toast').textContent,v.captureStatus,v.transportStatus])`)); };
  const hears = async text => { await js(`hears(${JSON.stringify(text)});await wait(60)`); };
  const box = () => js(`const b=say.getBoundingClientRect(),x=say.box,r=x.getBoundingClientRect(),c=say.clip.getBoundingClientRect();return {h:b.height,top:b.top,bottom:b.bottom,clip:c.height,text:say.value,scroll:x.scrollTop,rest:x.scrollHeight-x.scrollTop-x.clientHeight,cut:x.classList.contains('cut'),low:!!say.low,words:say.words.innerText.trim(),left:r.left-b.left,right:b.right-r.right,card:$('.card')&&$('.card').getBoundingClientRect().height,y:W.scrollY}`);
  const off = async (name, words) => { out[name + ': the microphone is off'] = await until('on()===0', 1500); out[name + ': the words are kept'] = words === undefined || await js(`return say.value===${JSON.stringify(words)}||JSON.parse(localStorage.getItem('autonomy.frontPage.drafts')||'{}')['t:o/a']?.text===${JSON.stringify(words)}`); out[name + ': the box says so'] = await js(`return !D.querySelector('.talking')&&!v.surfaceClaim`); };
  try {
    // ---- a tap listens, no keyboard, the session's own words wait
    await go();
    out['quiet until it is tapped'] = await js(`return on()===0&&say.box.contentEditable==='false'&&/Tap to talk|Say something/.test(say.innerText+say.box.dataset.hint)`);
    await js(`v.bindSession('mine');v.setBufferText('for my session');v.setMicMode('muted')`);
    await listen();
    out['nothing takes the focus, so no keyboard'] = await js(`return D.activeElement===D.body&&say.box.contentEditable==='false'&&!D.querySelector('[contenteditable=true]')`);
    out['says in words that it listens'] = await js(`return /Listening. Tap to pause./.test(W.getComputedStyle(say.box,':before').content+say.words.innerText)&&say.box.getAttribute('aria-pressed')==='true'`);
    out['nothing of the session is in it'] = await js(`return say.value===''&&v.bufferText===''`);
    await hears('hello'); await hears('hello there');
    out['the words live in the box'] = await js(`return say.value==='hello there'&&W.sent.length===0`);
    await tap('.say .tx'); await hears('hello there friend');
    await off('a second tap', 'hello there friend');
    out['the session has its words back'] = await js(`return v.boundSessionId==='mine'&&v.bufferText==='for my session'&&v.micMode==='muted'`);
    await listen(); await hears('and more');
    out['goes on after what is there'] = await js(`return say.value==='hello there friend and more'`);
    await js(`W.failNext=1`); await tap('.say .send'); await t.wait(100);
    await off('a send that failed', 'hello there friend and more');
    await tap('.say .send'); out['sends once, to its own session'] = await until(`W.sent.length===1&&W.sent[0].text==='hello there friend and more'&&W.sent[0].to.ref==='s1@alpha'&&say.value===''`);

    await js(`say.placeholder='A session with quite a long name of its own'`); out['a long name is one line, cut at a word'] = await js(`return say.box.dataset.hint==='A session with quite a long…'&&say.getBoundingClientRect().height===48`);

    // ---- every way of leaving
    const leave = async (name, how) => { await js(`say.value=''`); await listen(); await hears('kept'); await how(); await off(name, 'kept'); };
    await leave('a tap outside', () => js(`D.querySelector('.top').click()`));
    await leave('another topic', () => tap('.topics button[data-id=b]')); await tap('.topics button[data-id=a]'); await t.wait(400);
    await leave('opening a card', () => tap('.card')); out['and the card opens with that tap'] = await until(`$('.sheet').classList.contains('open')`); await js(`$('.sheet .x').click();await wait(700)`);
    await leave('another page of the app', () => js(`window.dispatchEvent(new Event('app:navigating'))`));
    await leave('the page goes', () => js(`window.dispatchEvent(new Event('pagehide'))`));
    await leave('its frame goes', () => js(`W.dispatchEvent(new Event('pagehide'))`));
    await leave('the background', () => js(`Object.defineProperty(D,'hidden',{value:true,configurable:true});D.dispatchEvent(new Event('visibilitychange'));delete D.hidden`));
    for (const where of ['D', 'document']) await leave('covered in ' + where, () => js(`const o=${where}.createElement('div');o.style.cssText='position:fixed;inset:0;z-index:99999';${where}.body.append(o);await wait(1500);o.remove()`));
    await leave('the app pauses it', () => js(`v.setMicMode('muted')`));
    out['and still the session has its words'] = await js(`return v.boundSessionId==='mine'&&v.bufferText==='for my session'`);
    await js(`say.value='';const o=Autonomy.voice.claimSurface({controls:'plugin'});window.other=o`); await tap('.say .ed'); await t.wait(100);
    out['another surface keeps its microphone'] = await js(`other.release();return on()===0&&/Something else/.test($('.toast').textContent)`);

    // ---- it grows by whole lines to five, then scrolls; the card behind never moves
    await js(`say.value=''`); await listen(); const low = await box(); let seen = [], cards = [low.card];
    for (let i = 1; i <= 44; i += 3) { await hears((LONG + LONG).split(' ').slice(0, i * 2).join(' ')); await t.wait(200); const b = await box(); seen.push(b.clip); cards.push(b.card); }
    out['whole lines, up to five'] = seen.every(h => Math.abs((h - 12) / 24 - Math.round((h - 12) / 24)) < .03) && Math.max(...seen) === 132 && new Set(seen).size === 5;
    out['never smaller while they speak'] = seen.every((h, i) => !i || h >= seen[i - 1]);
    out['the card stays as it was'] = new Set(cards).size === 1;
    let b = await box();
    out['the newest words are in view'] = b.rest < 1.5 && b.cut && b.scroll > 24;
    out['the text has the full width'] = b.left < 1 && b.right < 1;
    out['the page has not moved'] = b.y === 0 && b.bottom <= 874;

    // ---- pulled down: one line, still listening
    const mid = async () => { const p = await js(`const r=say.clip.getBoundingClientRect();return [r.left+150,r.top+40]`); return p; };
    await t.drag(await mid(), [0, 50], 200, {hold: true, still: true}); const held = await box();
    out['it follows the finger'] = held.clip >= 82 && held.clip < 98;
    await t.touch('touchEnd'); await t.wait(500);
    b = await box(); if (b.low) { await js(`say.low=false`); }
    await js(`await wait(400)`); await hears(LONG + 'one'); await t.wait(250);
    await t.drag(await mid(), [0, 90], 160); await t.wait(500); b = await box();
    out['pulled down it is one line'] = b.low && b.clip === 0 && b.h === 48;
    out['one line says that it listens and shows the newest words'] = /^Listening/.test(b.words) && b.words.endsWith('one') && await js(`return say.classList.contains('talking')&&on()===1`);
    await hears(LONG + 'one two'); await t.wait(1600); b = await box();
    out['it goes on listening, however long'] = b.low && b.words.endsWith('one two') && await js(`return on()===1&&!!v.surfaceClaim`);
    out['the newest word is visible in it'] = await js(`const s=say.words.lastChild,r=D.createRange(),n=s.firstChild.firstChild;r.setStart(n,n.length-3);r.setEnd(n,n.length);const a=r.getBoundingClientRect(),q=s.getBoundingClientRect();return a.width>0&&a.right<=q.right+1&&a.left>=q.left`);
    let p = await js(`const r=say.words.getBoundingClientRect();return [r.left+120,r.top+24]`);
    await t.drag(p, [0, -90], 160); await t.wait(500); b = await box();
    out['pushed up it is itself again'] = !b.low && b.clip === 132 && b.rest < 1.5 && await js('return on()===1');
    // a phone that stutters sends one big step
    p = await mid(); await t.touch('touchStart', p[0], p[1]); await t.touch('touchMove', p[0], p[1] + 110); await t.touch('touchEnd'); await t.wait(500); out['one big step is a swipe too'] = (await box()).low;
    await js(`say.low=false`); await hears(LONG + LONG); await t.wait(300);
    // caught on its way
    await t.drag(await mid(), [0, 70], 120); await t.wait(40); p = await js(`const r=say.getBoundingClientRect();return [r.left+150,r.top+20]`); await t.touch('touchStart', p[0], p[1]); const c1 = await box(); await t.wait(120); const c2 = await box();
    out['it can be caught on its way'] = c1.clip > 0 && Math.abs(c1.clip - c2.clip) < 1; await t.touch('touchEnd'); await t.wait(500);
    out['and always ends whole'] = [0, 132].includes((await box()).clip); await js(`if(say.low){say.low=false}`); await hears(LONG + LONG + 'three'); await t.wait(300);
    // away from the newest words a pull scrolls the text
    await js(`say.box.scrollTop=20;await wait(60)`); await t.drag(await mid(), [0, -60], 160); await t.wait(400); b = await box();
    out['away from the end a pull scrolls'] = !b.low && b.clip === 132 && b.scroll > 60 && Math.abs(b.scroll / 24 - Math.round(b.scroll / 24)) < .1;
    // the one line pauses with a tap
    await js(`say.box.scrollTop=9999;await wait(60)`); await t.drag(await mid(), [0, 90], 160); await t.wait(500); await tap('.say .words_');
    await off('a tap on the one line', LONG + LONG + 'three');
    out['paused, it says so'] = /^Paused/.test((await box()).words);
    await js(`say.value=''`); out['empty it is small again'] = (await box()).h === 48;

    // ---- typing
    await js(`say.value='typed'`); await tap('.say .keys'); await t.wait(200);
    out['the small button opens the keyboard'] = await js(`return D.activeElement===say.box&&say.box.contentEditable==='true'`);
    await t.send('Input.insertText', {text: ' more'}); await t.wait(60);
    out['typing goes to the end'] = await js(`return say.value==='typed more'&&on()===0`);
    await js(`say.box.blur();await wait(60)`); out['then it is a microphone again'] = await js(`return say.box.contentEditable==='false'&&say.value==='typed more'`);
    await js(`say.value=''`); await listen(); await hears('spoken'); await tap('.say .keys'); await t.wait(200); await off('typing', 'spoken');
    await js(`say.value='';say.box.blur()`);

    // ---- an opened question, and another view's box
    await tap('.card'); await t.wait(700); await listen('.foot .ed'); await hears('only if it can be undone');
    out['the same on an opened card'] = await js(`return $('.foot .ed').value==='only if it can be undone'&&D.activeElement!==$('.foot .tx')`);
    await tap('.foot .send'); out['it answers in their words'] = await until(`W.sent.length===2&&W.sent[1].option==='own-words'&&W.sent[1].text==='only if it can be undone'`); out['and is off'] = await until('on()===0');
    await t.wait(700);
    await js(`const e=W.SUMMARY_VIEW.box({key:'doc',to:'the writer',send:x=>{W.got=x}});e.id='mine';e.style.cssText='position:fixed;z-index:50;left:20px;right:20px;top:200px';$('#sv').append(e)`); await listen('#mine'); await hears('shorter'); await tap('#mine .send');
    out['a box in another view'] = await until(`W.got==='shorter'&&on()===0&&$('#mine').value===''`); await js(`$('#mine').remove()`);

    // ---- a reload keeps the words and does not listen; without the grant it says so
    await js(`say.value=''`); await listen(); await hears('on my way out'); await js(`F.contentWindow.location.reload();await wait(300)`); await until(`$('.say .ed')`);
    await off('a reload', 'on my way out');
    await js(`Autonomy.voiceSurfaces=[]`); await until(`say.classList.contains('can-talk')`); await tap('.say .ed'); await t.wait(100); out['needs the grant'] = await js('return on()===0&&!v.surfaceClaim');

    // ---- a desk: a click selects it and listens, and typing just works; voice off: a plain text box
    await go(1440, 900);
    await js(`window.db=$('.low .ed');db.scrollIntoView({block:'center'});await wait(900);db.value='';const r=db.getBoundingClientRect();window.dxy=[r.left+r.width/2,r.top+r.height/2]`);
    const click = async () => { const [x, y] = await js('return dxy'); for (const type of ['mousePressed', 'mouseReleased']) await t.send('Input.dispatchMouseEvent', {type, x, y, button: 'left', clickCount: 1}); };
    await click(); out['a click listens'] = await until(`on()===1&&db.classList.contains('talking')`);
    await t.send('Input.dispatchKeyEvent', {type: 'keyDown', key: 'h', text: 'h'}); await t.send('Input.dispatchKeyEvent', {type: 'keyUp', key: 'h'}); await t.send('Input.insertText', {text: 'ello'}); await t.wait(100);
    out['a key types, and the microphone is off'] = await js(`return db.value==='hello'&&on()===0`);
    await js(`Alpine.store('flags',{get:()=>false})`); out['with voice off it is a text box'] = await until(`!say.classList.contains('can-talk')&&say.box.contentEditable==='true'&&W.getComputedStyle(say.keys).display==='none'`);
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
  const failed = Object.entries(out).filter(([, ok]) => ok !== true);
  assert.deepEqual(failed, [], JSON.stringify(failed));
  console.log('PASS front page dictation (' + Object.keys(out).length + ' checks)');
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
