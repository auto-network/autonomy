/* A photo or a file with the words, on the real page in Chromium. The picker is the phone's own and is not opened: the test hands the
 * page's file input what a picker would. Where the files go is played here; seam.js is read for real against a played server. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const dir = path.resolve(__dirname, '../../page'), page = require('./served.cjs').page, seam = fs.readFileSync(path.join(dir, 'again.js'), 'utf8') + '</script><script>' + fs.readFileSync(path.join(dir, 'orgs.js'), 'utf8') + '</script><script>' + fs.readFileSync(path.join(dir, 'seam.js'), 'utf8');
const at = '2026-12-22T22:00:00Z', ask = (id, s) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: {kind: 'session', ref: s, label: 'Desk ' + id}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const topic = (id, s) => ({id, label: 'Topic ' + id, title: 'Topic ' + id, now: '', source: {kind: 'session', ref: s, label: 'Session ' + id}, asks: [ask('q' + id, s)]});
const state = {version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: at, messages: [], topics: [topic('a', 's1@alpha'), topic('b', 's2@beta')]}]};
const T = `window.sent=[];window.ups=[];window.mode='ok';window.SUMMARY_TRANSPORT={message:m=>{sent.push(m);return Promise.resolve({ok:true,delivered:true})},answer:m=>{if(window.lost){lost=0;return Promise.reject(1)}sent.push(m);return Promise.resolve({})},
  upload:(ref,f)=>new Promise((ok,no)=>{const u={ref,name:f.name,ok:()=>ok({name:f.name,path:'/tmp/'+f.name,rel_path:'.uploads/'+f.name,mime:f.type,size:f.size,session:ref}),no:()=>no(new Error('x'))};ups.push(u);if(mode==='ok')u.ok();if(mode==='no')u.no()})};`;
const html = '<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + ';' + T + '</script>' + page;
let down = '';
const got = [], server = http.createServer((q, r) => {
  let b = ''; q.on('data', d => b += d); q.on('end', () => {
    if (q.url === '/') { r.setHeader('Content-Type', 'text/html; charset=utf-8'); return r.end(html); }
    if (q.url === '/seam') { r.setHeader('Content-Type', 'text/html; charset=utf-8'); return r.end('<!doctype html><script>' + seam + '</script><script>window.SUMMARY_VIEW={state:()=>({orgs:[]}),replace(){},work(){}}</script>'); }
    if (/\/output\//.test(q.url)) { if (down === 'cut') return q.socket.destroy(); if (down === 'hangs') return; if (down) { r.writeHead(503); return r.end(); } const there = !/gone/.test(q.url); r.writeHead(there ? 200 : 404, {'Content-Type': there ? 'image/svg+xml' : 'text/plain'}); return r.end(there ? '<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>' : ''); }
    got.push([q.method, decodeURIComponent(q.url), b]); r.setHeader('Content-Type', 'application/json');
    r.end(JSON.stringify(q.url.endsWith('/upload') ? {ok: true, files: [{path: '/tmp/a.png', rel_path: '.uploads/a.png', filename: 'a.png', mime: 'image/png', size: 3}]} : q.url.split('?')[0] === '/api/summary/state' ? state : {ok: true}));
  });
});
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-attach-' + process.pid);
  const pick = (box, ...names) => t.js(`(async()=>{const c=document.createElement('canvas');c.width=60;c.height=90;const x=c.getContext('2d');x.fillStyle='#7ab';x.fillRect(0,0,60,90);const blob=await new Promise(r=>c.toBlob(r));
    const d=new DataTransfer();${JSON.stringify(names)}.forEach(n=>d.items.add(new File([blob],n,{type:/png$/.test(n)?'image/png':'application/pdf'})));const i=document.querySelector(${JSON.stringify(box + ' input')});i.files=d.files;i.dispatchEvent(new Event('change'));await new Promise(r=>setTimeout(r,80))})()`);
  const type = (box, v) => t.js(`(b=>{b.textContent=${JSON.stringify(v)};b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector(${JSON.stringify(box + ' .tx')}))`);
  const strips = box => t.js(`(b=>({n:b.querySelectorAll('.strip span').length,up:b.querySelectorAll('.strip .up').length,bad:b.querySelectorAll('.strip .bad').length,words:b.value,send:!b.querySelector('.send').disabled,h:b.getBoundingClientRect().height,sending:b.classList.contains('sending')}))(document.querySelector(${JSON.stringify(box)}))`);
  const shot = async n => { if (process.env.SHOTS) fs.writeFileSync(path.join(process.env.SHOTS, n + '.png'), Buffer.from((await t.send('Page.captureScreenshot')).data, 'base64')); };
  const S = '.say .ed', F = '.foot .ed';
  try {
    await t.go(url, 402, 874); await t.wait(300);
    out['the button is there, big enough, and opens the picker'] = await t.js(`(p=>{const r=p.getBoundingClientRect();let n=0;p.parentNode.querySelector('input').addEventListener('click',e=>{n++;e.preventDefault()});p.click();return r.width>=44&&r.height>=44&&n===1})(document.querySelector('.say .pic'))`);
    out['any file, not only pictures'] = await t.js(`(i=>i.type==='file'&&i.multiple&&!i.accept&&!i.hasAttribute('capture'))(document.querySelector('.say input'))`);
    const card = await t.js(`document.querySelector('.card').getBoundingClientRect().height`); await shot('empty');
    await pick(S, 'shed.png', 'a list of the drills.pdf'); let s = await strips(S);
    out['both show, and can be sent without words'] = s.n === 2 && s.up === 0 && s.send && s.h < 130; out['to the session of the box'] = await t.js(`ups.every(u=>u.ref==='s1@alpha')`); await shot('two');
    out['the card gives way, and nothing of it is under the box'] = await t.js(`(c=>c.height<${card}&&Math.max(...[...document.querySelectorAll('.card')].map(x=>x.getBoundingClientRect().bottom))<=document.querySelector('.say .ed').getBoundingClientRect().top)(document.querySelector('.card').getBoundingClientRect())`);
    await type(S, 'word '.repeat(300)); s = await strips(S); out['never taller than its limit'] = s.h <= 260; await shot('long');
    await t.js(`document.querySelectorAll('.say .strip button')[1].click()`); out['one can be taken off'] = (await strips(S)).n === 1;
    // talking about a card beside it: the same button, and the photo goes with the words
    await t.js(`CardTalk.open('qa')`); await t.wait(300); const C = '.ct .ed'; out['the talk about a card has the button'] = await t.js(`(p=>{const r=p.getBoundingClientRect();return !p.hidden&&r.width>=44&&r.height>=44})(document.querySelector('.ct .pic'))`);
    out['what was begun under the card goes on there'] = (s => s.n === 1 && s.words.startsWith('word'))(await strips(C));
    await pick(C, 'door.png'); await type(C, 'This door.'); await t.js(`ups.length=0;document.querySelector('.ct .send').click()`); await t.wait(400);
    out['and sends the photo with the words, as a message'] = await t.js(`(m=>m&&m.ask==='qa'&&m.text==='This door.'&&m.files.length===2&&!m.option)(sent[sent.length-1])&&document.querySelector('.ct .me span').textContent==='This door.'`) && (await strips(C)).n === 0; await shot('talk');
    await t.js(`sent.length=0;CardTalk.close(true)`); await t.wait(200);
    out['sent there, it is gone from the box under the card too'] = (s => s.n === 0 && s.words === '' && !s.send)(await strips(S));
    // begun for one session, it stays with it, also over another section
    await pick(S, 'shed.png'); await type(S, 'word'); await t.wait(100);
    await t.tap('.topics [data-id=b]'); await t.wait(500); out['over another section it says whose it is'] = (s => s.n === 1 && s.words === 'word')(await strips(S)) && await t.js(`!!document.querySelector('.whose_')`);
    await t.tap('.topics [data-id=a]'); await t.wait(500); out['and it is still there'] = (s => s.n === 1 && s.words === 'word')(await strips(S)) && await t.js(`!document.querySelector('.whose_')`);
    await type(S, 'This is the shed'); await t.tap('.say .send'); await t.wait(300);
    out['sent together, once'] = await t.js(`sent.length===1&&sent[0].text==='This is the shed'&&sent[0].to.ref==='s1@alpha'&&sent[0].files.length===1&&sent[0].files[0].path==='/tmp/shed.png'`);
    out['then the box is empty'] = (s => s.n === 0 && s.words === '' && !s.send && s.h === 48)(await strips(S));
    // a failure keeps everything and says so; Send tries again
    await t.js(`mode='no'`); await pick(S, 'fail.png'); await type(S, 'Keep me'); s = await strips(S);
    out['a failed upload is marked and said'] = s.bad === 1 && await t.js(`/upload/.test(document.querySelector('.toast').textContent)`); await shot('failed');
    await t.tap('.say .send'); await t.wait(200); s = await strips(S);
    out['nothing is sent, words and picture stay'] = s.n === 1 && s.words === 'Keep me' && !s.sending && await t.js(`sent.length===1&&/Nothing was sent/.test(document.querySelector('.toast').textContent)`);
    await t.js(`mode='ok'`); await t.tap('.say .send'); await t.wait(300); out['Send tried again'] = await t.js(`sent.length===2&&sent[1].files.length===1`);
    // sent while it is still on its way, and they move on meanwhile
    await t.js(`mode='wait';ups=[]`); await pick(S, 'slow.png'); await type(S, 'For the first'); await t.tap('.say .send'); await t.tap('.say .send'); await t.wait(100);
    out['waits for the picture, and the box is theirs again'] = await t.js(`sent.length===2`) && (s => !s.sending && s.n === 0 && s.words === '')(await strips(S)); out['it shows as sending, with its picture'] = await t.js(`(e=>!!e&&/For the first/.test(e.innerText)&&/Sending/.test(e.innerText)&&!!e.querySelector('.me img'))(document.querySelector('.say .th'))`);
    await t.tap('.topics [data-id=b]'); await t.wait(500); await type(S, 'For the second'); await t.js(`ups[0].ok()`); await t.wait(300);
    out['it goes to the session it was written to, once'] = await t.js(`sent.length===3&&ups.length===1&&sent[2].to.ref==='s1@alpha'&&sent[2].text==='For the first'`);
    out['what they write meanwhile is untouched'] = (s => s.words === 'For the second' && !s.sending)(await strips(S));
    await t.tap('.topics [data-id=a]'); await t.wait(500); out['and stays for the second session, over the first one'] = (s => s.n === 0 && s.words === 'For the second')(await strips(S)) && await t.js(`document.querySelector('.say .ed').to()==='s2@beta'&&!!document.querySelector('.whose_')`);
    await t.js(`(b=>{b.textContent='';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.say .tx'))`); await t.wait(200); out['emptied, it is the first one\'s again, with nothing in it'] = (s => s.n === 0 && s.words === '')(await strips(S)) && await t.js(`document.querySelector('.say .ed').to()==='s1@alpha'`);
    // words written while it was on its way, and it doesn't get there: both are there, the picture too
    await t.js(`mode='wait';ups=[]`); await pick(S, 'lost.png'); await type(S, 'With a picture'); await t.tap('.say .send'); await t.wait(100); await type(S, 'And this'); await t.js(`ups[0].no()`); await t.wait(300);
    out['it doesn\'t get there: words and picture are back, nothing is lost'] = (s => s.n === 1 && /^With a picture\s+And this$/.test(s.words.trim()))(await strips(S)) && await t.js(`sent.length===3&&!/Sending/.test((document.querySelector('.say .th')||{innerText:''}).innerText)`);
    await t.js(`mode='ok'`); await t.tap('.say .send'); await t.wait(300); out['and go together'] = await t.js(`(m=>m.files.length===1&&/^With a picture/.test(m.text))(sent.pop())`) && (await strips(S)).n === 0;
    // what is said after the photo doesn't get there before it, and a photo that fails holds nothing up
    await t.js(`mode='wait';ups=[]`); await pick(S, 'first.png'); await type(S, 'Look at this'); await t.tap('.say .send'); await t.wait(100); await type(S, 'And make it blue'); await t.tap('.say .send'); await t.wait(200); const early = await t.js('sent.length'), both = await t.js(`document.querySelector('.say .th').innerText`);
    await t.js(`ups[0].ok()`); await t.wait(300); out['the next words wait for the photo before them'] = early === 3 && /And make it blue/.test(both) && /Sending/.test(both) && await t.js(`sent.slice(3).map(m=>m.text).join('|')==='Look at this|And make it blue'`) && (await strips(S)).words === ''; await t.js('sent.length=3');
    await t.js(`ups=[]`); await pick(S, 'fails.png'); await type(S, 'Not this'); await t.tap('.say .send'); await t.wait(100); await type(S, 'But this'); await t.tap('.say .send'); await t.wait(100); await t.js(`ups[0].no()`); await t.wait(400); out['one that fails doesn\'t hold them up'] = await t.js(`sent.slice(3).map(m=>m.text).join('|')==='But this'`) && (s => s.n === 1 && s.words.trim() === 'Not this')(await strips(S)); await t.js(`sent.length=3;document.querySelector('.say .strip button').click();document.querySelector('.say .ed').value='';0`); await t.wait(100);
    // the page is closed while it is on its way: the words are kept, and that the picture isn't is said
    await t.js(`mode='wait';ups=[]`); await pick(S, 'closed.png'); await type(S, 'Closed meanwhile'); await t.tap('.say .send'); await t.wait(1200); const was = await t.js(`JSON.stringify(sent)`); await t.go(url, 402, 874); await t.wait(400);
    out['closed while it was on its way: the words, and that the picture is gone'] = (s => s.n === 0 && s.words.trim() === 'Closed meanwhile')(await strips(S)) && await t.js(`/photo isn’t here any more/.test(document.querySelector('.say .lost_').textContent)`); await t.js(`window.sent=JSON.parse(${JSON.stringify(was)});document.querySelector('.say .ed').value='';0`); await t.wait(100);
    // uploaded, and the page is closed before Send: both are there again, with the words, and go to the session they lie with; sent once, they don't come back
    const again = async () => { await t.wait(1300); await t.go(url, 402, 874); await t.wait(500); }, lostIs = () => t.js(`(e=>!!e&&!e.hidden)(document.querySelector('.say .lost_'))`), here = () => t.js(`[...document.querySelectorAll('.say .strip span')].map(e=>(e.querySelector('img')||{}).alt||e.textContent.trim()).join()`);
    await t.js(`mode='ok'`); await pick(S, 'door.png', 'list.pdf'); await type(S, 'Both stay'); await again();
    out['closed after the upload: photo, file and words are there again'] = await here() === 'door.png,list.pdf' && (s => s.up === 0 && s.bad === 0 && s.send && s.words === 'Both stay')(await strips(S)) && !await lostIs() && await t.js(`(i=>i.complete&&i.naturalWidth>0)(document.querySelector('.say .strip img'))`);
    await t.js('ups=[]'); await t.tap('.say .send'); await t.wait(300); out['sent from there, without uploading again'] = await t.js(`ups.length===0&&sent.length===1&&sent[0].text==='Both stay'&&sent[0].to.ref==='s1@alpha'&&sent[0].files.map(f=>f.path+f.session).join()==='/tmp/door.pngs1@alpha,/tmp/list.pdfs1@alpha'`);
    await again(); out['sent, it does not come back'] = (s => s.n === 0 && s.words === '' && !s.send)(await strips(S)) && !await lostIs();
    await pick(S, 'one.png', 'two.png'); await t.js(`document.querySelector('.say .strip button').click()`); await again(); out['taken off, it stays off; and without words too'] = await here() === 'two.png' && (await strips(S)).send;
    await t.tap('.topics [data-id=b]'); await t.wait(500); out['it stays with the session it was added for'] = await t.js(`document.querySelector('.say .ed').to()==='s1@alpha'&&!!document.querySelector('.whose_')`); await t.tap('.topics [data-id=a]'); await t.wait(500);
    // the dashboard starts anew, or there is no connection, just as the page opens: that says nothing about the file
    for (const how of ['503', 'cut']) { down = how; await again(); await t.wait(500); out[how + ': they stay, and nothing is said'] = await here() === 'two.png' && !await lostIs(); down = ''; await t.js(`dispatchEvent(new Event('online'))`); await t.wait(400);
      out[how + ': shown once it answers again'] = await here() === 'two.png' && await t.js(`(i=>i.complete&&i.naturalWidth>0)(document.querySelector('.say .strip img'))`); }
    down = '503'; await again(); await type(S, 'Sent all the same'); await t.tap('.say .send'); await t.wait(400); out['sent while the file can\'t be asked for'] = await t.js(`sent.length===1&&sent[0].files[0].path==='/tmp/two.png'`); down = '';
    down = 'hangs'; await pick(S, 'three.png'); await type(S, 'On a line that hangs'); await again(); await t.tap('.say .send'); await t.wait(2500); const held = await t.js('sent.length'); await t.wait(2200); out['nobody answers at all: it goes out after four seconds'] = held === 0 && await t.js(`sent.length===1&&sent[0].files[0].path==='/tmp/three.png'`); down = '';
    // only a clear no takes one out, a photo or any other file
    for (const [name, says] of [['gone.png', 'The photo isn’t here any more, please add it again.'], ['gone.pdf', 'A file isn’t here any more, please add it again.']]) { await pick(S, name); await type(S, 'Without it'); await again();
      out[name + ': its session has it no longer: that is said, and the words stay'] = (s => s.n === 0 && s.words === 'Without it')(await strips(S)) && await lostIs() && await t.js(`document.querySelector('.say .lost_').textContent.trim()`) === says; await t.js(`document.querySelector('.say .ed').value='';0`); await t.wait(100); }
    // not known yet, and gone when they send: nothing goes out without it
    down = '503'; await pick(S, 'gone.png'); await type(S, 'With it'); await again(); down = ''; await t.tap('.say .send'); await t.wait(500); out['gone when they send: nothing goes out, the words are back, and it is said'] = await t.js('sent.length') === 0 && (s => s.n === 0 && s.words.trim() === 'With it')(await strips(S)) && await lostIs();
    await t.js(`window.sent=JSON.parse(${JSON.stringify(was)});document.querySelector('.say .ed').value='';0`); await t.wait(100);
    // on an opened card, as the answer
    await t.js(`mode='ok'`); await t.tap('.card h2'); await t.wait(800); await pick(F, 'answer.png'); await shot('card'); await type(F, 'Like this one'); await t.tap('.foot .send'); await t.wait(900);
    out['an answer carries it'] = await t.js(`(m=>m.ask==='qa'&&m.asked==='Question qa?'&&m.option==='own-words'&&m.text==='Like this one'&&m.files[0].session==='s1@alpha')(sent[3])`);
    out['the receipt shows it'] = await t.js(`document.querySelector('.card .own_ img').getAttribute('src')==='/api/session/s1%40alpha/output/.uploads/answer.png'`); await shot('receipt');
    // an answer that didn't arrive: words and photo are back; and it is given to the wording they saw, also when that changed on the way
    await t.tap('.topics [data-id=b]'); await t.wait(500); await t.js(`document.querySelector('.say .ed').value=''`); await t.tap('.card h2'); await t.wait(800); await pick(F, 'again.png'); await type(F, 'Not lost'); await t.js(`lost=1`); await t.tap('.foot .send'); await t.wait(1200);
    await t.tap('.card h2'); await t.wait(800); out['an answer that fails gives words and photo back'] = (s => s.n === 1 && s.words === 'Not lost' && s.send)(await strips(F)) && await t.js(`sent.length===4`);
    await t.js(`mode='wait';ups=[]`); await pick(F, 'late.png'); await t.tap('.foot .send'); await t.js(`SUMMARY_VIEW.state().orgs[0].topics[1].asks[0].ask='Reworded?';ups[0].ok()`); await t.wait(500);
    out['an answer names the wording they saw'] = await t.js(`sent.length===5&&sent[4].asked==='Question qb?'&&sent[4].files.length===2`); await t.js(`mode='ok'`);
    // a big screen; and the production seam
    await t.go(url, 1440, 900); await t.wait(300); out['on a desk as well'] = await t.js(`(p=>!!p&&!p.hidden&&p.getBoundingClientRect().width>=44)(document.querySelector('.big .low .pic'))`); await shot('desk');
    await t.send('Page.navigate', {url: url + 'seam'}); await t.wait(500); got.length = 0;
    await t.js(`SUMMARY_TRANSPORT.upload('s1@alpha',new File(['abc'],'a.png',{type:'image/png'})).then(f=>SUMMARY_TRANSPORT.message({to:{ref:'s1@alpha'},text:'Hi',files:[f]}))`); await t.wait(200);
    const calls = got.filter(g => g[0] === 'POST').map(g => g[1]);
    out['the seam uses the session viewer\'s routes'] = JSON.stringify(calls) === JSON.stringify(['/api/session/s1@alpha/upload', '/api/summary/message', '/api/session/s1@alpha/uploads']) && got.find(g => g[1].endsWith('/upload'))[2].includes('name="file"');
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page attachments (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
