/* The pile under a real finger (OD-152): left goes on, right goes back to the card before. The card that comes in follows the finger from the
 * first pixel, can be let go halfway either way, and a flick counts by its speed. At the first card a pull to the right gives way and springs
 * back; in the first section the overview lies before it. A drag up or down still scrolls the card. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, ask = (id, why) => ({id, ask: 'Question ' + id + '?', why: why || 'w', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}]});
const long = 'The volunteers can carry both tables, but the van has room for one only, and the lamp has to go as well. '.repeat(12);
const state = over => ({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [],
  ...(over ? {overview: {where: 'The library opens on Saturday.', at: '2026-12-22T21:00:00Z', aim: '', now: [], done: [], next: [], run: {state: 'idle', why: ''}}} : {}), topics: [
  {id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [ask('a1'), ask('a2', long), ask('a3'), ask('a4')]}, {id: 'b', label: 'Yard', title: 'Yard', now: '', source: src, asks: [ask('b1'), ask('b2')]}, {id: 'c', label: 'Shed', title: 'Shed', now: '', source: src, asks: [ask('c1')]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url === '/over')) + `;window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-flip-' + process.pid), P = [200, 300];
  const look = () => t.js(`(()=>{const c=[...document.querySelectorAll('.card[data-id]')].sort((a,b)=>b.style.zIndex-a.style.zIndex),x=e=>e?new DOMMatrix(getComputedStyle(e).transform).e:null,p=[...document.querySelectorAll('.topics [aria-selected=true] .pips i')];
    return {ids:c.map(e=>e.dataset.id).join(),top:c[0].dataset.id,x:x(c[0]),under:x(c[1]),n:document.querySelectorAll('.card').length,on:document.querySelector('.topics [aria-selected=true]').textContent.trim(),at:p.findIndex(e=>e.classList.contains('at')),open:document.querySelector('.sheet').classList.contains('open'),inert:c.map(e=>+e.inert).join('')}})()`);
  const flip = async (dx, ms = 160) => { await t.drag(P, [dx, 0], ms); await t.wait(1300); return look(); }, tab = async id => { await t.js(`document.querySelector('.topics button[data-id=${id}]').click()`); await t.wait(500); };
  try {
    await t.go(url, 402, 874); let a = await look(), v; out['starts at the first'] = a.ids === 'a1,a2,a3,a4' && a.at === 0;
    v = await flip(-170); out['left goes on'] = v.ids === 'a2,a3,a4,a1' && v.x === 0 && v.at === 1; v = await flip(-170); out['and on'] = v.top === 'a3' && v.at === 2;
    v = await flip(170); out['right goes back'] = v.ids === 'a2,a3,a4,a1' && v.x === 0 && v.at === 1 && v.inert === '0111'; v = await flip(170); out['to the first'] = v.ids === 'a1,a2,a3,a4' && v.at === 0;
    // the first card gives way and springs back
    await t.drag(P, [160, 0], 200, {hold: true, still: true}); v = await look(); out['at the first it gives way'] = v.top === 'a1' && v.x > 15 && v.x < 50; await t.touch('touchEnd'); await t.wait(900); v = await look(); out['and springs back'] = v.ids === 'a1,a2,a3,a4' && v.x === 0;
    v = await flip(120, 50); out['a flick there too'] = v.ids === 'a1,a2,a3,a4' && v.x === 0;
    for (let i = 0; i < 4; i++) v = await flip(-170); out['past the last, left comes to the first'] = v.ids === 'a1,a2,a3,a4';
    // under the finger: from the first pixel, both ways, let go halfway
    await flip(-170); await t.touch('touchStart', ...P); const xs = []; for (const d of [8, 12, 20, 60, 120, 200]) { await t.touch('touchMove', P[0] + d, P[1]); await t.wait(50); v = await look(); xs.push([d, v.top, v.x, v.under]); }
    const w = 402 * .94; out['the card before follows the finger from the first pixel'] = xs.slice(1).every(([d, top, x, under]) => top === 'a1' && Math.abs(x - (d - 8 - w)) < 1.5 && under === 0); out['and the present one stays'] = xs.every(q => q[1] !== 'a1' || q[3] === 0);
    await t.touch('touchMove', P[0] - 40, P[1]); await t.wait(60); v = await look(); out['turned round, the present one goes with it'] = v.top === 'a2' && Math.abs(v.x + 48) < 2 && v.ids === 'a2,a3,a4,a1';
    await t.touch('touchMove', P[0] + 60, P[1]); await t.wait(60); v = await look(); out['and round again'] = v.top === 'a1' && Math.abs(v.x - (52 - w)) < 2; for (let i = 0; i < 8; i++) { await t.touch('touchMove', P[0] + 60, P[1]); await t.wait(16); } await t.touch('touchEnd'); await t.wait(1300);
    v = await look(); out['let go early it stays where it was'] = v.ids === 'a2,a3,a4,a1' && v.x === 0 && v.inert === '0111' && v.n === 4;
    v = await flip(70, 50); out['a quick flick counts by its speed'] = v.top === 'a1'; v = await flip(-70, 50); out['on as well'] = v.top === 'a2';
    // caught on its way in, and sent back
    await t.drag(P, [170, 0], 130); await t.wait(70); await t.touch('touchStart', 60, 300); await t.wait(40); const c0 = (await look()).x; await t.wait(100); out['it can be caught'] = (await look()).x === c0 && c0 < -4; for (let i = 1; i < 9; i++) { await t.touch('touchMove', 60 - i * 25, 300); await t.wait(16); } await t.touch('touchEnd'); await t.wait(1300); v = await look(); out['and sent back'] = v.top === 'a2' && v.x === 0;
    // up and down scrolls
    await t.drag([200, 420], [0, -160], 200); await t.wait(500); v = await look(); out['up and down scrolls the card'] = v.top === 'a2' && v.x === 0 && !v.open && await t.js(`document.querySelector('.card[data-id=a2] .in').scrollTop`) > 60;
    out['the place kept is this card'] = await t.js(`SUMMARY_VIEW.place().card`) === 'a2'; await flip(170); out['and moves with it'] = await t.js(`SUMMARY_VIEW.place().card`) === 'a1'; await t.tap('.card[data-id=a1] h2'); await t.wait(700); out['a tap still opens it'] = (await look()).open; await t.js(`document.querySelector('.x').click()`); await t.wait(700);
    // the first one is gone: the next is the first
    await t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.orgs[0].topics[0].asks.shift();SUMMARY_VIEW.replace(s)})()`); await t.wait(1300); await flip(-170); await flip(170); v = await flip(170); out['without the first, the next is where back stops'] = v.ids === 'a2,a3,a4';
    // two cards, one card, the keys
    await tab('b'); v = await flip(170); out['two: the first stays'] = v.ids === 'b1,b2'; v = await flip(-170); out['two: on'] = v.ids === 'b2,b1'; v = await flip(170); out['two: back'] = v.ids === 'b1,b2' && v.n === 2;
    await tab('c'); v = await flip(170); const one = v.ids; v = await flip(-170); out['one stays'] = one === 'c1' && v.ids === 'c1' && v.x === 0;
    await tab('b'); const key = async k => { await t.js(`document.querySelector('.card:not([inert])').dispatchEvent(new KeyboardEvent('keydown',{key:'${k}',bubbles:true}))`); await t.wait(1300); return (await look()).top; };
    out['keys: right on, left back'] = await key('ArrowRight') === 'b2' && await key('ArrowLeft') === 'b1' && await key('ArrowLeft') === 'b1';

    // the overview lies before the first section's first card, and nowhere else
    await t.go(url + 'over', 402, 874); v = await look(); const over = v.top; out['the overview first'] = v.on === 'Overview' && v.ids.endsWith('a1,a2,a3,a4'); v = await flip(170); out['nothing lies before it'] = v.top === over && v.x === 0;
    v = await flip(-170); out['on from it'] = v.ids === 'a1,a2,a3,a4' && v.on.startsWith('Desk'); v = await flip(170); out['and back to it'] = v.top === over && v.on === 'Overview' && v.n === 5 && v.x === 0 && await t.js(`!document.querySelector('.say .need').hidden&&document.querySelector('.say .ed').hidden`);
    await flip(-170); await t.drag(P, [60, 0], 200, {still: true}); await t.wait(1300); v = await look(); out['let go early it leaves again'] = v.ids === 'a1,a2,a3,a4' && v.n === 4 && v.on.startsWith('Desk') && await t.js(`!document.querySelector('.say .ed').hidden`);
    await tab('b'); v = await flip(170); out['not in another section'] = v.ids === 'b1,b2' && v.on.startsWith('Yard'); await tab('a'); v = await flip(170); out['also when the section was chosen by a tap'] = v.top === over && v.on === 'Overview';
    // less motion
    await t.send('Emulation.setEmulatedMedia', {features: [{name: 'prefers-reduced-motion', value: 'reduce'}]}); await t.go(url, 402, 874); v = await flip(-170); const on = v.top; v = await flip(170); const back = v.top; await flip(-170); await t.drag(P, [40, 0], 200, {still: true}); await t.wait(300); v = await look(); out['with less motion: on, back, and let go early'] = on === 'a2' && back === 'a1' && v.ids === 'a2,a3,a4,a1' && v.x === 0;
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(failed) + JSON.stringify(xs));
    console.log('PASS front page flip (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
