/* The picture of a design or a deck fills its place on the card, in the opened card and on the desk. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const D = '2026-12-22T21:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Desk'}, id = '11111111-2222-3333-4444-555555555555';
const state = {version: 'x', generated_at: D, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: D, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [{id: 'k1', ask: 'Is this the page people see first?', why: 'w', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}], preview: {id, kind: 'design', title: 'Open hours first', href: '/design/' + id, state: 'ready', image: '/pic'}}]}]}]};
const server = http.createServer((q, r) => { if (q.url === '/pic') { r.setHeader('Content-Type', 'image/svg+xml'); return r.end('<svg xmlns="http://www.w3.org/2000/svg" width="1280" height="800"><rect width="1280" height="800" fill="#fff"/></svg>'); }
  r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + ';window.SUMMARY_TRANSPORT={}</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-picture-' + process.pid);
  /* what is painted is the box without its padding, moved by its margin: both have to be the whole place */
  const full = w => t.js(`(()=>{const i=document.querySelector('${w} .pv img'),m=i&&i.closest('.im').getBoundingClientRect(),r=i&&i.getBoundingClientRect(),c=i&&getComputedStyle(i);return !!i&&i.naturalWidth>0&&+c.opacity>.9&&c.padding==='0px'&&m.width>200&&['left','top','width','height'].every(k=>Math.abs(m[k]-r[k])<1)})()`);
  try {
    for (const [w, h] of [[390, 844], [375, 667]]) { await t.go(url, w, h); await t.wait(1200); out[w + ': on the card'] = await full('.card'); await t.tap('.card h2'); await t.wait(1300); out[w + ': in the opened card'] = await full('.sheet'); }
    await t.go(url, 1280, 860); await t.wait(1300); out['on the desk'] = await full('.big[data-id=k1]');
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page picture (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
