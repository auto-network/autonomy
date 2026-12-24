/* A question for the state that never gets an answer: the page asks once more beside it, cuts nothing off, and takes the newest. Time runs twentyfold. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), page = require('./served.cjs').page;
const seams = ['again.js', 'orgs.js', 'seam.js'].map(f => '<script>' + fs.readFileSync(path.resolve(__dirname, '../../page/' + f), 'utf8') + '</script>').join('');
const now = '2026-12-24T07:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Desk'};
const state = why => JSON.stringify({version: why, generated_at: now, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: now, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [
  {id: 'q', ask: why, why: 'Six people asked.', default: 'y', detail: [], ref: src, updated_at: now, options: [{id: 'y', label: 'Yes', then: {title: 'Opening', steps: []}}]}]}]}]});
const FAST = `(()=>{const D=Date.now.bind(Date),t0=D(),T=setTimeout,I=setInterval;Date.now=()=>t0+(D()-t0)*20;window.setTimeout=(f,ms,...a)=>T(f,ms>=1000?ms/20:ms,...a);window.setInterval=(f,ms,...a)=>I(f,ms>=1000?ms/20:ms,...a)})();window.EventSource=function(){return{addEventListener(){}}};window.SUMMARY_VIEW=0;`;
let held = [], times = [], cut = 0, plan = () => 'now';
const server = http.createServer((q, r) => {
  if (q.url.startsWith('/api/summary/state')) { const n = times.push(Date.now()), how = plan(n), say = x => { r.setHeader('Content-Type', 'application/json'); r.end(state(x)); }; r.on('close', () => { if (!r.writableEnded) cut++; });
    if (how === 'now') say('Answer ' + n); else held.push(() => say('Answer ' + n)); return; }
  if (q.url.startsWith('/api')) { r.statusCode = 404; return r.end('{}'); }
  r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>' + FAST + '</script>' + seams + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-no-answer-' + process.pid);
  await t.go('data:text/html,<script>window.SUMMARY_VIEW=1</script>', 402, 874);
  const go = async p => { held = []; times = []; plan = p; await t.send('Page.navigate', {url}); await t.wait(500); };
  const card = () => t.js(`(document.querySelector('.stack .card h2')||{}).textContent||''`), until = async (f, ms) => { for (const e = Date.now() + ms; Date.now() < e;) { if (await f()) return true; await t.wait(40); } return false; }, gap = (a, b) => (times[b] - times[a]) * 20 / 1000;
  try {
    await go(n => n === 1 ? 'hold' : 'now'); out['while it hangs the page is empty and asks nothing more'] = times.length === 1 && await card() === '';
    out['after half a minute it asks again, and the page is there'] = await until(async () => await card() === 'Answer 2', 2500) && gap(0, 1) >= 29 && gap(0, 1) < 45 || [times.length, gap(0, 1)];
    out['the header waits no more for the one that died'] = await until(() => t.js('!SUMMARY_WAITING()'), 1500); out['nothing was cut off'] = cut === 0;
    held[0](); await t.wait(300); out['its late answer changes nothing'] = !/Answer 1$/.test(await card());
    // both slow: the first that comes is taken
    await go(() => 'hold'); await until(() => times.length === 2, 3000); await t.wait(200); held[0](); out['a slow answer still counts, also after it asked again'] = await until(async () => await card() === 'Answer 1', 1500) || await card(); held[1](); out['and the newer one after it'] = await until(async () => await card() === 'Answer 2', 1500) || await card();
    // one after the other without an answer: each time it waits longer
    await go(() => 'hold'); await until(() => times.length === 2, 3000); held[0]();       // the old one ends while the newer is under way: that one gets its full time all the same
    await until(() => times.length === 3, 5000); out['the second time it waits a minute, also when the old one ended meanwhile'] = gap(1, 2) >= 58 && gap(1, 2) < 80 || [times.length, gap(1, 2)];
    // it answered in between: the patience is as at the beginning
    await go(n => n === 1 || n === 3 ? 'hold' : 'now'); await until(() => times.length >= 4, 5000); out['after an answer it is half a minute again'] = gap(2, 3) >= 29 && gap(2, 3) < 45 || gap(2, 3);
  } catch (e) { out.error = String(e && e.stack || e); }
  await t.close(); server.closeAllConnections(); server.close();
  const bad = Object.entries(out).filter(([, v]) => v !== true);
  if (bad.length) { console.error(JSON.stringify(bad)); process.exitCode = 1; } else console.log(`PASS front page no answer (${Object.keys(out).length} checks)`);
})();
