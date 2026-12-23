/* Send right after the last word, with the row of buttons (auto-zm3yd): the message has the whole sentence. The app's real capture engine and real pieces of
 * sound: a tone while a word is "spoken", silence else. The recogniser is played after the times measured on Home: a pass every 350 ms, 75 ms behind the
 * sound, its answer 30 ms later. What a real one hears is not shown here, nor a phone. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict'), {open} = require('./touch.cjs'), row = require('./row_page.cjs');
const lib = path.resolve(__dirname, '../../../../static/js/lib'), read = f => fs.readFileSync(path.join(lib, f), 'utf8');
const fake = `<script>window.tracks=[];window.sockets=[];window.words=[];window.gain=null;
  navigator.mediaDevices.getUserMedia=async()=>{const c=new AudioContext(),o=c.createOscillator(),g=c.createGain(),d=c.createMediaStreamDestination();g.gain.value=0;o.connect(g).connect(d);o.start();gain=[c,g];tracks.push(...d.stream.getTracks());return d.stream};
  // speaks: [ms from now, how long, the word], ...
  window.speak=list=>{const t0=performance.now(),[c,g]=gain;list.forEach(([a,n,w])=>{g.gain.setValueAtTime(.3,c.currentTime+a/1000);g.gain.setValueAtTime(0,c.currentTime+(a+n)/1000);words.push([t0+a+n,w])});return t0+Math.max(...list.map(x=>x[0]+x[1]))};
  window.WebSocket=class extends EventTarget{constructor(url){super();this.url=url;this.readyState=0;this.n=0;this.epoch=0;this.from=0;sockets.push(this);setTimeout(()=>{this.readyState=1;this.dispatchEvent(new Event('open'))},5);this.timer=setTimeout(()=>{this.pass();this.timer=setInterval(()=>this.pass(),350)},Math.random()*350)}
    in(f){this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(f)}))}
    pass(){const upto=performance.now()-75,t=words.filter(w=>w[0]<=upto&&w[0]>this.from).map(w=>w[1]).join(' '),e=this.epoch;if(!t||t===this.said||!this.on||window.deaf)return;this.said=t;setTimeout(()=>this.in({type:'transcript',kind:window.kind||'partial',text:t,epoch:e,ts_ms:1}),30)}
    send(d){if(typeof d==='string'){const m=JSON.parse(d);if(m.type==='start'||m.type==='unmute'){this.on=1;this.in({type:'voice_state',connection_id:'c',fsm_state:'listening',upstream:'ready',epoch:this.epoch})}if(m.type==='mute')this.on=0;
        if(m.type==='reset'){this.from=performance.now();this.said='';setTimeout(()=>{this.epoch++;this.in({type:'buffer_state',text:'',epoch:this.epoch,audio_ready_token:'t'})},15)}return}
      this.in({type:'audio_flow',connection_id:'c',forwarded:++this.n})}
    close(){this.on=0;clearInterval(this.timer);clearTimeout(this.timer);this.readyState=3;setTimeout(()=>this.dispatchEvent(new Event('close')),0)}};Object.assign(WebSocket,{CONNECTING:0,OPEN:1,CLOSING:2,CLOSED:3});</script>`;
const server = http.createServer((q, r) => {
  const u = q.url.split('?')[0]; if (u === '/voice-capture.js' || u.endsWith('/voice-smoke-worklet.js')) { r.setHeader('Content-Type', 'application/javascript'); return r.end(read(path.basename(u))); }
  if (u !== '/') return row.server.emit('request', q, r);
  const end = r.end.bind(r); r.end = b => end(String(b).replace('<script src="/voice-store.js"></script>', fake + '<script src="/voice-store.js"></script><script src="/voice-capture.js"></script>')); row.server.emit('request', q, r);
});
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const t = await open('front-page-send-last-' + process.pid), out = {}, js = code => t.js(`(async()=>{const F=document.getElementById('f'),W=F.contentWindow,D=F.contentDocument,v=Alpine.store('voice'),say=D.querySelector('.say .ed'),$=s=>D.querySelector(s),wait=ms=>new Promise(r=>setTimeout(r,ms)),until=async(f,ms)=>{for(let i=0;i<ms/10;i++){if(f())return true;await wait(10)}return false};${code}})()`);
  const go = async row => { const blind = process.env.BLIND; await t.go('http://127.0.0.1:' + server.address().port + '/', 402, 874); await js(`Alpine.store('flags',{get:k=>['voice.client_enabled','voice.reset_suppression'].includes(k)||k==='front_page.words_above'&&${row}});await until(()=>say.classList.contains('can-talk')&&say.classList.contains('row_')===${row},4000);say.value='';await wait(200)`); if (blind) await js(`const s=Autonomy.voiceCapture._state;delete Autonomy.voiceCapture._state`); };
  // listens, speaks a sentence whose last word ends *before* ms before the tap on Send, and says what became of it
  const LIST = `[[60,150,'Block'],[260,140,'them'],[440,130,'on'],[620,220,'Monday']]`, begin = `W.sent.length=0;words.length=0;await until(()=>v.effectiveState==='listening'&&gain,4000);await wait(250);`;
  const tap = async s => { const [x, y] = await js(`const r=$(${JSON.stringify(s)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]`); await t.touch('touchStart', x, y); await t.wait(30); await t.touch('touchEnd'); };
  const sentence = async (before, then = '', after = 750, list = LIST) => (await tap('.say .mic'), js(begin + `const end=speak(${list});await wait(end+${before}-performance.now());const box=say,t0=performance.now();box.querySelector('.send').click();const shown=box.classList.contains('tapped_');${then};await until(()=>W.sent.length,1500);const took=performance.now()-t0;await wait(${after});const r={text:W.sent.map(m=>m.text).join(' / '),n:W.sent.length,took:Math.round(took),shown,left:say.value,whom:say.to(),on:W.SUMMARY_VOICE.listening(),to:W.sent[0]&&W.sent[0].to&&W.sent[0].to.ref,ask:W.sent[0]&&W.sent[0].ask};say.value='';await wait(150);return r`));
  try {
    if (process.env.OLD) { await go(false); let n = 0; const N = +process.env.OLD; for (let i = 0; i < N; i++) { const r = await sentence(100); if (process.env.SEE) console.log(JSON.stringify(r)); if (r.text === 'Block them on Monday') n++; } console.log('today: ' + n + ' of ' + N + ' whole'); return; }
    await go(true); let r;
    // the page reaches the pieces of sound through the engine's _state ("exposed for tests"). Without it Send goes by the words, quietly: so this must be red then
    await tap('.say .mic'); out['the way to the sound is there (voiceCapture._state.workletNode.port)'] = await js(`await until(()=>v.effectiveState==='listening',4000);const n=((window.Autonomy.voiceCapture||{})._state||{}).workletNode;let got=0;const f=e=>{const d=e.data||{};if(d.type==='audio'&&d.buffer&&d.buffer.byteLength>0)got++};if(n&&n.port)n.port.addEventListener('message',f);await wait(700);if(n&&n.port)n.port.removeEventListener('message',f);return got>=3`); await tap('.say .mic'); await t.wait(900); await js(`say.value='';await wait(100)`);
    if (!process.env.TOUCHED) { const runs = []; for (let i = 0; i < 20; i++) runs.push(await sentence(100, '', 150));
    out['20 of 20: the whole sentence, once'] = runs.every(r => r.text === 'Block them on Monday' && r.n === 1 && !r.on && r.left === '') || runs.filter(r => r.text !== 'Block them on Monday' || r.n !== 1 || r.on || r.left);
    out['never longer than 0.6 s, and the button shows it at once'] = runs.every(r => r.took < 680 && r.shown) || runs.map(r => r.took); out['it ends as soon as the last word is there'] = runs.some(r => r.took < 560) || runs.map(r => r.took);
    const quiet = []; for (let i = 0; i < 3; i++) quiet.push(await sentence(1000, '', 150)); out['after a second of silence it goes at once'] = quiet.every(r => r.took < 60 && r.text === 'Block them on Monday' && !r.shown) || quiet;
    r = await sentence(100, `await wait(60);box.querySelector('.send').click();await wait(80);box.querySelector('.send').click()`); out['three taps, one message'] = r.n === 1 && r.text === 'Block them on Monday' || r;
    } else {
    // something else is touched meanwhile: what stands there goes, to whom it was for, and the late word stays in its box
    const touch = s => `await wait(20);const q=${s};q.dispatchEvent(new W.PointerEvent('pointerdown',{bubbles:true}));q.click();`;
    r = await sentence(20, touch(`$('.topics [data-id=b]')`));
    out['another section: it goes at once, to the first one'] = r.n === 1 && r.took < 90 && r.to === 's1@alpha' || r; await js(`$('.topics [data-id=a]').click();await wait(700)`);
    out['the late word is in the box it was spoken in'] = (r.text + ' ' + r.left).trim() === 'Block them on Monday' && r.whom === 's1@alpha' || r;
    r = await sentence(20, touch(`$('.stack .card')`)); await js(`$('.sheet .x').click();await wait(900)`); out['a card opened: the same, and nothing is lost'] = r.n === 1 && r.took < 90 && r.to === 's1@alpha' && (r.text + ' ' + r.left).trim() === 'Block them on Monday' && r.whom === 's1@alpha' || r;
    r = await sentence(100, `await wait(30);window.dispatchEvent(new Event('app:navigating'))`); out['the page is left: sent, once, and the microphone is off'] = r.n === 1 && r.took < 100 && !r.on && 'Block them on Monday'.startsWith(r.text) || r;
    await go(true); r = await sentence(100, `await wait(30);Object.defineProperty(D,'hidden',{value:true,configurable:true});D.dispatchEvent(new Event('visibilitychange'));delete D.hidden`); out['the app goes to the background: the same'] = r.n === 1 && r.took < 100 && !r.on || r;
    // typing in the wait ends it with the words as they stand
    r = await sentence(20, `await wait(30);say.keys.dispatchEvent(new W.PointerEvent('pointerdown',{bubbles:true}));say.keys.click();await wait(30);D.execCommand('insertText',false,'typed')`); out['typing in the wait: sent at once, and nothing is lost'] = r.n === 1 && r.took < 90 && !/typed/.test(r.text) && /typed/.test(r.left) && (r.text + ' ' + r.left).replace(/\s*typed\s*/, ' ').trim() === 'Block them on Monday' || r; await js(`if(say.classList.contains('typing'))say.keys.click();say.value='';await wait(900);say.value='';await wait(200)`);
    // on an opened question it is the answer, and one that was given whole
    await js(`$('.stack .card').click();await wait(900)`); await tap('.foot .mic'); r = await js(begin + `const f=$('.foot .ed'),end=speak(${LIST});await wait(end+100-performance.now());f.querySelector('.send').click();await until(()=>W.sent.length,1500);await wait(600);return {n:W.sent.length,m:W.sent[0]}`); out['an answer waits as well'] = r.n === 1 && r.m.option === 'own-words' && r.m.text === 'Block them on Monday' || r;
    // an answer that had to go at once: its late word stands in that card's conversation, with whom it was for
    await go(true); await js(`$('.stack .card').click();await wait(900)`); await tap('.foot .mic'); r = await js(begin + `const f=$('.foot .ed'),end=speak(${LIST});await wait(end+20-performance.now());f.querySelector('.send').click();await wait(20);$('.sheet .scroll').dispatchEvent(new W.PointerEvent('pointerdown',{bubbles:true}));await until(()=>W.sent.length,1500);await wait(1500);const b=$('.sheet .x');if($('.sheet').classList.contains('open')){b.click();await wait(900)}return {n:W.sent.length,m:W.sent[0].text,o:W.sent[0].option,id:W.sent[0].ask,key:say.key_(),left:say.value}`);
    out['an answer that went at once: its late word is in the card\'s conversation'] = r.n === 1 && r.o === 'own-words' && (r.m + ' ' + r.left).trim() === 'Block them on Monday' && r.key === 'talk:' + r.id || r;
    }
    // without sound to go by, and with a recogniser that brings nothing more: the limit holds
    await go(true); r = await sentence(100, `window.deaf=1`); await js(`window.deaf=0`); out['nothing more comes: it goes after 0.6 s all the same'] = r.n === 1 && r.took >= 550 && r.took < 700 || r;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS send waits for the last word' + (process.env.TOUCHED ? ', touched meanwhile (' : ' (') + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
