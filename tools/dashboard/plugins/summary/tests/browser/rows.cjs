/* The row of topics under a real finger (OD-105): a drag moves it, a tap chooses. Headless Chrome is not iOS: how its own momentum
 * feels, and that no update disturbs it there, only a phone can show. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const ask = id => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: {kind: 'session', ref: 's@a'}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const topics = 'abcdefgh'.split('').map(id => ({id, label: 'Section ' + id, title: 'Section ' + id, now: '', source: {kind: 'session', ref: 's@a'}, asks: [ask(id + '1'), ask(id + '2')]}));
const state = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [], topics}]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + ';window.SUMMARY_TRANSPORT={}</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {};
  const t = await require('./touch.cjs').open('front-page-rows-' + process.pid);
  try {
    await t.go(url, 402, 874);
    const x = () => t.js(`document.querySelector('.topics').scrollLeft`), on = () => t.js(`document.querySelector('.topics [aria-selected=true]').dataset.id`);
    const top = () => t.js(`[...document.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0].dataset.id`), max = () => t.js(`(r=>r.scrollWidth-r.clientWidth)(document.querySelector('.topics'))`);
    const news = () => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.orgs[0].topics[1].asks.push({...s.orgs[0].topics[1].asks[0],id:'b'+Date.now()});SUMMARY_VIEW.replace(s)})()`);
    const marks = () => t.js(`document.querySelectorAll('.topics [data-id=b] .pips i').length`);
    const row = [300, (await t.at('.topics [data-id=a]'))[1]];

    await t.drag(row, [-150, 0], 300, {still: true}); await t.wait(300);
    const moved = await x();
    out.dragMovesTheRow = moved > 110 && moved < 165; out.dragChoosesNothing = await on() === 'a' && await top() === 'a1';
    out.cardsStay = await t.js(`Math.abs(new DOMMatrix(getComputedStyle(document.querySelector('.card')).transform).e)<.5&&!document.querySelector('.sheet').classList.contains('show')`);

    await t.drag([row[0], row[1]], [150, 0], 300, {hold: true}); const held = await x();                // a live update while it is held
    await news(); await t.wait(700); const during = await x();
    out.updateWaits = Math.abs(during - held) < 1 && await marks() === 2;
    await t.touch('touchMove', row[0] + 90, row[1]); await t.wait(60); out.stillUnderTheFinger = await x() > during + 40;
    await t.touch('touchEnd'); await t.wait(1500);
    out.updateArrives = await marks() === 3; const rest = await x(); await news(); await t.wait(600); out.updateKeepsItsPlace = Math.abs(await x() - rest) < 1 && await marks() === 4;

    await t.js(`document.querySelector('.topics').scrollLeft=0`); await t.wait(400);
    await t.drag([330, row[1]], [-120, 0], 70); const lifted = await x(); await t.wait(60); await news(); await t.wait(900);
    out.flickRunsOn = await x() > lifted + 60; out.flickChoosesNothing = await on() === 'a';

    // the last one, barely visible
    await t.js(`(()=>{const r=document.querySelector('.topics'),b=r.querySelector('[data-id=h]');r.scrollLeft=b.offsetLeft-r.clientWidth+24})()`); await t.wait(400);
    await t.tap('.topics [data-id=h]'); await t.wait(900);
    out.tapChooses = await on() === 'h' && await top() === 'h1'; out.tapBringsItIn = Math.abs(await x() - await max()) < 2;
    // one in the middle comes in with some of its neighbour
    await t.js(`(()=>{const r=document.querySelector('.topics'),b=r.querySelector('[data-id=e]');r.scrollLeft=b.offsetLeft-r.clientWidth+30})()`); await t.wait(400);
    await t.tap('.topics [data-id=e]'); await t.wait(900);
    const box = s => t.js(`(r=>[r.left,r.right])(document.querySelector('.topics [data-id=${s}]').getBoundingClientRect())`), [e, f] = [await box('e'), await box('f')];
    out.neighbourShows = e[0] >= 0 && e[1] <= 402 && f[0] < 402 - 20 && f[1] > 402;
    // the cards moving on takes the row along
    await t.js(`SUMMARY_NEXT()`); await t.wait(50); await t.js(`SUMMARY_NEXT()`); await t.wait(900); const n = await box(await on()); out.followsTheCards = await on() === 'f' && n[0] >= 0 && n[1] <= 402;
    // a sideways drag on a card is the card's
    const was = await x(), first = await top(); await t.drag(await t.at('.card h2'), [-180, 0], 160); await t.wait(1300);
    out.cardDragLeavesTheRow = Math.abs(await x() - was) < 1 && await top() !== first;

    await t.send('Emulation.setEmulatedMedia', {features: [{name: 'prefers-reduced-motion', value: 'reduce'}]});
    await t.js(`document.querySelector('.topics [data-id=a]').click()`); out.atOnceWhenCalm = await x() === 0;
    await t.send('Emulation.setEmulatedMedia', {features: []});

    await t.go(url, 1000, 800); const [wx, wy] = await t.at('.topics [data-id=b]');
    await t.send('Input.dispatchMouseEvent', {type: 'mouseWheel', x: wx, y: wy, deltaX: 0, deltaY: 90}); await t.wait(300); out.wheelMovesIt = await x() > 40;
    await t.js(`document.querySelector('.topics [data-id=a]').click()`); await t.wait(900);
    await t.js(`document.querySelector('.topics [data-id=a]').focus()`);
    for (const type of ['keyDown', 'keyUp']) await t.send('Input.dispatchKeyEvent', {type, key: 'ArrowRight', code: 'ArrowRight', windowsVirtualKeyCode: 39}); await t.wait(1200);
    out.arrowsMove = await on() === 'b';
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page rows (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
