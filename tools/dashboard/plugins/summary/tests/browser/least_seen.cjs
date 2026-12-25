/* The order of the cards: the one they haven't looked at for the longest time is on top, made anew when they come back and never while they look. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const ago = min => new Date(Date.now() - min * 6e4).toISOString().slice(0, 19) + 'Z';
const ask = (id, asked, looked, more) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], asked_at: ago(asked), updated_at: ago(asked), seen_at: ago(1), looked_at: looked ? ago(looked) : null,
  ref: {kind: 'session', ref: 's@a'}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}], ...more});
const soon = h => new Date(Date.now() + h * 36e5).toISOString().slice(0, 19) + 'Z';
const topic = (id, asks) => ({id, label: 'Section ' + id, title: 'Section ' + id, now: '', source: {kind: 'session', ref: 's@a'}, asks});
const at_work = (id, asked, looked, state, said) => ask(id, asked, looked, {answer: {option: 'y', label: 'Yes', text: 'Yes', at: ago(asked - 1), work: {state, title: 'Doing it', done_title: 'It is done', steps: ['One', 'Two'], step: 1, at: ago(said)}}});
const WORLDS = {
  works: () => [topic('a', [at_work('w1', 900, 90, 'working', 2), at_work('w2', 900, 80, 'working', 3), at_work('w3', 900, 70, 'working', 4), ask('old', 2000, 400)])],
  finished: () => [topic('a', [at_work('w1', 900, 90, 'working', 2), at_work('w2', 900, 80, 'done', 30), ask('old', 2000, 400)])],
  piles: () => [topic('a', [ask('a1', 900, 5), ask('a2', 900, 50), ask('a3', 900, 500)]),
    topic('b', [ask('b1', 900, 40), ask('b2', 900, 700), ask('b3', 80, 0), ask('b4', 60, 0)])],
  presses: () => [topic('a', [ask('a1', 900, 500), ask('a2', 900, 5, {holds_up: 'The desk can’t open', needed_by: soon(3)}), ask('a3', 900, 2, {holds_up: 'The paint', needed_by: soon(60)})])],
};
const outer = (world, opens, place) => `<!doctype html><meta name="viewport" content="width=device-width"><style>*{margin:0}</style><script>window.FRONT_PAGE_OPENS=${JSON.stringify(opens)};window.FRONT_PAGE_PLACE=${JSON.stringify(place)}</script><iframe id="f" src="/${world}" style="border:0;width:100vw;height:100vh"></iframe>`;
const html = (world, gone) => '<!doctype html><meta name="viewport" content="width=device-width"><script>' + (gone === null ? '' : `localStorage.setItem('sv.gone',String(Date.now()-${gone}));`) +
  'window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: ago(0), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: ago(0), messages: [], topics: WORLDS[world]()}]}) +
  ';window.sent=[];window.SUMMARY_TRANSPORT={seen:m=>(sent.push(m),Promise.resolve())};window.bad=[];addEventListener("error",e=>bad.push(e.message))</script>' + page;
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); const [, w, g] = q.url.split('/'); r.end(w === 'app' ? outer('piles', g === 'house' ? 'house' : true, {org: 'o', topic: 'b', card: 'b1', open: g !== 'closed', talk: false, line: null, at: [0], card_at: 0}) : !WORLDS[w] ? '' : html(w, g === undefined ? 36e5 : +g)); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {};
  const t = await require('./touch.cjs').open('front-page-least-seen-' + process.pid);
  const at = async () => { const p = await t.js(`SUMMARY_VIEW.place()`); return p.topic + ' ' + p.card; };
  const looked = () => t.js(`sent.filter(m=>m.looked).map(m=>m.ask)`);
  const go = async (w, wd, h) => { await t.go(url + w, wd, h); for (let i = 0; i < 60 && !await t.js(`!!window.SUMMARY_VIEW`); i++) await t.wait(50); await t.wait(300); };
  const away = async ms => { await t.js(`(()=>{const now=Date.now;Object.defineProperty(document,'hidden',{configurable:true,get:()=>true});document.dispatchEvent(new Event('visibilitychange'));Date.now=()=>now()+${ms};Object.defineProperty(document,'hidden',{configurable:true,get:()=>false});document.dispatchEvent(new Event('visibilitychange'));Date.now=now})()`); await t.wait(500); };
  const pick = async id => { await t.js(`document.querySelector('.topics [data-id=${id}]').click()`); await t.wait(700); };
  const swipe = async () => { await t.js(`(c=>c.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true})))([...document.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0])`); await t.wait(1200); };
  try {
    await go('piles', 402, 874);
    const first = await at(); out['the section whose first card is next: the newest they never saw'] = first === 'b b4';
    await t.wait(700); out['a glance is not a look'] = (await looked()).length === 0;
    await t.wait(1800); out['two seconds on top are'] = JSON.stringify(await looked()) === '["b4"]';
    await t.wait(2500); out['what lies beneath is not looked at'] = JSON.stringify(await looked()) === '["b4"]' && await at() === 'b b4';
    await swipe(); const s1 = await at(); await swipe(); const s2 = await at(); await swipe(); const s3 = await at();
    out['then the other new one, then by how long ago'] = JSON.stringify([s1, s2, s3]) === '["b b3","b b2","b b1"]' || JSON.stringify([s1, s2, s3]);
    out['passed by quickly, they were not looked at'] = !(await looked()).includes('b3') || await looked();
    await pick('a'); out['another section: longest ago on top'] = await at() === 'a a3' || await at();
    await t.wait(2400); await away(5000); out['back within a minute: where they were'] = await at() === 'a a3';
    await away(70000); out['back after more than a minute: another card on top'] = await at() === 'a a2' || await at();
    // on the way back nothing moves under words or a dictation
    await t.wait(2400); await t.js(`window.SUMMARY_VOICE={listening:()=>true}`); await away(70000); out['not while it listens'] = await at() === 'a a2' || await at(); await t.js(`delete window.SUMMARY_VOICE`);
    await t.js(`SUMMARY_VIEW.home()`); await t.wait(500); out['the house leads to what is next'] = await at() === 'b b3' || await at();
    // news from the server changes no place
    await t.js(`(s=>{s=JSON.parse(JSON.stringify(s));s.orgs[0].topics[1].asks.reverse().forEach(a=>{a.looked_at='2020-01-01T00:00:00Z'});SUMMARY_VIEW.replace(s)})(FIXTURE)`); await t.wait(900); out['a new state moves nothing'] = await at() === 'b b3' || await at();
    await go('works', 402, 874); out['how far work is moves no card: the old question is on top'] = await at() === 'a old' || await at();
    await go('finished', 402, 874); out['finished work is news'] = await at() === 'a w2' || await at();
    for (const [how, card] of [['start', 'b b1'], ['closed', 'b b4'], ['house', 'b b4']]) { await t.go(url + 'app/' + how, 402, 874); await t.wait(1500); const p = await t.js(`document.getElementById('f').contentWindow.SUMMARY_VIEW.place()`); out['the app starts again, or the house: ' + how] = p.topic + ' ' + p.card === card || p; }
    await go('presses', 402, 874);
    out['needed within a day and holding work up: first, though seen lately'] = await at() === 'a a2' || await at();
    out['it says by when'] = await t.js(`/Waiting on this, by (tomorrow, )?\\d/.test([...document.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0].textContent)`);
    await t.wait(2400); await pick('a'); await t.js(`document.querySelector('.topics [data-id=a]').click()`); await t.wait(500);
    await t.js(`SUMMARY_VIEW.home()`); await t.wait(500); out['a new visit shows it again'] = await at() === 'a a2' || await at();
    await go('piles', 1440, 900); await t.wait(2600);
    out['wide: what is looked at is marked'] = (await looked()).length <= 1 && await t.js('bad.length') === 0 || [await looked(), await t.js('bad')];
    out['wide: the newest unseen comes first'] = await t.js(`(l=>l.indexOf('b4')<l.indexOf('b3')&&l.indexOf('b3')<l.indexOf('b2')&&l.indexOf('b2')<l.indexOf('b1'))([...document.querySelectorAll('.big')].map(b=>b.dataset.id))`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page least seen (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
