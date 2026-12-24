/* Until the first state is there the page is empty. After four seconds it says so in one line, and goes on by itself when the state comes. */
'use strict';
const http = require('http'), page = require('./served.cjs').page, now = '2026-12-24T07:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Desk'};
const state = {version: 'x', generated_at: now, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: now, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [
  {id: 'q', ask: 'Open on Sunday?', why: 'Six people asked.', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Yes', then: {title: 'Opening', steps: []}}]}]}]}]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.STATE=' + JSON.stringify(state) + ';window.began=Date.now();window.SUMMARY_VIEW=0;window.seen=[];setInterval(()=>{const e=document.querySelector(".loading_"),x=e&&!e.hidden?e.textContent:"";if(x!==(seen.at(-1)||["",""])[1])seen.push([Date.now()-began,x])},20);</script>' + page + '<script>window.up=1</script>'); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-still-loading-' + process.pid);
  const cards = () => t.js(`document.querySelectorAll('.stack .card').length`), line = () => t.js(`(e=>e&&!e.hidden?e.textContent:'')(document.querySelector('.loading_'))`);
  let up = false; const go = async () => { if (!up) await t.go('data:text/html,<script>window.SUMMARY_VIEW=1</script>', 402, 874); up = true; await t.send('Page.navigate', {url}); for (let i = 0; i < 60 && !(await t.js('!!window.up').catch(() => false)); i++) await t.wait(25); };
  try {
    await go();
    await t.wait(2500); out['at first nothing'] = await line() === ''; await t.wait(2300); out['then one line'] = await line() === 'Still loading\u2026';
    out['not before four seconds'] = await t.js(`seen.length===1&&seen[0][0]>=3950&&seen[0][0]<4900`) || await t.js('seen');
    out['in the middle'] = await t.js(`(()=>{const e=document.querySelector('.loading_'),r=document.createRange();r.selectNodeContents(e);const b=r.getBoundingClientRect();return Math.abs(b.left+b.width/2-innerWidth/2)<2&&Math.abs(b.top+b.height/2-innerHeight/2)<2})()`); if (process.env.SHOTS) await t.shot(process.env.SHOTS + '/still-loading.png');
    await t.js('window.SUMMARY_WAITING=()=>true'); await t.wait(700); out['without a connection it says that instead'] = await line() === 'Waiting for the server.'; await t.js('window.SUMMARY_SIGNED_OUT=true'); await t.wait(700); out['and signed out, that'] = await line() === 'You\u2019re signed out.';
    await t.wait(1500); await t.js('window.FIXTURE=STATE'); await t.wait(900); out['when the state comes the page is there and the line gone'] = await cards() === 1 && await t.js(`!document.querySelector('.loading_')`);
    await go(); await t.wait(600); await t.js('window.FIXTURE=STATE'); await t.wait(4200); out['with a quick state it never shows'] = await cards() === 1 && await t.js('seen.length') === 0;
  } catch (e) { out.error = String(e && e.stack || e); }
  await t.close(); server.close();
  const bad = Object.entries(out).filter(([, v]) => v !== true);
  if (bad.length) { console.error(JSON.stringify(bad)); process.exitCode = 1; } else console.log(`PASS front page still loading (${Object.keys(out).length} checks)`);
})();
