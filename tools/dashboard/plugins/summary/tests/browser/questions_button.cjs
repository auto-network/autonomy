/* "Answer N questions" is on the overview whenever a question waits: whole, in view and to be tapped, whatever else stands there. Whether they can write
 * there, whether anybody has written, a line about the backup, the areas, a small phone: each of these had a place of its own for the button, and one had none. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page, D = new Date(Date.now() - 36e5).toISOString(), src = {kind: 'session', ref: 's1@alpha', label: 'Desk'};
const card = (id, more = {}) => ({id, ask: 'Question ' + id + '?', why: 'Six members asked.', default: 'y', detail: [], ref: src, asked_at: D, seen_at: D, updated_at: D, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}], ...more}), lines = l => l.map(text => ({line: text, text, at: D, refs: []}));
const PARTS = {backup: {backup: {text: 'The offsite copy of Hall has been missing 9 files for 20 days.', links: []}}}, ORG = {
  box: {box: {to: null}}, talk: {talk: {to: {ref: 's1@alpha', label: 'Desk'}, state: 'idle', lines: [{id: 'l1', who: 'them', text: 'Two shelves are done. The third needs a word from you about the drills.', at: D}], seen_key: 'say:1', seen_at: D}},
  areas: {areas: {title: 'The library opens on Saturday.', at: D, lines: ['The desk', 'The shelves', 'The late tools', 'The opening hours', 'The fees', 'The map', 'The door'].map((text, i) => ({text, stands: 'The labels are printed and hang on every shelf.', state: i ? 'way' : 'you', refs: []}))}}};
const state = q => { const on = q.split('+'), n = +(on.find(x => /^\d+$/.test(x)) || 9), of = m => Object.assign({}, ...on.map(x => m[x] || {}));
  return {version: q, generated_at: new Date().toISOString(), selected: {org: 'lib', topic: 'a'}, ...of(PARTS), orgs: [{id: 'lib', name: 'Library', updated_at: D, messages: [], ...of(ORG),
    overview: {where: 'The library runs on its own shelves; the desk has moved to the front room, and members can borrow by themselves.', at: D, now: lines(['Shelves are labelled', 'The drills are sorted by size, from the smallest', 'The fees are written down', 'The opening hours stand at the door']), done: lines(['The desk has moved', 'The door is painted']), next: lines(['Labels'])},
    topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, status: {where: 'The desk is open.', at: D, seen_at: D, changed: [], next: [], risks: [], decided: []}, asks: Array.from({length: n}, (_, i) => card('a' + i, on.includes('holds') && i === 3 ? {holds_up: 'The labels can\u2019t be printed', needed_by: new Date(Date.now() + 3 * 36e5).toISOString()} : {}))}]}]}; };
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener("error",e=>bad.push(e.message));window.FIXTURE=' + JSON.stringify(state(decodeURIComponent(q.url.slice(1)))) + ';window.SUMMARY_TRANSPORT=new Proxy({},{get:(_,k)=>k==="then"?undefined:()=>Promise.resolve({})})</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r)); const url = 'http://127.0.0.1:' + server.address().port + '/', wrong = [], t = await require('./touch.cjs').open('front-page-questions-button-' + process.pid); let n = 0;
  const eq = (what, is, should) => { n++; try { assert.deepEqual(is, should); } catch (_) { wrong.push(what); console.log(what, JSON.stringify(is)); } };
  /* the buttons that are to be seen: their words, high enough, and all of each in view with nothing over it */
  const seen = () => t.js(`[...document.querySelectorAll('.need button,.first .low .opt.go')].filter(b=>b.offsetHeight).map(b=>{const r=b.getBoundingClientRect(),at=(x,y)=>{const e=document.elementFromPoint(x,y);return !!e&&b.contains(e)};return [b.textContent,r.height>=44&&r.bottom<=innerHeight&&at(r.left+r.width/2,r.top+2)&&at(r.left+r.width/2,r.bottom-3)]})`);
  const KINDS = ['', 'backup', 'box', 'box+backup', 'talk', 'talk+backup', 'box+talk+backup', 'areas', 'areas+box+backup', 'areas+talk+backup', 'box+backup+holds'];
  try {
    for (const [w, h] of [[402, 810], [375, 603], [375, 548]]) for (const k of KINDS) { await t.go(url + k, w, h); await t.wait(350); eq(`${w}x${h} ${k || 'plain'}`, await seen(), [['Answer 9 questions', true]]); if (process.env.SHOT && h !== 548) await t.shot(process.env.SHOT + k.replaceAll('+', '-') + '-' + w + '.png'); }
    await t.go(url + 'box+backup+1', 402, 810); await t.wait(350); eq('one alone', await seen(), [['Answer the question', true]]);
    await t.go(url + 'box+backup+0', 402, 810); await t.wait(350); eq('none: no button', await seen(), []);
    for (const k of ['box+backup', 'areas+box+backup', 'box+talk+backup']) { await t.go(url + k, 402, 810); await t.wait(400); await t.tap('.need button'); await t.wait(900); eq(k + ', tapped: the questions alone', [await t.js(`document.querySelector('.only_ b').textContent`), await t.js(`(c=>!!c&&/^a/.test(c.dataset.id))(document.elementFromPoint(innerWidth/2,innerHeight/2).closest('.card'))`)], ['9 questions', true]); }
    await t.go(url + 'box+backup+holds', 402, 810); await t.wait(400); await t.tap('.need button'); await t.wait(900); eq('the one that holds work up and is needed today comes first', await t.js(`document.elementFromPoint(innerWidth/2,innerHeight/2).closest('.card').dataset.id`), 'a3');
    // it comes and goes with the questions, while they look
    await t.go(url + 'box+backup+0', 402, 810); await t.wait(400); await t.js(`SUMMARY_VIEW.replace(${JSON.stringify(state('box+backup+2'))})`); await t.wait(900); eq('a question comes while they look at it', await seen(), [['Answer 2 questions', true]]);
    for (const k of ['box+backup', 'areas+talk+backup', 'talk+holds']) { await t.go(url + k, 1280, 860); await t.wait(500); eq('on a desk: ' + k, await seen(), [['Answer 9 questions', true]]); }
    eq('no fault', await t.js('bad'), []);
  } finally { await t.close(); server.close(); }
  assert.deepEqual(wrong, []); console.log(`PASS front page questions button (${n} checks)`);
})().catch(e => { console.error(e); process.exit(1); });
