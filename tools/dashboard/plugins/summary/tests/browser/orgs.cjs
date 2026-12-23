/* Several organizations on one page (auto-u5pjk): the same card in two of them, "Other work" in each, one that can't be read, one that isn't set up,
 * and the switch for the statuses. The real scripts against a server that judges by `org`, as the plugin does. Invented organizations. */
'use strict';
const http = require('http'), assert = require('assert/strict'), served = require('./served.cjs');
const at = '2026-12-22T22:00:00Z', src = o => ({kind: 'session', ref: 's@' + o, label: 'The ' + o + ' desk'}), LOST = "This organization can't be read right now.";
const ask = (o, i = 1) => ({id: 's@a:' + i, ask: 'Open the ' + o + ' gate ' + i + '?', why: 'w', default: 'y', detail: [], ref: src(o), asked_at: at, state: 'ask', updated_at: at, seen_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'Opening it', steps: []}}, {id: 'n', label: 'No', then: {title: 'x', steps: []}}]});
const status = o => ({where: 'The ' + o + ' shed is dry.', at, changed: [], next: [], risks: [], decided: [], seen_at: at});
let got = [], lost = [], none = false, off = [], bare = [], served_ = 0, busy = '', clash = false;
const only = (id, now, trouble) => ({id, name: id || 'Front page', trouble, updated_at: at, messages: [], topics: [{id: 'quiet', label: 'All', title: now, now, source: {kind: 'session', ref: ''}, asks: []}]});
function one(o) {
  if (lost.includes(o)) return only(o, LOST, 'unreadable'); if (o === 'cedar') return only(o, "This organization isn't set up yet.", 'not set up');
  const mine = got.filter(x => x.body.org === o), cards = bare.includes(o) ? [] : [ask(o), ask(o, 2)];
  for (const x of mine) { const a = cards.find(a => a.id === x.body.ask); if (!a) continue; if (x.what === 'answer') a.answer = {option: x.body.option, label: x.body.text, text: x.body.text, at: at + x.body.n, work: {state: 'working', title: 'Opening it', steps: [], at}}; if (x.what === 'dismiss') cards.splice(cards.indexOf(a), 1); }
  return {id: o, name: o[0].toUpperCase() + o.slice(1), unattended: !off.includes(o), updated_at: at + ++served_, messages: [], ...(off.includes(o) || bare.includes(o) ? {} : {overview: {where: 'The ' + o + ' garden is quiet.', at, done: [], now: [], next: [], waiting: []}}),
    topics: [{id: 'p-desk', label: 'Desk', title: 'Desk', now: '', source: src(o), asks: cards}, {id: 'other-work', label: 'Other work', title: 'Other work', now: '', source: src(o), asks: [], ...(bare.includes(o) || mine.some(x => x.body.ask === 'status:other-work') ? {} : {status: status(o)})}]};
}
const state = () => { const orgs = none ? [only('', "The page can't read which organizations to show.", 'unreadable')] : ['acorn', 'birch', 'cedar'].map(one); return {version: 'x', generated_at: at, look: {}, orgs, selected: {org: orgs[0].id, topic: orgs[0].topics[0].id}}; };
const server = http.createServer((q, r) => { let raw = ''; q.on('data', d => { raw += d; }); q.on('end', () => {
  const json = (o, code = 200) => { r.writeHead(code, {'Content-Type': 'application/json'}); r.end(JSON.stringify(o)); };
  if (q.url === '/') { r.setHeader('Content-Type', 'text/html; charset=utf-8'); return r.end(`<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener('error',e=>bad.push(e.message));addEventListener('unhandledrejection',e=>bad.push('unhandled '+e.reason));window.EventSource=function(){return{addEventListener(){}}}</script>` + served.server + served.page); }
  if (q.url === '/api/summary/state') return json(state()); if (q.method !== 'POST') return json({}, 404);
  const body = JSON.parse(raw || '{}'), what = q.url.split('/').pop(); if (what === 'seen') { got.push({what, body}); return json({ok: true}); }
  if (busy && body.org === busy) return json({status: 'unreadable', error: LOST}, 503);
  if (clash) return json({status: 'unclear', error: 'two of your organizations have this'}, 409);
  if (!body.org) return json({status: 'unclear', error: 'Which organization?'}, 409); got.push({what, body});
  if (what === 'unattended') { off = off.filter(o => o !== body.org).concat(body.on ? [] : [body.org]); return json({ok: true, org: body.org, unattended: body.on}); }
  json({status: 'ok', delivered: true, at: at + body.n}); }); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-orgs-' + process.pid);
  const go = async (w = 402, h = 874) => { got = []; await t.go(url, w, h); await t.wait(500); }, text = s => t.js(`(e=>e?e.innerText.replace(/\\u00a0/g,' ').replace(/\\s+/g,' ').trim():'')(document.querySelector(${JSON.stringify(s)}))`);
  const tab = async (o, p) => { await t.js(`[...document.querySelectorAll('.orgs button')].find(b=>b.dataset.id===${JSON.stringify(o)}).click()`); await t.wait(500); if (p) { await t.js(`[...document.querySelectorAll('.topics button')].find(b=>(b.dataset.id||'').startsWith(${JSON.stringify(p)})).click()`); await t.wait(500); } };
  const press = w => t.js(`(b=>{b.click();return 1})([...document.querySelectorAll('.card:not([inert]) button,.wall button,.clear button')].filter(b=>b.offsetParent&&b.textContent.trim()===${JSON.stringify(w)})[0])`), did = () => got.filter(x => x.what !== 'seen').map(x => [x.what, x.body.org, x.body.ask || x.body.id || ''].join(' ')).join(), fresh = () => t.js(`document.dispatchEvent(new Event('visibilitychange'))`);
  const shot = async n => { if (process.env.SHOTS) await t.shot(process.env.SHOTS + '/' + n + '.png'); };
  try {
    await go(); await tab('birch', 'p-desk'); out['each shows its own card'] = /Open the birch gate 1/.test(await text('.stack'));
    await press('Yes'); await t.wait(1600); out['the same key: the answer goes to the one it is on'] = did() === 'answer birch s@a:1' && /Opening it/.test(await text('.stack'));
    await tab('acorn', 'p-desk'); out['and the other one is still open'] = /Open the acorn gate 1\?/.test(await text('.stack')) || /Open the acorn gate 1/.test(await text('.stack'));
    await t.wait(400); await t.js(`document.querySelector('.card:not([inert]) .never_').click()`); await t.wait(1600); out['a dismissal as well'] = did() === 'answer birch s@a:1,dismiss acorn s@a:1';
    got = got.filter(x => x.what !== 'seen'); await tab('birch', 'other-work'); out['"Other work" is each one\'s own'] = /birch shed is dry/.test(await text('.stack')); await press('Dismiss'); await t.wait(1500); out['dismissed in one of them'] = did().endsWith('dismiss birch status:other-work');
    await tab('acorn', 'other-work'); out['and still there in the other'] = /acorn shed is dry/.test(await text('.stack'));
    // words
    await tab('birch', 'p-desk'); await t.js(`(()=>{const e=document.querySelector('.say .tx');e.focus();document.execCommand('insertText',false,'Is the hose there?')})()`); await tab('acorn', 'p-desk'); out['words begun in one stay with it, and the box says so'] = await text('.whose_') === 'To The birch desk';
    await t.js(`document.querySelector('.say .send').click()`); await t.wait(900); const sent = got.find(x => x.what === 'message').body; out['and go to that one, not to what is on the screen'] = sent.org === 'birch' && sent.to.ref === 's@birch' && sent.ask === 's@a:1' && (!sent.showing || sent.showing.ask === 's@a:1');
    // one can't be read: its own things wait, the others go
    busy = 'acorn'; await go(); await tab('acorn', 'p-desk'); await press('Yes'); await t.wait(300); await tab('birch', 'p-desk'); await press('Yes'); await t.wait(1000); out['one that can\'t be read holds up nobody else'] = did() === 'answer birch s@a:1';
    out['its answer is kept with its organization'] = await t.js(`Object.keys(localStorage).filter(k=>/^sv.unsent/.test(k)).map(k=>JSON.parse(localStorage[k]).body.org).join()`) === 'acorn'; busy = ''; await t.wait(4500); out['and goes out by itself'] = did() === 'answer birch s@a:1,answer acorn s@a:1';
    lost = ['acorn']; await go(); await tab('acorn'); out['never read: only the line, and nothing claimed'] = (await text('.stack')) === LOST && await t.js(`document.querySelector('.trouble_').hidden`); await shot('orgs-lost'); lost = [];
    await go(); await tab('acorn', 'p-desk'); lost = ['acorn']; await fresh(); await t.wait(1600); out['read before: it keeps what was last known, and says so'] = /Open the acorn gate 1/.test(await text('.stack')) && await text('.trouble_') === LOST + ' This is what was last known.'; await shot('orgs-last-known');
    await tab('birch', 'p-desk'); out['the others say nothing of it'] = await t.js(`document.querySelector('.trouble_').hidden`); none = true; lost = []; await fresh(); await t.wait(1600); out['no list: the page stays, with the line'] = /Open the birch gate 1/.test(await text('.stack')) && /can't read which organizations/.test(await text('.trouble_')); none = false; await fresh(); await t.wait(1600); out['over: the line is gone'] = await t.js(`document.querySelector('.trouble_').hidden`);
    await tab('cedar'); out['not set up: it says that, and nobody can write to nobody'] = await text('.stack') === "This organization isn't set up yet." && await t.js(`document.querySelector('.say').hidden`) && !/Open the session/.test(await text('.under')); await shot('orgs-not-set-up');
    clash = true; await go(); await tab('birch', 'p-desk'); await press('Yes'); await t.wait(700); out['a refusal in words is told in words'] = await text('.toast') === 'That didn’t send. Two of your organizations have this. The question is back.'; clash = false;
    // the switch
    off = ['acorn']; bare = ['acorn']; await go(); await tab('acorn'); const offer = await text('.stack'); out['no statuses yet: what it does and what it uses'] = /Nobody writes statuses here yet\..*It runs on your Claude plan, only when something has changed, and at most 40 times a day for a project\. Switch it on/.test(offer); await shot('orgs-switch');
    await press('Switch it on'); await t.wait(1500); out['one tap'] = did() === 'unattended acorn ' && got.find(x => x.what === 'unattended').body.on === true && !/Nobody writes/.test(await text('.stack'));
    await go(); await tab('birch'); await shot('orgs-stop'); await press('Stop writing statuses'); await t.wait(900); const undo = await t.js(`(b=>{const x=!!b;b&&b.click();return x})(document.querySelector('.toast button'))`); await t.wait(900); out['off again in the same place, and back with Undo'] = undo && got.filter(x => x.what === 'unattended').map(x => x.body.org + x.body.on).join() === 'birchfalse,birchtrue';
    off = ['acorn']; bare = []; await go(1280, 860); out['on a wide page it stands on the first card'] = /Nobody writes statuses here yet/.test(await text('.wall .first')); await shot('orgs-wide-switch'); lost = ['birch']; await fresh(); await t.wait(1500); await tab('birch'); out['wide: the line above what was last known'] = (await text('.trouble_')).startsWith(LOST) && await t.js(`document.querySelector('.wall').getBoundingClientRect().height>500&&document.documentElement.scrollHeight<=innerHeight`); await shot('orgs-wide-lost');
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page orgs (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true)), did()); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(String(e && e.message || e).slice(0, 700)); process.exit(1); });
