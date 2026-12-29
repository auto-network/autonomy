/* The page that was closed before something went out: the server, the page and the hands that closed.cjs and last_word.cjs share (auto-5459p).
 * The real seam and page; drafts are kept on the device as dictate.js does. `ahead` moves the page's clock, and its waits run twentyfold; with `quick` an hour takes 4 s. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const read = f => fs.readFileSync(path.resolve(__dirname, '../../page/' + f), 'utf8'), front = require('./served.cjs');
const at = '2026-12-22T22:00:00Z', ref = {kind: 'session', ref: 's@a', label: 'The lending desk'};
const ask = id => ({id, ask: 'Block ' + id + '?', why: 'w', default: 'y', detail: [], ref, asked_at: at, state: 'ask', updated_at: at, seen_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'Turning the block on', steps: []}}, {id: 'n', label: 'No', then: {title: 'x', steps: []}}]});
const final = a => { a.options[0].then.final = true; return a; }; let served = 0;      // no state is quite like the last one, as on a busy evening
const played = require('./played_rule.cjs'), rule = played.make(() => stored, id => state().orgs[0].topics[0].asks.find(a => a.id === id).answer);
let more = () => null, change = s => s, mode = 'well', stored = [], tries = [], base;
/* the server as it is built: a number it knows gets the first result */
function state() { const s = {version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'}, look: {}, orgs: [{id: 'o', name: 'Library', updated_at: at + stored.length + '.' + ++served, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref, asks: [ask('k:1'), final(ask('k:2')), ask('k:3')]}]}]}, asks = s.orgs[0].topics[0].asks;
  for (const x of stored) { const a = asks.find(a => a.id === x.body.ask), k = x.path.split('/').pop();
    if (k === 'message') s.orgs[0].messages = [{id: 'msg:' + x.body.n, place: x.body.ask ? {kind: 'card', ref: x.body.ask, about: x.body.about} : {kind: 'section', ref: 'a', about: ''}, to: ref, text: x.body.text, at, state: 'delivered', updated_at: at, seen_at: at}];
    if (k === 'answer' && a) a.answer = {option: x.body.option, label: x.body.text, text: x.body.text || 'A photo', ...(x.body.files ? {files: x.body.files.map(({name, ...up}) => ({name, href: '/api/session/' + up.session + '/output/' + up.rel_path, image: true, up}))} : {}), at: at + x.body.n, work: x.body.option === 'own-words' ? {state: 'queued', title: 'Sent to the session', title_ours: true, steps: [], at} : {state: 'working', title: 'Turning the block on', steps: [], at}};
    if (k === 'better' && a) a.better = {state: 'asked'};
    if (k === 'revert' && a) delete a.answer; if (k === 'dismiss') asks.splice(asks.indexOf(a), 1); if (k === 'good' && a) { if (x.body.on) a.good = at; else delete a.good; } }
  return change(s); }
const server = http.createServer((q, r) => { let raw = ''; q.on('data', d => { raw += d; }); q.on('end', () => {
  const json = (o, code = 200) => { r.writeHead(code, {'Content-Type': 'application/json'}); r.end(JSON.stringify(o)); };
  if (q.url.startsWith('/?')) { const ahead = +new URL(q.url, 'http://x').searchParams.get('ahead') || 0; r.setHeader('Content-Type', 'text/html; charset=utf-8'); return r.end(`<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener('error',e=>bad.push(e.message));addEventListener('unhandledrejection',e=>bad.push('unhandled '+e.reason));{const N=Date.now.bind(Date);Date.now=()=>N()+${ahead};const T=setTimeout,I=setInterval;window.setTimeout=(f,ms,...a)=>T(f,ms>=3e6&&window.quick?ms/900:ms>=900&&!(window.slow&&ms===window.slow)?ms/20:ms,...a);window.setInterval=(f,ms,...a)=>I(f,ms>=5000?ms/20:ms,...a);window.EventSource=function(){return{addEventListener(){}}}}window.FIXTURE=${JSON.stringify(state())}</script><script></script>` + front.server + front.without('dictate.js').replace('var drafts={}', "var drafts=window.DR=JSON.parse(localStorage.dr||'{}');setInterval(function(){localStorage.dr=JSON.stringify(drafts)},50)")); }
  if (q.url.startsWith('/static/js/lib/auto-moves.js')) { r.setHeader('Content-Type', 'text/javascript; charset=utf-8'); return r.end(require('fs').readFileSync(require('path').join(__dirname, '../../../../static/js/lib/auto-moves.js'))); }
  if (q.url.startsWith('/unlock')) { r.setHeader('Content-Type', 'text/html; charset=utf-8'); return r.end('<!doctype html><script>window.bad=[]</script><p>Sign in</p>'); }
  if (mode === 'signed out' && q.url.startsWith('/api/')) return json({error: 'authentication required'}, 401);
  if (q.url.split('?')[0] === '/api/summary/state') return mode === 'away' ? json({}, 503) : json(state());
  if (/there\.png$/.test(q.url)) { r.writeHead(200, {'Content-Type': 'image/png'}); return r.end(Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==', 'base64')); }
  if (/^\/api\/session\/[^/]+\/output\//.test(q.url) && !/\/gone\./.test(q.url)) { r.writeHead(200, {'Content-Type': 'image/svg+xml'}); return r.end('<svg xmlns="http://www.w3.org/2000/svg" width="4" height="4"/>'); }       // what was uploaded lies with its session, except a file called "gone"
  if (q.method !== 'POST') return json({}, 404);
  if (/\/upload$/.test(q.url)) { json({files: [{filename: 'shed.png', path: '/x/shed.png', rel_path: 'uploads/shed.png', mime: 'image/png', size: 9}]}); return; }
  const body = raw ? JSON.parse(raw) : {}, path_ = q.url; if (!/(message|answer|revert|dismiss|good|putback|better|cancel|start|begin|resume|restart|stopped\/away|backup\/away)$/.test(path_)) return json({});
  tries.push({path: path_, body, mode}); if (mode === 'hang') return;      // what they do gets no reply, while everything else works
  if (mode === 'away') return tries.length % 2 ? json({}, 503) : q.socket.destroy();
  if (mode === 'answers locked' && !path_.endsWith('answer')) return;      // the message gets no reply
  if (mode.endsWith('locked')) return json({status: 'locked', error: 'Your vault is locked. It goes out when you open it.'}, 503);
  if (mode === 'refuse') return json({error: 'no'}, 404);
  if (path_.endsWith('answer') && body.waited && body.ask === 'k:2') return json({status: 'ask'});
  const refused = rule(path_, body); if (refused) return json(refused);
  const own = more(path_, body); if (own && own.code) return json(own.body, own.code);
  const known = stored.find(x => x.body.n === body.n), out = {status: 'ok', delivered: true, at: at + body.n, ...(path_.endsWith('dismiss') ? {status: 'dismissed', undo_s: 6} : path_.endsWith('/good') ? {status: body.on ? 'good' : 'open'} : path_.endsWith('better') ? {status: 'asked', better: {state: 'asked'}} : {})};
  if (!known) stored.push({path: path_, body});
  if (mode.startsWith('lost')) { mode = mode === 'lost' ? 'well' : 'away'; return q.socket.destroy(); }                    // it is stored, and nobody hears of it
  Object.assign(out, own); json(known ? {...out, repeat: true} : out); }); });
exports.play = async function (name, checks) {
  await new Promise(r => server.listen(0, '127.0.0.1', r)); base = 'http://127.0.0.1:' + server.address().port + '/?';
  const out = {}, t = await require('./touch.cjs').open('front-page-' + name.replace(/ /g, '-') + '-' + process.pid), names = l => l.map(x => x.path.split('/').pop() + (x.body.ask ? ' ' + x.body.ask : '')).join();
  const open = async (ahead = 0) => { await t.go(base + 'ahead=' + ahead + '&r=' + Math.random(), 402, 874); await t.wait(500); }, fresh = async () => { change = s => s; mode = 'away'; stored = []; await t.js(`localStorage.clear();window.DR&&Object.keys(DR).forEach(k=>delete DR[k]);0`); await open(); await t.js('localStorage.clear();0'); stored = []; tries = []; mode = 'well'; };
  const text = s => t.js(`(e=>e?e.innerText.replace(/\\u00a0/g,' ').replace(/\\s+/g,' ').trim():'')(document.querySelector(${JSON.stringify(s)}))`), box = () => text('.say .tx'), line = () => text('.say .st_ span'), left = () => t.js(`Object.keys(localStorage).filter(k=>k.startsWith('sv.unsent.')).length`);
  const type = (x, s = '.say') => t.js(`(()=>{const e=document.querySelector('${s} .tx');e.focus();document.execCommand('insertText',false,${JSON.stringify(x)});document.querySelector('${s} .send').click()})()`), tap = (id, s) => t.js(`document.querySelector('.card[data-id="${id}"] ${s}').click()`), card = id => text(`.card[data-id="${id}"]`);
  const MIN = 60e3, HOUR = 60 * MIN;
  const w = {port: server.address().port, out, t, names, open, fresh, text, box, line, left, type, tap, card, MIN, HOUR, set change(f) { change = f; }, set more(f) { more = f; }, get mode() { return mode; }, set mode(m) { mode = m; }, get stored() { return stored; }, get tries() { return tries; }, set tries(l) { tries = l; }};
  try {
    await open(); await checks(w);
    out['the page never leaves open which answer it means'] = played.unnamed.length === 0;
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page ' + name + ' (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true)), names(stored), tries.length, mode); throw e; } finally { await t.close(); server.close(); }
};
