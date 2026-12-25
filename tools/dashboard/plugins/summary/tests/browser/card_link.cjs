/* A link to one card (/summary?card=<its id>): opened from anywhere, and followed on the page as it stands. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const D = '2026-12-22T21:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Desk'};
const card = id => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y0', detail: [], ref: src, seen_at: D, updated_at: D, options: [{id: 'y0', label: 'Yes', then: {title: 'x', steps: []}}]});
const topic = (id, label, asks) => ({id, label, title: label, now: '', source: src, asks: asks.map(card), status: {where: label + ' is fine.', at: D, seen_at: D, changed: [], next: [], risks: [], decided: []}});
const org = (id, name, topics) => ({id, name, updated_at: D, messages: [], topics});
const state = {version: 'x', generated_at: D, selected: {org: 'lib', topic: 'a'}, orgs: [org('lib', 'Library', [topic('a', 'Desk', ['a1', 'a2', 'a3']), topic('b', 'Yard', ['b1', 'b2'])]), org('shed', 'Shed', [topic('c', 'Tools', ['c1', 's1@0a1b:hours', 's2@0a1b:same']), topic('d', 'Paint', ['d1', 'd2', 'd3', 's2@9f9f:same'])])]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + `;window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={};if(/away/.test(location.search))localStorage.setItem('sv.gone',String(Date.now()-36e5))</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r)); const url = 'http://127.0.0.1:' + server.address().port + '/', wrong = [], t = await require('./touch.cjs').open('front-page-card-link-' + process.pid); let n = 0;
  const eq = (what, is, should) => { n++; try { assert.deepEqual(is, should); } catch (_) { wrong.push(what); console.log(what, JSON.stringify(is)); } };
  /* the organization, the card that lies in front of them, whether it is opened, what is said */
  const seen = () => t.js(`(()=>{const w=innerWidth>=900,f=w?[...document.querySelectorAll('.wall .big[data-id]')].filter(c=>{const r=c.getBoundingClientRect(),p=document.querySelector('.wall').getBoundingClientRect();return r.height&&r.top>=p.top-1&&r.top<innerHeight*.6}).map(c=>c.dataset.id):[(document.elementFromPoint(innerWidth/2,innerHeight/2).closest('.card')||{dataset:{}}).dataset.id],s=document.querySelector('.toast.on');return [document.querySelector('.orgs [aria-selected=true]').dataset.id,f,!!document.querySelector('.sheet.open'),s?s.innerText.trim():'']})()`);
  const has = async (what, o, id) => { const s = await seen(); eq(what, [s[0], s[1].includes(id), s[2], s[3]], [o, true, false, '']); };
  try {
    for (const [w, h] of [[390, 844], [1280, 800]]) { const k = w + ': ', go = async q => { await t.go(url + q, w, h); await t.wait(500); };
      await go('?frame=1&card=a3'); await has(k + 'opened by the link: that card', 'lib', 'a3');
      await go('?frame=1&card=b2'); await has(k + 'of another section', 'lib', 'b2');
      await go('?frame=1&card=d2'); await has(k + 'of another organization', 'shed', 'd2');
      for (const i of ['s1@0a1b:hours', 's1:hours', 's1@Bench:hours']) { await go('?frame=1&card=' + i); await has(k + 'a question by its session and name: ' + i, 'shed', 's1@0a1b:hours'); }
      await go('?frame=1&card=s2@9f9f:same'); await has(k + 'the whole id finds its own', 'shed', 's2@9f9f:same'); await go('?frame=1&card=s2:same'); eq(k + 'two that fit: none', (await seen())[3], 'This card isn\u2019t here any more.');
      await go('?frame=1&away&card=a3'); await has(k + 'after a long time away, too', 'lib', 'a3');
      await go('?frame=1&card=gone'); let s = await seen(); eq(k + 'gone: that is said, and the page is there', [s[0], s[3]], ['lib', 'This card isn\u2019t here any more.']);
      await go('?frame=1'); s = await seen(); eq(k + 'without a link: as ever', [s[0], s[3]], ['lib', '']);
      for (const [id, o, whole = id] of [['b2', 'lib'], ['s1:hours', 'shed', 's1@0a1b:hours'], ['d3', 'shed'], ['d2', 'shed'], ['a2', 'lib']]) { eq(k + id + ' is found', await t.js(`window.k=0,SUMMARY_VIEW.toCard('${id}',()=>k++)&&k`), 1); await t.wait(900); await has(k + 'followed on the page: ' + id, o, whole); }
      eq(k + 'one that is gone: nothing moves', await t.js(`window.k=0,[SUMMARY_VIEW.toCard('gone',()=>k++),k]`), [false, 0]); await has(k + 'still there', 'lib', 'a2'); eq(k + 'no fault', await t.js('bad'), []);
    }
  } finally { await t.close(); server.close(); }
  assert.deepEqual(wrong, []); console.log(`PASS front page card_link (${n} checks)`);
})().catch(e => { console.error(e); process.exit(1); });
