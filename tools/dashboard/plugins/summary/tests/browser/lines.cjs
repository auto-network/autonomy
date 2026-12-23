/* A line of the overview opens on a phone (auto-4e7fj), with real touches: the served page over an invented library. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').without('dictate.js');
const at = m => `2026-12-22T22:${String(m).padStart(2, '0')}:00Z`, who = (ref, label) => ({kind: 'session', ref, label});
const line = (text, m, topic, more) => ({text, at: m == null ? undefined : at(m), topic, ...more}), story = 'Every tool gets a label with its number, so a return is one scan at the desk. Two shelves are left, and then the paper list can go.';
const work = {id: 'w1', ask: 'Should the drills be sorted by size?', why: 'w', default: 'y', detail: [], ref: who('s3@alpha', 'Yard crew'), options: [{id: 'y', label: 'Yes', then: {title: 'Sorting the drills', steps: []}}],
  answer: {option: 'y', label: 'Yes', at: at(10), work: {state: 'working', at: at(20), title: 'Sorting the drills', steps: [{text: 'Take them down', state: 'done'}, {text: 'Put them back by size', state: 'active'}], update: {headline: 'Half of the drills hang by size.', detail: 'The big ones first.', at: at(20)}}}};
const overview = {where: 'The lending desk works, and members get their letters by themselves.', at: at(41), aim: 'Tools for everybody in the street.',
  now: [line('Scanning the returns from real labels', 30, 'a', {detail: story, session: who('s1@alpha', 'Returns desk'), refs: [{label: 'See the list', href: '/graph/abc'}]}), line('Sorting the drills by size', 25, 'b', {detail: 'Half of them hang already.', session: who('s3@alpha', 'Yard crew')})],
  done: ['Late tools are not lent any more', 'Letters go out by themselves', 'Drills are labelled', 'A map of the shelves'].map((x, i) => line(x, 20 - i, 'b', {detail: story, session: who('s9@alpha', 'Letters')})), waiting: [], next: [line('Nobody has started the opening hours', null, 'c')]};
const topics = [{id: 'a', asks: []}, {id: 'b', asks: [work]}, {id: 'c', asks: []}].map(t => ({label: 'Section ' + t.id, title: 'Section ' + t.id, now: '', source: t.id === 'c' ? null : who('s9@alpha', 'Letters'), status: {where: 'The desk is open.', at: at(40), changed: [], next: [], risks: [], decided: []}, ...t}));
const said = {id: 'msg:1', place: {kind: 'line', ref: 'b', about: 'Letters go out by themselves'}, to: who('s9@alpha', 'Letters'), text: 'In two languages?', at: at(35), state: 'replied', reply: {text: 'Yes, since this morning.', at: at(38)}, updated_at: at(38), seen_at: null};
/* without an overview of its own the lines come out of the sections' statuses and the cards */
const plain = {where: overview.where, at: at(41)}, two = ['The letters are printed in color', 'The letters have a number'];
const server = http.createServer((q, r) => { const kind = q.url.slice(1); r.setHeader('Content-Type', 'text/html; charset=utf-8');
  if (kind.startsWith('back=')) { r.end('<!doctype html><meta name="viewport" content="width=device-width"><style>*{margin:0}</style><script>window.SUMMARY_VIEW=1;window.FRONT_PAGE_PLACE=' + decodeURIComponent(kind.slice(5).replace('&plain', '')) + '</script><iframe id="f" src="/' + (kind.endsWith('&plain') ? 'plain' : 'all') + '" style="border:0;width:100vw;height:100vh"></iframe>'); return; }
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: at(45), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: at(41), messages: kind === 'said' ? [said] : kind === 'plain' ? [{...said, id: 'msg:2', place: {kind: 'line', ref: 'b', about: 'Sorting the drills'}, text: 'Mind the small ones', at: at(44), reply: null}] : [], topics: kind === 'plain' ? topics.map(t => t.id === 'b' ? {...t, status: {...t.status, changed: two.map(text => ({text}))}} : t) : topics, overview: kind === 'plain' ? plain : overview}]})
    + ';window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.SUMMARY_VOICE={attach:(b,o)=>{window.D=o.drafts}};window.SUMMARY_TRANSPORT={message:m=>(sent.push(m),Promise.resolve({delivered:true})),seen:()=>Promise.resolve({})};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-lines-' + process.pid);
  const TOP = `[...document.querySelectorAll('.stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0]`, IN = `document.querySelector('.card.over .in')`;
  const open = () => t.js(`document.querySelector('.sheet').classList.contains('show')`), top = () => t.js(`${TOP}.dataset.id`), title = () => t.js(`(document.querySelector('.body h2')||{}).textContent`), txt = s => t.js(`(document.querySelector('${s}')||{}).textContent`);
  const row = x => t.js(`(b=>{b.scrollIntoView({block:'center'});const r=b.getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})([...document.querySelectorAll('.card.over button.deed')].find(b=>b.querySelector('b').textContent===${JSON.stringify(x)}))`);
  const tap = async x => { const [px, py] = await row(x); await t.touch('touchStart', px, py); await t.wait(40); await t.touch('touchEnd'); };
  const [first, letters, drills] = [overview.now[0].text, 'Letters go out by themselves', overview.now[1].text];
  const shot = async n => { if (process.env.SHOTS) await t.shot(path.join(process.env.SHOTS, n + '.png')); };
  try {
    await t.go(url + 'all', 402, 874);
    out['a line with nothing behind it is only read'] = await t.js(`[...document.querySelectorAll('.card.over .deed')].filter(d=>d.tagName!=='BUTTON').map(d=>d.querySelector('b').textContent).join()`) === overview.next[0].text;
    out['every line is big enough for a thumb'] = await t.js(`[...document.querySelectorAll('.card.over button.deed')].every(b=>b.offsetHeight>=44)`);
    await shot('line-card');
    // a drag that starts on a line reads on or swipes, and opens nothing
    let p = await row(first); await t.drag(p, [3, -140], 200); await t.wait(600); out['a drag up from a line reads on'] = !await open() && await top() === 'org:o';
    p = await row(first); await t.drag(p, [-40, 2], 200, {still: true}); await t.wait(700); out['a short drag from a line opens nothing'] = !await open() && await top() === 'org:o';
    // it grows from where it stands
    await t.go(url + 'all', 375, 602); await row(letters); const y = await t.js(`${IN}.scrollTop`);
    const grow = await t.js(`(()=>{const b=[...document.querySelectorAll('.card.over button.deed')].find(b=>b.querySelector('b').textContent===${JSON.stringify(letters)}),r=b.querySelector('b').getBoundingClientRect();b.click();const q=document.querySelector('.body h2').getBoundingClientRect();return [q.left-r.left,q.top-r.top].map(Math.abs).map(Math.round)})()`);
    out['its words start on its words'] = grow[0] <= 2 && grow[1] <= 6 || JSON.stringify(grow); await t.wait(900);
    out['it opens'] = await open() && await title() === letters; await t.tap('.body h2'); await t.wait(900);
    out['one tap back, and the card is where it was'] = !await open() && await top() === 'org:o' && Math.abs(await t.js(`${IN}.scrollTop`) - y) <= 1;
    // what it says
    await t.go(url + 'all', 402, 874);
    await tap(first); await t.wait(900); await shot('line-open');
    out['a tap opens it'] = await open() && await title() === first && await txt('.body .story') === story; out['when, and who'] = await txt('.body .meta') === 'Under way' + 'Returns desk' && await t.js(`document.querySelector('.body .meta .sess').getAttribute('href')`) === '/session/s1@alpha' || await txt('.body .meta');
    out['its links'] = await txt('.body .go2') === 'See the list'; out['no second way back, no second box'] = await t.js(`!document.querySelector('.body .up')&&document.querySelectorAll('.sheet .ed').length===1&&!!document.querySelector('.foot .ed')`);
    out['nothing is wider than the page'] = await t.js(`document.querySelector('.scroll').scrollWidth<=innerWidth&&document.documentElement.scrollWidth<=innerWidth`);
    // words left in the box are still there; what is sent goes to its session and shows under it
    const type = x => t.js(`(()=>{const e=document.querySelector('.foot .tx');e.focus();document.execCommand('insertText',false,${JSON.stringify(x)})})()`), box = () => t.js(`document.querySelector('.foot .tx').textContent`);
    await type('Which shelves?'); await t.tap('.body h2'); await t.wait(900); await tap(first); await t.wait(900); out['words not sent yet are kept'] = await box() === 'Which shelves?';
    await t.js(`document.querySelector('.foot .send').click()`); await t.wait(500);
    out['it goes to the session behind it'] = JSON.stringify(await t.js('sent')) === JSON.stringify([{to: {kind: 'session', ref: 's1@alpha'}, text: 'Which shelves?', topic: 'a', about: first, inside: true, org: 'o'}]) || JSON.stringify(await t.js('sent'));
    out['and shows where it was written'] = await txt('.body .th .me') === 'Which shelves?' && (await txt('.body .th .st_')).startsWith('Delivered to Returns desk') && await box() === ''; await shot('line-sent');
    await t.js(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))`); await t.wait(900); out['Escape closes it'] = !await open();
    // work with a card of its own
    await tap(drills); await t.wait(900); out['work with a card shows its report and steps'] = await txt('.body .news .head') === work.answer.work.update.headline && await t.js(`document.querySelectorAll('.body .st li').length`) === 2; await shot('line-work');
    await t.js(`[...document.querySelectorAll('.body .go2 button')].find(b=>b.textContent==='Open its card').click()`); await t.wait(1300); out['and leads to it'] = !await open() && await top() === 'w1' && await t.js(`document.querySelector('.topics [aria-selected=true]').dataset.id`) === 'b';
    out['its card opens as itself, with its conversation'] = (await t.js(`${TOP}.querySelector('.in').click()`), await t.wait(900), !await open() && await t.js(`document.querySelector('.ct').getAttribute('aria-label').startsWith('About: ')`)); await t.js(`document.querySelector('.ct-back').click()`); await t.wait(400);
    // a reply
    await t.go(url + 'said', 402, 874); await t.js(`SUMMARY_NEXT('new')`); await t.wait(1000); out['a new reply leads to its line'] = await open() && await title() === letters && await txt('.body .th .you p') === said.reply.text; await shot('line-reply');
    // coming back
    await t.go(url + 'back=' + encodeURIComponent(JSON.stringify({org: 'o', topic: 'a', card: 'org:o', open: true, line: first, at: [0]})), 402, 874); const W = `document.getElementById('f').contentWindow`; for (let i = 0; i < 60 && !await t.js(`!!${W}.SUMMARY_VIEW`); i++) await t.wait(50); await t.wait(600);
    out['coming back to an open line'] = await t.js(`${W}.document.querySelector('.sheet').classList.contains('show')&&${W}.document.querySelector('.body h2').textContent===${JSON.stringify(first)}&&${W}.SUMMARY_VIEW.place().line===${JSON.stringify(first)}&&!${W}.bad.length`);
    await t.go(url + 'back=' + encodeURIComponent(JSON.stringify({org: 'o', topic: 'a', card: 'org:o', open: true, line: 'A line that is gone', at: [0]})), 402, 874); for (let i = 0; i < 60 && !await t.js(`!!${W}.SUMMARY_VIEW`); i++) await t.wait(50); await t.wait(600);
    out['a line that is gone: the overview'] = await t.js(`!${W}.document.querySelector('.sheet').classList.contains('show')&&${W}.SUMMARY_VIEW.place().card==='org:o'&&!${W}.bad.length`);
    // two lines of one status are two: their words, and which of them was open
    await t.go(url + 'plain', 402, 874); const shut = async () => { await t.tap('.body h2'); await t.wait(900); }, see = async x => { await tap(x); await t.wait(900); return box(); };
    await see(two[1]); await type('Which color?'); const place = await t.js('SUMMARY_VIEW.place()'); await shut();
    out['a line\u2019s words are not in its neighbour'] = await see(two[0]) === '' && await title() === two[0]; await shut(); out['but in itself'] = await see(two[1]) === 'Which color?'; await shut();
    await t.js(`D['i:o/status:b']='Kept from before'`); out['words kept the old way are found, once'] = await see(two[0]) === 'Kept from before' && !await t.js(`D['i:o/status:b']`); await shut();
    const name = await t.js(`[...document.querySelectorAll('.card.over button.deed b')].map(b=>b.textContent).find(x=>/drills/.test(x))`); await t.js(`D['sent ${Date.parse(at(44))}.1 i:o/w1']='Mind the small ones'`); out['what did arrive does not come back into the box'] = name === 'Sorting the drills' && await see(name) === '' || name;
    await t.go(url + 'back=' + encodeURIComponent(JSON.stringify(place)) + '&plain', 402, 874); for (let i = 0; i < 60 && !await t.js(`!!${W}.SUMMARY_VIEW`); i++) await t.wait(50); await t.wait(600); out['coming back opens the same of the two'] = await t.js(`${W}.document.querySelector('.sheet').classList.contains('show')&&${W}.document.querySelector('.body h2').textContent`) === two[1];
    await t.go(url + 'all', 375, 602); await tap(first); await t.wait(900); out['a small phone'] = await open() && await t.js(`document.querySelector('.scroll').scrollWidth<=innerWidth&&document.querySelector('.foot .ed').getBoundingClientRect().bottom<=innerHeight`); out['no errors'] = await t.js('bad.join()') === '';
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS a line of the overview on a phone (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
