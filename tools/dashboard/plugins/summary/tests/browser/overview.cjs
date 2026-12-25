/* The organization's opening card on a big screen: what waits for the person opens its question, one time is shown, and every line
 * is whole at the sizes people have. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const {page, inOrder} = require('./served.cjs');
const src = {kind: 'session', ref: 's@a'}, at = '2026-12-22T21:40:00Z';
const ask = id => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const lines = (what, n) => Array.from({length: n}, (_, i) => ({text: what + ' ' + i + ', said in as many words as it takes', topic: 'a', refs: [], detail: 'A light paragraph.', at}));
function state(kind) {
  const old = kind === 'old', overview = {where: 'The desk can lend tools on Saturday; nobody has started on the returns, and two rules are undecided.', aim: '', at,
    run: kind === 'again' ? {state: 'idle', why: ''} : {state: 'idle', why: 'Written 19 minutes ago'},
    now: lines('Under way', 4), done: lines('Finished', 5), next: lines('Next', 3),
    ...(old ? {} : {waiting: [{...lines('The rule goes in once you choose', 1)[0], ask: 'q2'}, {...lines('Already answered', 1)[0], ask: 'q3'}, {...lines('Gone from the page', 1)[0], ask: 'q9'}]})};
  return {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: at, messages: [], overview,
    topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [...(kind === 'press' ? [{...ask('q2'), asked_at: at, needed_by: new Date(Date.now() + 3 * 36e5).toISOString(), holds_up: 'Saturday\u2019s workshop can\u2019t be announced.'}, ask('q1')] : [ask('q1'), ask('q2')]),
      {...ask('q3'), answer: {option: 'y', label: 'Yes', text: 'Yes', at, work: {state: 'done', title: 'It is set', quiet: true, steps: []}}}]}]}]};
}
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(inOrder(state(q.url.slice(1)))) + ';window.sent=[];window.SUMMARY_TRANSPORT={overview:m=>(sent.push(m),Promise.resolve({started:true}))}</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {};
  const t = await require('./touch.cjs').open('front-page-overview-' + process.pid);
  const shown = `(()=>{const r=document.querySelector('.first .r'),b=r.getBoundingClientRect(),l=document.querySelector('.first .l');return {groups:[...r.querySelectorAll('.grp')].map(g=>[g.querySelector('h3').textContent,[...g.querySelectorAll('.deed')].filter(d=>d.offsetHeight).length]),
    whole:r.scrollHeight<=r.clientHeight+1&&[...r.querySelectorAll('.deed')].every(d=>!d.offsetHeight||d.getBoundingClientRect().bottom<=b.bottom)&&l.scrollHeight<=l.clientHeight+1,text:document.querySelector('.first').innerText}})()`;
  try {
    for (const [w, h] of [[1440, 900], [1280, 720]]) {
      await t.go(url, w, h); const s = await t.js(shown), k = w + ': ';
      out[k + 'whole lines only'] = s.whole; out[k + 'every group keeps one'] = s.groups.length === 4 && s.groups.every(g => g[1] >= 1);
      out[k + 'in order'] = s.groups.map(g => g[0]).join() === 'Under way,Waiting for you,Finished,Next';
      out[k + 'only open questions wait'] = s.groups[1][1] === 1 && !/Already answered|Gone from/.test(s.text);
      out[k + 'one time'] = (s.text.match(/ago|just now/g) || []).length === 1 && /Updated 20 minutes ago/.test(s.text) && !/Update this/.test(s.text);
    }
    await t.js(`[...document.querySelectorAll('.first .deed')].find(d=>/once you choose/.test(d.textContent)).click()`); await t.wait(900);
    out.opensItsQuestion = await t.js(`document.querySelector('.big.at').dataset.id`) === 'q2';
    out.shapesTellThemApart = await t.js(`(()=>{const m=h=>[...document.querySelectorAll('.first .grp')].find(g=>g.querySelector('h3').textContent===h).querySelector('.pips svg').innerHTML,n=m('Under way'),w=m('Waiting for you'),x=m('Next');
      return /stroke-dasharray/.test(n)&&!/spin/.test(n)&&/fill="var\\(--needs/.test(w)&&!/<circle/.test(x)&&/<path/.test(x)})()`);
    out.asTodayWithoutAPressingOne = await t.js(`document.querySelector('.first .low').innerText`).then(x => /Answer 2 questions/.test(x));
    await t.go(url + 'press', 1440, 900); const low = await t.js(`document.querySelector('.first .low').innerText`);
    out.theSameButtonWithAPressingOne = low.startsWith('Answer 2 questions') && !/Question q2|more|See the/.test(low);
    out.button = await t.js(`(b=>b.offsetHeight>=48&&b.scrollWidth<=b.clientWidth)(document.querySelector('.first .low .opt.go'))`);
    await t.js(`document.querySelector('.first .low .opt.go').click()`); await t.wait(900); out.thePressingOneComesFirst = await t.js(`document.querySelector('.big.at').dataset.id`) === 'q2' && await t.js(`/Waiting on this, by [^S]*Saturday/.test(document.querySelector('.big.at').innerText)`);
    await t.go(url + 'press', 402, 874); out.onTheCard = await t.js(`document.querySelector('.card').dataset.id==='q2'&&/Waiting on this, by [^S]*Saturday/.test(document.querySelector('.card').innerText)`);
    const next = () => t.js(`[...document.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0].dataset.id`);
    out.onThePhoneAsWell = await t.js(`[...document.querySelectorAll('.need button')].map(b=>b.textContent+(b.offsetHeight>=48)).join()`) === 'Answer 2 questionstrue';
    await t.js(`document.querySelector('.need .opt').click()`); await t.wait(700); out.itComesFirstThere = await t.js(`(c=>c&&c.dataset.id)(document.elementFromPoint(innerWidth/2,300).closest('.card'))`) === 'q2';
    await t.go(url + 'press', 402, 874); await t.js('SUMMARY_NEXT()'); await t.wait(500); out.itIsNextAsWell = await next() === 'q2';
    await t.js('SUMMARY_NEXT()'); await t.wait(500); out.nextIsTheOther = await next() === 'q1';
    await t.js('SUMMARY_NEXT()'); await t.wait(500); out.andBackToThePressingOne = await next() === 'q2';
    await t.go(url + 'old', 1440, 900); out.olderStates = (await t.js(shown)).groups.map(g => g[0]).join() === 'Under way,Finished,Next';
    await t.go(url + 'again', 1440, 900); out.asksForNoJob = !/Update this|written again/.test((await t.js(shown)).text) && await t.js(`!document.querySelector('.first .by button')`);
    await t.go(url, 1440, 420); const tiny = await t.js(shown); out.oneEachThenItScrolls = tiny.groups.every(g => g[1] === 1);
    await t.go(url, 1440, 900); const more = await t.js(`document.querySelector('.first .more_').textContent`), before = await t.js(`[...document.querySelectorAll('.first .deed')].filter(d=>d.offsetHeight).length`);
    await t.js(`document.querySelector('.first .more_').click()`); await t.wait(60); out.theRestIsBehindMore = /^\d+ more$/.test(more) && await t.js(`[...document.querySelectorAll('.first .deed')].filter(d=>d.offsetHeight).length`) === before + parseInt(more) && await t.js(`!document.querySelector('.first .more_')`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page overview (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
