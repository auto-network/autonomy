/* "New" lasts until somebody is there: what changes by itself in a page nobody touches is not seen, on the phone, on a desk, for a card, an
 * overview's sentence and a reply. The page's clock jumps instead of a minute's wait. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, T = h => `2026-12-22T${h}:00:00Z`;
const card = id => ({id, ask: 'Should lamp ' + id + ' go?', why: 'w', default: 'y', detail: [], ref: src, asked_at: T(12), seen_at: T(13), updated_at: T(13), state: 'working', options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}],
  answer: {option: 'y', label: 'Yes', text: 'Yes', at: T(12), work: {state: 'working', title: 'Moving lamp ' + id, steps: [], at: T(13)}}});
const state = over => ({version: 'x', generated_at: T(22), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: T(13), messages: [],
  ...(over ? {overview: {where: 'The library opens on Saturday.', at: T(12), seen_at: T(23), aim: '', now: [], done: [], next: [], run: {state: 'idle', why: ''}}, talk: {to: {ref: 's9@SJC', label: 'Desk'}, state: 'idle', seen_key: 'say:o', seen_at: T(13), lines: [{id: 'say:1', who: 'them', text: 'Nine are out.', at: T(13), n: 1}]}} : {}),
  topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [card('a1'), card('a2')]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url === '/over')) + `;window.sent=[];window.bad=[];if(location.pathname==='/quick'){const o=setTimeout,i=setInterval;window.really=ms=>new Promise(r=>o(r,ms));window.setTimeout=(f,ms,...a)=>o(f,(ms||0)/20,...a);window.setInterval=(f,ms,...a)=>i(f,ms/20,...a)}addEventListener('error',e=>bad.push(e.message));{const now=Date.now.bind(Date);let ahead=0;Date.now=()=>now()+ahead;window.later=s=>{ahead+=s*1000}}
    window.SUMMARY_TRANSPORT={seen:m=>{sent.push(m.ask+' '+m.at.slice(11,13));return Promise.resolve({})}}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-seen-' + process.pid);
  const sent = async () => { const l = await t.js('sent.splice(0).join()'); return l; }, away = () => t.js('later(90)');
  const change = js => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state())),o=s.orgs[0],a=o.topics[0].asks;${js};s.version='v'+Math.random();o.updated_at=new Date().toISOString();SUMMARY_VIEW.replace(s)})()`);
  const work = (i, h) => change(`a[${i}].updated_at=a[${i}].answer.work.at='${T(h)}'`), isNew = id => t.js(`!!document.querySelector('.pips i.new[data-id=${id}]')`);
  const go = async (to, w, h) => { await t.go(url + to, w, h); await t.wait(700); }, mouse = (x, y) => t.send('Input.dispatchMouseEvent', {type: 'mouseMoved', x, y});
  try {
    await go('', 402, 874); await work(0, 14); await t.wait(2200); out['just opened: the top card is seen without a touch'] = await sent() === 'a1 14';
    await away(); await work(0, 15); await t.wait(2600); out['an untouched page: it stays new'] = await sent() === '' && await isNew('a1');
    await t.drag([200, 300], [0, -20], 60); await t.wait(2000); out['touched again: seen, once'] = await sent() === 'a1 15' && !await isNew('a1');
    await work(1, 15); await t.wait(600); await t.drag([260, 300], [-170, 0], 160); await t.wait(3200); out['flipping works as before'] = await sent() === 'a2 15';
    await away(); await work(1, 16); await t.wait(2600); const quiet = await sent(); await t.js(`Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'))`); await t.wait(700);
    await t.js(`delete document.hidden;document.dispatchEvent(new Event('visibilitychange'))`); await t.wait(1900); out['coming to the front counts, without a touch'] = quiet === '' && await sent() === 'a2 16';

    await go('', 1440, 900); await t.js(`document.querySelector('.topics button[data-id=a]').click()`); await mouse(700, 400); await mouse(705, 402); await t.wait(1800); await sent();
    const top = await t.js(`document.querySelector('.wall .at').dataset.id`), i = top === 'a1' ? 0 : 1; await work(i, 14); await t.wait(2200); out['on a desk, with somebody there'] = await sent() === top + ' 14';
    await away(); await work(i, 15); await t.wait(2600); await mouse(705, 402); await t.wait(1800); out['on a desk nobody sits at, also with the mouse at rest'] = await sent() === '' && await isNew(top);
    await mouse(720, 410); await t.wait(1900); out['the mouse moves: seen'] = await sent() === top + ' 15';

    const says = h => change(`o.talk.lines.push({id:'say:${h}',who:'them',text:'Now it is ${h}.',at:'${T(h)}',n:1})`);
    for (const [w, h] of [[402, 874], [1440, 900]]) { await go('over', w, h); await sent(); await away(); await says(14); await t.wait(3700); const none = await sent(); await t.js(`dispatchEvent(new KeyboardEvent('keydown',{key:'Shift'}))`); await t.wait(3200);
      out[w + ': a sentence on the overview'] = none === '' && await sent() === 'say:o 14'; }

    await go('', 402, 874); await sent(); await away(); await change(`o.messages=[{id:'msg:1',place:{kind:'section',ref:'a',about:''},to:{ref:'s1@SJC',label:'Desk'},text:'Is the lamp heavy?',at:'${T(13)}',state:'replied',updated_at:'${T(14)}',seen_at:null,reply:{text:'Two people can carry it.',at:'${T(14)}'}}]`);
    await t.wait(2900); const none = await sent(); await t.js(`dispatchEvent(new KeyboardEvent('keydown',{key:'Shift'}))`); await t.wait(2200); out['a reply'] = none === '' && await sent() === 'msg:1 14';
    // a night in a tab nobody touches: what waits to be seen doesn't pile up (the page's timers run twenty times as fast here)
    for (const [w, h] of [[402, 874], [1440, 900]]) { await go('quick', w, h); await t.js(`later(90)`);
      let n = 0, most = 0;
      for (let k = 0; k < 50; k += 10) { const got = await t.js(`(async()=>{let n=0,most=0;for(let i=${k};i<${k}+10;i++){const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state())),o=s.orgs[0],at='2026-12-22T15:'+String(i).padStart(2,'0')+':00Z';o.topics[0].asks[0].updated_at=o.topics[0].asks[0].answer.work.at=at;
          o.messages=[{id:'msg:1',place:{kind:'section',ref:'a',about:''},to:{ref:'s1@SJC',label:'Desk'},text:'Heavy?',at:'2026-12-22T13:00:00Z',state:'replied',updated_at:at,seen_at:null,reply:{text:'Two can carry it.',at}}];
          s.version='q'+i;o.updated_at=at;SUMMARY_VIEW.replace(s);await really(190);most=Math.max(most,SUMMARY_SEEN.waiting());n+=SUMMARY_VIEW.state().version==='q'+i?1:0}return [n,most].join()})()`); n += +got.split(',')[0]; most = Math.max(most, +got.split(',')[1]); }
      out[w + ': nothing piles up in fifty refreshes (' + n + ' drawn, at most ' + most + ' waiting)'] = n >= 45 && most >= 1 && most <= 3 && await sent() === ''; }
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page seen (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
