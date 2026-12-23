/* The full view under a real finger (OD-67): pulled down from the top of its text it follows one to one, and letting go changes only
 * where it is heading. Every frame is recorded. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page;
const body = Array.from({length: 24}, (_, i) => 'Paragraph ' + i + ' of what it is about, long enough to have to be scrolled.');
const ask = id => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [{id: 'd', type: 'text', title: 'Why', body}], ref: {kind: 'session', ref: 's@a'}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}, {id: 'n', label: 'No', then: {title: 'Not doing it', steps: []}}]});
const state = {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [],
  topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's@a'}, asks: [ask('q1'), ask('q2')]}]}]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state) + ';window.SUMMARY_TRANSPORT={}</script>' + page); });
/* each frame: the time, the top edge of the full view, and where its first words are */
const RECORD = `window.rec=[];window.take=(window.take||0)+1;window.up=0;addEventListener('touchend',()=>{window.up=performance.now()},{capture:true,once:true});(function f(my){if(window.take!==my)return;requestAnimationFrame(t=>{f(my);const c=new MessageChannel();c.port1.onmessage=()=>{                // after everything has drawn this frame
  const s=document.querySelector('.sheet'),m=/inset\\(([-\\d.]+)px/.exec(s.style.clipPath),h=document.querySelector('.body h2');
  rec.push([t,s.classList.contains('show')?(m?+m[1]:0):null,h?h.getBoundingClientRect().top:null])};c.port2.postMessage(0)})})(window.take)`;
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, show = process.env.SHOW;
  const t = await require('./touch.cjs').open('front-page-swipe-' + process.pid);
  try {
    await t.go(url, 402, 874);
    const isOpen = () => t.js(`document.querySelector('.sheet').classList.contains('show')`), y = () => t.js(`(m=>m?+m[1]:0)(/inset\\(([-\\d.]+)px/.exec(document.querySelector('.sheet').style.clipPath))`);
    const open = async () => { await t.tap('.card h2'); await t.wait(800); assert(await isOpen(), 'it opens'); };
    const record = async f => { await t.js(RECORD); await f(); const r = await t.js(`(window.take++,rec)`); return r; };
    /* no frame moves further than the speed it has allows: the largest change of speed between frames, in px per ms */
    const jolt = (r, k) => { let worst = 0, v0 = null; for (let i = 1; i < r.length; i++) { if (r[i][k] == null || r[i - 1][k] == null) { v0 = null; continue; } const dt = Math.max(8, r[i][0] - r[i - 1][0]), v = (r[i][k] - r[i - 1][k]) / dt; if (v0 != null) worst = Math.max(worst, Math.abs(v - v0)); v0 = v; } return worst; };

    let r = await record(async () => { await t.tap('.card h2'); await t.wait(800); });
    out.opensFromTheCard = r.some(f => f[1] > 40) && await isOpen() && await y() === 0; if (show) console.log('open jolt', jolt(r, 1), jolt(r, 2));

    await t.drag([200, 200], [0, 150], 320, {hold: true, still: true}); await t.wait(60);
    out.followsOneToOne = Math.abs(await y() - 144) < 1; const held = await y();                // the first few pixels decide what the gesture is
    await t.touch('touchMove', 200, 330); await t.wait(50); out.andBack = Math.abs(await y() - (held - 20)) < 2;
    r = await record(async () => { await t.touch('touchMove', 200, 260); await t.wait(120); await t.touch('touchEnd'); await t.wait(900); });
    out.shortPullSpringsBack = await isOpen() && await y() === 0; out.springsSmoothly = jolt(r.slice(8), 1) < 1.2;

    r = await record(async () => { await t.drag([200, 200], [0, 80], 100); await t.wait(1100); });
    out.pullCloses = !await isOpen() && await t.js(`document.querySelector('.card').style.visibility`) === '';
    const up = await t.js('window.up'), lifted = r.findIndex(f => f[0] >= up) - 1, after = r.slice(lifted); if (show) console.log('close', JSON.stringify(r.slice(lifted - 3, lifted + 12).map(f => [Math.round(f[0] - r[0][0]), f[1] && Math.round(f[1])])), jolt(r, 1));
    const speed = 80 / 100, first = (r[lifted + 2][1] - r[lifted][1]) / (r[lifted + 2][0] - r[lifted][0]);       // over two frames, already slowing
    if (show) console.log('speed', speed, first, jolt(after, 1));
    // it lands on the card's own words: same place, same size, so nothing pops
    const land = await t.js(`(async()=>{const c=document.querySelector('.card');c.dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));await new Promise(r=>setTimeout(r,700));
      document.querySelector('.x').click();let last=null,near=0,whole=0,t=performance.now();for(let i=0;i<90;i++){await new Promise(requestAnimationFrame);const s=document.querySelector('.sheet');if(!s.classList.contains('show'))break;const a=document.querySelector('.body h2').getBoundingClientRect(),b=c.querySelector('h2').getBoundingClientRect();last=[a.left-b.left,a.top-b.top,a.height/b.height,+(s.style.opacity||1)];
        const n=performance.now(),y=+(/inset\\(([-\\d.]+)px/.exec(s.style.clipPath)||[0,0])[1],home=window.home=window.home||c.parentNode.getBoundingClientRect().top;if(Math.abs(y-home)<12)near+=n-t;if(Math.abs(y-home)<20&&last[3]<.3&&c.style.visibility!=='hidden'&&+c.style.getPropertyValue('--lift')>.7)whole=1;t=n}return [...last,Math.round(near),whole]})()`);
    if (show) console.log('land', land); out.landsOnTheCard = Math.abs(land[0]) < 1 && Math.abs(land[1]) < 1.5 && Math.abs(land[2] - 1) < .02 && land[3] < .1;
    out.doesNotLinger = land[4] <= 100; out.comesHomeWhole = land[5] === 1;                              // its buttons and shadow are there before it arrives
    out.keepsItsSpeed = lifted > 0 && first > speed * .55 && first < speed * 1.6; out.closesSmoothly = jolt(after, 1) < .6;

    await open(); await t.drag([200, 200], [0, 45], 48); await t.wait(1100); out.quickFlickCloses = !await isOpen();

    await open();                                                                               // caught on its way, both ways
    await t.drag([200, 200], [0, 170], 180); await t.wait(90); const going = await y(); await t.touch('touchStart', 200, 420); await t.wait(80); const caught = await y();
    await t.wait(120); out.canBeCaught = Math.abs(await y() - caught) < 1 && await isOpen(); if (show) console.log('caught', going, caught);
    await t.touch('touchMove', 200, 300); await t.wait(40); await t.touch('touchMove', 200, 200); await t.wait(100); await t.touch('touchEnd'); await t.wait(900); out.caughtAndReopened = await isOpen() && await y() === 0;
    out.stillWorks = await t.js(`document.querySelector('.foot .opt').textContent`) === 'Yes';

    const top = () => t.js(`document.querySelector('.scroll').scrollTop`);
    await t.drag([200, 600], [0, -300], 260, {still: true}); await t.wait(700); const read = await top(); out.textScrolls = read > 150 && await y() === 0;
    await t.drag([200, 300], [0, 120], 260, {still: true}); await t.wait(500); out.onlyFromTheTop = await isOpen() && await y() === 0 && await top() < read;
    await t.js(`document.querySelector('.scroll').scrollTop=200`); await t.wait(100); const before = await t.js(`document.querySelector('.body h2').getBoundingClientRect().top`);
    r = await record(async () => { await t.js(`document.querySelector('.x').click()`); await t.wait(900); });
    out.closingFromBelowDoesNotJump = Math.abs(r[1][2] - before) < 60 && !await isOpen(); if (show) console.log('from below', before, r.slice(0, 4).map(f => f[2]));

    await open(); await t.tap('.foot .opt'); await t.wait(1500);
    out.answering = !await isOpen() && await t.js(`document.querySelector('.card').textContent.includes('Doing it')&&document.querySelector('.card').style.visibility===''&&!SUMMARY_VIEW.busy()`);
    await t.send('Emulation.setEmulatedMedia', {features: [{name: 'prefers-reduced-motion', value: 'reduce'}]});
    await t.js(`document.querySelector('.card').click()`); const ct = () => t.js(`!!document.querySelector('.ct')`), there = await ct(); await t.js(`document.querySelector('.ct-back').click()`); out.atOnceWhenCalm = there && !await ct();        // it was answered above: card and conversation
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page swipe (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
