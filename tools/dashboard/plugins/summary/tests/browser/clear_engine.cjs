/* The row's Clear over the app's real capture engine, with a silent microphone and a played server that answers a reset as voice_transport.py does:
 * a new epoch and an empty buffer. The end of what was said before arrives late, still with the old epoch. What a real recogniser hears is not shown here. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict'), {open} = require('./touch.cjs'), row = require('./row_page.cjs');
const lib = path.resolve(__dirname, '../../../../static/js/lib'), read = f => fs.readFileSync(path.join(lib, f), 'utf8');
const fake = `<script>window.tracks=[];window.sockets=[];
  navigator.mediaDevices.getUserMedia=async()=>{const c=new AudioContext(),o=c.createOscillator(),g=c.createGain(),d=c.createMediaStreamDestination();g.gain.value=0;o.connect(g).connect(d);o.start();tracks.push(...d.stream.getTracks());return d.stream};
  window.WebSocket=class extends EventTarget{constructor(url){super();this.url=url;this.readyState=0;this.n=0;this.epoch=0;this.resets=0;sockets.push(this);setTimeout(()=>{this.readyState=1;this.dispatchEvent(new Event('open'))},5)}
    in(f){this.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(f)}))} hears(t,epoch=this.epoch){this.in({type:'transcript',kind:'partial',text:t,epoch,ts_ms:1})}
    send(d){if(typeof d==='string'){const m=JSON.parse(d);if(m.type==='start'||m.type==='unmute')this.in({type:'voice_state',connection_id:'c',fsm_state:'listening',upstream:'ready',epoch:this.epoch});
        if(m.type==='reset'){this.resets++;const old=this.epoch;setTimeout(()=>{this.hears(window.late,old);this.in({type:'transcript',kind:'final',text:window.late,epoch:old,ts_ms:1})},10);setTimeout(()=>{this.epoch++;this.in({type:'buffer_state',text:'',epoch:this.epoch,audio_ready_token:m.token||m.audio_ready_token||'t'});this.in({type:'voice_state',connection_id:'c',fsm_state:'listening',upstream:'ready',epoch:this.epoch})},40);setTimeout(()=>{this.in({type:'transcript',kind:'final',text:window.late,epoch:old,ts_ms:1})},90)}return}
      this.in({type:'audio_flow',connection_id:'c',forwarded:++this.n})}
    close(){this.readyState=3;setTimeout(()=>this.dispatchEvent(new Event('close')),0)}};Object.assign(WebSocket,{CONNECTING:0,OPEN:1,CLOSING:2,CLOSED:3});</script>`;
const server = http.createServer((q, r) => {
  const u = q.url.split('?')[0]; if (u === '/voice-capture.js' || u.endsWith('/voice-smoke-worklet.js')) { r.setHeader('Content-Type', 'application/javascript'); return r.end(read(path.basename(u))); }
  if (u !== '/') return row.server.emit('request', q, r);
  const end = r.end.bind(r); r.end = b => end(String(b).replace('<script src="/voice-store.js"></script>', fake + '<script src="/voice-store.js"></script><script src="/voice-capture.js"></script>')); row.server.emit('request', q, r);
});
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const t = await open('front-page-clear-engine-' + process.pid), out = {}, js = code => t.js(`(async()=>{const F=document.getElementById('f'),W=F.contentWindow,D=F.contentDocument,v=Alpine.store('voice'),say=D.querySelector('.say .ed'),s=sockets[sockets.length-1],wait=ms=>new Promise(r=>setTimeout(r,ms));${code}})()`);
  const tap = async s => { const [x, y] = await js(`const r=D.querySelector(${JSON.stringify(s)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]`); await t.touch('touchStart', x, y); await t.wait(40); await t.touch('touchEnd'); await t.wait(150); };
  try {
    await t.go('http://127.0.0.1:' + server.address().port + '/', 402, 874);
    await js(`Alpine.store('flags',{get:k=>['voice.client_enabled','voice.reset_suppression','front_page.words_above'].includes(k)});for(let i=0;i<60&&!say.classList.contains('row_');i++)await wait(50)`);
    await tap('.say .mic'); out['the engine listens'] = await js(`for(let i=0;i<80&&v.effectiveState!=='listening';i++)await wait(50);return v.effectiveState==='listening'&&tracks.filter(t=>t.readyState==='live').length===1`);
    out['its words arrive'] = await js(`s.hears('Not like');await wait(80);return say.value==='Not like'`);
    await js(`window.late='Not like this at all'`); await tap('.say .clr_'); await t.wait(500);
    out['Clear: the end of the old sentence stays away'] = await js(`return s.resets===1&&say.value===''`) || await js(`return [s.resets,say.value]`);
    out['nor does a final of it, before or after the server has begun anew'] = await js(`return s.epoch===1&&say.value===''&&v.bufferText===''`);
    out['and it listens on, on the same connection'] = await js(`for(let i=0;i<60&&v.effectiveState!=='listening';i++)await wait(50);return v.effectiveState==='listening'&&say.classList.contains('talking')&&sockets.length===1&&tracks.filter(t=>t.readyState==='live').length===1`);
    out['only the new words stand there'] = await js(`s.hears('But like');await wait(60);s.hears('But like that');await wait(80);return say.value==='But like that'`) || await js(`return say.value`);
    await tap('.say .clr_'); out['Undo'] = await js(`return say.value==='Not like But like that'`) || await js(`return say.value`); out['and on'] = await js(`s.hears('But like that, please');await wait(80);return say.value==='Not like But like that, please'`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS clear over the engine (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
