/* What they do is sent until the server has it, and arrives once: the real seam and page against a server that loses replies, restarts and refuses.
 * The page's clock runs twentyfold, so that a minute away is three seconds. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const read = f => fs.readFileSync(path.resolve(__dirname, '../../page/' + f), 'utf8'), served = require('./served.cjs');
const at = '2026-12-22T22:00:00Z', ref = {kind: 'session', ref: 's@a', label: 'The lending desk'};
const ask = id => ({id, ask: 'Block ' + id + '?', why: 'w', default: 'y', detail: [], ref, asked_at: at, state: 'ask', updated_at: at, seen_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'Turning the block on', steps: []}}, {id: 'n', label: 'No', then: {title: 'x', steps: []}}]});
const played = require('./played_rule.cjs'), rule = played.make(() => stored, id => state().orgs[0].topics[0].asks.find(a => a.id === id).answer);
let mode = 'well', began = true, stored = [], tries = [], base;
/* the server as it is built: a number it knows gets the first result */
function state() { const s = {version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'}, look: {}, orgs: [{id: 'o', name: 'Library', updated_at: at + stored.length, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref, asks: [ask('k:1'), ask('k:2'), ask('k:3')]}]}]}, asks = s.orgs[0].topics[0].asks;
  for (const x of stored) { const a = asks.find(a => a.id === x.body.ask), k = x.path.split('/').pop();
    if (k === 'message') s.orgs[0].messages = [{id: 'msg:' + x.body.n, place: x.body.ask ? {kind: 'card', ref: x.body.ask, about: x.body.about} : {kind: 'section', ref: 'a', about: ''}, to: ref, text: x.body.text, at, state: 'delivered', updated_at: at, seen_at: at}];
    if (k === 'answer' && a) a.answer = {option: x.body.option, label: x.body.text, text: x.body.text, at: at + x.body.n, work: {state: began ? 'working' : 'queued', title: 'Turning the block on', steps: [], at}};
    if (k === 'revert' && a) delete a.answer; if (k === 'dismiss') asks.splice(asks.indexOf(a), 1); if (k === 'good' && a) { if (x.body.on) a.good = at; else delete a.good; } }
  return s; }
const server = http.createServer((q, r) => { let raw = ''; q.on('data', d => { raw += d; }); q.on('end', () => {
  const json = (o, code = 200) => { r.writeHead(code, {'Content-Type': 'application/json'}); r.end(JSON.stringify(o)); };
  if (q.url === '/') { r.setHeader('Content-Type', 'text/html; charset=utf-8'); return r.end(`<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener('error',e=>bad.push(e.message));addEventListener('unhandledrejection',e=>bad.push('unhandled '+e.reason));{const T=setTimeout,I=setInterval;window.setTimeout=(f,ms,...a)=>T(f,ms>=900?ms/20:ms,...a);window.EventSource=function(){return{addEventListener(){}}}}window.FIXTURE=${JSON.stringify(state())}</script><script></script>` + served.server + served.without('dictate.js')); }
  if (q.url.split('?')[0] === '/api/summary/state') return mode === 'away' ? json({}, 503) : json(state());
  if (q.method !== 'POST') return json({}, 404);
  const body = raw ? JSON.parse(raw) : {}, path_ = q.url; if (!/(message|answer|revert|dismiss|good)$/.test(path_)) return json({});
  tries.push({path: path_, body, mode});
  if (mode === 'away') return tries.length % 2 ? json({}, 503) : q.socket.destroy();
  if (mode === 'refuse') return json({error: 'no'}, 404);
  const refused = rule(path_, body); if (refused) return json(refused);
  const known = stored.find(x => x.body.n === body.n), out = {status: 'ok', delivered: true, at: at + body.n, ...(path_.endsWith('dismiss') ? {status: 'dismissed', undo_s: 6} : path_.endsWith('/good') ? {status: body.on ? 'good' : 'open'} : {})};
  if (!known) stored.push({path: path_, body});
  if (mode === 'lost') { mode = 'well'; return q.socket.destroy(); }                    // it is stored, and nobody hears of it
  json(known ? {...out, repeat: true} : out); }); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r)); base = 'http://127.0.0.1:' + server.address().port + '/';
  const out = {}, t = await require('./touch.cjs').open('front-page-again-' + process.pid), names = l => l.map(x => x.path.split('/').pop() + (x.body.ask ? ' ' + x.body.ask : '')).join();
  const go = async () => { stored = []; tries = []; mode = 'well'; await t.go(base, 402, 874); await t.wait(600); await t.js(`window.said=[];new MutationObserver(()=>{const e=document.querySelector('.toast');if(e.classList.contains('on'))said.push(e.innerText.trim())}).observe(document.querySelector('.toast'),{attributes:true,childList:true,subtree:true});0`); };      // what it says is gone quickly on this clock
  const type = x => t.js(`(()=>{const e=document.querySelector('.say .tx');e.focus();document.execCommand('insertText',false,${JSON.stringify(x)});document.querySelector('.say .send').click()})()`);
  const top = id => t.js(`(c=>c&&c.dataset.id==='${id}')([...document.querySelectorAll('.card')].find(c=>!c.inert))`), tap = (id, s) => t.js(`document.querySelector('.card[data-id="${id}"] ${s}').click()`), line = () => t.js(`(document.querySelector('.say .st_ span')||{}).textContent`), toast = () => t.js(`said.join('|')`);
  try {
    await go(); mode = 'lost'; await type('Is the lamp there?'); await t.wait(1200);
    out['the reply was lost: sent again with the same number, stored once'] = tries.length === 2 && tries[0].body.n === tries[1].body.n && /^[A-Za-z0-9._-]{12,64}$/.test(tries[0].body.n) && stored.length === 1 && /^Delivered/.test(await line());
    await go(); mode = 'lost'; await tap('k:1', '.opt'); await t.wait(1400); out['an answer as well'] = names(stored) === 'answer k:1' && tries.length === 2 && /Turning the block on/.test(await t.js(`document.querySelector('.card[data-id="k:1"]').textContent`));

    await go(); mode = 'away'; await type('Is the lamp there?'); await t.wait(400); await tap('k:1', '.opt'); await t.wait(500); const during = names(stored);
    out['away: it says so, and nothing is given back'] = during === '' && await toast() === '' && /Waiting for the server|Sending/.test(await line()); await t.wait(2200);
    const knocks = tries.length; mode = 'well'; await t.wait(1600); out['it answers again: all of it, once, in order, without a touch'] = names(stored) === 'message k:1,answer k:1' && knocks < 20       /* Chrome repeats a cut connection by itself */ && /^Delivered/.test(await line());

    await go(); mode = 'away'; await tap('k:1', '.opt'); await t.wait(900); await t.js(`void SUMMARY_TRANSPORT.revert({ask:'k:1',only:${JSON.stringify(tries[0].body.n)}}).catch(()=>{})`); await t.wait(200); mode = 'well'; await t.wait(1600); out['an answer and taking it back stay in their order'] = names(stored) === 'answer k:1,revert k:1';
    // yes, 'Change your answer', no: with nothing getting through for two minutes; and with the yes already there
    const press = words => t.js(`(b=>{b.click();return 1})([...document.querySelectorAll('.ct button,.sheet.show button,.card[data-id="k:1"] button')].filter(b=>b.offsetParent&&b.textContent.trim()===${JSON.stringify(words)})[0])`), change = async () => { await tap('k:1', 'h2'); await t.wait(700); await press((await t.js(`[...document.querySelectorAll('.ct button,.sheet.show button,.card[data-id="k:1"] button,.big[data-id="k:1"] button')].some(b=>b.offsetParent&&b.textContent.trim()==='Edit your answer')`)?'Edit your answer':'Change your answer')); await t.wait(700); }, shut = () => t.js(`document.querySelector('.sheet').classList.contains('show')&&dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));0`);
    const says = () => t.js(`document.querySelector('.card[data-id="k:1"]').innerText.replace(/\\s+/g,' ')`), stands = () => { const l = stored.filter(x => /(answer|revert)$/.test(x.path)); return l.length && l[l.length - 1].path.endsWith('answer') ? l[l.length - 1].body.text : ''; };
    began = false; await go(); mode = 'away'; await tap('k:1', '.opt'); await t.wait(200); await change(); await press('No'); await shut(); await t.wait(4500); mode = 'well'; await t.wait(1800); out['two minutes away: their last word stands'] = names(stored) === 'answer k:1,answer k:1' && stands() === 'No' && stored[1].body.instead.only === stored[0].body.n;
    await go(); await tap('k:1', '.opt'); await t.wait(900); mode = 'away'; await change(); await press('No'); await shut(); await t.wait(4500); mode = 'well'; await t.wait(1800); out['the same with the yes already there'] = names(stored) === 'answer k:1,answer k:1' && stands() === 'No'; began = true;
    await go(); await tap('k:1', '.opt'); await t.wait(2600); mode = 'away'; await change(); await press('No'); await shut(); await t.wait(3000); mode = 'well'; await t.wait(1800); out['its session at work: taken back, and then no'] = names(stored) === 'answer k:1,revert k:1,answer k:1' && stands() === 'No';
    // phone: a yes it had from the server is taken back, and no; meanwhile, on the desk, that yes was changed to something else
    const desk = (ask, text, n) => { stored.push({path: '/api/summary/revert', body: {ask, n: n + '-r'}}, {path: '/api/summary/answer', body: {ask, option: 'own-words', text, n}}); };
    await go(); await tap('k:1', '.opt'); await t.wait(2600); out['a yes from the server has a time for a name'] = await t.js(`(a=>!a.n&&!!a.at)(SUMMARY_VIEW.find('k:1').a.answer)`); mode = 'away'; await change(); await press('No'); await shut(); await t.wait(700); desk('k:1', 'Maybe.', 'desk-0000000003'); mode = 'well'; await t.wait(2200);
    out['what they answered on the desk since stays, and is told'] = stands() === 'Maybe.' && names(stored) === 'answer k:1,revert k:1,answer k:1' && /Your answer “Maybe\.” stands\. Change your answer/.test(await says());
    await go(); await tap('k:1', '.opt'); await t.wait(2600); mode = 'away'; await t.js(`[...document.querySelectorAll('.card[data-id="k:1"] button')].find(b=>b.textContent==='Good for now').click()`); await t.wait(500); desk('k:1', 'Maybe.', 'desk-0000000004'); mode = 'well'; await t.wait(1600); out['nor is that one put away with the old one'] = !stored.some(x => /dismiss$/.test(x.path)) && /“Maybe\.” stands/.test(await says());
    await go(); await t.js(`document.querySelector('.card[data-id="k:1"] h2').click()`); await t.wait(500); await t.js(`[...document.querySelectorAll('.sheet .link_')].find(b=>/need this/.test(b.textContent)).click()`); let undo = false; for (let i = 0; i < 40 && !undo; i++) { await t.wait(15); undo = await t.js(`!!document.querySelector('.toast.on button')`); }       /* six seconds are 0.3 on this clock */ mode = 'away'; await t.js(`document.querySelector('.toast button').click()`); await t.wait(300); out['an undo says which dismissal it means'] = undo && tries.some(x => /revert$/.test(x.path) && x.body.at === at + stored[0].body.n);
    // another answer stands, given on another device
    await go(); stored.push({path: '/api/summary/answer', body: {ask: 'k:1', option: 'y', text: 'Yes', n: 'desk-0000000001'}}); await tap('k:1', '.opt:nth-of-type(2)'); await t.wait(900); const met = await says(); out['another answer stands: it says so'] = /Your answer “Yes” stands\. Change your answer/.test(met) && /Another answer of yours stands/.test(await toast()) && stored.length === 1;
    await t.wait(1500); out['and still does after a refresh'] = /Your answer “Yes” stands/.test(await says()); await t.js(`document.querySelector('.card[data-id="k:1"] .unsent_ .link_').click()`); await t.wait(900); out['from there it is changed'] = names(stored) === 'answer k:1,revert k:1' && /Yes No/.test(await says());
    await go(); stored.push({path: '/api/summary/answer', body: {ask: 'k:1', option: 'y', text: 'Yes', n: 'desk-0000000001'}}); await tap('k:1', 'h2'); await t.wait(700); await t.js(`(()=>{const e=document.querySelector('.foot .tx');e.focus();document.execCommand('insertText',false,'Only on Saturdays.');document.querySelector('.foot .send').click()})()`); await t.wait(1500); out['their own words are not lost by it'] = stored.length === 1 && /“Yes” stands/.test(await says()); await t.js(`document.querySelector('.card[data-id="k:1"] .unsent_ .link_').click()`); await t.wait(900); await tap('k:1', 'h2'); await t.wait(800); out['they are in its box'] = await t.js(`document.querySelector('.foot .tx').innerText.trim()`) === 'Only on Saturdays.';
    await go(); stored.push({path: '/api/summary/answer', body: {ask: 'k:1', option: 'y', text: 'Yes', n: 'desk-0000000001'}}); await tap('k:1', '.never_'); await t.wait(1200); out['nor is a dismissal'] = stored.length === 1 && /“Yes” stands/.test(await says());
    await go(); mode = 'away'; await t.wait(800); await tap('k:1', '.never_'); await t.wait(3600); out['a dismissal that does not get through: the card is back'] = await t.js(`!!document.querySelector('.card[data-id="k:1"]')`) && /question is back|card is back/.test(await toast()); const n = tries.length; mode = 'well'; await t.wait(1500); out['and it is not dismissed after all'] = stored.length === 0 && tries.length === n;
    await go(); mode = 'refuse'; await type('Is the lamp there?'); await t.wait(900); out['a refusal: once, and the words are back'] = tries.length === 1 && await t.js(`document.querySelector('.say .tx').innerText.trim()`) === 'Is the lamp there?' && /didn.t send/.test(await toast());
    await go(); await type('Is it?'); await t.wait(700); await type('Is it?'); await t.wait(900); out['the same words twice, meant twice'] = stored.length === 2 && stored[0].body.n !== stored[1].body.n;
    out['the page never leaves open which answer it means'] = played.unnamed.length === 0;
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page again (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true)), names(stored), tries.length, mode); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
