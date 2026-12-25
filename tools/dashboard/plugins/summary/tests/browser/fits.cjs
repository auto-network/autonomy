/* On a phone the page itself never scrolls: the pile takes the
 * room down to the bar, what doesn't fit in a card scrolls inside it, and its buttons stay where they are. Real touches. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const {page, inOrder} = require('./served.cjs');
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, many = 'The drills are checked and the list of names is printed. What is missing is somebody who carries the table over, and a second key for the side door, which the shop has promised for Friday. ';
const opt = (id, label) => ({id, label, then: {title: 'x', steps: []}});
const ask = (id, o) => ({id, ask: 'Should late tools be blocked?', why: 'Four are late.', default: 'y', detail: [], ref: src, options: [opt('y', 'Block them'), opt('n', 'Leave them')], ...o});
const status = {where: 'The desk is ready for Saturday, but the second table is still in the shed and nobody has a key.', about: many + many, changed: [{text: many}, {text: 'The list of names is printed and lies on the desk.'}], next: [], risks: [{text: many}], decided: [], at: '2026-12-22T21:00:00Z', seen_at: null};
const long = ask('long', {ask: 'Which of the four ways to keep the late tools apart from the others should the volunteers use from Saturday on?', why: many + many + many, options: [opt('a', 'The red shelf by the door'), opt('b', 'A box under the desk'), opt('c', 'The old cupboard')]});
const kinds = {status: {status, asks: [ask('q1'), ask('q2'), ask('q3')]}, long: {asks: [long, ask('q1')]}, short: {asks: [ask('q1')]}, none: {asks: []}};
const state = kind => ({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-21T01:00:00Z', messages: [], topics: [
  {id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, ...kinds[kind]}, {id: 'b', label: 'Shed', title: 'Shed', now: '', source: src, asks: [ask('q8')]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(inOrder(state(q.url.slice(1)))) + `;window.sent=[];window.SUMMARY_TRANSPORT={answer:m=>(sent.push(m),Promise.resolve()),message:m=>Promise.resolve({delivered:true})}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-fits-' + process.pid);
  const look = () => t.js(`(()=>{const D=document,q=s=>D.querySelector(s),R=e=>e.getBoundingClientRect(),c=[...D.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex),i=c[0]&&c[0].querySelector('.in');
    return {page:D.scrollingElement.scrollTop+scrollY+q('#sv').scrollTop,over:D.scrollingElement.scrollHeight-innerHeight,box:R(q('.say .ed')).top,say:R(q('.say')).top,card:c[0]&&R(c[0]).bottom,edge:Math.max(...c.map(x=>R(x).bottom)),tall:[...new Set(c.map(x=>x.offsetHeight))].length,
      top:c[0]&&c[0].dataset.id,at:i&&i.scrollTop,rest:i&&i.scrollHeight-i.clientHeight-i.scrollTop,t:i&&i.style.getPropertyValue('--t'),b:i&&i.style.getPropertyValue('--b'),open:q('.sheet').classList.contains('open')||!!q('.ct'),x:c[0]&&R(c[0]).left}})()`);
  // it opens on the section with a question on top; these are about the first one
  const go = async (kind, w, h) => { await t.go(url + kind, w, h); if (await t.js(`(b=>!!b&&(b.click(),true))(document.querySelector('.topics [data-id=a]:not([aria-selected=true])'))`)) await t.wait(700); };
  const mid = () => t.js(`(r=>[r.left+r.width/2,r.top+r.height*.4])(document.querySelector('.card').getBoundingClientRect())`);
  try {
    for (const [w, h] of [[402, 874], [402, 740], [375, 667]]) for (const kind of ['status', 'long', 'short']) {
      const k = `${w}x${h} ${kind}: `; await go(kind, w, h); let a = await look(); const m = await mid();
      out[k + 'nothing between the pile and the box'] = a.box - a.edge >= 6 && a.box - a.edge <= 16; out[k + 'one height'] = a.tall === 1;
      await t.drag([w / 2, h - 10], [0, -200], 120); await t.drag([w / 2, 20], [0, 200], 120); await t.drag(m, [0, 220], 160); await t.wait(150); let b = await look();
      out[k + 'the page never scrolls'] = a.over <= 0 && b.page === 0 && b.at === 0 && !b.open && b.card === a.card;
      out[k + 'every button is on the card'] = await t.js(`[...document.querySelector('.card').querySelectorAll('.acts .opt')].every(o=>{const r=o.getBoundingClientRect();return r.height>=48&&o.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})`);
      if (kind === 'short') { out[k + 'no fade when all is there'] = a.b === '0px' && a.t === '0px'; continue; }
      if (kind === 'long' && a.rest < 2) continue;
      out[k + 'a fade says there is more'] = a.b === '34px' && a.t === '0px';
      await t.drag(m, [0, -150], 200); await t.wait(700); b = await look(); out[k + 'it scrolls inside, and does not open or move'] = b.at > Math.min(60, a.rest - 2) && b.page === 0 && !b.open && Math.abs(b.x - a.x) < 1;
      for (let i = 0; i < 8 && (await look()).rest > 1; i++) { await t.drag(m, [0, -190], 90); await t.wait(450); } b = await look();
      out[k + 'its last line can be read'] = b.rest <= 1 && b.b.startsWith('0') && await t.js(`(c=>{const i=c.querySelector('.in'),l=i.lastElementChild.getBoundingClientRect(),k=c.querySelector('.acts');return l.bottom<=(k?k:c).getBoundingClientRect()[k?'top':'bottom']})(document.querySelector('.card'))`);
      if (w === 402 && h === 874) {
        const place = await t.js('SUMMARY_VIEW.place()'); out[k + 'its place is kept for the way back'] = Math.abs(place.card_at - b.at) <= 1;
        await t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.orgs[0].topics[1].label='Barn';SUMMARY_VIEW.replace(s)})()`); await t.wait(900); let c = await look(); out[k + 'and when something new arrives'] = Math.abs(c.at - b.at) <= 1;
        await t.drag(m, [-170, 0], 130); await t.wait(1100); c = await look(); out[k + 'sideways the card goes'] = c.top !== a.top && c.at === 0;
        for (let i = 0; i < 4 && (await look()).top !== a.top; i++) { await t.drag(m, [-170, 0], 130); await t.wait(1100); } c = await look(); out[k + 'and comes back where it was read to'] = c.top === a.top && Math.abs(c.at - b.at) <= 1;
        await t.touch('touchStart', m[0], m[1]); await t.wait(30); await t.touch('touchEnd'); await t.wait(700); out[k + 'a tap opens it'] = (await look()).open;
        await t.js(`(document.querySelector('.ct-back')||document.querySelector('.x')).click()`); await t.wait(700); c = await look(); out[k + 'and it closes to the same place'] = !c.open && Math.abs(c.at - b.at) <= 1 && await t.js(`(c=>c.style.visibility===''&&Math.abs(c.getBoundingClientRect().left-20)<1)(document.querySelector('.card'))`);
      }
    }
    // a keyboard that takes the window's lower half: the whole card scrolls, buttons and all
    await t.go(url + 'long', 402, 874); await t.send('Emulation.setDeviceMetricsOverride', {width: 402, height: 470, deviceScaleFactor: 1, mobile: true}); await t.wait(300);
    let a = await look(); out['keyboard: the page still never scrolls'] = a.over <= 0 && a.edge < a.box;
    out['keyboard: every button can be reached'] = await t.js(`(()=>{const c=document.querySelector('.card');return [...c.querySelectorAll('.acts .opt')].every(o=>{o.scrollIntoView({block:'nearest'});const r=o.getBoundingClientRect();return o.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))})&&document.scrollingElement.scrollTop===0})()`);
    await t.send('Emulation.setDeviceMetricsOverride', {width: 402, height: 874, deviceScaleFactor: 1, mobile: true}); await t.wait(300);
    a = await look(); out['and all is back after it'] = a.box - a.edge <= 16 && await t.js(`!document.querySelector('.card.low')`);
    // what was said stands under the cards and never over them (OD-143), by the rectangles
    const said = (id, reply) => ({id: 'msg:' + id, place: {kind: 'section', ref: 'a', about: ''}, to: {ref: 's1@SJC', label: 'Desk'}, text: 'Could somebody look at the second table before noon, please, and at the lamp?', at: '2026-12-22T21:5' + id + ':00Z', state: reply ? 'replied' : 'delivered', updated_at: '2026-12-22T21:5' + id + ':30Z', seen_at: null, ...(reply ? {reply: {text: reply, at: '2026-12-22T21:5' + id + ':30Z'}} : {})});
    const tell = m => t.js(`(()=>{const s=JSON.parse(JSON.stringify(SUMMARY_VIEW.state()));s.orgs[0].messages=${JSON.stringify(m)};SUMMARY_VIEW.replace(s)})()`);
    const rects = () => t.js(`(()=>{const R=e=>e&&e.getBoundingClientRect(),q=s=>document.querySelector(s),th=R(q('.say .th')),c=[...document.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex),b=[...c[0].querySelectorAll('.acts .opt')],h=R(c[0].querySelector('h2'));
      return {edge:Math.max(...c.map(x=>R(x).bottom)),card:R(c[0]).bottom,th:th&&th.top,thEnd:th&&th.bottom,tall:th&&th.height,box:R(q('.say .ed')).top,p:R(q('.say .th .you .said_'))&&R(q('.say .th .you .said_')).height,low:c[0].classList.contains('low'),title:h.top>=R(c[0]).top&&h.top+30<=R(c[0]).bottom,
        buttons:b.every(o=>{const r=R(o);return o.contains(document.elementFromPoint(r.left+r.width/2,r.top+r.height/2))}),page:document.scrollingElement.scrollTop}})()`);
    for (const [w, h] of [[402, 874], [375, 667]]) for (const kind of ['long', 'status']) {
      const k = `${w}x${h} ${kind}, `; await go(kind, w, h); const alone = await rects(); let r;
      const clear = (name, r) => { out[k + name + ': under the card, over the box'] = r.th >= r.edge && r.thEnd <= r.box && r.page === 0; out[k + name + ': title and buttons stay'] = r.title && (r.buttons || r.low && kind === 'long' && h < 700); };
      await tell([said(1)]); await t.wait(1000); clear('sent', r = await rects()); out[k + 'sent: the card is shorter'] = r.card < alone.card;
      await tell([said(1, many.slice(0, 120))]); await t.wait(1000); clear('a reply', await rects());
      await tell([said(1, many + many + many + many)]); await t.wait(1000); const three = await rects(); clear('a long reply', three);
      await t.js(`document.querySelector('.say .more_').click()`); await t.wait(250); r = await rects(); out[k + 'opened: over the page, all of it, and the message under the cards keeps its height'] = r.tall === three.tall && await t.js(`(f=>{const w=f.querySelector('.words_');w.scrollTop=9e4;const p=w.querySelector('p:not(.me)'),b=p.getBoundingClientRect();return !f.hidden&&p.scrollHeight<=p.clientHeight+1&&b.bottom<=innerHeight})(document.querySelector('.file_'))`);
      await t.js(`document.querySelector('.file_ .back_').click()`); await t.wait(250); clear('opened, and back', await rects());
      await tell([said(1, many + many + many + many), said(2, many), said(3)]); await t.wait(1000); clear('three of them', await rects());
      await t.js(`document.querySelector('.say .ed').box.focus()`); await tell([]); await t.wait(1000); await t.js(`document.activeElement.blur()`); await t.wait(200); await tell([]); await t.wait(1000);
      r = await rects(); out[k + 'gone: the card is as tall as before'] = r.card === alone.card && !r.th;
    }
    // a long text of theirs: the card stands still while they write, and gives way once they stop
    await t.go(url + 'long', 402, 874); const h0 = (await look()).card;
    await t.js(`(b=>{b.box.focus();b.value=${JSON.stringify(many + many)};b.box.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.say .ed'))`); await t.wait(200); a = await look();
    out['the card stands still while they write'] = a.card === h0 && a.box < a.card;
    await t.js(`document.activeElement.blur()`); await t.wait(200); a = await look(); out['and no button stays under a long text'] = a.card < h0 && a.box - a.edge >= 6;
    await t.js(`(b=>{b.value='';b.box.focus();b.box.blur()})(document.querySelector('.say .ed'))`); await t.wait(200); out['empty again, the room is back'] = (await look()).card === h0;
    await t.go(url + 'none', 402, 874); out['an empty section'] = (await look()).over <= 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page fits (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
