/* The organization's overview, the first card of all on a phone (auto-4e7fj), with real touches: the served page over an invented library. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const {page, inOrder} = require('./served.cjs');
const at = m => `2026-12-22T22:${String(m).padStart(2, '0')}:00Z`, line = (text, m, topic, ref) => ({text, at: m == null ? undefined : at(m), topic, detail: 'What it is, and what remains to be done about it.', refs: [], ...(ref ? {session: {ref, label: 'Returns desk'}} : {})});
const ask = (id, ref) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: {kind: 'session', ref, label: 'Returns desk'}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const overview = {where: 'The lending desk works, and members get their letters by themselves.', at: at(41), aim: 'Tools for everybody in the street.',
  now: ['Scanning the returns from real labels', 'Painting the shelves in the back room', 'Sorting the drills by size'].map((x, i) => line(x, 30 - i, i ? 'b' : 'a', 's' + i + '@alpha')),
  done: ['Late tools are not lent any more', 'Letters go out by themselves', 'Drills are labelled', 'A map of the shelves'].map((x, i) => line(x, 20 - i, 'b', 's9@alpha')),
  waiting: [{...line('A rule for Sundays', null, 'c'), ask: 'c1'}],
  next: [line('Nobody has started the opening hours', null, 'b')]};
/* the first section's own card is taller than a small phone has room for */
const topics = [['a', []], ['b', [ask('b1', 's1@alpha'), ask('b2', 's1@alpha')]], ['c', [ask('c1', 's2@alpha')]]].map(([id, asks]) => ({id, label: 'Section ' + id, title: 'Section ' + id, now: '', source: {kind: 'session', ref: 's9@alpha', label: 'Returns desk'}, asks,
  ...(id !== 'c' ? {status: {where: 'The desk is open on every day of the week, and the late tools come back by themselves since the letters go out.', at: at(40), changed: ['Letters go out in two languages now', 'Drills have labels that say what they are for', 'The shelves have a map'].map(text => ({text})), next: [], risks: [], decided: []}} : {})}));
const state = kind => ({version: 'x', generated_at: at(45), ...(kind === 'disk' ? {disk: {text: 'Attic has 60 GB left on its disk, about 9 days at this pace', tight: false}} : {}), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: at(41), messages: [], topics: kind === 'tall' ? [{...topics[0], status: undefined, asks: [{...ask('a1', 's1@alpha'), options: ['y', 'n', 'c', 'd', 'e', 'f'].map(id => ({id, label: 'Answer ' + id, then: {title: 'Doing it', steps: []}}))}]}, ...topics.slice(1)] : kind === 'calm' ? topics.map(t => ({...t, asks: []})) : topics, ...(kind === 'none' ? {} : {overview})}]});
const server = http.createServer((q, r) => { const kind = q.url.slice(1); r.setHeader('Content-Type', 'text/html; charset=utf-8');
  if (kind.startsWith('back=')) { r.end('<!doctype html><meta name="viewport" content="width=device-width"><style>*{margin:0}</style><script>window.SUMMARY_VIEW=1;window.FRONT_PAGE_PLACE=' + decodeURIComponent(kind.slice(5)) + '</script><iframe id="f" src="/all" style="border:0;width:100vw;height:100vh"></iframe>'); return; }
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(inOrder(state(kind))) + ';window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.SUMMARY_TRANSPORT={message:m=>(sent.push(m),Promise.resolve({delivered:true}))};</script>'
    + (kind === 'off' ? page.replace('var OVERVIEW=true', 'var OVERVIEW=false') : page)); });
(async () => {
  assert.equal(page.split('var OVERVIEW=true').length, 2, 'one line turns it off');
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}; let s_;
  const t = await require('./touch.cjs').open('front-page-first-' + process.pid);
  const see = () => t.js(`(()=>{const q=s=>document.querySelector(s),c=[...document.querySelectorAll(document.querySelector('.decks').hidden?'.stack .card':'.decks .stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0];return {top:c&&c.dataset.id,tab:(q('.topics [aria-selected=true]')||{}).textContent,need:!!q('.need')&&!q('.need').hidden,box:!q('.say .ed').hidden&&!q('.say').hidden,open:q('.sheet').classList.contains('show'),title:(q('.body h2')||{}).textContent,place:SUMMARY_VIEW.place()}})()`);
  const card = '.stack .card.over', text = (...l) => l.join('|');
  try {
    for (const [w, h] of [[402, 874], [375, 667], [375, 602]]) {
      const n = w + 'x' + h + ': '; await t.go(url + 'all', w, h); let s = await see();
      out[n + 'it is first, and no box'] = s.top === 'org:o' && s.tab === 'Overview' && s.need && !s.box && await t.js(`document.querySelector('.topics').firstElementChild.textContent`) === 'Overview';
      out[n + 'above the button, scrolling inside, the page never'] = await t.js(`(()=>{const c=document.querySelector('${card}').getBoundingClientRect(),n=document.querySelector('.need').getBoundingClientRect(),i=document.querySelector('${card} .in'),d=document.documentElement;return c.bottom<=n.top+1&&n.bottom<=innerHeight&&i.scrollHeight>i.clientHeight&&d.scrollWidth<=innerWidth&&d.scrollHeight<=innerHeight+1&&[...document.querySelectorAll('.stack .card')].every(k=>k.offsetHeight<=e_.offsetHeight)})()`.replace('(()=>{', "(()=>{const e_=document.querySelector('.stack .card.over');"));
      await t.drag([w * .5, h * .5], [3, -150], 200); await t.wait(500); out[n + 'an upward drag reads on, and swipes nothing'] = await t.js(`document.querySelector('${card} .in').scrollTop>20`) && (await see()).top === 'org:o';
      out[n + 'its last line can be read'] = await t.js(`(()=>{const i=document.querySelector('${card} .in');i.scrollTop=9999;return i.lastElementChild.textContent.startsWith('Updated ')&&i.lastElementChild.getBoundingClientRect().bottom<=document.querySelector('${card}').getBoundingClientRect().bottom})()`);
      await t.drag([w * .7, h * .5], [-40, 2], 200, {still: true}); await t.wait(700); out[n + 'a short drag springs back'] = (await see()).top === 'org:o';
      // the section's card lies under it all along and keeps its size when it is uncovered
      await t.js(`window.H=[];(function f(){const c=[...document.querySelectorAll('.stack .card')].find(c=>c.dataset.id==='c1');H.push(c?Math.round(c.offsetHeight):0);if(H.length<100)requestAnimationFrame(f)})()`);
      await t.drag([w * .75, h * .5], [-w * .5, 4], 130); await t.wait(1300); s = await see();
      out[n + 'swiped away, the section with a question on top'] = s.top === 'c1' && s.tab.startsWith('Section c') && !s.need && s.box; out[n + 'which was there and keeps its size'] = await t.js(`new Set(H).size===1&&H[0]>0`);
      await t.tap('.topics .home'); await t.wait(500); out[n + 'the tile leads back'] = (await see()).top === 'org:o';
      await t.tap('.need button'); await t.wait(700); s = await see(); out[n + 'the button leads to the first question'] = s.top === 'b1' && s.tab.startsWith('Section b') && s.box;
      await t.tap('.orgs button'); await t.wait(500); out[n + 'so does the name lead back'] = (await see()).top === 'org:o';
      await t.tap('.topics [data-id=a]'); await t.wait(500); out[n + 'a tab leads to its section'] = (await see()).top === 'status:a';
    }
    // a card with more answers than a small phone has room for: it ends where this one does, and its last answer can be reached
    await t.go(url + 'tall', 375, 602); const tall = () => t.js(`(()=>{const o=document.querySelector('${card}'),k=[...document.querySelectorAll('.stack .card')].find(c=>c.dataset.id==='a1');return [o?o.offsetHeight:0,k.offsetHeight]})()`);
    const under = await tall(); await t.drag([280, 300], [-190, 4], 130); await t.wait(1300); const after = await tall();
    out['a tall card under it does not show below it'] = under[1] === under[0] && under[0] > 0; out['and keeps its size'] = after[0] === 0 && after[1] === under[1];
    out['with every answer in reach'] = await t.js(`(()=>{const b=[...document.querySelectorAll('.card[data-id=a1] .opt')].find(b=>b.textContent==='Answer f');b.scrollIntoView({block:'nearest'});const r=b.getBoundingClientRect(),e=document.elementFromPoint(r.left+r.width/2,r.top+r.height/2);return b===e||b.contains(e)})()`);
    // the same words, in the same order, as the wide page's own first card
    const words = `.map(e=>e.textContent)`; await t.go(url + 'all', 402, 874);
    const phone = await t.js(`[...document.querySelectorAll('${card} h2,${card} section h3,${card} .deed b,${card} .deed em,${card} .aim p')]${words}`);
    await t.tap(card + ' h2'); await t.wait(600); out['a tap on its words opens nothing'] = !(await see()).open;
    await t.js(`[...document.querySelectorAll('${card} button.deed')].find(b=>b.textContent.startsWith('A rule for Sundays')).click()`); await t.wait(600); out['a waiting line leads to its question'] = (await see()).top === 'c1';
    await t.js(`SUMMARY_VIEW.replace((s=>(s.orgs[0].overview.where='New words.',s))(JSON.parse(JSON.stringify(FIXTURE))))`); await t.wait(1600); out['news leaves them where they are'] = (await see()).top === 'c1';
    await t.tap('.topics .home'); await t.wait(500); out['and is there when they come back'] = await t.js(`document.querySelector('${card} h2').textContent`) === 'New words.';
    await t.js(`SUMMARY_VIEW.replace((s=>(s.orgs[0].overview.where='Newer words.',s))(JSON.parse(JSON.stringify(FIXTURE))))`); await t.wait(1600); s_ = await see(); out['news while it is read keeps it first'] = s_.top === 'org:o' && await t.js(`document.querySelector('${card} h2').textContent`) === 'Newer words.';
    // a refresh while they read: not under the finger, and then without moving them
    const I = `document.querySelector('${card} .in')`, renew = x => t.js(`SUMMARY_VIEW.replace((s=>(s.orgs[0].overview.where='${x}',s))(JSON.parse(JSON.stringify(FIXTURE))))`), first = () => t.js(`document.querySelector('${card} h2').textContent`);
    const fades = () => t.js(`(i=>i.classList.contains('long')&&parseFloat(i.style.getPropertyValue('--b'))>0)(${I})`); out['it fades while there is more'] = await fades();
    await t.drag([200, 450], [3, -120], 200, {still: true, hold: true}); await t.wait(1100); await renew('Read on.'); await t.wait(1300); const held = await first(), y0 = await t.js(`${I}.scrollTop`); await t.touch('touchEnd'); await t.wait(1600);
    out['a refresh waits for the finger, and keeps the place'] = y0 > 20 && held === 'Newer words.' && await first() === 'Read on.' && Math.abs(await t.js(`${I}.scrollTop`) - y0) <= 1 || JSON.stringify([y0, held, await first(), await t.js(`${I}.scrollTop`)]);
    await t.js(`${I}.scrollTop=9999`); await t.wait(200); out['and no fade at its end'] = !await fades();
    await t.js(`SUMMARY_NEXT()`); await t.wait(600); out['the header leads to a question'] = /^[bc]1$/.test((await see()).top); out['no errors'] = await t.js('bad.length') === 0;
    const back = async place => { await t.go(url + 'back=' + encodeURIComponent(JSON.stringify(place)), 402, 874); const W = `document.getElementById('f').contentWindow`; for (let i = 0; i < 60 && !await t.js(`!!${W}.SUMMARY_VIEW`); i++) await t.wait(50); await t.wait(500); return t.js(`[${W}.SUMMARY_VIEW.place().card,${W}.bad.length].join()`); };
    out['coming back to it'] = await back({org: 'o', topic: 'a', card: 'org:o', open: false, line: null, at: [0]}) === 'org:o,0'; out['coming back to a question'] = await back({org: 'o', topic: 'c', card: 'c1', open: false, line: null, at: [0]}) === 'c1,0';
    await t.go(url + 'calm', 402, 874); let s = await see(); out['nothing needs you'] = s.top === 'org:o' && await t.js(`document.querySelector('.need').textContent`) === 'Nothing needs you.';
    for (const kind of ['none', 'off']) { await t.go(url + kind, 402, 874); s = await see(); out[kind + ': the page without it'] = s.top === 'c1' && s.tab.startsWith('Section c') && !s.need && s.box && await t.js(`!document.querySelector('.home,.over')`); }
    // a machine that runs out of disk: one line under the headline, in both faces; it opens nothing and is nothing that needs them
    for (const [w, h, face] of [[402, 874, card], [1440, 900, '.big.first']]) { await t.go(url + 'disk', w, h);
      out[w + ': the disk line'] = await t.js(`(()=>{const l=[...document.querySelectorAll('.disk_')].filter(e=>e.offsetParent),h=document.querySelector('${face} h2');return l.length===1&&l[0].textContent==='Attic has 60 GB left on its disk, about 9 days at this pace'&&l[0].closest('${face}')!=null&&h.getBoundingClientRect().bottom<=l[0].getBoundingClientRect().top&&!l[0].closest('button,a')&&!bad.length})()`); }
    await t.go(url + 'all', 402, 874); out['no line without need'] = await t.js(`!document.querySelector('.disk_')`);
    await t.go(url + 'all', 1440, 900); const B = '.big.first'; out['a big screen is untouched'] = await t.js(`!document.querySelector('.home,.card.over')&&getComputedStyle(document.querySelector('.need')).display==='none'&&!bad.length`);
    const big = await t.js(`[document.querySelector('${B} h2'),...document.querySelectorAll('${B} .r h3,${B} .deed b,${B} .deed em'),...document.querySelectorAll('${B} .aim h3,${B} .aim p')]${words}`);
    out['the same words as there'] = text(...phone.slice().sort()) === text(...big.slice().sort()) || text(...phone) + ' <> ' + text(...big);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS the overview on a phone (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
