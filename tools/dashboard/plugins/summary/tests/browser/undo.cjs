/* Undo after the Dismiss of a card (auto-cy7da), with real touches: a status, an answered card, what they asked for, two in a row, where the line stands, the last card of a section,
 * before the server has answered, and a page state from before that arrives in between. gone.cjs does the same for an open question. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const src = {kind: 'session', ref: 's1@alpha', label: 'Desk'}, D = '2026-12-22T21:00:00Z';
const card = (id, st) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y0', detail: [], ref: src, seen_at: '2026-12-22T21:30:00Z', updated_at: D, options: [{id: 'y0', label: 'Yes', then: {title: 'x', steps: []}}], ...(st ? {state: st, answer: {option: 'y0', label: 'Yes', text: 'Yes', at: D, work: {state: st, title: 'Doing ' + id, done_title: 'Did ' + id, steps: [], at: D}}} : {})});
const status = where => ({where, at: D, seen_at: D, changed: [], next: [], risks: [], decided: []}), wish = (id, state) => ({id, line: 'Wish ' + id, words: 'w', state, stands: 'Heard', at: D, since: D, ref: src});
const topic = (id, label, more) => ({id, label, title: label, now: '', source: src, asks: [], ...more});
const said = (n, min, reply) => ({id: 'msg:' + n, place: {kind: 'section', ref: 'c'}, to: src, text: 'Mine ' + n, at: `2026-12-22T21:${min}:00Z`, seen_at: '2026-12-22T21:59:00Z', state: 'replied', updated_at: `2026-12-22T21:${min}:30Z`, reply: {text: reply, at: `2026-12-22T21:${min}:30Z`}});
const state = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [said('m2', 50, 'The newer one.'), said('m1', 40, 'The older one.')], topics: [
  topic('a', 'Desk', {status: status('The desk is open.'), asked: {at: 'k1', open: [wish('o1', 'heard')], today: [wish('t1', 'live')], earlier: [wish('e1', 'live')]}, asks: [card('a1', 'working')]}), topic('b', 'Yard', {status: status('The yard is dry.')}), topic('c', 'Roof', {asks: [card('c1')]})]}]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + `;window.sent=[];window.bad=[];window.slow=[];addEventListener('error',e=>bad.push(e.message));
    const T=k=>m=>{sent.push([k,m]);const r={ok:true,status:k==='dismiss'?'dismissed':'put_back',...(k==='dismiss'?{undo_s:window.secs||6}:{})};return window.away?new Promise(ok=>slow.push(()=>ok(r))):window.fail===k?Promise.reject(new Error('HTTP 500')):Promise.resolve(r)};
    window.SUMMARY_TRANSPORT={dismiss:T('dismiss'),good:T('good'),putBack:T('putBack'),revert:T('revert'),dismissMessage:T('dismiss')}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-undo-' + process.pid);
  const ids = () => t.js(`[...document.querySelectorAll('.stack .card[data-id]')].filter(c=>c.style.opacity!=='0').sort((a,b)=>b.style.zIndex-a.style.zIndex).map(c=>c.dataset.id).join()`), sent = () => t.js('sent');
  const lines = () => t.js(`[...document.querySelectorAll('.toast.on')].map(e=>{const b=e.querySelector('button'),r=e.getBoundingClientRect(),k=b&&b.getBoundingClientRect();return {t:e.innerText.replace(/\\s+/g,' ').trim(),y:Math.round(r.top),x:Math.round(r.left),h:k?k.height:0,w:k?k.width:0}})`);
  const until = async (e, ms = 2500) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(30)) if (await t.js(`(()=>{try{return !!(${e})}catch(_){return false}})()`)) return true; return false; };
  const mark = (id, sel) => t.js(`(()=>{document.querySelectorAll('[data-hit]').forEach(e=>e.removeAttribute('data-hit'));const e=${sel};e.scrollIntoView({block:'nearest'});e.setAttribute('data-hit','1')})()`);
  const bye = async id => { await mark(id, `[...document.querySelectorAll('.stack .card[data-id="${id}"] button')].find(b=>b.textContent==='Good for now')`); await t.tap('[data-hit]'); };
  const undo = async (n = 0) => { await mark('', `document.querySelectorAll('.toast.on button')[${n}]`); await t.tap('[data-hit]'); };
  const state_ = f => t.js(`(()=>{const s=JSON.parse(JSON.stringify(window.FIXTURE));s.version='y'+Math.random();s.orgs[0].updated_at=new Date().toISOString();(${f})(s.orgs[0]);SUMMARY_VIEW.replace(s)})()`);
  // the page opens on the section with a question; these are about the first one
  const go = async (w = 390, h = 844) => { await t.go(url, w, h); await t.wait(500); await t.js(`(b=>b&&b.click())(document.querySelector('.topics button[data-id=a]:not([aria-selected=true])'))`); await t.wait(700); }, last = (l, k) => l.filter(x => x[0] === k).map(x => x[1]).pop();
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b), drop = {'status:a': `o=>{o.topics[0].status=null}`, 'asked:a': `o=>{o.topics[0].asked=null}`, a1: `o=>{o.topics[0].asks.shift()}`};
  const next = async () => { await t.drag([250, 300], [-170, 0], 160); await t.wait(450); };
  try {
    await go(); const all = await ids(), order = all.split(',');
    out['the invented page'] = same([...order].sort(), ['a1', 'asked:a', 'status:a']);
    // each kind in its turn: gone at once, Undo, and it is where it was, whatever state comes in between and after
    for (const [id, what] of [['status:a', {at: D}], ['a1', {at: D}], ['asked:a', {at: 'k1', with: ['o1', 't1', 'e1']}]]) {
      await go(); for (let i = order.indexOf(id); i > 0; i--) await next();
      const before = await ids(), words = await t.js(`document.querySelector('.card[data-id="${id}"]').innerText`); await bye(id); await t.wait(60); const [l] = await lines(); await t.wait(400);
      out[id + ': it leaves, with an Undo a finger can hit'] = before.startsWith(id) && !(await ids()).includes(id) && l && l.t === 'Good for now. Undo' && l.h >= 44 && l.w >= 44;
      await state_(drop[id]); await t.wait(1400); await undo();
      out[id + ': undone, it is back in its place'] = await until(`[...document.querySelectorAll('.stack .card')].some(c=>c.dataset.id==='${id}')`) && await ids() === before && await t.js(`document.querySelector('.card[data-id="${id}"]').innerText`) === words && (await lines()).length === 0;
      await state_(drop[id]); await t.wait(1500); out[id + ': a late state does not take it away'] = await ids() === before;
      const s = await sent(); out[id + ': the server is told which'] = same(s.map(x => x[0]), ['dismiss', 'putBack']) && same(last(s, 'putBack'), {ask: id, ...what});
    }
    // two in a row: the newer one takes the place, and the Undo of the first is over with it
    await go(); const [p, q] = order; await bye(p); await t.wait(900); const [one] = await lines(); await bye(q); await t.wait(500); const two = await lines();
    out['two in a row: one line, where the first was'] = two.length === 1 && two[0].y === one.y && two[0].t === 'Good for now. Undo';
    await undo(); await t.wait(600); out['its Undo is the second card\u2019s; the first stays away'] = !(await ids()).includes(p) && (await ids()).startsWith(q) && (await lines()).length === 0 && same((await sent()).map(x => [x[0], x[1].ask]), [['dismiss', p], ['dismiss', q], ['putBack', q]]);
    await go(); await bye(p); await t.wait(900); await t.js(`[...document.querySelectorAll('.stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex).map(c=>[...c.querySelectorAll('button')].find(b=>b.textContent==='Good for now')).find(b=>b&&b.closest('.card').dataset.id==='${q}').click()`); await until(`SUMMARY_VIEW&&sent.length===2`); await t.wait(330); const quick = await t.js(`(b=>{const n=sent.length;b.click();return sent.length===n})(document.querySelector('.toast.on button'))`); out['a press meant for the first undoes nothing'] = quick;
    // always right above the box, whatever stands there: cards of every height, and a reply over the box; it never climbs
    const ask = (id, n) => ({...card(id), options: ['Yes, please', 'No, never', 'Later', 'Ask me'].slice(0, n).map((label, i) => ({id: 'y' + i, label, then: {title: 'x', steps: []}}))}), wrong = [], reply = n => `o.messages=[{id:'msg:9',place:{kind:'card',ref:'p${n}'},to:o.topics[0].source,text:'The links',at:'${D}',state:'replied',updated_at:'${D}',seen_at:'${D}',reply:{text:'${'You are right, the second one sits higher than the first. '.repeat(3)}',at:'${D}'}}]`;
    const place = () => t.js(`(()=>{const l=document.querySelector('.toast.on').getBoundingClientRect(),b=[...document.querySelectorAll('.say .ed')].find(e=>e.offsetHeight).getBoundingClientRect(),h=document.querySelector('.say .th:not(.ghost_)');return [Math.round((b.top-l.bottom)*10)/10,Math.abs(l.left+l.width/2-innerWidth/2)<1,!!h&&h.getBoundingClientRect().height>60,Math.round(l.top)]})()`);
    for (const [w, h] of [[390, 844], [402, 874], [375, 667], [390, 500]]) for (const pile of [[2, 2, 3], [3, 4, 3], [2, 1, 2]]) for (const said_ of h === 500 ? [''] : ['', reply(1)]) { await go(w, h === 500 ? 844 : h); await state_(`o=>{Object.assign(o.topics[0],{status:null,asked:null,asks:${JSON.stringify(pile.map((n, i) => ask('p' + i, n)))}});${said_}}`); await until(`document.querySelectorAll('.stack .card[data-id^=p]').length>2`); await t.wait(700);
      if (h === 500) { await t.send('Emulation.setDeviceMetricsOverride', {width: w, height: h, deviceScaleFactor: 1, mobile: true}); await t.wait(500); }       // as with the keyboard up
      await t.js(`[...document.querySelectorAll('.stack .card[data-id=p0] button')].find(b=>b.textContent==='Good for now').click()`); await until(`document.querySelector('.toast.on')`); await t.wait(300); const a = await place(); await t.wait(900); const b = await place(); if (process.env.PICTURES && w === 402 && said_ && pile[1] === 2) await t.shot(process.env.PICTURES + '/notice.png');
      if (a[0] !== 8 || b[0] !== 8 || !a[1] || !!said_ !== b[2]) wrong.push([w, h, pile.join(''), !!said_, a, b]); }
    out['8 px above the box, always, and it stays there'] = wrong.length === 0; if (wrong.length) console.error(JSON.stringify(wrong));
    // before the server has answered: the Undo is there, and it goes right behind
    await go(); await t.js('away=true'); await bye(p); await t.wait(500); const early = await lines(); await undo(); await t.wait(500);
    out['no answer yet: undone all the same'] = early.length === 1 && await ids() === all && same((await sent()).map(x => x[0]), ['dismiss', 'putBack']); await t.js('away=false;slow.forEach(f=>f())'); await t.wait(500); out['and the late answer changes nothing'] = await ids() === all && (await lines()).length === 0;
    // the only card of a section, which goes with it
    await go(); await t.tap('.topics button[data-id=b]'); await t.wait(900); await bye('status:b'); await t.wait(900); const on = await ids(); await state_('o=>{o.topics.splice(1,1)}'); await t.wait(1400); await undo(); await t.wait(1200);
    out['the last of a section: both are back'] = !on.includes('status:b') && await ids() === 'status:b' && await t.js(`[...document.querySelectorAll('.topics button[data-id]')].map(b=>b.dataset.id).join()`) === 'a,b,c';
    // a message is no card: it goes, with the older ones, and nothing is said about it; only that it didn't work would be
    await go(); await t.tap('.topics button[data-id=c]'); await t.wait(900); const talk = () => t.js(`(document.querySelector('.say .th:not(.ghost_)')||{innerText:''}).innerText`), away = async () => { await mark('', `[...document.querySelectorAll('.say .th button')].find(b=>b.textContent==='Dismiss')`); await t.tap('[data-hit]'); }, had = await talk(); await away(); await t.wait(100); const none = await talk(), ml = await lines(); await t.wait(900);
    const ms = await sent(); out['messages: both gone, no line, no Undo'] = /newer one/.test(had) && none === '' && ml.length === 0 && (await lines()).length === 0 && same(ms.map(x => x[0]), ['dismiss']) && same(ms[0][1], {id: 'msg:m2', at: '2026-12-22T21:50:30Z', with: {'msg:m1': '2026-12-22T21:40:30Z'}});
    await go(); await t.tap('.topics button[data-id=c]'); await t.wait(900); await t.js(`fail='dismiss'`); await away(); await t.wait(600); const sad = await lines(); out['it did not work: both are back, and it says so'] = await talk() === had && sad.length === 1 && /It is back\.$/.test(sad[0].t) && sad[0].h === 0;
    // left alone, the line goes and the card stays away; it didn't work: the card stays away and it says so
    await go(); await t.js('secs=1'); await bye(p); await t.wait(1700); out['left alone it stays dismissed'] = (await lines()).length === 0 && !(await ids()).includes(p) && same((await sent()).map(x => x[0]), ['dismiss']);
    // the time runs out under the finger: the press is still the line's, never what lies under it; a moment later it is out of the way
    await go(); await t.js('secs=1'); await bye(p); await t.wait(300); const at = await t.js(`(r=>[r.left+r.width/2,r.bottom-4])(document.querySelector('.toast.on button').getBoundingClientRect())`), hit = () => t.js(`!!(document.elementFromPoint(${at}).closest('.toast'))`);
    await until(`!document.querySelector('.toast.on')`); const late_ = await hit(); await t.wait(1000); out['a press as the time runs out reaches nothing else'] = late_ && !await hit();
    await t.js(`secs=6;fail='putBack'`); await bye(q); await t.wait(500); await undo(); await t.wait(900); out['the Undo failed: it says so'] = /card is hidden/.test((await lines()).map(l => l.t).join()) && !(await ids()).includes(q);
    await go(); await t.js(`fail='dismiss'`); await bye(p); await t.wait(1200); out['the dismissal failed: the card is back, without an Undo'] = await ids() === all && /card is back/.test((await lines()).map(l => l.t).join()) && !(await t.js(`!!document.querySelector('.toast.on button')`));
    // a card that makes room by itself is nothing they tapped
    await go(); await t.js(`SUMMARY_VIEW.state().orgs[0].topics[0].asks.push(${JSON.stringify(card('a2', 'done'))},...['n1','n2','n3'].map(i=>({...${JSON.stringify(card('n'))},id:i,ask:'Question '+i+'?'})));SUMMARY_VIEW.work('a1',{})`); await t.wait(700); const made = await sent(); out['making room says nothing'] = same(made, [['dismiss', {ask: 'a2', at: D}]]) && (await lines()).length === 0;
    // less motion; and on a desk, where every card stands in its own place
    await go(); await t.send('Emulation.setEmulatedMedia', {features: [{name: 'prefers-reduced-motion', value: 'reduce'}]}); await bye(p); await t.wait(400); const calm = await lines(); await undo(); await t.wait(400); out['with less motion'] = calm.length === 1 && await ids() === all; await t.send('Emulation.setEmulatedMedia', {features: []});
    await go(1440, 900); const wall = () => t.js(`[...document.querySelectorAll('.wall .big[data-id]')].map(c=>c.dataset.id).join()`), w = await wall(), mid = w.split(',').find((x, i) => i > 1 && order.includes(x)); await t.js(`(c=>{c.scrollIntoView();[...c.querySelectorAll('button')].find(b=>b.textContent==='Good for now').click()})(document.querySelector('.wall .big[data-id="${mid}"]'))`); await t.wait(700); const off = await wall(); await t.js(`document.querySelector('.toast.on button').click()`); await t.wait(700);
    out['on a desk, between the same two'] = !off.includes(mid) && await wall() === w; out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page undo (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
