/* Answers that can't be taken back (auto-dd0xx): they go out on the second tap, and once one has arrived the page offers no edit that wouldn't count. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const src = {kind: 'session', ref: 's1@alpha', label: 'Desk'}, D = '2026-12-22T21:00:00Z';
const opt = (id, label, final) => ({id, label, then: {title: 'Doing ' + id, steps: ['One step'], ...(final ? {final: true} : {})}});
const ask = (id, more) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: src, seen_at: D, updated_at: D, options: [opt('y', 'Sell the old kiln', true), opt('n', 'Keep it')], ...more});
const given = (id, stays) => ask(id, {state: 'sent', answer: {option: 'y', label: 'Sell the old kiln', text: 'Sell the old kiln', at: D, ...(stays ? {stays: true} : {}), work: {state: 'queued', title: 'Selling the kiln', steps: [], at: D}}});
const kinds = {open: [ask('k1'), ask('k2')], stays: [given('k1', true)], edits: [given('k1', false)], gallery: [ask('k1', {detail: [{type: 'gallery', id: 'g', title: 'Two ways', items: [{option: 'y', title: 'Sell', headline: 'H', body: 'B'}, {option: 'n', title: 'Keep', headline: 'H', body: 'B'}]}], peek: {label: 'More', block: 'g'}})]};
const state = k => ({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: D, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: kinds[k]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url.slice(1))) + `;window.sent=[];window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={answer:m=>{sent.push(m);return Promise.resolve(window.reply||{status:'answered',at:'${D}'})},message:m=>Promise.resolve({ok:true})}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-final-' + process.pid);
  const ROOT = {card: `.card[data-id=k1]`, sheet: '.sheet.open', wall: '.big[data-id=k1]'}, n = () => t.js('sent.length'), q = (w, i) => `[...document.querySelectorAll('${ROOT[w]} .opt')].filter(b=>b.offsetParent)[${i}]`;
  const tap = async (w, i) => { await t.js(`document.querySelectorAll('[data-hit]').forEach(e=>e.removeAttribute('data-hit'));${q(w, i)}.setAttribute('data-hit','1')`); if (w === 'wall') await t.js(`document.querySelector('[data-hit]').click()`); else await t.tap('[data-hit]'); await t.wait(60); };
  const words = (w, i) => t.js(`(b=>b?b.textContent:'')(${q(w, i)})`), box = (w, i) => t.js(`[...document.querySelectorAll("${ROOT[w]} .opt")].filter(b=>b.offsetParent).map(e=>[e.offsetLeft,e.offsetTop,e.offsetWidth,e.offsetHeight]).join(";")`), SURE = 'Tap again to confirm';
  const go = async (k, w = 390, h = 844) => { await t.go(url + k, w, h); await t.wait(800); }, text = s => t.js(`(e=>e?e.innerText.replace(/\\s+/g,' '):'')(document.querySelector('${s}'))`), openCard = async () => { await t.tap('.card[data-id=k1] h2'); await t.wait(700); };
  try {
    for (const [w, a, b] of [['card', 390, 844], ['card', 375, 667], ['sheet', 390, 844], ['wall', 1440, 900]]) { const p = w + ' ' + a + ': ';
      await go('open', a, b); if (w === 'sheet') await openCard(); const was = await box(w, 0); await tap(w, 0);
      out[p + 'one tap asks again and sends nothing'] = await n() === 0 && await words(w, 0) === SURE; out[p + 'nothing moves under the finger'] = await box(w, 0) === was;
      await tap(w, 0); await tap(w, 0); out[p + 'a double tap is one tap'] = await n() === 0 && await words(w, 0) === SURE;
      await t.wait(450); await tap(w, 0); await t.wait(300); out[p + 'the second one sends, once'] = JSON.stringify(await t.js('sent.map(m=>m.option)')) === '["y"]'; }
    await go('open'); await tap('card', 0); if (process.env.SHOT) { await t.wait(200); await t.shot(process.env.SHOT); } await t.wait(4300); out['its time over, it is as before'] = await words('card', 0) === 'Sell the old kiln'; await tap('card', 0); out['and the next tap is a first one'] = await n() === 0 && await words('card', 0) === SURE;
    await tap('card', 1); await t.wait(300); out['an answer that can be taken back goes at once'] = JSON.stringify(await t.js('sent.map(m=>m.option)')) === '["n"]';
    await go('open'); await tap('card', 0); await t.js(`SUMMARY_VIEW.fresh(SUMMARY_VIEW.find('k1').a)`); out['drawn anew, it still asks'] = await words('card', 0) === SURE;
    await go('gallery'); await openCard(); const use = `[...document.querySelectorAll('.sheet .gal .opt')][0]`; await t.js(`${use}.click()`); await t.wait(450); const g = await t.js(`${use}.textContent`), g0 = await n(); await t.js(`${use}.click()`); await t.wait(200); out['chosen from the pictures as well'] = g === SURE && g0 === 0 && await n() === 1;
    // it has arrived, and another one wouldn't count
    for (const [k, w, a] of [['stays', '.sheet .body', 390], ['edits', '.sheet .body', 390], ['stays', '.big[data-id=k1]', 1440], ['edits', '.big[data-id=k1]', 1440]]) { await go(k, a, a < 900 ? 844 : 900); if (a < 900) await openCard(); const x = await text(w);
      out[k + ' ' + a] = k === 'stays' ? /It has your answer\. Tell it what you want instead\./.test(x) && !/Edit your answer|stands until you send another/.test(x) && await t.js(`!!document.querySelector('${a < 900 ? '.sheet .foot .ed' : w + ' .ed'}')`) : /Your answer stands until you send another\./.test(x) && /Edit your answer/.test(x); }
    // the page didn't know yet: what became of it is said, and doesn't lie over their words
    await go('edits'); await openCard(); await t.js(`window.reply=${JSON.stringify({status: 'message', delivered: true, answer: given('k1', true).answer})};[...document.querySelectorAll('.sheet button')].find(b=>b.textContent==='Edit your answer').click()`); await t.wait(500); await t.js(`[...document.querySelectorAll('.foot .opt')].find(b=>b.textContent==='Keep it').click()`); await t.wait(400);
    await t.js(`(()=>{const s=JSON.parse(JSON.stringify(window.FIXTURE));s.version='y';s.orgs[0].updated_at=new Date().toISOString();s.orgs[0].topics[0].asks=[${JSON.stringify(given('k1', true))}];s.orgs[0].messages=[{id:'msg:1',place:{kind:'card',ref:'k1',about:'x'},to:${JSON.stringify(src)},text:'My answer is now: Keep it',at:'${D}',seen_at:'${D}',updated_at:'${D}',state:'delivered'}];SUMMARY_VIEW.replace(s)})()`); for (let i = 0; i < 40 && !await t.js(`!!document.querySelector('.say .th')`); i++) await t.wait(50); await t.wait(750);
    const lie = await t.js(`(()=>{const l=document.querySelector('.toast.on'),m=document.querySelector('.say .th:not(.ghost_)');if(!l||!m)return [!!l,!!m].join();const a=l.getBoundingClientRect(),b=m.getBoundingClientRect();return a.bottom<=b.top||a.top>=b.bottom?l.innerText.trim():'over it'})()`);
    out['it says what became of it, beside their words'] = lie === 'It has your answer already. This went to it as a message.' || lie; out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page final (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
