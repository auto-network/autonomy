/* When the server doesn't answer, the page says so where they are, and no word is lost (the operator, 2026-12-23, during an outage). The
 * transport here answers only when the test says so; time runs twentyfold, so that 5 s are 250 ms. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const read = f => fs.readFileSync(path.resolve(__dirname, '../../page/' + f), 'utf8'), page = require('./served.cjs').page, seam = read('seam.js');
const at = '2026-12-22T22:00:00Z', ref = {kind: 'session', ref: 's@a', label: 'The lending desk'}, opt = (id, label) => ({id, label, then: {title: 'Turning the block on', steps: []}});
const ask = (id, more) => ({id, ask: 'Block ' + id + '?', why: 'w', default: 'y', detail: [], ref, asked_at: at, options: [opt('y', 'Yes'), opt('n', 'No')], ...more});
const state = {version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: at, messages: [], topics: [
  {id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref, asks: [ask('q1'), ask('q2')]}, {id: 'b', label: 'Yard', title: 'Yard', now: '', source: ref, asks: [ask('q3', {answer: {option: 'y', label: 'Yes', text: 'Yes', at, work: {state: 'working', title: 'Doing it', at, steps: []}}})]}]}]};
const fast = 'const T_=setTimeout;window.setTimeout=(f,ms,...a)=>T_(f,ms>=4000?ms/20:ms,...a);';
const wires = `window.open_=[];window.sent=[];window.bad=[];addEventListener('error',e=>bad.push(e.message));addEventListener('unhandledrejection',e=>bad.push('unhandled '+e.reason));
  const w=k=>m=>new Promise((ok,no)=>{sent.push([k,m.text||m.ask]);open_.push({ok,no})});window.SUMMARY_TRANSPORT={message:w('message'),answer:w('answer'),dismiss:w('dismiss'),seen:()=>Promise.resolve()};`;
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); const again = q.url === '/again';
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>' + fast + 'window.FIXTURE=' + JSON.stringify(state) + ';' + (again ? 'if(localStorage.got){const m=JSON.parse(localStorage.got);FIXTURE.orgs[0].messages=[m]}if(localStorage.done)FIXTURE.orgs[0].topics[0].asks[0].answer={option:"own-words",label:"Yes",text:"Yes",at:localStorage.done,work:{state:"queued",title:"Sent to the session",steps:[]}};' : '') + wires + '</script>' + page.replace("var drafts={}", "var drafts=window.DR=JSON.parse(localStorage.dr||'{}');setInterval(function(){localStorage.dr=JSON.stringify(drafts)},50)")); });
(async () => {
  assert.ok(page.includes('var drafts={}'), 'the drafts can be watched');
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-silent-' + process.pid);
  const go = async (p = '', w = 402) => { await t.go(url + p, w, 874); await t.wait(400); }, fresh = async (w) => { await go(); await t.js('Object.keys(DR).forEach(k=>delete DR[k]);localStorage.clear()'); await go('', w); };
  const type = (s, x) => t.js(`(()=>{const e=document.querySelector('${s} .tx');e.focus();const g=getSelection();g.selectAllChildren(e);g.collapseToEnd();document.execCommand('insertText',false,${JSON.stringify(x)})})()`), send = s => t.js(`document.querySelector('${s} .send').click()`);
  const box = s => t.js(`document.querySelector('${s} .tx').innerText.trim()`), line = () => t.js(`(document.querySelector('.say .st_ span')||{}).textContent`), reply = (how, x = '{ok:true,delivered:true}') => t.js(`open_.shift().${how}(${x})`), card = () => t.js(`[...document.querySelectorAll('.stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0].textContent`);
  try {
    // a message: free at once, honest while it waits, never sent twice
    await fresh(); await type('.say', 'When do we open?'); await send('.say'); await t.wait(120);
    out['the box is free at once'] = await box('.say') === '' && await line() === 'Sending'; await t.wait(400); out['it says what it waits for'] = await line() === 'Waiting for the server.';
    await type('.say', 'And on Sunday?'); await send('.say'); await t.wait(120); out['the next one goes too'] = await t.js('sent.length') === 2 && await box('.say') === '';
    await t.wait(3300); out['after a minute it claims nothing'] = await line() === 'No answer yet. It keeps trying.'; await reply('ok'); await reply('ok'); await t.wait(200); out['an answer that late still counts'] = /^Delivered to/.test(await line()) && await t.js('sent.length') === 2;
    // refused: back in the box, before what stands there by now
    await fresh(); await type('.say', 'First'); await send('.say'); await t.wait(80); await type('.say', 'Second'); await reply('no', 'new Error("HTTP 500")'); await t.wait(200); out['refused, both are there'] = /^First\s+Second$/.test(await box('.say'));
    // the page is loaded anew while it is on its way
    await fresh(); await type('.say', 'Do not lose me'); await send('.say'); await t.wait(200); await go('again'); out['loaded anew: the words are back'] = await box('.say') === 'Do not lose me';
    await fresh(); await type('.say', 'I did arrive'); await send('.say'); await t.wait(200); await t.js(`localStorage.got=JSON.stringify({id:'msg:1',place:{kind:'card',ref:'q1'},to:${JSON.stringify(ref)},text:'I did arrive',at:new Date().toISOString(),updated_at:new Date().toISOString(),state:'delivered'})`); await go('again');
    out['unless they had arrived'] = await box('.say') === '' && !await t.js(`Object.keys(DR).some(k=>k.startsWith('sent '))`);
    // the same short word elsewhere is not theirs: an older card was once answered 'Yes', in their own words here
    const own = async () => { await t.js(`document.querySelector('.stack .card[data-id=q1] h2').click()`); await t.wait(800); };
    await fresh(); await own(); await type('.foot', 'Yes'); await send('.foot'); await t.wait(200); await go('again'); await own(); out['the same word elsewhere takes nothing from them'] = await box('.foot') === 'Yes';
    await fresh(); await own(); await type('.foot', 'Yes'); await send('.foot'); await t.wait(200); await t.js(`localStorage.done=new Date().toISOString()`); await go('again'); out['but its own answer does'] = !await t.js(`Object.values(DR).some(x=>x.trim()==='Yes'&&true)`) || await t.js('JSON.stringify(DR)');
    await fresh(); await type('.say', 'Yes'); await send('.say'); await t.wait(200); await t.js(`localStorage.got=JSON.stringify({id:'msg:1',place:{kind:'section',ref:'b'},to:${JSON.stringify(ref)},text:'Yes',at:new Date().toISOString(),updated_at:new Date().toISOString(),state:'delivered'})`); await go('again'); out['nor in another section'] = await box('.say') === 'Yes';
    // an answer: not sent before the server has it
    await fresh(); await t.js(`[...document.querySelectorAll('.stack .card[data-id=q1] .opt')].find(b=>b.textContent==='Yes').click()`); await t.wait(210); out['an answer is sending'] = !/Turning the block on/.test(await card()) && /Sending|Block q1/.test(await card()); await t.wait(700); out['then waits'] = /Waiting for the server\./.test(await card());
    await reply('ok'); await t.wait(900); out['then is what it was'] = /Turning the block on/.test(await card()) && !/Waiting/.test(await card());
    await fresh(); await t.js(`[...document.querySelectorAll('.stack .card[data-id=q1] .opt')].find(b=>b.textContent==='Yes').click()`); await t.wait(600); await reply('no', 'new Error("HTTP 500")'); await t.wait(500); out['refused, the question is back'] = await t.js(`!!document.querySelector('.stack .card[data-id=q1] .opt')`);
    // their own words on an open card
    await fresh(); await t.js(`document.querySelector('.stack .card[data-id=q1] h2').click()`); await t.wait(800); await type('.foot', 'Ask Robin first'); await send('.foot'); await t.wait(200); await go('again'); await t.js(`document.querySelector('.stack .card[data-id=q1] h2').click()`); await t.wait(800); out['own words survive as well'] = await box('.foot') === 'Ask Robin first';
    // dismissed, and nobody answers
    await fresh(); await t.js(`document.querySelector('.topics [data-id=b]').click()`); await t.wait(500); await t.js(`(b=>b&&b.click())([...document.querySelectorAll('.stack .card[data-id=q3] button')].find(b=>b.textContent==='Good for now'))`); await t.wait(700);
    if ((await t.js('sent')).some(x => x[0] === 'dismiss')) { out['dismissed, it goes'] = !await t.js(`document.querySelector('.stack .card[data-id=q3]')`); await t.wait(3400); out['without an answer it is back'] = await t.js(`!!document.querySelector('.topics [data-id=b] .pips i')`); }
    out['no errors'] = (await t.js('bad')).join() || true;
    // the header's word: after 5 s, at least 2 s, and not for time spent in the background
    const S = await t.js(`(()=>{let now=1e6;const D=Date.now;Date.now=()=>now;const r=[],doc=document;try{const src=${JSON.stringify(seam.slice(seam.indexOf('  var WAIT_MS'), seam.indexOf('  function post(')))};const f=new Function(src+';return {answered,w:window.SUMMARY_WAITING}')();let end;f.answered(new Promise(ok=>{end=ok}));f.answered(new Promise(()=>{}),20000);r.push(f.w());now+=4900;r.push(f.w());now+=200;r.push(f.w());doc.dispatchEvent(new Event('visibilitychange'));now+=100;r.push(f.w());now+=2100;r.push(f.w());now+=3000;r.push(f.w());return r}finally{Date.now=D}})()`);
    out['the header'] = JSON.stringify(S) === '[false,false,true,true,false,true]' || JSON.stringify(S);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(out)); console.log('PASS a silent server (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
