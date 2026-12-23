/* What each kind of card says and what it doesn't (OD-113 to OD-116): a status asks nothing, a session's name is its link and stands
 * once, no mark looks like something to tick, and nothing changes silently under somebody who reads it. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const long = 'Lending desk: who may borrow what, and for how long this winter', src = {kind: 'session', ref: 's1@SJC', label: long}, at = '2026-12-22T21:30:00Z';
const L = (text, ...refs) => ({text, refs: refs.map(([label, href]) => ({label, href}))});
const status = {where: 'The desk is ready for Saturday.', about: 'Members can borrow and return without a volunteer. What is missing is the rule for late returns, which two people are still trying out.', at, seen_at: at,
  changed: [L('Returns are scanned at the door.', ['Van', '/session/s2@SJC']), L('The lamp is fixed.', ['See the question', '/summary']), L('Labels are on every tool.', ['A note', '/graph/a'], ['Van', '/session/s2@SJC'])],
  risks: [L('The scanner fails in the cold.'), L('One key is lost.')], next: [L('Print the letters.'), L('Open on Sunday.'), L('Buy a second scanner.')], decided: []};
const ask = {id: 'q1', ask: 'Should late tools be blocked?', why: 'w', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}]};
const work = {state: 'working', title: 'Turning the block on', at, steps: [{text: 'Add the check', state: 'done'}, {text: 'Tell the volunteers', state: 'active'}, {text: 'Watch it for a week', state: 'next'}]};
const answered = {...ask, id: 'q2', answer: {option: 'y', label: 'Yes', text: 'Yes', at, work}}, sent = {...ask, id: 'q3', answer: {option: 'y', label: 'Yes', text: 'Yes', at, work: {state: 'queued', title: 'Sent', steps: [{text: 'One', state: 'next'}]}}};
const state = bare => ({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: at, messages: [],
  overview: {where: 'The library opens on Saturday.', at, aim: '', now: [{text: 'Scanning the returns', topic: 'a', detail: 'A paragraph.', refs: [{label: 'See the question', href: '/summary'}, {label: long, href: '/session/s1@SJC'}, {label: 'A design', href: '/design/d'}], session: {ref: 's1@SJC', label: long}}], done: [], next: [], run: {state: 'idle', why: ''}},
  topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, run: {state: 'idle', why: ''}, status: bare ? {...status, about: undefined, changed: [], risks: [], next: []} : status, asks: [ask, answered, sent]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url === '/bare')) + ';window.sent=[];window.SUMMARY_TRANSPORT={status:m=>(sent.push(m),Promise.resolve({started:true}))}</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-cards-' + process.pid);
  const $ = s => `document.querySelector('${s}')`, S = `.big[data-id="status:a"]`;
  const next = f => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.generated_at='2026-12-22T22:00:30Z';(${f})(s.orgs[0]);SUMMARY_VIEW.replace(s)})()`);
  const glowing = s => t.js(`[...document.querySelectorAll('${s} .glow')].map(e=>e.textContent.trim())`);
  try {
    for (const [w, h] of [[1440, 900], [1280, 720]]) {
      await t.go(url, w, h); const k = w + ': ', c = await t.js(`(c=>({text:c.innerText,links:[...c.querySelectorAll('.l a,.low a')].map(a=>[a.textContent,a.getAttribute('href'),a.getAttribute('aria-label')]),r:(r=>r.scrollHeight<=r.clientHeight+1)(c.querySelector('.r')),l:(l=>l.scrollHeight<=l.clientHeight+1)(c.querySelector('.l')),
        heads:[...c.querySelectorAll('.r h3')].map(x=>x.textContent),n:[...c.querySelectorAll('.r .lines')].map(u=>[...u.querySelectorAll('li')].filter(x=>x.offsetHeight).length),hint:c.querySelector('.tx').dataset.hint,high:c.querySelector('.to_ .sess').offsetHeight}))(${$(S)})`);
      out[k + 'a status asks nothing'] = !/Asked by|Update this|See the question/.test(c.text);
      out[k + 'the name once, a link, cut at a word'] = c.links.length === 1 && c.links[0][1] === '/session/s1@SJC' && c.links[0][0] === 'Lending desk: who may borrow what, and for\u2026' && c.links[0][2].endsWith(long) && c.hint.startsWith('Ask Lending desk') && c.high >= 44;
      out[k + 'one time'] = (c.text.match(/ago|just now/g) || []).length === 1; out[k + 'whole lines'] = c.r && c.l;
      out[k + 'risk before next, and shortened last'] = c.heads.join() === 'Since you looked,At risk,Next' && (c.n.join() === '3,2,3' || c.n[1] >= c.n[2]) && c.n.every(x => x > 0);
    }
    await t.go(url + 'bare', 1440, 900); out.shrinksToWhatItHolds = await t.js(`${$(S)}.offsetHeight<innerHeight*.6`);
    await t.go(url, 1440, 900);
    // an opened line: its session's name is the link, nothing leads back to this page, nothing names it twice
    await t.js(`${$('.first .deed')}.click()`); await t.wait(400);
    const line = await t.js(`(r=>({text:r.innerText,links:[...r.querySelectorAll('a')].map(a=>a.textContent)}))(${$('.item')})`);
    out.lineNamesItsSessionOnce = line.links.length === 2 && line.links[0].startsWith('Lending desk') && line.links[1] === 'A design' && !/talking to|Open the session|See the question/.test(line.text);
    // steps: a heading, a check, a turning ring, a dash; nothing round and empty
    const marks = await t.js(`[...document.querySelectorAll('.big[data-id=q2] .st li svg')].map(s=>s.innerHTML)`);
    out.stepsAreNoCheckboxes = /What happens now/.test(await t.js(`${$('.big[data-id=q2]')}.innerText`)) && /<path/.test(marks[0]) && /spin/.test(marks[1]) && /<path/.test(marks[2]) && !/<circle/.test(marks[2]);
    out.noEmptyRingForSent = await t.js(`!/<circle/.test(${$('.topics [data-id=q3]')}.innerHTML)`);
    await t.js(`${$('.item .up')}.click()`); await t.wait(1100);
    // what arrives glows once, in the card that was there; the words say when
    await next(`o=>{o.topics[0].status={...o.topics[0].status,at:'2026-12-22T22:00:20Z',changed:[{text:'The door opens by itself.',refs:[]},...o.topics[0].status.changed.slice(0,2)]};o.overview.at='2026-12-22T22:00:20Z';o.overview.now[0].text='Scanning the last returns'}`); await t.wait(200);
    const g = await glowing(S), g1 = await glowing('.first'); out.newLinesGlow = g.some(x => x.startsWith('The door opens')) && !g.some(x => /Returns are scanned|One key/.test(x)); out.soDoesTheOverview = g1.includes('Scanning the last returns');
    out.saysWhen = /Updated just now/.test(await t.js(`${$(S)}.innerText`)); await t.wait(2300); out.onlyOnce = (await glowing('')).length === 0;
    await t.js(`SUMMARY_VIEW.work('q2',{update:{headline:'The check is on at the desk.',detail:'It has run since noon.',at:'${at}'}})`); await t.wait(80); out.aReportGlows = (await glowing('.big[data-id=q2]')).includes('The check is on at the desk.');

    // on a phone: read in full, asked to be written again, and the new one takes its place while it is read
    await t.go(url, 402, 874); out.phoneCard = await t.js(`(c=>c.dataset.id==='status:a'&&!c.querySelector('a.who')&&/Members can borrow/.test(c.innerText)&&/Updated 30 minutes ago/.test(c.innerText))(${$('.card')})`);
    await t.tap('.topics [data-id=a]'); await t.wait(500);       // the summary of everything is the first card; its section shows this one
    await t.tap('.card h2'); await t.wait(800);
    out.noJobOnTheCard = !/written again/i.test(await t.js(`${$('.card')}.innerText`)); await t.js(`[...document.querySelectorAll('.sheet .plain')].find(b=>/Have this written again/.test(b.textContent)).click()`); await t.wait(80);
    out.oldTextStays = await t.js('sent.length') === 1 && /The desk is ready/.test(await t.js(`${$('.sheet')}.innerText`)) && /Being written again/.test(await t.js(`${$('.sheet')}.innerText`));
    await next(`o=>{o.topics[0].run={state:'idle',why:'x'};o.topics[0].status={...o.topics[0].status,at:'2026-12-22T22:00:20Z',where:'The desk is open.'}}`); await t.wait(700);
    out.newTextInPlace = await t.js(`(s=>s.classList.contains('open')&&/The desk is open/.test(s.innerText)&&/Updated just now/.test(s.innerText)&&s.querySelector('h2').classList.contains('glow'))(${$('.sheet')})`);
    await t.send('Emulation.setEmulatedMedia', {features: [{name: 'prefers-reduced-motion', value: 'reduce'}]});
    await next(`o=>{o.topics[0].status={...o.topics[0].status,at:'2026-12-22T22:00:25Z',where:'The desk is shut.'}}`); await t.wait(700); out.calmHasOnlyTheWords = await t.js(`/The desk is shut/.test(${$('.sheet')}.innerText)`) && (await t.js(`document.querySelectorAll('.glow').length`)) === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page cards (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
