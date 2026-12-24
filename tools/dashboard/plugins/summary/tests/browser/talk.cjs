/* The session that answers for the organization (OD-117, OD-123): over the box stand one sentence of theirs and one of its own,
 * nothing earlier; new lines come in place while they type; and only the server says what the session does with a message. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page;
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, T = m => `2026-12-22T21:${String(m).padStart(2, '0')}:00Z`;
const ask = {id: 'q1', ask: 'Should late tools be blocked?', why: 'w', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}]};
const long = 'What about the big one? It is the one by the window, and it has been there for a while, so somebody should move it.';
const lines = [{id: 'say:s1/1', n: 1, who: 'them', text: 'Number one is done.', more: '', at: T(1)}, {id: 'msg:a', who: 'you', text: long, at: T(2), state: 'delivered'},
  {id: 'say:s1/2', n: 2, who: 'them', text: 'The big one is done.', more: 'It took a while, because the shelf had to be moved first.', at: T(3)}];
const written = {where: 'The desk is ready for Saturday, but the second table is still in the shed.', more: 'The drills are checked and the list of names is printed. What is missing is somebody who carries the table over, and a second key for the side door, which the shop has promised for Friday.',
  changed: [{text: 'The drills are checked, and the two old ones are gone.'}, {text: 'The list of names is printed and lies on the desk.'}], next: [], risks: [{text: 'The second key may come too late for the first visitors.'}], decided: [], at: '2026-12-22T21:00:00Z', seen_at: null};
const state = kind => ({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: T(1), messages: [],
  overview: {where: 'The library opens on Saturday.', at: T(1), aim: '', now: [], done: [], next: [], run: {state: 'idle', why: ''}},
  ...(kind === 'none' ? {} : {talk: {to: {ref: 's9@SJC', label: 'Lending desk'}, state: ['full', 'ended', 'away', 'working'].includes(kind) ? kind : kind === 'full-mine' ? 'full' : 'idle', seen_key: 'say:s9:overview', seen_at: null,
    lines: kind === 'silent' ? [] : kind.endsWith('mine') ? [...lines, {id: 'msg:z', who: 'you', text: 'And now?', at: T(30), state: 'delivered'}] : lines}}),
  topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, ...(kind === 'status' ? {status: written} : {}), asks: [ask]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url.slice(1))) + `;window.sent=[];window.seen=[];window.bad=[];addEventListener('error',e=>bad.push(e.message));
    window.SUMMARY_TRANSPORT={message:m=>window.failNext?(window.failNext=0,Promise.reject(1)):(sent.push(m),Promise.resolve({delivered:true,key:'k'+sent.length})),seen:m=>(seen.push(m),Promise.resolve())}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-talk-' + process.pid);
  const next = f => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.generated_at='2026-12-22T22:00:30Z';(${f})(s.orgs[0].talk);SUMMARY_VIEW.replace(s)})()`);
  const add = (n, text, extra = '') => `k=>{k.lines.push({id:'say:s1/x${n}',n:${n},who:'them',text:'${text}',more:'',at:'2026-12-22T21:5${n % 10}:00Z'});${extra}}`;
  const text = s => t.js(`(e=>e?e.innerText:'')(document.querySelector('${s}'))`), write = v => t.js(`(e=>{e.value=${JSON.stringify(v)};e.box.focus();e.box.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.say .ed'))`);
  const send = () => t.js(`document.querySelector('.say .send').click()`), value = () => t.js(`document.querySelector('.say .ed').value`);
  try {
    await t.go(url + 'x', 402, 874);
    const ex = await text('.say .ex');
    out['their last words, its line and what stands under it'] = /^You\s+What about the big one/.test(ex) && /The big one is done\.\s+It took a while/.test(ex);
    out['nothing earlier'] = !/Number one/.test(ex);
    out['their words are one line, however long'] = await t.js(`(e=>e.getBoundingClientRect().height<30&&e.scrollWidth>e.clientWidth)(document.querySelector('.ex .y span'))`);
    out['new is marked'] = await t.js(`!!document.querySelector('.ex .t i')`);
    out['the box names who reads it'] = await t.js(`document.querySelector('.say .tx').dataset.hint.replace(/^(Reply to|Message) /,'')`) === 'Lending desk';
    out['the card ends above it, and nothing scrolls'] = await t.js(`document.querySelector('.card').getBoundingClientRect().bottom<=document.querySelector('.ex').getBoundingClientRect().top+4&&document.documentElement.scrollHeight<=innerHeight`);
    out['the session opens by its name, and no speech mark leads there'] = await t.js(`(a=>a.getAttribute('href')==='/session/s9@SJC'&&a.textContent==='Lending desk'&&a.getBoundingClientRect().height>=44&&!document.querySelector('.ex svg'))(document.querySelector('.ex a'))`);
    await t.tap('.ex .t span'); await t.wait(500); out['a tap on the line opens no transcript'] = await t.js(`!document.querySelector('.sheet').classList.contains('show')`);
    await t.wait(2300); out['seen once'] = await t.js(`seen.length===1&&seen[0].ask==='say:s9:overview'&&seen[0].at==='${T(3)}'`);

    await write('Half a sent'); await next(add(6, 'The van is back.')); await t.wait(120);
    out['a line arrives while they type'] = /The van is back/.test(await text('.say .ex')) && !/The big one is done/.test(await text('.say .ex')) && await value() === 'Half a sent';
    await next(`k=>{k.lines=k.lines.slice(0,3)}`); await t.wait(100); out['never an older one'] = /The van is back/.test(await text('.say .ex'));
    await write('Good. And the key?'); await send(); await t.wait(120);
    const sent = await t.js('sent[0]'); out['it goes to the one who answers, once'] = sent.overview === true && sent.org === 'o' && sent.text === 'Good. And the key?' && !sent.ask && await t.js('sent.length') === 1;
    out['it shows at once, alone'] = /^You\s+Good\. And the key\?\s+Lending desk\s+Lending desk has it\.$/.test((await text('.say .ex')).trim()) && await value() === '';
    await next(`k=>{k.lines.push({id:'msg:k1',who:'you',text:'Good. And the key?',at:'2026-12-22T21:57:00Z',state:'delivered'});k.state='working'}`); await t.wait(100);
    out['busy is said'] = /It.s finishing something first\. Your message is in\./.test(await text('.say .ex'));
    await next(add(8, 'It is under the mat.', `k.state='idle'`)); await t.wait(100); out['its answer takes the place'] = /And the key\?\s+Lending desk\s+It is under the mat\.$/.test((await text('.say .ex')).trim());
    await t.js('failNext=1'); await write('Lost?'); await send(); await t.wait(150); out['a failed one stays in the box'] = await value() === 'Lost?' && !/Lost\?/.test(await text('.say .ex'));
    await t.js(`document.activeElement.blur()`); await t.wait(2700); await next(add(9, 'One more thing.')); await t.wait(200); out['it counts as one new thing'] = await t.js(`SUMMARY_COUNTS().fresh`) === 1;

    for (const [kind, words, box] of [['full', /can.t take in more right now\.\s*$/, false], ['full-mine', /can.t take in more right now\. Your message waits\./, false], ['ended', /has ended, so nobody reads/, false], ['away', /can.t be reached right now/, true], ['working', /Working on it/, true], ['mine', /Lending desk has it/, true]]) {
      await t.go(url + kind, 402, 874); out['it says: ' + kind] = words.test(await text('.say .ex')) && await t.js(`(b=>!b.hidden&&b.offsetHeight>0)(document.querySelector('.say .ed'))`) === box;
    }
    // a full status card gives way: it ends, with the pile's edges, above the exchange
    for (const [w, h] of [[402, 874], [402, 810], [402, 760], [375, 603]]) {
      await t.go(url + 'status', w, h); await t.wait(200);
      out['a status card ends above it at ' + w + 'x' + h] = await t.js(`document.querySelector('.card').dataset.id==='status:a'&&[...document.querySelectorAll('.card')].every(c=>c.getBoundingClientRect().bottom<=document.querySelector('.ex').getBoundingClientRect().top+1)&&document.documentElement.scrollHeight<=innerHeight`);
    }
    await t.go(url + 'x', 402, 874); await next(`k=>{k.lines.push({id:'msg:w',who:'you',text:'Hello?',at:'2026-12-22T21:58:00Z',state:'waiting'})}`); await t.wait(150); out['not delivered is said as that, no more'] = /Not delivered yet; it keeps trying\.$/.test((await text('.say .ex')).trim());
    await t.go(url + 'silent', 402, 874); out['nothing said yet: only the box'] = await t.js(`!document.querySelector('.ex')&&document.querySelector('.say .tx').dataset.hint.replace(/^(Reply to|Message) /,'')==='Lending desk'`);
await t.go(url + 'none', 402, 874); out['nobody answers: as before'] = await t.js(`!document.querySelector('.ex')&&document.querySelector('.say .ed').hidden&&/Answer the question/.test(document.querySelector('.say .need').textContent)`);
    // it belongs to the overview: its questions' button is on the card, a section has its own box, and words never cross over to somebody they weren't begun for
    await t.go(url + 'x', 402, 874); const seen_ = () => t.js(`(b=>({ex:!!document.querySelector('.say .ex'),hint:b.box.dataset.hint.replace(/^(Reply to|Message) /,''),value:b.value,hidden:b.hidden,need:[...document.querySelectorAll('.need')].filter(n=>n.offsetHeight).map(n=>!!n.closest('.card.over')).join()}))(document.querySelector('.say .ed'))`);
    let v = await seen_(); out['on the overview: the exchange, its box, and the button on the card'] = v.ex && v.hint === 'Lending desk' && v.need === 'true' && await t.js(`(b=>b.offsetHeight>=48&&b.contains(document.elementFromPoint(b.getBoundingClientRect().left+60,b.getBoundingClientRect().top+20)))(document.querySelector('.card.over .need .opt'))`);
    await write('For the one who answers'); await t.js(`document.activeElement.blur()`); await t.js(`document.querySelector('.topics button[data-id=a]').click()`); await t.wait(700);
    v = await seen_(); out['in a section: the words begun on the overview stay the overview\'s, and the box says so'] = !v.ex && !v.hidden && v.hint === 'Lending desk' && v.value === 'For the one who answers' && v.need === '' && await t.js(`document.querySelector('.whose_').textContent==='To Lending desk'&&document.querySelector('.say .ed').classList.contains('away_')`);
    await t.js(`document.querySelector('.whose_').click()`); await t.wait(700); v = await seen_(); out['its name leads back, and the words are there'] = v.ex && v.value === 'For the one who answers' && v.hint === 'Lending desk' && await t.js(`!document.querySelector('.whose_:not(.named_)')&&!document.querySelector('.say .ed').classList.contains('away_')`);
    await write(''); await t.js(`document.activeElement.blur();document.querySelector('.topics button[data-id=a]').click()`); await t.wait(700); v = await seen_(); out['with nothing begun a section has its own box, empty'] = !v.ex && v.hint === 'Desk' && v.value === '';
    await write('For the desk'); await send(); await t.wait(300); const m = await t.js('sent[sent.length-1]'); out['and it writes there'] = !m.overview && m.to.ref === 's1@SJC' && m.text === 'For the desk';
    await t.js(`document.activeElement.blur();document.querySelector('.topics .home').click()`); await t.wait(700); v = await seen_(); out['back on the overview: its box again'] = v.ex && v.value === '' && v.hint === 'Lending desk';
    await t.js(`document.querySelector('.card.over .need .opt').click()`); await t.wait(700); out['the button leads to the question'] = await t.js(`[...document.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0].dataset.id`) === 'q1' && !(await seen_()).ex;
    await next(add(6, 'The van is back.')); await t.wait(900); await t.js(`SUMMARY_NEXT('new')`); await t.wait(700); v = await seen_(); out['something new leads back to it'] = v.ex && /The van is back/.test(await text('.say .ex'));
    await t.go(url + 'x', 1440, 900); out['a desk: in the first card'] = /The big one is done/.test(await text('.first .low .ex')) && await t.js(`document.querySelector('.first .low .tx').dataset.hint.replace(/^(Reply to|Message) /,'')`) === 'Lending desk' && await t.js(`(l=>l.scrollHeight<=l.clientHeight+1)(document.querySelector('.first .l'))`);
    await next(add(6, 'The van is back.')); await t.wait(150); out['a desk: in place'] = /The van is back/.test(await text('.first .low .ex')) && await t.js(`document.querySelectorAll('.first .ed').length`) === 1;
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page talk (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
