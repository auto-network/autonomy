/* An answer for them is always there to be read (OD-161). Seen on 2026-12-23: a section whose cards had all gone said "An answer for you", showed none, and
 * its link led nowhere. Announced and drawn come from one list; nobody to write to hides the box, never the words. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const at = '2026-12-22T22:00:00Z', src = (ref, label) => ({kind: 'session', ref, label});
const said = (place, more = {}) => ({id: 'msg:1', place, to: src('s1@a', 'The garden desk'), text: 'Is the gate open?', at, state: 'replied', updated_at: at, seen_at: null, reply: {text: 'It opens at nine on Saturday.', at}, ...more});
const here = {kind: 'section', ref: 's-gate', about: ''}, status = {where: 'The gate is painted.', at, changed: [], next: [], risks: [], decided: [], seen_at: at};
const ask = {id: 'q:1', ask: 'Paint it green?', why: 'w', default: 'y', detail: [], ref: src('s2@a', 'The paint desk'), asked_at: at, state: 'ask', updated_at: at, seen_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'Painting it', steps: []}}]};
const topic = (ref, more = {}) => ({id: 's-gate', label: 'Gate', title: 'Gate', now: '', source: src(ref, ref ? 'The garden desk' : undefined), asks: [], ...more});
const line = {overview: {where: 'The garden opens on Saturday.', at, now: [{text: 'Painting the gate', topic: 's-gate', session: src('s1@a', 'The garden desk')}], done: [], next: [], waiting: []}};
const kinds = {nobody: [[topic('')], [said(here)]], somebody: [[topic('s1@a')], [said(here)]], put_away: [[topic('s2@a', {status, asks: [ask]})], [said(here)]], status: [[topic('s1@a', {status})], [said(here)]],
  on_a_line: [[topic('s1@a')], [said({kind: 'line', ref: 's-gate', about: 'Painting the gate'})], line], line_gone: [[topic('s1@a')], [said({kind: 'line', ref: 's-gate', about: 'Digging the pond'})], line]};
const state = k => ({version: k, generated_at: at, selected: {org: 'o', topic: 's-gate'}, orgs: [{id: 'o', name: 'Garden', updated_at: at + k, messages: kinds[k][1], topics: kinds[k][0], ...(kinds[k][2] || {})}]});
const server = http.createServer((q, r) => { const k = q.url.slice(1); if (!kinds[k]) { r.statusCode = 404; return r.end(); } r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end(`<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener('error',e=>bad.push(e.message));window.sent=[];window.SUMMARY_TRANSPORT={seen:m=>Promise.resolve(),dismiss:m=>Promise.resolve({ok:true}),dismissMessage:m=>(sent.push(m),Promise.resolve()),message:m=>(sent.push(m),Promise.resolve({delivered:true}))};window.FIXTURE=${JSON.stringify(state(k))}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const out = {}, t = await require('./touch.cjs').open('front-page-answer-shown-' + process.pid), url = 'http://127.0.0.1:' + server.address().port + '/', TEXT = 'It opens at nine on Saturday.';
  /* read as they would: on the screen, not only in the document */
  const reads = x => t.js(`[...document.querySelectorAll('p,span')].some(e=>{if(e.textContent.trim()!==${JSON.stringify(x)})return false;const q=e.getBoundingClientRect(),h=document.elementFromPoint(q.left+q.width/2,q.top+q.height/2);return q.height>0&&!!h&&(h===e||e.contains(h)||h.contains(e))})`);
  const says = () => t.js(`document.querySelector('#sv').innerText.replace(/\\s+/g,' ')`), box = () => t.js(`!!document.querySelector('.say .ed').offsetHeight`), link = () => t.js(`(a=>a?a.getAttribute('href'):null)([...document.querySelectorAll('a')].find(a=>a.textContent==='Open the session'&&a.offsetHeight))`);
  const go = async (k, w = 402, h = 874) => { await t.go(url + k, w, h); await t.wait(500); if (w > 900) { await t.js(`(b=>b&&b.click())(document.querySelector('.topics [data-id="s-gate"]'))`); await t.wait(900); } else { await t.js(`(b=>b&&b.click())(document.querySelector('.topics [data-id="s-gate"]'))`); await t.wait(500); } };
  try {
    await go('nobody'); out['the answer stands there, also when nobody can be written to'] = await reads(TEXT) && /An answer for you/.test(await says()); out['no box that writes to nobody'] = !await box(); out['no link that leads nowhere'] = await link() === null;
    await t.js(`[...document.querySelectorAll('.say .th .put')].find(b=>b.textContent==='Dismiss').click()`); await t.wait(500); out['and it can be put away'] = (await t.js('sent')).length === 1 && !await reads(TEXT) && !/An answer for you/.test(await says());
    await go('somebody'); out['with its session there: the answer, the box and the link'] = await reads(TEXT) && await box() && await t.js(`document.querySelector('.say .ed').to()`) === 's1@a' && await link() === '/session/s1@a';
    await go('put_away'); await t.wait(800); await t.js(`(b=>b&&b.click())([...document.querySelectorAll('.card:not([inert]) .dismiss_')][0])`); await t.wait(1500); out['the status dismissed, a question of somebody else on top: it stands under that'] = await reads(TEXT) && /Paint it green/.test(await says());
    await go('status'); await t.js(`[...document.querySelectorAll('.card:not([inert]) button')].find(b=>b.textContent==='Good for now').click()`); await t.wait(1500); out['its status card dismissed: it stands in the section'] = await reads(TEXT);
    await go('on_a_line'); out['on a line of the overview: not announced in the section'] = !/An answer for you/.test(await says()); await go('line_gone'); out['that line is gone: here, and shown'] = /An answer for you/.test(await says()) && await reads(TEXT);
    for (const k of ['nobody', 'somebody', 'line_gone']) { await go(k, 1280, 860); out['wide, ' + k] = await reads(TEXT); }
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS an answer is shown (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(String(e && e.message || e).slice(0, 900)); process.exit(1); });
