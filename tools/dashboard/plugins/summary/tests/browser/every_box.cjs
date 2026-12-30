/* One test for every box one can speak into: speak, delete all, speak again; delete a word in the middle, speak on; send, speak again. What was deleted stays
 * deleted. In the real app, with its real recorder; the sound and the recogniser are played. A new box goes into BOXES. BOX=... runs a part. */
'use strict';
const assert = require('assert/strict'), fs = require('fs'), os = require('os'), path = require('path'), http = require('http'), net = require('net');
const {execFileSync} = require('child_process'), root = path.resolve(__dirname, '../../../../../..');
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'every-box-')), env = {...process.env, AUTONOMY_ORGS_DIR: path.join(home, 'orgs')};
for (const k of ['GRAPH_DB', 'GRAPH_ORG', 'GRAPH_API']) delete env[k];
const mock = (...a) => execFileSync(process.env.PYTHON || 'python3', ['-m', 'tools.dashboard.mock_server', ...a], {cwd: root, env, stdio: 'ignore', timeout: 60000});
const free = () => new Promise(ok => { const s = net.createServer().listen(0, '127.0.0.1', () => { const {port} = s.address(); s.close(() => ok(port)); }); });
const now = Date.now(), T = m => new Date(now - m * 6e4).toISOString(), src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'}, opt = id => ({id, label: 'Answer ' + id, then: {title: 'x', steps: []}});
const q = (id, more) => ({id, ask: 'Question ' + id + '?', why: 'Two members asked.', default: 'y', detail: [], ref: src, asked_at: T(9), updated_at: T(9), seen_at: T(1), state: 'ask', options: [opt('y'), opt('n')], link: {label: 'Open the drawing', href: '/design/d1'}, ...more});
const DOC = {note: 'n1', org: 'o', version: 3, title: 'Rules', lines: [], suggestions: [], said: [], writer: {ref: 'w@alpha', label: 'The keeper'}, blocks: [{id: '0', kind: 'paragraph', level: 0, marker: '', sentences: [{id: '0.0', start: 0, end: 14, lead: false, spans: [{t: 'Lock the '}, {t: 'door.', h: '/present/p1'}]}, {id: '0.1', start: 15, end: 30, lead: false, spans: [{t: 'Sweep the room.'}]}]}]};
const page = {version: 'x', generated_at: T(0), selected: {org: 'o', topic: 'a'}, look: {}, auto: {org: 'o', to: {ref: 's7@alpha', label: 'Auto'}, state: 'idle', design: '11111111-2222-4333-8444-555555555555', machine: 'alpha', opens: true, lines: []},
  orgs: [{id: 'o', name: 'Library', updated_at: T(9), messages: [], overview: {where: 'All is well.', at: T(5), aim: 'Tools for all.', now: [{id: 'i1', text: 'Counting the drills', detail: 'Forty so far.', refs: [], topic: 'a', at: T(4), session: {ref: 's1@alpha', label: 'Lending desk'}}], done: [], next: []}, talk: {to: src, lines: [], state: 'idle'},
    topics: [{id: 'a', label: 'Lending', title: 'Lending', now: '', source: src, asks: [q('q1'), q('q2')], status: {headline: 'Lending runs', about: 'It runs.', at: T(6), changed: [], risks: [], next: [], decided: []}},
      {id: 'b', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's2@alpha', label: 'Desk'}, asks: [q('q3', {ref: {kind: 'session', ref: 's2@alpha', label: 'Desk'}})]}]},
    {id: 'p', name: 'Orchard', updated_at: T(9), messages: [], box: {looks: true, now_names: [], named: null, holder: src}, overview: {where: 'All is well.', at: T(5), aim: 'Apples.', now: [], done: [], next: []}, topics: [{id: 'c', label: 'Trees', title: 'Trees', now: '', source: src, asks: []}]}]};
const WORK = {id: 'd1', design_id: 'd1', title: 'A drawing', description: '', status: 'pending', created_at: T(9), revisions: ['d1'], creator_session_id: 's1@alpha', variants: [{id: 'main', html: '<!doctype html><body><section>Drawn</section></body>'}]};
/* Two modes: with voice.reset_suppression and front_page.own_microphone on, and MODE=plain with both off, as a new installation has them when only the
 * dictation is switched on. There nobody can make the recogniser forget: it goes on sending the whole sentence. */
const PLAIN = process.env.MODE === 'plain';
const got = []; let refuse = 0; const front = port => http.createServer((q, a) => {
  const flags = {'voice.client_enabled': true, 'voice.voiceover_enabled': true, 'voice.reset_suppression': !PLAIN, 'front_page.own_microphone': !PLAIN}, url = decodeURIComponent(q.url), json = (x, s = 200) => { a.writeHead(s, {'content-type': 'application/json'}); a.end(JSON.stringify(x)); };
  if (q.method === 'POST' && /^\/api\/summary\/(message|answer|document\/n1\/say)$/.test(url)) { let b = ''; q.on('data', d => b += d); q.on('end', () => { b = JSON.parse(b); got.push({url, ...b}); if (refuse) setTimeout(json, 500, {error: 'ended'}, refuse); else json({key: 'k', delivered: true}); }); return; }
  if (/^\/api\/summary\/document\/n1(\?|$)/.test(url)) return json(DOC);
  if (/^\/api\/design\/d1(\/full)?(\?|$)/.test(url)) return json(WORK);
  if (url.startsWith('/api/session/send')) { let b = ''; q.on('data', d => b += d); q.on('end', () => { b = JSON.parse(b); got.push({url, text: b.message || b.text || '', to: b.tmux_session || b.session || ''}); if (refuse) setTimeout(json, 600, {ok: false, error: 'ended'}, refuse); else json({ok: true}); }); return; }
  if (url.startsWith('/api/summary/state')) return json(page);
  if (url.startsWith('/api/feature-flags')) return json({flags});
  if (url.startsWith('/api/graph/settings-key/autonomy.schema?key=dashboard.feature_flags#')) return json({payload: {set_id: 'dashboard.feature_flags', schema_revision: 1}});
  if (url.startsWith('/api/graph/settings/dashboard.feature_flags')) return json({members: Object.keys(flags).map(key => ({key, payload: {enabled: flags[key]}}))});
  const up = http.request({port, host: '127.0.0.1', path: q.url, method: q.method, headers: q.headers}, r => { a.writeHead(r.statusCode, r.headers); r.pipe(a); }); up.on('error', () => a.destroy()); a.on('close', () => up.destroy()); q.pipe(up); });

/* a microphone and a recogniser that is played. Like the real one it keeps the sentence it is hearing and sends all of it again with each word, until it is reset or told to forget. */
const PLAYED = `(()=>{const PLAIN=${process.env.MODE === 'plain'};window.slips=[];addEventListener('error',e=>slips.push(e.message));if(window!==top)return;
  window.MediaDevices&&Object.defineProperty(MediaDevices.prototype,'getUserMedia',{value:async()=>{window.asked=(window.asked||0)+1;const c=new AudioContext(),o=c.createOscillator(),g=c.createGain(),d=c.createMediaStreamDestination();g.gain.value=.2;o.connect(g).connect(d);o.start();window.KEEP=[c,o,g,d];return d.stream}});
  const Real=WebSocket,E=window.EAR={on:false,hears:[],epoch:0,ws:null,resets:0};
  E.at=0;E.send=()=>E.in({type:'transcript',kind:'partial',text:E.hears.join(' '),epoch:E.epoch,ts_ms:1,start_ms:E.at});E.say=w=>{if(!E.on||!E.ws)return false;E.hears.push(w);E.send();return true};
  E.closes=()=>{const text=E.hears.join(' ');E.hears=[];E.in({type:'transcript',kind:'final',text,epoch:E.epoch,ts_ms:1,start_ms:E.at});E.at+=3000};E.drops=()=>{E.hears=[];E.at+=3000};
  E.again=()=>E.on&&E.hears.length&&E.send();
  E.in=f=>E.ws&&E.ws.dispatchEvent(new MessageEvent('message',{data:JSON.stringify(f)}));
  window.WebSocket=function(u,p){if(!/\\/ws\\/voice/.test(u))return p?new Real(u,p):new Real(u);const w=new EventTarget();w.readyState=0;w.url=u;let n=0;const id='c'+Math.random(),st=()=>setTimeout(()=>E.ws===w&&E.in({type:'voice_state',connection_id:id,fsm_state:E.on?'listening':'muted',upstream:'ready',epoch:E.epoch}),3);
    w.close=()=>{w.readyState=3;if(E.ws===w){E.ws=null;E.on=false;E.hears=[]}setTimeout(()=>w.dispatchEvent(new Event('close')),1)};
    w.send=x=>{if(typeof x!=='string'){if(E.on&&++n%3===0)E.in({type:'audio_flow',connection_id:id,forwarded:n});return}const m=JSON.parse(x);if(m.type==='start'||m.type==='unmute'){E.on=true;st()}if(m.type==='mute'){E.on=false;st()}
      if(m.type==='reset'){E.resets++;if(!PLAIN)E.hears=[];setTimeout(()=>{if(!PLAIN)E.epoch++;E.in({type:'buffer_state',text:'',epoch:E.epoch,audio_ready_token:'t'})},15)}};
    E.ws=w;E.epoch=0;E.hears=[];setTimeout(()=>{w.readyState=1;w.dispatchEvent(new Event('open'))},10);return w};Object.assign(window.WebSocket,{CONNECTING:0,OPEN:1,CLOSING:2,CLOSED:3})})()`;
(async () => {
  const port = await free(), out = {}, t = await require(process.env.TOUCH || './touch.cjs').open('every-box-' + process.pid), f = front(port), js = e => t.js(e);
  const eq = (n, a, b) => { out[n] = JSON.stringify(a) === JSON.stringify(b); if (!out[n]) console.log('NOT', n, JSON.stringify(a), JSON.stringify(b)); };
  const until = async (e, ms = 6000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(30)) if (await js(`(()=>{try{return !!(${e})}catch(_){return false}})()`).catch(() => false)) return true; return false; };
  const V = `Alpine.store('voice')`, F = `document.getElementById('summary-frame').contentWindow`, Q = s => `${F}.document.querySelector(${JSON.stringify(s)})`, T = s => `document.querySelector(${JSON.stringify(s)})`;
  let at = ''; const load = async p => { await js('window.old=1;0').catch(() => 0); await t.send('Page.navigate', {url: at + p}); assert(await until(`!window.old&&window.Alpine&&${V}&&${V}.enabled&&window.navigateTo`, 15000), 'the app is there'); if (t.touch) { await t.touch('touchStart', 200, 3); await t.touch('touchEnd'); } };       // one real touch: without it Chromium lets no sound run
  const go = async p => { await js(`navigateTo(${JSON.stringify(p)});0`); await until(`location.pathname===${JSON.stringify(p)}`); await t.wait(500); }, ready = () => until(`${F}.SUMMARY_VIEW&&${F}.AutoPage&&${F}.document.querySelector('.say .ed.can-talk')`);
  const front_ = (open, box) => ({pauses: true, open: async () => { await load('/summary'); assert(await ready(), 'the front page is there'); await t.wait(400); await open(); assert(await until(`${Q(box)}.classList.contains('can-talk')&&${Q(box)}.getClientRects().length`), box); await t.wait(400); },
    mic: `${Q(box)}.querySelector('.mic')`, text: `${Q(box)}.value`, edit: x => `(e=>{e.box.textContent=${JSON.stringify(x)};e.box.dispatchEvent(new (${F}.Event)('input',{bubbles:true}))})(${Q(box)})`, send: `${Q(box)}.querySelector('.send')`});
  const topic = id => js(`${F}.document.querySelector('.topics [data-id="${id}"]').click();0`);
  /* every box one can speak into: how it is opened, its microphone, its words, a change by hand, Send */
  const BOXES = {
    'under a card': front_(() => topic('b'), '.say .ed'),
    'a card\'s conversation': front_(async () => { await topic('b'); await js(`${F}.CardTalk.open('q3');0`); }, '.ct .ed'),
    'a document': front_(async () => { await js(`${F}.DocumentView.open({note:'n1'});0`); await until(Q('.dv-any .ed')); }, '.dv-any .ed'),
    'Auto\'s page': front_(() => js(`${F}.AutoPage.on()||${F}.AutoPage.show();0`), '.au .ed'),
    'the capsule\'s keyboard': {open: async () => { await load('/sessions'); await js(`getSessionStore('s1@alpha').isLive=true;${V}.bindSession('s1@alpha');${V}.setMicMode('muted');0`); await t.wait(500); await js(`${V}.openSheet();0`); await until(T('.voice-sheet__buffer') + '.getClientRects().length'); }, mic: T('.voice-sheet__mic'),
      text: `${T('.voice-sheet__buffer')}.value`, edit: x => `(e=>{e.value=${JSON.stringify(x)};e.dispatchEvent(new Event('input',{bubbles:true}))})(${T('.voice-sheet__buffer')})`, send: T('.voice-sheet__send'), after: `${V}.sheetOpen||${V}.openSheet()`},
  };
  try {
    mock('start', '--port', String(port)); await new Promise(ok => f.listen(0, '127.0.0.1', ok)); at = 'http://127.0.0.1:' + f.address().port;
    await t.go('data:text/html,<script>SUMMARY_VIEW=1</script>', 402, 874); await t.send('Page.enable'); await t.send('Page.addScriptToEvaluateOnNewDocument', {source: PLAYED});
    const only = (process.env.BOX || '').split(';').filter(Boolean);
    for (const x of only) assert(BOXES[x] || x === 'over a design', 'no such box: ' + x);
    for (const [name, b] of Object.entries(BOXES)) {
      if (only.length && !only.includes(name)) continue;
      const text = async () => (await js(b.text)).replace(/\s+/g, ' ').trim();
      const listen = async () => { if (await js(`EAR.on&&${V}.micMode==='listening'`)) return; await js(`(${b.mic}).click();0`); assert(await until(`EAR.on&&${V}.micMode==='listening'`, 5000), name + ': it listens'); await t.wait(150); };
      const say = async (...w) => { await listen(); for (const x of w) { if (!await js(`EAR.say(${JSON.stringify(x)})`)) { await t.wait(400); await listen(); assert(await js(`EAR.say(${JSON.stringify(x)})`), name + ': it hears ' + x); } await t.wait(45); } await t.wait(120); };
      const edit = async x => { await js(b.edit(x) + ';0'); await t.wait(60); await js('EAR.again();0'); await t.wait(150); };
      const fresh = async () => { await js('localStorage.clear();sessionStorage.clear();0').catch(() => 0); await b.open(); };
      await load('/sessions'); await fresh();
      await say('one', 'two', 'three'); eq(name + ': it hears', await text(), 'one two three');
      await edit(''); eq(name + ': all deleted, also when the recogniser says it once more', await text(), ''); eq(name + (b.pauses ? ': a change by hand pauses the microphone, as typing does on the front page' : ': the microphone stays on'), await js('EAR.on'), !b.pauses); await js(`EAR.hears[1]&&(EAR.hears[1]='too',EAR.again());0`); await t.wait(120); eq(name + ': nor when it corrects a word of them', await text(), ''); await say('four'); eq(name + ': then only what is said after', await text(), 'four'); await say('five'); eq(name + ': and so on', await text(), 'four five');
      await say('wrong', 'six'); await edit('four five six'); eq(name + ': a word in the middle deleted', await text(), 'four five six'); await say('seven', 'eight'); eq(name + ': it stays deleted, and what is said follows', await text(), 'four five six seven eight');
      await edit('four five and six seven eight'); await say('and', 'more'); eq(name + ': a word put into the middle while they speak', await text(), 'four five and six seven eight and more');
      await js(`${V}.setMicMode('muted');0`).catch(() => 0); await t.wait(700); await edit('Typed with the microphone off.'); await say('spoken'); eq(name + ': typed with the microphone off, then spoken', await text(), 'Typed with the microphone off. spoken');
      await edit('four'); await edit('fo'); await edit('f'); await say('nine'); eq(name + ': deleted letter by letter', await text(), 'f nine');
      // another sentence that begins with the same words: it goes on in the same breath, the old one was closed, it was never closed, the connection was renewed
      for (const [how, what] of [['in the same breath', '0'], ['the old one closed', 'EAR.closes()'], ['the old one never closed', 'EAR.drops()'], ['the connection renewed', 'EAR.ws&&EAR.ws.close()']]) {
        await edit(''); if (!PLAIN) await t.wait(60); await say('book', 'the', 'room'); await edit(''); await js(what + ';0'); await t.wait(what.includes('close()') ? 1500 : 120); await until(`EAR.ws&&${V}.connState!=='disconnected'`); eq(`${name}: deleted, ${how}: nothing comes back`, await text(), ''); await say('book', 'the', 'hall'); eq(`${name}: deleted, ${how}: the new sentence stands there whole`, await text(), 'book the hall'); }
      // a deleted sentence of one word, corrected since; the next one soon after a short one that was closed; the recogniser's clock begins at 0 again
      await js('EAR.closes();0'); await edit(''); await say('read'); await edit(''); await js(`EAR.hears[0]&&(EAR.hears[0]='red',EAR.again());0`); await t.wait(120); eq(name + ': one word deleted, then corrected by the recogniser: it stays away', await text(), ''); await say('book'); eq(name + ': and what follows it stands there', await text(), 'book');
      await js('EAR.closes();0'); await edit(''); await say('close', 'the', 'door'); await edit(''); await js('EAR.at-=1000;EAR.again();0'); await t.wait(120); eq(name + ': deleted, and the recogniser puts its beginning a second earlier: it stays away', await text(), ''); await say('now'); eq(name + ': and what follows it stands there', await text(), 'now'); await js('EAR.at+=1000;0');
      await js('EAR.closes();0'); await edit(''); await say('no'); await edit(''); await js('EAR.closes();EAR.at-=2500;0'); await t.wait(120); await say('book', 'it'); eq(name + ': the next sentence half a second after a short one', await text(), 'book it');
      await js('EAR.closes();0'); await edit(''); await say('book', 'the', 'room'); await edit(''); await js('EAR.hears=[];EAR.at=0;0'); await say('book', 'the', 'hall'); eq(name + ': its clock begins again: the new sentence stands there whole', await text(), 'book the hall');
      await edit('f nine');
      got.length = 0; await js(`(${b.send}).click();0`); await t.wait(900); if (b.after) await js(b.after + ';0'); eq(name + ': sent, it is empty', await text(), ''); await say('ten', 'eleven'); eq(name + ': and what is said then stands alone', await text(), 'ten eleven');
      eq(name + ': what was sent is what stood there', got.map(m => m.text), ['f nine']);
      eq(name + ': no errors', (await js('slips')).filter(x => !/resumeError/.test(x)), []);       // the design page's session card asks for a name that page lacks
    }
    if (!PLAIN && (!only.length || only.includes('over a design'))) {        // without the switch no dictation goes on over a design
      // begun in a card, changed over a design in the capsule's keyboard, and back: the card's box holds what is left, and nothing else comes again
      const card = BOXES['a card\'s conversation'], keys = BOXES['the capsule\'s keyboard']; await load('/sessions'); await js('localStorage.clear();sessionStorage.clear();0'); await card.open(); await js(`(${card.mic}).click();0`); assert(await until(`EAR.on&&${V}.micMode==='listening'`), 'it listens');
      const say = async (...w) => { for (const x of w) { await until('EAR.on'); await js(`EAR.say(${JSON.stringify(x)})`); await t.wait(45); } await t.wait(120); }; await say('keep', 'this', 'not', 'that');
      await go('/design/d1'); await js(`${V}.openSheet();0`); await until(T('.voice-sheet__buffer') + '.getClientRects().length'); eq('over a design: the keyboard has the card\'s words', await js(keys.text), 'keep this not that'); await js(keys.edit('keep this') + ';0'); await t.wait(150);
      await js(`${V}.dismissSheet();${V}.setMicMode('listening');0`); await until('EAR.on'); await t.wait(200); await say('and', 'on'); eq('over a design: deleted there, and spoken on', await js(`${V}.bufferText`), 'keep this and on');
      await js('history.back();0'); await until(`${Q('.ct .ed')}.classList.contains('talking')`, 8000); await t.wait(200); eq('back in the card: only what is left', await js(`${Q('.ct .ed')}.value`), 'keep this and on'); await say('here'); eq('and it goes on there', await js(`${Q('.ct .ed')}.value`), 'keep this and on here');
    }
    // the server refuses a message sent from the capsule: it says so, without opening the box or switching the microphone off, and shows the way
    if (!only.length || only.includes('the capsule\'s keyboard')) {
      const name = 'the capsule\'s keyboard', b = BOXES[name], say = async (...w) => { for (const x of w) { await js(`EAR.say(${JSON.stringify(x)})`); await t.wait(40); } await t.wait(120); };
      const line = () => js(`(e=>e.getClientRects().length?e.textContent.replace(/\\s+/g,' ').trim():'')(${T('[data-testid=voice-unconfirmed]')})`), toasts = () => js(`[...document.querySelectorAll('#toast-container .toast')].map(e=>e.textContent)`), capsule = () => js(`Alpine.$data(document.querySelector('.voice-sheet')).runCapsuleAction('send');0`);
      await load('/sessions'); await js('localStorage.clear();sessionStorage.clear();0'); await b.open(); if (!await js('EAR.on')) await js(`(${b.mic}).click();0`); assert(await until(`EAR.on&&${V}.micMode==='listening'`), name + ': it listens');
      refuse = 409; await say('first', 'message'); await js(`(${b.send}).click();0`); await t.wait(150); await say('newer', 'words'); await until(`document.querySelector('#toast-container .toast')`, 4000);
      eq(name + ': refused with the box shut: it is said once, the box stays shut and the microphone on', [await toasts(), await js(`${V}.sheetOpen`), await js('EAR.on'), await js(`${V}.bufferText`)], [['Message not confirmed'], false, true, 'newer words']);
      await capsule(); await t.wait(200); eq(name + ': Send on the shut capsule while that stands there: not said twice, and the words stay', [await toasts(), await js(`${V}.bufferText`)], [['Message not confirmed'], 'newer words']);
      await js(`document.querySelector('#toast-container .toast').remove();0`); await capsule(); await t.wait(200); eq(name + ': and once it is gone, Send says why nothing goes', await toasts(), ['Message not confirmed']);
      await js(`${V}.openSheet();0`); await t.wait(300); eq(name + ': in the box stands the line with the way to the session, and the notice is gone', [await line(), await toasts()], ['Not confirmed Open session', []]);
      await js(`(${b.send}).click();0`); await t.wait(200); eq(name + ': a second message waits, and nothing else is said', [await js(`${V}.sheetError`), await js(`${V}.bufferText`), got.filter(m => /newer/.test(m.text)).length], ['', 'newer words', 0]);
      refuse = 0; await js(`getSessionStore('s1@alpha').outbox=null;0`); await t.wait(200); eq(name + ': it did arrive: the line is gone', await line(), ''); await js(`(${b.send}).click();0`); await t.wait(500); eq(name + ': and the newer one goes out', got.filter(m => /newer words/.test(m.text)).length, 1);
    }
    const failed = Object.entries(out).filter(([, ok]) => ok !== true).map(x => x[0]); assert.deepEqual(failed, []); assert(Object.keys(out).length, 'nothing was checked'); console.log('PASS words changed by hand, in every box (' + (PLAIN ? 'plain, ' : '') + Object.keys(out).length + ' checks)');
  } finally { await t.close(); try { mock('stop', '--port', String(port)); } catch (_) {} f.closeAllConnections(); f.close(); fs.rmSync(home, {recursive: true, force: true}); }
})().catch(e => { console.error(e); process.exitCode = 1; });
