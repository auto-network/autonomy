/* The first card shows the areas of what an organization works towards, each with where it stands (areas.py). Without any the page is as it was. Real touches, invented library. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http');
const page = require('./served.cjs').page, now = '2026-12-24T07:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'};
const day = n => { const d = new Date(); d.setDate(d.getDate() + n); return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`; };
const who = (s, label) => ({ref: s + '@alpha', label});
const line = (text, stands, state, more = {}) => ({id: 'area:' + text.toLowerCase(), text, stands, state, refs: [], session: who('s-' + text.toLowerCase(), 'The ' + text.toLowerCase()), ...more});
const lines = [line('Set-up', 'The first minute after it is being built', 'threat', {runs: ['The six steps work on a new computer.'], built: ['The new look of the steps.'], missing: ['The guide after the steps.', 'A first session that prepares cards.'], questions: ['Which order: name first, or address first?']}),
  line('Roof', 'Your answer: tin or tiles?', 'you', {ask: 'q1'}), ...['Website', 'Licence', 'Release', 'Doors', 'Windows', 'Heating', 'Network', 'Numbers', 'Posters'].map((n, i) => line(n, 'Works in the small hall, not in the large one', i % 3 ? 'way' : 'rest')), line('Paying', 'Free on the day, nothing is sold', 'rest')];
const ask = {id: 'q1', ask: 'Tin or tiles for the roof?', why: 'Tin is cheaper, tiles are quieter.', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Tin', then: {title: 'Ordering tin', steps: []}}, {id: 'n', label: 'Tiles', then: {title: 'Ordering tiles', steps: []}}]};
const state = on => ({version: 'x', generated_at: now, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Tool library', color: '#3a86c8', updated_at: now, messages: [], 
  overview: {where: 'The library opens on Saturday.', at: '2026-12-24T03:00:00Z', now: [{text: 'The desk is being set up', topic: 'a'}], done: [], next: [], waiting: []},
  ...(on ? {areas: {title: '{days} to the fair.', under: 'The first try is on Sunday.', day: day(8), at: now, lines}} : {}),
  topics: [{id: 'a', label: 'Roof', title: 'Roof', now: '', source: src, asks: [ask]}]}]});
const server = http.createServer((q, r) => { const f = /\/fonts\/([\w-]+\.woff2)$/.exec(q.url); if (f) { r.setHeader('Content-Type', 'font/woff2'); return r.end(fs.readFileSync(path.resolve(__dirname, '../../page/fonts', f[1]))); }
  r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url !== '/off')) + ';window.sent=[];window.SUMMARY_TRANSPORT={message:m=>(sent.push(m),Promise.resolve({delivered:true})),seen:()=>Promise.resolve()};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port, out = {}, t = await require('./touch.cjs').open('front-page-areas-' + process.pid);
  const shot = async n => { if (process.env.SHOTS) await t.shot(path.join(process.env.SHOTS, n + '.png')); };
  const over = () => t.js(`(()=>{const b=document.querySelector('.topics [data-id="@"]');b&&b.click()})()`);
  try {
    await t.go(url + '/off', 402, 874); await over(); await t.wait(600); out['without areas the card is as it was'] = await t.js(`!document.querySelector('.area_')&&/opens on Saturday/.test(document.querySelector('.over h2').textContent)`);
    await t.go(url + '/', 402, 874); await over(); await t.wait(700); await shot('phone');
    out['the headline counts the days'] = await t.js(`document.querySelector('.over h2').textContent`) === 'Eight days to the fair.';
    const rows = await t.js(`[...document.querySelectorAll('.over .area_')].map(b=>{const r=b.getBoundingClientRect(),w=[...b.querySelectorAll('b,em')].map(e=>e.scrollWidth<=e.clientWidth+1&&e.getBoundingClientRect().right<=innerWidth-20);return {h:r.height,fits:w.every(Boolean),t:b.textContent,dot:b.querySelector('circle').getAttribute('fill')+b.querySelector('circle').getAttribute('stroke')}})`);
    out['all of them, in their order, each big enough for a finger and its words whole'] = rows.length === 12 && rows.every(x => x.h >= 44 && x.fits) && rows[0].t.startsWith('Set-up') && rows[11].t.startsWith('Paying') || rows;
    out['what is at risk, what waits and the rest look different'] = new Set([rows[0].dot, rows[1].dot, rows[2].dot]).size === 3 && rows[1].dot.includes('--needs') && rows[0].dot.includes('--bad') && !rows[3].dot.includes('--work') || rows.map(x => x.dot);
    out['the last can be read'] = await t.js(`(()=>{const i=document.querySelector('.over .in');i.scrollTop=9e3;const a=[...i.querySelectorAll('.area_')].at(-1).getBoundingClientRect(),c=document.querySelector('.card.over').getBoundingClientRect();return a.bottom<=c.bottom+1})()`); await t.js(`document.querySelector('.over .in').scrollTop=0`);
    await t.tap('.over .area_'); await t.wait(900); await shot('phone-open'); const said = await t.js(`document.querySelector('.sheet').textContent.replace(/\\s+/g,' ')`);
    out['a tap opens the area: what runs, is built, is missing, is open'] = ['Most at risk', 'The six steps work', 'Built, not on your computers', 'The guide after the steps.', 'Which order'].every(x => said.includes(x)) || said;
    out['and no way to a status it hasn\'t got'] = !/project.s status/.test(said);
    out['and who directs it'] = said.includes('The set-up') && await t.js(`document.querySelector('.sheet a.sess').getAttribute('href')`) === '/session/s-set-up@alpha';
    await t.js(`(()=>{const e=document.querySelector('.foot .ed');e.value='When is it done?';e.querySelector('.send').click()})()`); await t.wait(300); out['what is written there goes to them, about it'] = await t.js(`sent.length===1&&sent[0].to.ref==='s-set-up@alpha'&&sent[0].about==='Set-up'`) || await t.js('sent');
    await t.go(url + '/', 402, 874); await over(); await t.wait(700); await t.js(`document.querySelectorAll('.over .area_')[1].click()`); await t.wait(900); out['one that waits for them leads to its question'] = await t.js(`/Tin or tiles/.test(document.querySelector('.stack .card h2').textContent)&&!document.querySelector('.stack .card.over')`);
    await t.go(url + '/', 1280, 900); await t.wait(600); await shot('page'); out['the wide page has them too'] = await t.js(`document.querySelectorAll('.first .area_').length===12&&/^Eight days/.test(document.querySelector('.first h2').textContent)&&/Updated just now/.test(document.querySelector('.first').textContent)&&!/hours ago/.test(document.querySelector('.first').textContent)`);
    out['there each sentence stands beside its name, in one column'] = await t.js(`(l=>new Set(l.map(e=>Math.round(e.getBoundingClientRect().left))).size===1&&l.every(e=>{const b=e.parentNode.querySelector('b').getBoundingClientRect(),r=e.getBoundingClientRect();return r.left>=b.right&&r.left-b.left<130&&Math.abs(r.top+r.height/2-b.top-b.height/2)<3}))([...document.querySelectorAll('.first .area_ em')])`);
    await t.js(`document.querySelector('.first .area_').click()`); await t.wait(600); out['and opens one beside the headline'] = await t.js(`/The guide after the steps/.test(document.querySelector('.first .item').textContent)`); await shot('page-open');
  } catch (e) { out.error = String(e && e.stack || e); }
  await t.close(); server.close();
  const bad = Object.entries(out).filter(([, v]) => v !== true);
  if (bad.length) { console.error(JSON.stringify(bad)); process.exitCode = 1; } else console.log(`PASS front page areas (${Object.keys(out).length} checks)`);
})();
