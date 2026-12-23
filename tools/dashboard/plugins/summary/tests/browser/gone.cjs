/* Dismissing an open question (auto-slkwy): a link under its answers, never a slip away from one; "Dismissed. Undo" for as long as the server says,
 * and undone it is back where it was, whatever state has arrived meanwhile. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, ask = (id, n = 2) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: src, options: ['Yes', 'No', 'Later'].slice(0, n).map((label, i) => ({id: 'y' + i, label, then: {title: 'x', steps: []}}))});
const state = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [], topics: [
  {id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [ask('a1'), ask('a2', 3), ask('a3')]}, {id: 'b', label: 'Yard', title: 'Yard', now: '', source: src, asks: [ask('b1', 0)]}]}]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + `;window.sent=[];window.secs=6;window.bad=[];addEventListener('error',e=>bad.push(e.message));
    window.SUMMARY_TRANSPORT={dismiss:m=>{sent.push(['dismiss',m]);return window.fail?Promise.reject(new Error('HTTP 500')):Promise.resolve({status:'dismissed',...(secs?{undo_s:secs}:{})})},revert:m=>{sent.push(['revert',m]);return window.fail2?Promise.reject(new Error('HTTP 500')):Promise.resolve({ok:true})},answer:m=>{sent.push(['answer',m]);return Promise.resolve()}}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-gone-' + process.pid);
  const ids = () => t.js(`[...document.querySelectorAll('.card[data-id]')].sort((a,b)=>b.style.zIndex-a.style.zIndex).filter(c=>c.style.opacity!=='0').map(c=>c.dataset.id).join()`), sent = () => t.js(`sent.map(x=>x[0]+':'+x[1].ask).join()`);
  const toast = () => t.js(`(e=>e.classList.contains('on')?e.innerText.replace(/\\s+/g,' ').trim():'')(document.querySelector('.toast'))`), undo = () => t.js(`document.querySelector('.toast button').click()`);
  const without = id => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.version='y'+Math.random();s.orgs[0].topics.forEach(t=>{t.asks=t.asks.filter(a=>a.id!=='${id}')});s.orgs[0].updated_at=new Date().toISOString();SUMMARY_VIEW.replace(s)})()`);
  const go = async (w = 402, h = 874) => { await t.go(url, w, h); await t.wait(900); };
  try {
    for (const [w, h] of [[402, 874], [375, 667]]) { await go(w, h);
      const m = await t.js(`(c=>{const o=[...c.querySelectorAll('.acts .opt')].map(e=>e.getBoundingClientRect()),d=c.querySelector('.never_').getBoundingClientRect(),k=c.getBoundingClientRect();return {gap:d.top-Math.max(...o.map(r=>r.bottom)),h:d.height,right:k.right-d.right,in:k.bottom-d.bottom,left:d.left>k.left+k.width/2}})(document.querySelector('.card[data-id=a1]'))`);
      out[w + ': under the answers, right, big enough, apart'] = m.gap >= 12 && m.h >= 44 && m.right >= 16 && m.right <= 26 && m.left && m.in >= 0; }
    await go(); await t.drag([260, 300], [-170, 0], 160); await t.wait(330); const quick = await t.js(`(()=>{const c=[...document.querySelectorAll('.card')].find(c=>!c.inert);c.querySelector('.never_').click();return c.dataset.id})()`); await t.wait(500);
    out['a tap meant for the card before does nothing'] = quick === 'a2' && await sent() === '' && await ids() === 'a2,a3,a1';
    await t.wait(400); await t.tap('.card[data-id=a2] .never_'); await t.wait(700);
    out['it leaves, and the question is named as shown'] = await ids() === 'a3,a1' && JSON.stringify(await t.js('sent[0]')) === JSON.stringify(['dismiss', {ask: 'a2', asked: 'Question a2?'}]); out['Dismissed. Undo'] = await toast() === 'Dismissed. Undo';
    out['no answer of the next card is under it'] = await t.js(`(r=>[...document.querySelectorAll('.card[data-id=a3] .acts .opt')].every(o=>{const k=o.getBoundingClientRect();return k.bottom<=r.top||k.top>=r.bottom}))(document.querySelector('.toast').getBoundingClientRect())`);
    await undo(); await t.wait(700); out['undone, it is back on top'] = await ids() === 'a2,a3,a1' && await sent() === 'dismiss:a2,revert:a2' && await toast() === '';
    // a state without it has come meanwhile, and another late one after the undo
    await t.wait(400); await t.tap('.card[data-id=a2] .never_'); await t.wait(500); await without('a2'); await t.wait(1400); const gone = await ids(); await undo(); await t.wait(700); const back = await ids(); await without('a2'); await t.wait(1500);
    out['also when the page had let it go'] = gone === 'a3,a1' && back === 'a2,a3,a1' && await ids() === 'a2,a3,a1';
    // one after the other: the undo of the first doesn't lie on the link of the next, also when that is the last card
    await t.wait(300); for (const id of ['a2', 'a3', 'a1']) { await t.tap(`.card[data-id=${id}] .never_`); await t.wait(1200); } out['three in a row'] = (await sent()).endsWith('dismiss:a2,dismiss:a3,dismiss:a1'); await go();
    // the time is the server's
    await t.drag([260, 300], [-170, 0], 160); await t.js('secs=1'); await t.wait(1400); await t.tap('.card[data-id=a2] .never_'); await t.wait(400); const there = await toast(); await t.wait(1200); out['as long as the server says'] = there === 'Dismissed. Undo' && await toast() === '';
    await t.js('secs=0'); await t.wait(300); await t.tap('.card[data-id=a3] .never_'); await t.wait(700); out['no undo where the server gives none'] = await ids() === 'a1' && await toast() === '';
    // the last of a section: they go on, and undo brings them back to it
    await t.js('secs=6'); await t.wait(300); await t.tap('.card[data-id=a1] .never_'); await t.wait(1200); const on = await ids(); await undo(); await t.wait(1200); out['the last one: on to the next section, and back'] = on === 'b1' && await ids() === 'a1' && await t.js(`document.querySelector('.topics [aria-selected=true]').dataset.id`) === 'a';
    // it didn't work
    await t.js('fail=1'); await t.wait(500); await t.tap('.card[data-id=a1] .never_'); await t.wait(1500); out['it failed: the card is back'] = await ids() === 'a1' && /card is back/.test(await toast()); await t.js('fail=0');
    await t.js('fail2=1'); await t.wait(2200); await t.tap('.card[data-id=a1] .never_'); await t.wait(1200); await undo(); await t.wait(900); out['the undo failed: it says so, and the card is gone'] = /still|dismissed/i.test(await toast()) && !(await ids()).includes('a1'); await t.js('fail2=0');
    // without buttons, opened, and on a desk
    await go(); await t.js(`document.querySelector('.topics button[data-id=b]').click()`); await t.wait(1000); await t.tap('.card[data-id=b1] .never_'); await t.wait(900); out['a question without answers of its own'] = await sent() === 'dismiss:b1';
    await go(); await t.tap('.card[data-id=a1] h2'); await t.wait(800); await t.tap('.sheet .never_'); await t.wait(1200); out['from the opened card'] = await sent() === 'dismiss:a1' && await ids() === 'a2,a3' && !await t.js(`document.querySelector('.sheet').classList.contains('show')`) && await toast() === 'Dismissed. Undo';
    await go(1440, 900); const big = `document.querySelector('.big[data-id=a1]')`; await t.js(`${big}.scrollIntoView()`); await t.wait(700); await t.js(`${big}.querySelector('.never_').click()`); await t.wait(900); const left = await t.js(`!${big}`); await undo(); await t.wait(900);
    out['on a desk'] = left && await t.js(`!!${big}`) && await sent() === 'dismiss:a1,revert:a1';
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page gone (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
