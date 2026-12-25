/* A screenshot of the last ten minutes is offered in a small menu at the photo icon (auto-3k832), with real touches on a phone. The phone's own picker is not opened here:
 * what counts is that the tap reaches the page's file input at once, since a phone opens it only straight from a tap. */
'use strict';
const http = require('http'), fs = require('fs'), assert = require('assert/strict'), page = require('./served.cjs').page;
const D = '2026-12-22T22:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Desk'};
const topic = (id, s) => ({id, label: id, title: id, now: '', source: {...src, ref: s}, asks: [{id: 'q' + id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: {...src, ref: s}, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}]}]});
const state = {version: 'x', generated_at: new Date().toISOString(), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: D, messages: [], topics: [topic('a', 's1@alpha'), topic('b', 's2@beta')]}]};
let shots = [], down = false, asked = 0; const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg==', 'base64');
const server = http.createServer((q, r) => {
  if (q.url === '/shots') { asked++; r.setHeader('Content-Type', 'application/json'); return r.end(JSON.stringify({shots})); }
  if (/^\/shot\//.test(q.url)) { r.writeHead(down ? 503 : 200, {'Content-Type': 'image/png'}); return r.end(down ? '' : PNG); }
  r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + `;window.bad=[];addEventListener('error',e=>bad.push(e.message));window.sent=[];window.ups=[];window.picked=0;document.addEventListener('click',e=>{if(e.target.type==='file'){picked++;e.preventDefault()}},true);
    window.SUMMARY_TRANSPORT={message:m=>{sent.push(m);return Promise.resolve({ok:true,delivered:true})},upload:(ref,f)=>{ups.push([ref,f.name,f.type,f.size]);return Promise.resolve({name:f.name,path:'/tmp/'+f.name,rel_path:'.uploads/'+f.name,mime:f.type,size:f.size,session:ref})},shots:()=>fetch('/shots').then(r=>r.json()),shot:id=>'/shot/'+id}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-offered-' + process.pid), S = '.say .ed';
  const ago = m => new Date(Date.now() - m * 6e4).toISOString(), go = async (w = 390, h = 844) => { await t.go(url, w, h); await t.js(`localStorage.removeItem('sv.shots');history.replaceState(null,'')`); await t.go(url, w, h); await t.wait(1900); }, n = () => t.js('picked'), pic = async (S_ = S) => { await t.tap(S_ + ' .pic'); await t.wait(350); };
  const menu = () => t.js(`(m=>m.classList.contains('on')?[...m.querySelectorAll('.pml_')].map(e=>e.innerText.replace(/\\s+/g,' ').trim()).join('|'):'')(document.querySelector('.pm_'))`), strip = () => t.js(`[...document.querySelectorAll('${S} .strip>span')].map(e=>e.querySelector('img').alt).join()`), both = when => 'From your iPhone ' + when + '|Photos, camera or files';
  const beside = () => t.js(`(()=>{const r=document.querySelector('.stack .card .talk-in').getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})()`), touch = async (x, y) => { await t.touch('touchStart', x, y); await t.wait(40); await t.touch('touchEnd'); await t.wait(350); }, step = () => t.js('!!(history.state||{}).menu_');
  try {
    await go(); await pic(); out['no screenshot: the phone\'s choice opens straight away'] = await n() === 1 && await menu() === '';
    shots = [{id: 'old', at: ago(11), mime: 'image/png'}]; await go(); await pic(); out['one of eleven minutes ago is not offered'] = await n() === 1 && await menu() === '';
    shots = [{id: 'new', at: ago(3), mime: 'image/png'}, {id: 'second', at: ago(5), mime: 'image/png'}];
    for (const [w, h] of [[390, 844], [375, 667]]) { await go(w, h); const was = await t.js(`document.querySelector('${S}').getBoundingClientRect().top`); await pic();
      out[w + ': the newest, and the phone\'s choice'] = await n() === 0 && await menu() === both('3 minutes ago');
      out[w + ': at the icon, whole, each line a finger high, the second one is the file input; the box stays as it was'] = await t.js(`(()=>{const m=document.querySelector('.pm_').getBoundingClientRect(),p=document.querySelector('${S} .pic').getBoundingClientRect(),i=document.querySelector('.pm_ img'),r=[...document.querySelectorAll('.pm_ .pml_')].map(e=>e.getBoundingClientRect()),l=r[1],e=document.elementFromPoint(l.left+l.width/2,l.top+l.height/2);return i.naturalWidth>0&&r.every(x=>x.height>=44)&&m.left>=0&&m.right<=innerWidth&&m.top>=0&&m.bottom<=p.top&&p.top-m.bottom<30&&e.type==='file'&&e.getAttribute('aria-label')==='Photos, camera or files'})()`) && Math.abs(await t.js(`document.querySelector('${S}').getBoundingClientRect().top`) - was) < 1; }
    if (process.env.SHOT) { await go(); await pic(); await t.shot(process.env.SHOT); }
    // a tap beside it closes it and does nothing else, also right on an answer
    await go(); await pic(); await touch(...await beside()); await t.wait(500); out['a tap beside it, on a link of the card: it closes, and nothing opens'] = await menu() === '' && await n() === 0 && await strip() === '' && !await t.js(`!!document.querySelector('.ct')||document.querySelector('.sheet').classList.contains('open')`) && !await step();
    await pic(); await t.js(`history.back()`); await t.wait(300); out['the way back closes it, and stays on the page'] = await menu() === '' && await t.js(`!!document.querySelector('.stack .card')`) && !await step();
    await pic(); await t.js(`document.querySelector('.pm_ .pml_').focus();document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowDown',bubbles:true}))`); const second = await t.js(`document.activeElement.type`); await t.js(`window.esc=0;addEventListener('keydown',()=>esc++);document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))`); await t.wait(200);
    out['by the keyboard: arrows, and Escape is its own'] = second === 'file' && await menu() === '' && await t.js(`esc===0&&document.activeElement.className==='pic'`);
    // the second line
    await pic(); await t.js(`(()=>{const l=document.querySelectorAll('.pm_ .pml_')[1].getBoundingClientRect();window.at=[l.left+l.width/2,l.top+l.height/2]})()`); await touch(...await t.js('at')); out['the second line opens the phone\'s choice from the very tap, and the menu goes'] = await n() === 1 && await menu() === '';
    await t.js(`(()=>{const d=new DataTransfer(),i=document.querySelector('.pm_ input');d.items.add(new File(['x'],'cat.png',{type:'image/png'}));i.files=d.files;i.dispatchEvent(new Event('change',{bubbles:true}))})()`); await t.wait(400); out['what is chosen there lies in the box it was opened from'] = await strip() === 'cat.png' && !await step(); await t.js(`document.querySelector('${S} .strip button').click()`); await t.wait(200);
    // the first
    await go(); await pic(); const drawn = q => t.js(`(i=>!!i&&i.complete&&i.naturalWidth>0)(document.querySelector('${q}'))`); await t.wait(200); out['its picture is seen in the menu'] = await drawn('.pm_ img'); await t.tap('.pm_ button'); await t.wait(400); out['and in the box, once it is chosen'] = await drawn(S + ' .strip img'); out['a tap adds it, and it goes to the session of the box'] = await strip() === 'screenshot.png' && await menu() === '' && await n() === 0 && JSON.stringify(await t.js('ups')) === JSON.stringify([['s1@alpha', 'screenshot.png', 'image/png', PNG.length]]);
    await t.wait(3100); await pic(); await t.wait(400); if (await menu() === '') await pic(); out['the one before it is offered next'] = await menu() === both('5 minutes ago'); await touch(200, 60);
    await t.tap(S + ' .send'); await t.wait(300); out['sent'] = await t.js(`sent.length===1&&sent[0].files[0].path==='/tmp/screenshot.png'`);
    shots = shots.slice(0, 1); await t.go(url, 390, 844); await t.wait(1900); await pic(); out['added once: not offered again, the page opened anew either'] = await menu() === '' && await n() === 1; shots = [{id: 'new', at: ago(3), mime: 'image/png'}];
    // other boxes: the open card, and its conversation
    await go(); await t.tap('.card:not([inert]) h2'); await t.wait(900); await pic('.foot .ed'); out['in an open card'] = await menu() === both('3 minutes ago'); await touch(200, 60);
    await go(); await t.js(`CardTalk.open('qa')`); await t.wait(700); await pic('.ct .ed'); out['in a card\'s conversation'] = await menu() === both('3 minutes ago'); await t.js(`document.activeElement.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))`); await t.wait(400); out['Escape closes the menu, not the conversation'] = await menu() === '' && await t.js(`!!document.querySelector('.ct .ed')`);
    down = true; await go(); await pic(); out['it can\'t be fetched: the phone\'s choice, with no tap more'] = await menu() === '' && await n() === 1; down = false;
    // taken while the page was away: known as soon as they are back
    shots = []; await go(); shots = [{id: 'fresh', at: ago(0), mime: 'image/png'}]; await t.wait(3100); await t.js(`dispatchEvent(new Event('focus'))`); await t.wait(400); await pic(); out['taken meanwhile: offered when they come back'] = await menu() === both('just now'); await touch(200, 60);
    const before = asked; await t.wait(2500); out['it doesn\'t ask all the time'] = asked - before <= 1; out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page offered (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
