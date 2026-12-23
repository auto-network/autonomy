/* A section without a card says what is known (the operator, 2026-12-23: "It's totally dead. Needs a full refresh?"): who works there, where
 * it last stood, when more comes. Invented library, real touches. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const seam = fs.readFileSync(path.resolve(__dirname, '../../page/seam.js'), 'utf8');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const now = '2026-12-22T22:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'};
const last = {where: 'The desk is ready for Saturday.', at: '2026-12-22T19:00:00Z', changed: [{text: 'Returns are scanned at the door.', refs: []}], next: [{text: 'Print the letters.', refs: []}], risks: [], decided: []};
const until = m => new Date(Date.parse(now) + m * 6e4).toISOString();
const kinds = {busy: {working: 3, last, run: {state: 'idle', why: 'Written 40 minutes ago', until: until(17)}}, one: {working: 1, run: {state: 'idle', why: '', until: until(3)}}, still: {working: 0, last, run: {state: 'idle', why: ''}},
  first: {working: 0, run: {state: 'idle', why: ''}}, writing: {working: 2, last, run: {state: 'writing', why: ''}}, silent: {last, run: {state: 'idle', why: "Its work can't be read right now"}}, bare: {}, many: {working: 14}};
// every section empty, as in their picture: somebody works in one of them
const hollow = s => { const [a, b, c] = s.orgs[0].topics; delete b.status; b.working = 2; b.last = last; a.working = 0; return s; };
const state = (kind, more = {}) => ({version: 'x', generated_at: now, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: now, messages: [], ...more,
  topics: [{id: 'a', label: 'Desk', title: 'The lending desk', now: '', source: src, asks: [], ...kinds[kind]}, {id: 'b', label: 'Yard', title: 'Yard', now: '', source: src, asks: [], status: {...last, at: now}}, {id: 'c', label: 'Roof', title: 'Roof', now: '', source: src, asks: [], working: 0}]}]});
const old = {overview: {where: 'The library opens on Saturday.', at: '2026-12-22T19:00:00Z', now: [{text: 'Scanning', topic: 'b'}], done: [], next: []}};
const server = http.createServer((q, r) => { const [kind, o] = q.url.slice(1).split('+'); r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(kind === 'hollow' ? hollow(state('still')) : state(kind, o ? old : {})) + ';window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.SUMMARY_TRANSPORT={status:m=>(sent.push(m),Promise.resolve({started:true})),seen:m=>(sent.push(["seen",m]),Promise.resolve()),message:m=>(sent.push(m),Promise.resolve({delivered:true}))};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-empty-' + process.pid);
  const go = async (k, w = 402, h = 874) => { await t.go(url + k, w, h); await t.wait(300); if (w < 900) { await t.js(`(a=>{if(!a())document.querySelector('.topics .rest').click();a().click()})(()=>document.querySelector('.topics [data-id=a]'))`);      // where nobody works it is behind '2 quiet'
    await t.wait(500); } };
  const says = () => t.js(`[...document.querySelectorAll('.clear > *')].map(e=>e.textContent)`), same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const N = 'Nothing needs you', renew = (k, f = '') => t.js(`SUMMARY_VIEW.replace((s=>{${f};return s})(${JSON.stringify(state(k))}))`);
  try {
    await go('busy'); out.asInTheirPicture = same(await says(), [N, 'Three sessions are working here.', 'Where it stood 3 hours ago', 'The next status comes in about 20 minutes.']);
    out.tileTurns = await t.js(`(b=>!b.classList.contains('calm')&&!!b.querySelector('.spin'))(document.querySelector('.topics [data-id=a]'))`);
    out.reach = await t.js(`document.querySelector('.clear .rest_').offsetHeight>=44&&document.documentElement.scrollWidth<=innerWidth`);
    await t.tap('.clear .rest_'); await t.wait(900); out.opensTheLast = await t.js(`document.querySelector('.sheet').classList.contains('open')&&/ready for Saturday/.test(document.querySelector('.body h2').textContent)&&/scanned at the door/.test(document.querySelector('.body').textContent)&&!document.querySelector('.body .dismiss_')`);
    await t.tap('.body h2'); await t.wait(900); out.andBack = same((await says()).slice(0, 2), [N, 'Three sessions are working here.']) && await t.js(`!document.querySelector('.sheet').classList.contains('show')&&!document.querySelector('.stack .card')&&!sent.length`);
    await go('one'); out.one = same(await says(), [N, 'One session is working here.', 'The next status comes in a few minutes.']);
    await go('many'); out.many = (await says())[1] === '14 sessions are working here.';
    await go('still'); out.still = same(await says(), [N, 'Nothing is running here.', 'Where it stood 3 hours ago', 'Have this written again']); await t.js(`document.querySelector('.clear .plain').click()`); await t.wait(300); out.asks = same(await t.js('sent'), [{topic: 'a'}]);
    await go('first'); out.first = same(await says(), [N, 'Nothing is running here.', 'Have this written']);
    await go('writing'); out.writing = (await says()).at(-1) === 'Being written now.';
    await go('silent'); out.notGuessed = same(await says(), [N, 'Where it stood 3 hours ago', "Its work can't be read right now."]);
    await go('bare'); out.nothingKnown = same(await says(), [N]);
    for (const [w, h] of [[402, 874], [1440, 900]]) {
      await t.go(url + 'hollow', w, h); await t.wait(400); const k = 'all empty, ' + w + ': ';
      out[k + 'where they work has its tile'] = await t.js(`(b=>!!b&&!!b.offsetHeight&&!b.classList.contains('calm')&&!!b.querySelector('.spin'))(document.querySelector('.topics [data-id=b]'))`);
      await t.js(`document.querySelector('.topics [data-id=b]').click()`); await t.wait(900);
      out[k + 'and says so'] = await t.js(`/Two sessions are working here/.test((document.querySelector('.clear')||{}).textContent||'')||/Two sessions are working here/.test((document.querySelector('.big[data-id="quiet:b"]')||{}).textContent||'')`);
    }
    // unread answers in it: they do need them
    const answer = i => ({id: 'msg:' + i, place: {kind: 'section', ref: 'a'}, to: src, text: 'When?', at: last.at, updated_at: now, seen_at: null, state: 'replied', reply: {text: 'On Saturday.', at: now}});
    for (const [n, title] of [[1, 'An answer for you'], [3, 'Three answers for you']]) { await go('busy'); await renew('busy', `s.orgs[0].messages=${JSON.stringify(Array.from({length: n}, (_, i) => answer(i)))}`); await t.wait(1700);
      const dot = () => t.js(`!!document.querySelector('.topics [data-id=a] .pips .new')`);
      out[title] = same((await says()).slice(0, 2), [title, 'Three sessions are working here.']) && await dot();
      const box = () => t.js(`[...document.querySelectorAll('.clear,.clear > :not(h2)')].map(e=>e.getBoundingClientRect()).map(r=>[r.top,r.height].map(Math.round).join()).join(' ')`), was = await box();
      if (n === 3) { await t.js(`(e=>{e.focus();document.execCommand('insertText',false,'And')})(document.querySelector('.say .tx'))`); await t.wait(2600); out['not while they write'] = (await says())[0] === title; await t.js(`(e=>{e.textContent='';e.dispatchEvent(new Event('input',{bubbles:true}));e.blur()})(document.querySelector('.say .tx'))`); }
await t.wait(2600); const is = await box(); out[title + ', the box stands still'] = is === was || was + ' -> ' + is;
      // the panel shows one at a time, and only what was shown counts as read: the headline counts down with it
      for (const left of n === 3 ? ['Two answers for you', 'An answer for you', N] : [N]) { out[title + ', then: ' + left] = (await says())[0] === left && await dot() === (left !== N) || (await says())[0]; if (left !== N) { await t.tap('.say .th .rest_'); await t.wait(2600); } }
      out[title + ', told'] = (await t.js('sent')).filter(x => x[0] === 'seen').length === n; }
    // on the desk the same, and the line about the next status keeps its distance
    await go('busy', 1440, 900); await renew('busy', `s.orgs[0].messages=${JSON.stringify([answer(0)])}`); await t.wait(1700); const desk = () => t.js(`(c=>c?c.querySelector('h2.q').textContent:'')(document.querySelector('.big[data-id="said:a"],.big[data-id="quiet:a"]'))`);
    out.deskNamesIt = await desk() === 'An answer for you'; await t.js(`(c=>c&&c.scrollIntoView())(document.querySelector('.big[data-id="said:a"]'))`); await t.wait(3400); out.deskOnceRead = await desk() === 'Your messages';
    out.deskLine = await t.js(`(p=>parseFloat(getComputedStyle(p).fontSize)>=15.5&&p.getBoundingClientRect().top-p.previousElementSibling.getBoundingClientRect().bottom>=8)(document.querySelector('.big .next_'))`);
    // it fills by itself, not while they write
    await go('busy'); await t.js(`(e=>{e.focus();document.execCommand('insertText',false,'Wait')})(document.querySelector('.say .tx'))`); await renew('busy', `s.orgs[0].topics[0].status=${JSON.stringify({...last, at: now, where: 'The desk is open.'})};delete s.orgs[0].topics[0].last`); await t.wait(1700);
    out.waitsForTheirWords = await t.js(`!!document.querySelector('.clear')`); await t.js(`(e=>{e.textContent='';e.dispatchEvent(new Event('input',{bubbles:true}));e.blur()})(document.querySelector('.say .tx'))`); await t.wait(1700); out.thenFills = await t.js(`!document.querySelector('.clear')&&/The desk is open/.test(document.querySelector('.stack .card').textContent)`);
    // the overview: old news doesn't read like now
    await t.go(url + 'busy+old', 402, 874); await t.wait(300); out.oldFirst = await t.js(`(c=>c.querySelector('h2').nextElementSibling.textContent==='Updated 3 hours ago'&&c.querySelectorAll('.by').length===1)(document.querySelector('.card.over'))`);
    await go('busy', 1440, 900); await t.js(`document.querySelector('.topics [data-id=a]').click()`); await t.wait(900);
    out.wide = await t.js(`(c=>!!c&&/Three sessions are working here/.test(c.textContent)&&/Where it stood 3 hours ago/.test(c.textContent)&&/scanned at the door/.test(c.textContent)&&!c.querySelector('.rest_'))(document.querySelector('.big[data-id="quiet:a"]'))`);
    out.errors = await t.js('bad.length') === 0;
    // who is at work changes all the time: the page is drawn anew for it only where a section stands empty
    const shape = new Function(seam.slice(seam.indexOf('function shape(s)'), seam.indexOf('function works(s)')) + ';return shape')(), with_ = (i, n) => { const s = state('busy'); s.orgs[0].topics[i].working = n; return shape(s); };
    out.redrawsWhereEmpty = with_(0, 3) !== with_(0, 4); out.andNowhereElse = with_(1, 1) === with_(1, 5);
    await go('busy', 375, 667); out.small = await t.js(`document.querySelector('.clear').getBoundingClientRect().bottom<=document.querySelector('.say').getBoundingClientRect().top`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(out)); console.log('PASS an empty section (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
