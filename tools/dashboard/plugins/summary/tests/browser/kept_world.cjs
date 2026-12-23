/* Two sessions answer in one section, s1 first and s2 later: the page, its server and the hands that kept_for.cjs and kept_back.cjs share. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page, now = Date.now(), iso = n => new Date(now + n).toISOString(), at = iso(-6e5);
const A = {kind: 'session', ref: 's1@a', label: 'The script desk'}, B = {kind: 'session', ref: 's2@a', label: 'The launch'}, C = {kind: 'session', ref: 's7@a', label: 'The birch desk'};
const said = (id, to, n) => ({id, place: {kind: 'section', ref: 'a', about: ''}, to, text: 'And this?', at: iso(n), state: 'replied', updated_at: iso(n), seen_at: iso(n), reply: {text: 'From ' + to.label + '.', at: iso(n)}});
const card = (id, to) => ({id, ask: 'Move it?', why: 'w', default: 'y', detail: [], ref: to, asked_at: at, updated_at: at, seen_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'Moving it', steps: []}}], answer: {option: 'y', label: 'Yes', text: 'Yes', at, work: {state: 'working', title: 'Moving it', steps: [], at}}});
/* path: which have answered; "status": the section has a status card; "gone": the first one stands nowhere on the page any more */
const state = p => { const both = p.includes('both'), gone = p.includes('gone'); return {version: 'x', generated_at: iso(0), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: at + p,
  messages: [said('msg:1', A, -5e5), ...(both ? [said('msg:2', B, -1e5)] : [])],
  topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: B, asks: [card('q:1', B)], ...(p.includes('status') ? {status: {where: 'The desk is ready.', at, changed: [], next: [], risks: [], decided: []}} : {})}, ...(gone ? [] : [{id: 'b', label: 'Yard', title: 'Yard', now: '', source: A, asks: [card('q:2', A)]}])]}, ...(p.includes('orgs') ? [{id: 'p', name: 'Birch', updated_at: at, messages: [], topics: [{id: 'c', label: 'Hall', title: 'Hall', now: '', source: C, asks: [card('q:9', C)]}]}] : [])]}; };
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url)) + ";window.sent=[];window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={seen:()=>Promise.resolve(),dismissMessage:()=>Promise.resolve(),message:m=>window.HANG?new Promise((y,n)=>{window.NO=()=>n(new Error('HTTP 404'))}):(sent.push(m),Promise.resolve({ok:true,delivered:true}))}</script>" + page); });
exports.play = async (name, checks) => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-' + name.replace(/ /g, '-') + '-' + process.pid), js = t.js;
  const go = async (p, w = 402) => { await t.go(url + p + (p.includes('?') ? '' : '?') + '&' + Math.random(), w, w < 900 ? 874 : 900); await t.wait(450); };
  const fresh = async (p, w) => { await go(p, w); await js('document.querySelectorAll(".ed").forEach(e=>e.value="");Storage.prototype.setItem=()=>{};localStorage.clear()'); await go(p, w); };
  const ED = '.say .ed', type = (x, s = ED) => js(`(b=>{b.textContent=${JSON.stringify(x)};b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('${s} .tx'))`), to = (s = ED) => js(`document.querySelector('${s}').to()`), text = (s = ED) => js(`document.querySelector('${s} .tx').innerText.trim()`), whose = () => js(`(document.querySelector('.say .whose_')||{textContent:''}).textContent`);
  const send = async (s = ED) => { await js(`document.querySelector('${s} .send').click()`); await t.wait(300); return js(`(m=>m&&m.to.ref+' | '+m.text)(sent[sent.length-1])`); };
  try {
    await checks({out, t, js, go, fresh, type, to, text, whose, send, said, A, B, ED});
    out['no errors'] = await js('bad.join()') === '';
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page ' + name + ' (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(e); process.exitCode = 1; } finally { await t.close(); server.close(); }
};
