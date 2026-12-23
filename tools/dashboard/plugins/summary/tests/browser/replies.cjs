/* Answers to words on a card that has left the page stand in its section, in the panel under the cards: where they were written, each to be
 * reached, new until seen, with a dot in the section's tab; on a desk as a page of their own when no status holds them. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const src = {kind: 'session', ref: 's1@SJC', label: 'Desk'}, T = m => `2026-12-22T21:${String(m).padStart(2, '0')}:00Z`;
const ask = id => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: src, asked_at: T(1), seen_at: T(2), options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}]});
const msg = i => ({id: 'msg:' + i, place: {kind: 'section', ref: 'a', about: '', on: 'Moving the lamp'}, to: src, text: 'Update ' + i + '?', at: T(10 + i), state: 'replied', reply: {text: 'Answer ' + i + '.', at: T(20 + i)}, updated_at: T(20 + i), seen_at: null});
const state = only => ({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'b'}, orgs: [{id: 'o', name: 'Library', updated_at: T(30), messages: [msg(3), msg(2), msg(1)],
  topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: only ? [] : [ask('a1')]}, {id: 'b', label: 'Yard', title: 'Yard', now: '', source: src, asks: [ask('b1')]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url === '/only')) + `;window.sent=[];window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={seen:m=>{sent.push('seen '+m.ask);return Promise.resolve({})},dismissMessage:m=>{sent.push('away '+m.id);return Promise.resolve({})}}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-replies-' + process.pid);
  const go = async (q, w = 402, h = 874) => { await t.go(url + q, w, h); await t.wait(700); }, sent = () => t.js('sent.splice(0).join()'), tab = id => t.js(`document.querySelector('.topics button[data-id=${id}]').click()`);
  const panel = () => t.js(`(e=>e?e.innerText.replace(/\\s+/g,' ').trim():'')(document.querySelector('.say .th'))`), dot = () => t.js(`!!document.querySelector('.topics button[data-id=a] .pips i.new')`);
  try {
    for (const q of ['', 'only']) { await go(q); const before = await dot(); await tab('a'); await t.wait(900); const first = await panel();
      out[q + ' found from the other section'] = before === true && await t.js(`document.querySelectorAll('.topics button[data-id=a]').length`) === 1;
      out[q + ' where they wrote it, their words, the answer'] = /^On: Moving the lamp Update 3\?/.test(first) && /Answer 3\./.test(first) && /2 more replies/.test(first);
      await t.wait(1400); out[q + ' seen, only the one that shows'] = await sent() === 'seen msg:3' && await dot();
      await t.tap('.say .th .rest_'); await t.wait(2000); const second = await panel(); out[q + ' the next one'] = /Answer 2\./.test(second) && /1 more reply/.test(second) && await sent() === 'seen msg:2';
      await t.tap('.say .th .rest_'); await t.wait(2000); const last = await panel(); out[q + ' and the last'] = /Answer 1\./.test(last) && !/more repl/.test(last) && await sent() === 'seen msg:1' && !await dot();
      await t.js(`[...document.querySelectorAll('.say .th .put')].find(b=>b.textContent==='Dismiss').click()`); await t.wait(400); out[q + ' dismissed'] = await sent() === 'away msg:1' && /Answer 3\./.test(await panel()); }
    for (const q of ['', 'only']) { await go(q, 1440, 900); await t.wait(1500); const early = await sent(); await tab('a'); await t.wait(900); await t.js(`document.querySelector('.big[data-id="said:a"]').scrollIntoView()`); await t.wait(3600); const all = await t.js(`document.querySelector('.big[data-id="said:a"]').innerText`), seen = await sent();
      out[q + ' on a desk: all of them, seen when they are on the screen'] = early === '' && [1, 2, 3].every(i => all.includes('Answer ' + i + '.')) && all.includes('On: Moving the lamp') && [1, 2, 3].every(i => seen.includes('seen msg:' + i)); }
    // one that lies below the edge of its page is not seen before it is scrolled to
    await go('only', 1440, 560); await t.wait(300); await tab('a'); await t.js(`document.querySelector('.big[data-id="said:a"]').scrollIntoView()`); await t.wait(2600); const above = await sent(), order = await t.js(`[...document.querySelectorAll('.big[data-id="said:a"] .you p')].map(p=>p.textContent).join()`);
    await t.js(`(l=>{l.scrollTop=l.scrollHeight})(document.querySelector('.big[data-id="said:a"] .l'))`); await t.wait(3400); out['on a desk: newest first, and seen only once it shows'] = order === 'Answer 3.,Answer 2.,Answer 1.' && above.includes('msg:3') && !above.includes('msg:1') && (await sent()).includes('msg:1');
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page replies (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
