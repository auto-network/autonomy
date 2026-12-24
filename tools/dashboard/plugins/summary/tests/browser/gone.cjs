/* "Good for now" on an open question: a link under its answers, never a slip away from one; with an Undo, and undone it is back where it was, whatever
 * state has arrived meanwhile. It comes back by itself when the server says so. "I don't need this" stands only where the question is open in full. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page;
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, ask = (id, n = 2) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: src, options: ['Yes', 'No', 'Later'].slice(0, n).map((label, i) => ({id: 'y' + i, label, then: {title: 'x', steps: []}}))});
const state = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [], topics: [
  {id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [ask('a1'), ask('a2', 3), ask('a3')]}, {id: 'b', label: 'Yard', title: 'Yard', now: '', source: src, asks: [ask('b1', 0)]}]}]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + `;window.sent=[];window.secs=6;window.bad=[];addEventListener('error',e=>bad.push(e.message));
    window.SUMMARY_TRANSPORT={good:m=>{sent.push([m.on?'good':'show',m]);return (m.on?window.fail:window.fail2)?Promise.reject(new Error('HTTP 500')):Promise.resolve(window.says||{status:m.on?'good':'open'})},dismiss:m=>{sent.push(['dismiss',m]);return window.fail?Promise.reject(new Error('HTTP 500')):Promise.resolve({status:'dismissed',...(secs?{undo_s:secs}:{})})},revert:m=>{sent.push(['revert',m]);return window.fail2?Promise.reject(new Error('HTTP 500')):Promise.resolve({ok:true})},answer:m=>{sent.push(['answer',m]);return Promise.resolve()}}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-gone-' + process.pid);
  const ids = () => t.js(`[...document.querySelectorAll('.card[data-id]')].sort((a,b)=>b.style.zIndex-a.style.zIndex).filter(c=>c.style.opacity!=='0').map(c=>c.dataset.id).join()`), sent = () => t.js(`sent.map(x=>x[0]+':'+x[1].ask).join()`);
  const toast = () => t.js(`(e=>e.classList.contains('on')?e.innerText.replace(/\\s+/g,' ').trim():'')(document.querySelector('.toast'))`), undo = () => t.js(`document.querySelector('.toast button').click()`);
  const without = id => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.version='y'+Math.random();s.orgs[0].topics.forEach(t=>{t.asks.forEach(a=>{if(a.id==='${id}')a.good='2026-12-22T22:00:00Z'})});s.orgs[0].updated_at=new Date().toISOString();SUMMARY_VIEW.replace(s)})()`);
  const go = async (w = 402, h = 874) => { await t.go(url, w, h); await t.wait(900); };
  try {
    for (const [w, h] of [[402, 874], [375, 667]]) { await go(w, h);
      const m = await t.js(`(c=>{const o=[...c.querySelectorAll('.acts .opt')].map(e=>e.getBoundingClientRect()),d=c.querySelector('.never_').getBoundingClientRect(),k=c.getBoundingClientRect();return {gap:d.top-Math.max(...o.map(r=>r.bottom)),h:d.height,side:d.left-k.left,in:k.bottom-d.bottom,left:d.right<k.left+k.width/2}})(document.querySelector('.card[data-id=a1]'))`);
      out[w + ': under the answers, left, big enough, apart'] = m.gap >= 12 && m.h >= 44 && m.side >= 16 && m.side <= 26 && m.left && m.in >= 0; }
    await go(); await t.drag([260, 300], [-170, 0], 160); await t.wait(330); const quick = await t.js(`(()=>{const c=[...document.querySelectorAll('.card')].find(c=>!c.inert);c.querySelector('.never_').click();return c.dataset.id})()`); await t.wait(500);
    out['a tap meant for the card before does nothing'] = quick === 'a2' && await sent() === '' && await ids() === 'a2,a3,a1';
    await t.wait(400); await t.tap('.card[data-id=a2] .never_'); await t.wait(700);
    out['it leaves, and the question is named as shown'] = await ids() === 'a3,a1' && JSON.stringify(await t.js('sent[0]')) === JSON.stringify(['good', {ask: 'a2', on: true, asked: 'Question a2?', said: ''}]); out['the notice'] = await toast() === 'Good for now. Undo';
    out['no answer of the next card is under it'] = await t.js(`(r=>[...document.querySelectorAll('.card[data-id=a3] .acts .opt')].every(o=>{const k=o.getBoundingClientRect();return k.bottom<=r.top||k.top>=r.bottom}))(document.querySelector('.toast').getBoundingClientRect())`);
    await undo(); await t.wait(700); out['undone, it is back on top'] = await ids() === 'a2,a3,a1' && await sent() === 'good:a2,show:a2' && await toast() === '';
    // a state without it has come meanwhile, and another late one after the undo
    await t.wait(400); await t.tap('.card[data-id=a2] .never_'); await t.wait(500); await without('a2'); await t.wait(1400); const gone = await ids(); await undo(); await t.wait(700); const back = await ids(); await without('a2'); await t.wait(1500);
    out['also when the page had let it go'] = gone === 'a3,a1' && back === 'a2,a3,a1' && await ids() === 'a2,a3,a1';
    // one after the other: the undo of the first doesn't lie on the link of the next, also when that is the last card
    await t.wait(300); for (const id of ['a2', 'a3', 'a1']) { await t.tap(`.card[data-id=${id}] .never_`); await t.wait(1200); } out['three in a row'] = (await sent()).endsWith('good:a2,good:a3,good:a1'); await go();
    // not needed any more: only in the full view, in plain words, and its session hears it when the server's seconds are over
    const needless = async id => { await t.tap(`.card[data-id=${id}] h2`); await t.wait(800); await t.js(`[...document.querySelectorAll('.sheet .link_')].find(b=>b.textContent==='I don\u2019t need this').scrollIntoView({block:'nearest'})`); await t.js(`[...document.querySelectorAll('.sheet .link_')].find(b=>b.textContent==='I don\u2019t need this').click()`); await t.wait(1000); };
    out['not on the card itself'] = !await t.js(`/need this/.test(document.querySelector('.stack').innerText)`);
    await needless('a1'); out['not needed: it leaves, as dismissed'] = await sent() === 'dismiss:a1' && await ids() === 'a2,a3' && await toast() === 'Dismissed. Undo'; await undo(); await t.wait(700); out['and that can be undone'] = await sent() === 'dismiss:a1,revert:a1' && (await ids()).startsWith('a1');
    await t.js('secs=0'); await t.wait(300); await needless('a1'); out['no undo where the server gives none'] = await ids() === 'a2,a3' && await toast() === '';
    // work waits for it: the notice says so; answered elsewhere or changed meanwhile: it stands there again
    await go(); await t.js(`SUMMARY_VIEW.find('a1').a.holds_up='The van'`); await t.tap('.card[data-id=a1] .never_'); await t.wait(700); out['work waits for it'] = await toast() === 'Good for now. Work waits for this one. Undo';
    await go(); await t.js(`window.says={status:'open',changed:true}`); await t.tap('.card[data-id=a1] .never_'); await t.wait(1400); out['it had just changed: back, and it says so'] = (await ids()).split(',').includes('a1') && /just changed/.test(await toast());
    // it comes back by itself: right behind the card being read
    await go(); await t.tap('.card[data-id=a2] .never_').catch(() => {}); await t.js(`SUMMARY_VIEW.find('a3').a.good||[...document.querySelectorAll('.card[data-id=a1] .never_')][0].click()`); await t.wait(900); const hid = await ids();
    await t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.version='q'+Math.random();s.orgs[0].updated_at=new Date().toISOString();s.orgs[0].topics[0].asks.forEach(a=>{if(a.id==='a1'){delete a.good;a.back='asks'}});SUMMARY_VIEW.replace(s)})()`); await t.wait(1500);
    out['back by itself, right behind the one being read'] = hid === 'a2,a3' && await ids() === 'a2,a1,a3';
    await go(); for (const id of ['a1', 'a2']) { await t.tap(`.card[data-id=${id}] .never_`); await t.wait(1200); } await t.wait(5500);
    // the last of a section: they go on, and undo brings them back to it
    await t.tap('.card[data-id=a3] .never_'); await t.wait(1200); const on = await ids(); await undo(); await t.wait(1200); out['the last one: on to the next section, and back'] = on === 'b1' && await ids() === 'a3' && await t.js(`document.querySelector('.topics [aria-selected=true]').dataset.id`) === 'a';
    // it didn't work
    await t.js('fail=1'); await t.wait(500); await t.tap('.card[data-id=a3] .never_'); await t.wait(1500); out['it failed: the card is back'] = await ids() === 'a3' && /card is back/.test(await toast()); await t.js('fail=0');
    await t.js('fail2=1'); await t.wait(2200); await t.tap('.card[data-id=a3] .never_'); await t.wait(1200); await undo(); await t.wait(900); out['the undo failed: it says so, and the card is gone'] = /question is hidden/.test(await toast()) && !(await ids()).includes('a3'); await t.js('fail2=0');
    // without buttons, opened, and on a desk
    await go(); await t.js(`document.querySelector('.topics button[data-id=b]').click()`); await t.wait(1000); await t.tap('.card[data-id=b1] .never_'); await t.wait(900); out['a question without answers of its own'] = await sent() === 'good:b1';
    await go(); await t.tap('.card[data-id=a1] h2'); await t.wait(800); await t.tap('.sheet .never_'); await t.wait(1200); out['from the opened card'] = await sent() === 'good:a1' && await ids() === 'a2,a3' && !await t.js(`document.querySelector('.sheet').classList.contains('show')`) && await toast() === 'Good for now. Undo';
    await go(1440, 900); const big = `document.querySelector('.big[data-id=a1]')`; await t.js(`${big}.scrollIntoView()`); await t.wait(700); await t.js(`${big}.querySelector('.never_').click()`); await t.wait(900); const left = await t.js(`!${big}`); await undo(); await t.wait(900);
    out['on a desk'] = left && await t.js(`!!${big}`) && await sent() === 'good:a1,show:a1';
    // an answered card, dismissed: a late state doesn't bring it back; the server's return does, on top, and put away again it stays away until the next one
    await go(); const put = (at, back) => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state())),l=s.orgs[0].topics[0].asks.filter(a=>a.id!=='a3');s.version='z'+Math.random();s.orgs[0].updated_at=new Date().toISOString();
      l.push({...${JSON.stringify(ask('a3'))},asked_at:'2026-12-22T20:00:00Z',seen_at:'2026-12-22T21:30:00Z',state:'working',updated_at:'${at}',answer:{option:'y0',label:'Yes',text:'Yes',at:'2026-12-22T21:00:00Z',${back ? `back:'${back}',` : ''}work:{state:'working',title:'Doing it',steps:[],at:'${at}'}}});s.orgs[0].topics[0].asks=l;SUMMARY_VIEW.replace(s)})()`);
    const bye = async () => { await t.js(`[...document.querySelectorAll('.card[data-id=a3] button')].find(b=>b.textContent==='Good for now').click()`); await t.wait(1300); };
    await put('2026-12-22T21:10:00Z'); await t.wait(1500); const had = await ids(); await bye(); const off = await ids(); await put('2026-12-22T21:10:00Z'); await t.wait(1500); out['answered and dismissed: a late state does not bring it back'] = had === 'a1,a2,a3' && off === 'a1,a2' && await ids() === 'a1,a2';
    await put('2026-12-22T22:10:00Z', '2026-12-22T22:10:00Z'); await t.wait(1500); out['back once: right behind the one being read'] = await ids() === 'a1,a3,a2';
    await bye(); await put('2026-12-22T22:20:00Z', '2026-12-22T22:10:00Z'); await t.wait(1500); out['dismissed again it stays away'] = await ids() === 'a1,a2';
    // it comes back behind a question that holds something up; and a full section doesn't clear it away before it was seen
    const many = (n, held, back, seen) => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state())),k=s.orgs[0].topics[0],q=${JSON.stringify(ask('q'))},d='2026-12-22T21:00:00Z',l=[];for(let i=0;i<${n};i++)l.push({...q,id:'n'+i,ask:'Question n'+i+'?',${held ? "...(i===1?{holds_up:'The van'}:{})" : ''}});
      l.push({...q,id:'r',seen_at:${seen ? "'2026-12-22T22:00:00Z'" : "'2026-12-22T21:30:00Z'"},updated_at:'2026-12-22T22:00:00Z',state:'done',answer:{option:'y0',label:'Yes',text:'Yes',at:d,${back ? "back:'2026-12-22T22:00:00Z'," : ''}work:{state:'done',title:'Done',done_title:'Done',steps:[],at:'2026-12-22T22:00:00Z'}}});if(${back}===0)l.pop();k.asks=l;s.version='m'+Math.random();s.orgs[0].updated_at=new Date().toISOString();SUMMARY_VIEW.replace(s)})()`);
    await go(); await many(3, true, 0); await t.wait(1400); await many(3, true, 1); await t.wait(1500); out['behind the one being read and the pressing one'] = await ids() === 'n0,n1,r';         // the three that can be seen of four
    for (const [seen, left] of [[false, true], [true, false]]) { await go(); await many(6, false, 1, seen); await t.wait(1500); await t.js(`SUMMARY_VIEW.work('n0',{})`).catch(() => {}); await t.js(`SUMMARY_VIEW.work('r',{state:'done'})`); await t.wait(900); out['a full section, and it is ' + (seen ? 'seen: it makes room' : 'unread: it stays')] = await t.js(`!SUMMARY_VIEW.find('r').a.dismissed`) === left && (await sent()).includes('dismiss:r') === !left; }
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page gone (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
