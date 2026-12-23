/* An answer that comes while they dictate a comment for everybody, with the box as it is and with the row of buttons: the words under way stay for
 * everybody, the next ones are the reply. The app's real voice store; words are put into it, no microphone is opened. */
'use strict';
const assert = require('assert/strict'), {open} = require('./touch.cjs'), {server} = require('./row_page.cjs'), out = {};
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r)); const t = await open('front-page-comments-spoken-' + process.pid), url = 'http://127.0.0.1:' + server.address().port + '/', at = '2026-12-22T21:30:00Z', later = '2026-12-22T21:40:00Z';
  const js = code => t.js(`(async()=>{const F=document.getElementById('f'),W=F.contentWindow,D=F.contentDocument,v=Alpine.store('voice'),$=s=>D.querySelector(s),say=$('.say .ed'),wait=ms=>new Promise(r=>setTimeout(r,ms)),txt=s=>($(s)||{innerText:''}).innerText.replace(/\\s+/g,' ').trim();${code}})()`);
  const S = [{ref: 's1@alpha', label: 'Lending desk'}, {ref: 's2@beta', label: 'Saturday opening hours'}], com = more => ({kind: 'comment', id: 'msg:1', text: 'We open at nine.', files: [], at, offered: 2, left_s: 400, state: 'looking', who: null, replies: [], updated_at: at, seen_at: null, can_cancel: true, ...more});
  const world = c => `const s=JSON.parse(JSON.stringify(W.SUMMARY_VIEW.state())),o=s.orgs[0];o.box=${JSON.stringify({looks: true, now_names: S, named: S[0], holder: S[0]})};o.overview={where:'The desk is ready.',at:'${at}',now:[],next:[],done:[],waiting:[],run:{state:'idle',why:''}};o.talk={to:null,lines:[${JSON.stringify(c)}]};W.SUMMARY_VIEW.replace(s);`;
  const answered = com({state: 'answered', who: S[1], can_cancel: false, updated_at: later, replies: [{text: 'I will change it.', at: later}]}), hears = x => js(`v.setBufferText(${JSON.stringify(x)});v.captureStatus='live';v.transportStatus='flowing';await wait(320)`);
  const line = () => js(`return txt('.say .reach')`), words = () => js(`return say.value.trim()`);
  try {
    for (const row of [false, true]) { const n = row ? 'with the row: ' : ''; await t.go(url, 402, 874); await t.js('localStorage.clear();0'); await t.go(url, 402, 874);
      await js(`Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_above'&&${row}});for(let i=0;i<60&&${row}&&!say.classList.contains('row_');i++)await wait(50);await wait(400);${world(com())}await wait(500);const h=$('.topics [data-id="@"]');if(h&&!$('.card.over'))h.click();await wait(600);W.said_=[];W.SUMMARY_TRANSPORT.message=m=>{W.said_.push(m);return Promise.resolve({status:'sent',id:'2',comment:Object.assign(${JSON.stringify(com())},{id:'msg:2',text:m.text,at:'2026-12-22T21:50:00Z',updated_at:'2026-12-22T21:50:00Z'})})}`);
      out[n + 'it begins for everybody'] = await line() === 'To everybody at work'; await js(`say.querySelector('.mic').click();await wait(120)`); await hears('And the shelf');
      await js(world(answered) + 'await wait(500)'); out[n + 'the answer comes while they talk: the line stays, and so do the words'] = await line() === 'To everybody at work' && /And the shelf/.test(await words()) && await js(`return say.classList.contains('talking')`);
      await hears('And the shelf needs a second look'); out[n + 'they go on talking'] = /second look/.test(await words()); await js(`say.querySelector('.send').click();await wait(1500)`);
      const m = await js('return W.said_'); out[n + 'sent: once, to everybody'] = m.length === 1 && m[0].everybody === true && !m[0].to && /second look/.test(m[0].text);
      await js(world({...answered, id: 'msg:3', at: '2026-12-22T21:55:00Z', updated_at: '2026-12-22T21:56:00Z', replies: [{text: 'Mine too.', at: '2026-12-22T21:56:00Z'}]}) + 'await wait(600)'); out[n + 'the next words are the reply'] = await line() === 'To Saturday opening hours'; }
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page comments, spoken (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exit(1); });
