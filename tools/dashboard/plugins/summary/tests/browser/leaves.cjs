/* What was sent leaves the text box, wherever it was written, also when the card is drawn again while it is on its way. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page;
// with voice on and the row of buttons (row.cjs), typing starts at the keyboard button
const voice = `<script>window.Autonomy={_activePluginId:'summary',voice:{}};window.Alpine={store:k=>k==='voice'?{enabled:true}:{get:()=>true}}</script>`;
const at = '2026-12-22T22:00:00Z', ref = {kind: 'session', ref: 's@a', label: 'The lending desk'};
const state = {version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: at, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref,
  asks: [{id: 'q', ask: 'Block them?', why: 'w', default: 'y', detail: [], ref, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}],
    answer: {option: 'y', label: 'Yes', text: 'Yes', at, work: {state: 'working', title: 'Turning the block on', at, steps: [{text: 'Add the check', state: 'active'}]}}}]}]}]};
// the server answers after a moment, as it does; "no" refuses
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); const row = q.url.includes('row'); r.end('<!doctype html><meta name="viewport" content="width=device-width">' + (row ? voice : '') + '<script>window.FIXTURE=' + JSON.stringify(state)
  + `;window.sent=[];window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={message:m=>new Promise((ok,no)=>{sent.push(m.text);setTimeout(()=>${q.url.startsWith('/no') ? "no(new Error('no'))" : 'ok({ok:true,delivered:true})'},300)})}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-leaves-' + process.pid);
  const type = (s, x) => t.js(`(()=>{const e=document.querySelector('${s} .tx'),k=document.querySelector('${s} .row_:not(.typing) .keys');if(k)k.click();e.focus();const g=getSelection();g.selectAllChildren(e);g.collapseToEnd();document.execCommand('insertText',false,${JSON.stringify(x)})})()`);
  const send = s => t.js(`document.querySelector('${s} .send').click()`), box = s => t.js(`(e=>[e.querySelector('.tx').innerText.trim(),e.classList.contains('has')].join())(document.querySelector('${s} .ed'))`);
  const places = {'on the phone, under the cards': [402, '.say', ''], 'on the phone, on an open card': [402, '.sheet', `document.querySelector('.stack .card').click()`], 'on the phone, in the conversation': [402, '.ct', `document.querySelector('.stack .card .talk-in').click()`], 'on a big screen': [1440, '.big[data-id=q]', '']};
  try {
    for (const row of ['', '?row']) for (const [place, [w, s, first]] of Object.entries(places)) {
      const n = place + (row && ', with the row of buttons');
      const open = async p => { p += row; await t.go(url + p, w, 874); if (await t.js('localStorage.length+sessionStorage.length')) { await t.js('localStorage.clear();sessionStorage.clear()'); await t.go(url + p, w, 874); }        // a card's words are kept wherever its box is: each place starts empty
        await t.wait(300); if (first) { await t.js(first); await t.wait(800); } };
      await open(''); await type(s, 'Card needs an update'); await send(s); await t.wait(1200);
      out[n + ': it leaves the box'] = await box(s) === ',false' || await box(s);
      await send(s); await t.wait(500); out[n + ': and goes once'] = await t.js('sent.length') === 1;
      await type(s, 'And this'); await send(s); await t.wait(1200); out[n + ': so does the next'] = await box(s) === ',false' && await t.js('sent.join()') === 'Card needs an update,And this';
      await open('no'); await type(s, 'Card needs an update'); await send(s); await t.wait(1200); out[n + ': refused, it stays'] = await box(s) === 'Card needs an update,true';
      out[n + ': no errors'] = await t.js('bad.length') === 0;
    }
    // one draft in two boxes, under the card and in its conversation: sent in one, it is gone from the other
    await t.go(url, 402, 874); await t.js('localStorage.clear()'); await t.go(url, 402, 874); await t.wait(300);
    const open_ = () => t.js("CardTalk.open('q')").then(() => t.wait(500)), back = () => t.js("document.querySelector('.ct-back').click()").then(() => t.wait(500));
    await type('.say', 'Begun below'); await open_(); await type('.ct', ' and above'); await back(); out['what was added in the conversation is under the card too'] = await box('.say') === 'Begun below and above,true';
    await open_(); await send('.ct'); await t.wait(700); await back(); out['sent in the conversation, it is gone from under the card, and went once'] = await box('.say') === ',false' && await t.js('sent.join()') === 'Begun below and above';
    await type('.say', 'Closed early'); await open_(); await send('.ct'); await t.js("document.querySelector('.ct-back').click()"); await t.wait(1000); out['also when it was closed while it was on its way'] = await box('.say') === ',false' && await t.js('sent.length') === 2;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS what was sent leaves the box (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
