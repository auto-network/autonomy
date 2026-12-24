/* An open question nobody has confirmed lately (auto-slkwy, part 3): quiet words on it, after the live ones from the next visit on, and out of every
 * count: the section, the bubble, the icon, Next, the overview and the blue dots say one number. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page;
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, NOW = '2026-12-22T18:00:00', T = '2026-12-22T14:20:00', rc = (state, counts, since = T) => ({recheck: {state, since, counts}});
const ask = (id, x) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: src, asked_at: '2026-12-22T09:00:00Z', seen_at: null, updated_at: '2026-12-22T09:00:00Z', ...x, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}]});
const five = {live: {}, quiet: rc('silent', false), ended: rc('ended', false), kept: rc('kept', false), held: {holds_up: 'The van', ...rc('silent', true)}};
const topic = (id, asks) => ({id, label: 'Desk ' + id, title: 'Desk ' + id, now: '', source: src, asks});
const over = {where: 'The library opens on Saturday.', at: NOW, aim: '', now: [], done: [], next: [], waiting: [{text: 'Somebody waits for the shelf.', ask: 'quiet', topic: 'a'}], run: {state: 'idle', why: ''}};
const state = q => { const u = new URL(q, 'http://x'), top = u.searchParams.get('top'), only = u.searchParams.get('only'), seen = u.searchParams.has('seen') ? {seen_at: '2026-12-22T10:00:00Z'} : {};
  const names = only ? only.split(',') : Object.keys(five), asks = [...names.filter(n => n === top), ...names.filter(n => n !== top)].map(n => ask(n, {...five[n], ...seen}));
  return {version: 'x', generated_at: NOW, selected: {org: 'o', topic: top ? 'a' : 'b'}, orgs: [{id: 'o', name: 'Library', updated_at: NOW, messages: [], ...(u.searchParams.has('over') ? {overview: over} : {}), topics: [topic('a', asks), topic('b', [ask('b1')])]}]}; };
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url)) + `;window.sent=[];window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={answer:m=>{sent.push(['answer',m.ask]);return Promise.resolve({})},good:m=>{sent.push(['good',m.ask]);return Promise.resolve({status:'good'})},dismiss:m=>{sent.push(['dismiss',m.ask]);return Promise.resolve({status:'dismissed',undo_s:6})}}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-recheck-' + process.pid);
  const go = async (q, w = 402, h = 874) => { await t.go(url + q, w, h); await t.wait(500); }, tab = async id => { await t.js(`document.querySelector('.topics button[data-id=${id}]').click()`); await t.wait(700); };
  const text = s => t.js(`(e=>e?e.innerText.replace(/\\u00a0/g,' '):'')(document.querySelector('${s}'))`), front = () => t.js(`(c=>c&&c.dataset.id)([...document.querySelectorAll('.card')].find(c=>!c.inert))`);
  // on to the next card until this one is on top
  const flipTo = async id => { for (let i = 0; i < 6 && await front() !== id; i++) { await t.js(`document.querySelector('.card:not([inert])').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}))`); await t.wait(700); } };
  // the three places that say a number, and the dots of the section that are a question's
  const numbers = () => t.js(`(()=>{const b=document.querySelector('.topics button[data-id=a]'),o=document.querySelector('.orgs [aria-selected=true]'),n=l=>+(/(\\d+) question/.exec(l)||[0,0])[1],other=1;
    return [n(b.getAttribute('aria-label')),+(o.querySelector('sup')||{textContent:0}).textContent-other,SUMMARY_COUNTS().asks-other,[...b.querySelectorAll('.pips i')].filter(i=>i.style.getPropertyValue('--c')==='var(--needs)').length].join()})()`);
  const time = async at => (await t.js(`new Date('${at}').toLocaleTimeString([],{hour:'numeric',minute:'2-digit'})`)).replace(/\s/g, ' ');      // as this device writes it
  try {
    await go('?top=live'); const T20 = await time(T);
    for (const top of Object.keys(five)) for (const seen of ['', '&seen=1']) { await go('?top=' + top + seen); await flipTo(top); out[`${top} on top, ${seen ? 'seen' : 'unseen'}: one number`] = await front() === top && await numbers() === '2,2,2,2'; }
    const says = {live: ['', ''], quiet: ['May be out of date', 'The session that asked hasn’t confirmed this since ' + T20 + '.'], ended: ['May be out of date', 'The session that asked has ended.'], kept: ['Still open', 'The session still needs this. Nothing new since ' + T20 + '.'], held: ['The session that asked isn’t answering.', 'The session that asked hasn’t confirmed this since ' + T20 + '.']};
    for (const top of Object.keys(says)) { await go('?top=' + top); await flipTo(top); const on = await text('.card:not([inert]) .in > .by'); await t.tap('.card:not([inert]) h2'); await t.wait(700); out[top + ': its words'] = on === says[top][0] && await text('.sheet .by') === says[top][1]; }
    const days = {'2026-12-22T00:05:00': 'since ' + await time('2026-12-22T00:05:00'), '2026-12-21T23:50:00': 'since yesterday, ' + await time('2026-12-21T23:50:00'), '2026-12-20T09:00:00': 'since Sunday', '2026-12-16T09:00:00': 'since Wednesday', '2026-12-15T09:00:00': 'since 15 December'};
    await go('?top=quiet'); await flipTo('quiet'); await t.tap('.card:not([inert]) h2'); await t.wait(700);
    for (const [at, words] of Object.entries(days)) { await t.js(`(a=>{a.recheck.since='${at}';SUMMARY_VIEW.fresh(a)})(SUMMARY_VIEW.find('quiet').a)`); await t.wait(80);
      const raw = await t.js(`document.querySelector('.sheet .by').textContent`); out[words] = raw === 'The session that asked hasn’t confirmed this ' + words.replace(/ /g, '\u00a0') + '.'; }

    await go(''); await tab('a'); { const seen = []; for (let i = 0; i < 5; i++) { seen.push(await front()); await t.js(`document.querySelector('.card:not([inert])').dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}))`); await t.wait(700); } const got = seen.join(); out['a visit: after the questions that wait (' + got + ')'] = got === 'live,held,quiet,ended,kept'; }
    const later = f => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));(${f})(s.orgs[0].topics[0].asks);s.version='v'+Math.random();s.orgs[0].updated_at=new Date().toISOString();SUMMARY_VIEW.replace(s)})()`);
    await later(`l=>{l.find(a=>a.id==='live').recheck={state:'silent',since:'${T}',counts:false}}`); await t.wait(1500); out['on the screen it stays where it is, with its words'] = await front() === 'live' && /May be out of date/.test(await text('.card:not([inert])')) && await numbers() === '1,1,1,1';
    await tab('b'); await tab('a'); out['on the next visit it stands behind'] = await front() === 'held';

    await go('?over&only=quiet,ended,kept&top=quiet'); out['only such ones: no number'] = await numbers() === '0,0,0,0'; await t.js(`SUMMARY_NEXT('ask')`); await t.wait(900); out['Next passes them'] = await front() === 'b1';
    await tab('a'); out['they are still found'] = /quiet|ended|kept/.test(await front()); await t.js(`document.querySelector('.topics button[data-id="@"]').click()`); await t.wait(900); out['the overview says nothing of them'] = !/shelf|Question (quiet|ended|kept)/.test(await text('.card.over'));
    await go('?top=ended'); await flipTo('ended'); await t.wait(800); await t.tap('.card:not([inert]) .never_'); await t.wait(700); out['it can be dismissed as ever'] = await t.js('sent.join()') === 'good,ended'; await go('?top=quiet'); await flipTo('quiet'); await t.wait(800); await t.tap('.card:not([inert]) .opt'); await t.wait(700); out['and answered'] = await t.js('sent.join()') === 'answer,quiet';
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page recheck (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
