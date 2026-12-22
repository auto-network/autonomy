/* The first card of an organization on a big screen, in real Chromium: the served page over one state.
 * The case is a page seen on 2026-12-22, in other words: a section's status, written after the overview's
 * work was done, took the places of the overview's own lines, and one job stood there twice. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const run = require('util').promisify(require('child_process').execFile);
const html = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8');
const at = m => `2026-12-22T22:${String(m).padStart(2, '0')}:00Z`, line = (text, m, ref, topic = 'desk') =>
  ({text, at: m == null ? undefined : at(m), topic, detail: 'What it is.', refs: [], session: ref && {ref, label: 'Someone'}});
const card = (id, ref, state, m, title) => ({id, ask: 'Question ' + id + '?', why: 'w', options: [], detail: [], ref: {kind: 'session', ref},
  answer: {option: 'y', label: 'Yes', at: at(1), work: {state, at: at(m), title, done_title: title, steps: [], ...(id === 'scan' ? {live: {kind: 'tests', done: 3, total: 8}} : {})}}});
const state = overview => ({version: 'x', generated_at: at(45), selected: {org: 'o', topic: 'desk'}, orgs: [{id: 'o', name: 'Library', overview, topics: [
  {id: 'desk', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's1@alpha'},
    status: {where: 'The desk is open.', at: at(40), changed: ['Late tools can no longer be lent out at the desk.', 'Members get a letter.', 'The desk has a new lamp.'].map(text => ({text, refs: []})),
      next: [{text: 'You decide about Sundays.', refs: []}], risks: [], decided: []},
    asks: [card('scan', 's2@alpha', 'working', 20, 'Scanning the returns from real labels'), card('old', 's1@alpha', 'done', 10, 'Late tools stay in'),
      card('fresh', 's3@alpha', 'done', 42, 'The door code is changed')]}]}]});
const overview = {where: 'The lending desk works.', at: at(41), aim: '', next: [],
  now: [line('Rebuilding the returns scan', 30, 's2@alpha'), line('Painting the shelves', null, 's4@alpha')],
  done: [line('Late tools are not lent', 9), line('Letters go out by themselves', 8), line('Drills are labelled', 7), line('A map of the shelves', 6)]};
let now = overview;
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><script>window.FIXTURE=' + JSON.stringify(state(now)) + '</script>' + html); });
const session = 'front-page-opening-' + process.pid;
const browser = async (...a) => (await run('agent-browser', ['--session', session, ...a], {timeout: 40000})).stdout;
const read = `(async()=>{for(let n=0;n<100&&!document.querySelector('.first .deed');n++)await new Promise(r=>setTimeout(r,50));
  const o={};document.querySelectorAll('.first .grp').forEach(g=>o[g.querySelector('h3').textContent]=[...g.querySelectorAll('.deed')].map(b=>b.querySelector('b').textContent+(/ of /.test(b.querySelector('em').textContent)?' '+b.querySelector('em').textContent:'')));
  document.querySelector('.first .deed').click();await new Promise(r=>setTimeout(r,50));o.links=[...document.querySelectorAll('.item .go2>*')].map(x=>x.textContent);return JSON.stringify(o)})()`;
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', see = async () => { await browser('open', url); return JSON.parse(JSON.parse(await browser('eval', read))); };
  await browser('set', 'viewport', '1440', '900');
  const got = await see();
  // the overview's own lines, then only what changed after it was written; the job is there once, with its card's ring and the way to it
  assert.deepEqual(got.Finished, ['The door code is changed', 'Late tools are not lent', 'Letters go out by themselves', 'Drills are labelled', 'A map of the shelves']);
  assert.deepEqual(got['Under way'], ['Rebuilding the returns scan 3 of 8', 'Painting the shelves']);
  assert.equal(got.Next, undefined);
  assert.ok(got.links.includes('Open its card'));
  // without an overview the page still tells what its cards and sections know
  now = undefined;
  const bare = await see();
  assert.equal(bare.Finished.length, 5);
  assert.deepEqual(bare['Under way'], ['Scanning the returns from real labels 3 of 8']);
  assert.deepEqual(bare.Next, ['You decide about Sundays.']);
  console.log('ok');
})().catch(e => { console.error(e); process.exitCode = 1; }).finally(async () => { await browser('close').catch(() => {}); server.close(); });
