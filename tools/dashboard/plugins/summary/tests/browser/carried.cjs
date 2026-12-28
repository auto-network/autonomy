/* A dictation to Auto that goes on while its box is away (voice-store.js, carried; dictate.js, away): in the real app, through ten pages and back. The
 * capsule is its sign, and looks as ever; a screen reader hears whom it is for; Send there goes to Auto as from the box. Words are put into the app's real voice store and no microphone
 * is opened, so this says nothing about speech, nor about what an iPhone does with a microphone. */
'use strict';
const assert = require('assert/strict'), fs = require('fs'), os = require('os'), path = require('path'), http = require('http'), net = require('net');
const {execFileSync} = require('child_process'), root = path.resolve(__dirname, '../../../../../..');
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'carried-')), env = {...process.env, AUTONOMY_ORGS_DIR: path.join(home, 'orgs')};
for (const k of ['GRAPH_DB', 'GRAPH_ORG', 'GRAPH_API']) delete env[k];
const mock = (...a) => execFileSync(process.env.PYTHON || 'python3', ['-m', 'tools.dashboard.mock_server', ...a], {cwd: root, env, stdio: 'ignore', timeout: 60000});
const free = () => new Promise(ok => { const s = net.createServer().listen(0, '127.0.0.1', () => { const {port} = s.address(); s.close(() => ok(port)); }); });
const D = new Date().toISOString(), src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'}, q = {id: 'q1', ask: 'May the drill go out for a week?', why: 'Two members asked, and the rule says three days.', default: 'y', detail: [], ref: src, asked_at: D, updated_at: D, seen_at: D, state: 'ask', options: [{id: 'y', label: 'A week', then: {title: 'x', steps: []}}, {id: 'n', label: 'Three days', then: {title: 'x', steps: []}}]};
const page = {version: 'x', generated_at: D, selected: {org: 'o', topic: 'a'}, look: {}, auto: {org: 'o', to: {ref: 's7@alpha', label: 'Auto'}, state: 'idle', design: '11111111-2222-4333-8444-555555555555', machine: 'alpha', lines: []}, orgs: [{id: 'o', name: 'Library', updated_at: D, messages: [], topics: [{id: 'a', label: 'Lending', title: 'Lending', now: '', source: src, asks: [q]}]}]};
const got = []; let refuse = 0; const front = port => http.createServer((q, a) => {
  const flags = {'voice.client_enabled': true, 'voice.voiceover_enabled': true, 'voice.reset_suppression': true, 'front_page.own_microphone': true}, url = decodeURIComponent(q.url), json = (x, s = 200) => { a.writeHead(s, {'content-type': 'application/json'}); a.end(JSON.stringify(x)); };
  if (url === '/api/summary/message') { let b = ''; q.on('data', d => b += d); q.on('end', () => { b = JSON.parse(b); got.push(b); if (refuse) setTimeout(json, 500, {error: 'ended'}, refuse); else json({key: 'k', delivered: true}); }); return; }
  if (url.startsWith('/api/summary/state')) return json(page);
  if (url.startsWith('/api/feature-flags')) return json({flags});
  if (url.startsWith('/api/graph/settings-key/autonomy.schema?key=dashboard.feature_flags#')) return json({payload: {set_id: 'dashboard.feature_flags', schema_revision: 1}});
  if (url.startsWith('/api/graph/settings/dashboard.feature_flags')) return json({members: Object.keys(flags).map(key => ({key, payload: {enabled: flags[key]}}))});
  const up = http.request({port, host: '127.0.0.1', path: q.url, method: q.method, headers: q.headers}, r => { a.writeHead(r.statusCode, r.headers); r.pipe(a); }); up.on('error', () => a.destroy()); a.on('close', () => up.destroy()); q.pipe(up); });
(async () => {
  const port = await free(), out = {}, t = await require('./touch.cjs').open('front-page-carried-' + process.pid), f = front(port), js = e => t.js(e);
  const eq = (n, a, b) => { out[n] = JSON.stringify(a) === JSON.stringify(b); if (!out[n]) console.log(n, JSON.stringify(a)); };
  const until = async (e, ms = 8000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(50)) if (await js(`(()=>{try{return !!(${e})}catch(_){return false}})()`).catch(() => false)) return true; return false; };
  const V = `Alpine.store('voice')`, F = `document.getElementById('summary-frame').contentWindow`, BOX = `${F}.document.querySelector('.au .ed')`;
  const words = x => js(`${V}.setBufferText(${JSON.stringify(x)},{update:'partial'});0`), store = () => js(`[${V}.micMode,${V}.bufferText,!!${V}.carried]`), box = () => js(`[${BOX}.value,${F}.SUMMARY_VOICE.listening()]`);
  const sign = () => js(`(e=>e&&e.getClientRects().length&&e.getBoundingClientRect().right<=innerWidth?e.getAttribute('aria-label'):'')(document.querySelector('.voice-capsule'))`);
  const draft = () => js(`((JSON.parse(localStorage['autonomy.frontPage.drafts']||'{}')['auto:s7@alpha'])||{}).text||''`), go = async p => { await js(`navigateTo(${JSON.stringify(p)});0`); await until(`location.pathname===${JSON.stringify(p)}`); await t.wait(350); };
  const auto = async () => { assert(await until(`${F}.AutoPage&&${V}.enabled&&${F}.document.querySelector('.au')`), 'Auto is there'); await js(`${F}.AutoPage.on()||${F}.AutoPage.show();0`); assert(await until(`${BOX}.classList.contains('can-talk')&&${BOX}.getClientRects().length`), 'its box is there'); await t.wait(700); };
  const talk = async () => { await js(`${BOX}.querySelector('.mic').click();0`); await t.wait(150); };
  const load = async p => { await js('window.old=1;0').catch(() => 0); await t.send('Page.navigate', {url: at + p}); assert(await until(`!window.old&&window.Alpine&&${V}&&${V}.enabled&&window.navigateTo`), 'the app is there'); };
  let at = '';
  try {
    mock('start', '--port', String(port)); await new Promise(ok => f.listen(0, '127.0.0.1', ok)); at = 'http://127.0.0.1:' + f.address().port;
    await t.go('data:text/html,<script>SUMMARY_VIEW=1</script>', 402, 874); await t.send('Page.enable'); await t.send('Page.addScriptToEvaluateOnNewDocument', {source: `window.slips=[];addEventListener('error',e=>slips.push(e.message));navigator.mediaDevices&&(navigator.mediaDevices.getUserMedia=()=>{window.top.asked=(window.top.asked||0)+1;return new Promise(()=>{})})`});
    await load('/summary'); await auto(); await js(`${BOX}.value='Typed first.';0`); await talk(); let said = 'one'; await words(said); eq('the box hears', await box(), ['Typed first. one', true]);
    let all = 'Typed first. one', n = 0; for (const p of ['/presentations', '/present/d1', '/design', '/design/d1', '/graph/n1', '/sessions', '/session/s2', '/missions/m1', '/search', '/activity']) {
      await go(p); all += ' p' + ++n; await words(all); eq(p + ': it goes on, for Auto, and its words are kept', [await store(), await sign(), await draft()], [['listening', all, true], 'To Auto', all]); }
    eq('the capsule shows its buttons and nothing else', await js(`(e=>[e.innerText.replace(/[\\d\\s]/g,''),Math.round(e.getBoundingClientRect().width)-[...e.querySelectorAll('.voice-capsule__action')].filter(x=>x.offsetWidth).length*50<=8])(document.querySelector('.voice-capsule'))`), ['', true]);
    eq('the microphone was asked for once', await js('window.asked'), 1); if (process.env.SHOT) await t.shot(process.env.SHOT + 'away.png');
    await go('/summary'); eq('the front page without its box: the sign stays, and its words don\'t lie over the page', [await sign(), (await store())[0], await js(`document.querySelector('.voice-caption').getClientRects().length`)], ['To Auto', 'listening', 0]); await auto(); eq('its box is back: the dictation is in it again', [await box(), (await store())[2], await sign()], [[all, true], false, '']);
    await words('one ' + all.split(' ').slice(3).join(' ') + ' more'); eq('and goes on there', (await box())[0], all + ' more');
    await js(`${F}.AutoPage.close();0`); await t.wait(500); eq('Auto\'s page is closed: it goes on, with the sign', [(await store())[0], await sign()], ['listening', 'To Auto']); await auto(); eq('and opened: in the box', await box(), [all + ' more', true]);
    // sent from another page
    await go('/present/d1'); await js(`${V}.sendBuffer();0`); await t.wait(400); eq('Send there: to Auto as from its box, once', got.map(m => [m.auto, m.org, m.to.ref, m.text, !!m.n]), [[true, 'o', 's7@alpha', all + ' more', true]]);
    eq('it listens on, empty, and nothing is left to send', [await store(), await draft(), await js(`localStorage['autonomy.voice.unsent']`)], [['listening', '', true], '', '[]']);
    refuse = 409; await words('Refused.'); await js(`${V}.sendBuffer();0`); await words('Said since'); await t.wait(900); refuse = 0; eq('refused: the words are back, before what was said since', [await store(), await draft()], [['listening', 'Refused. Said since', true], 'Refused. Said since']);
    // loaded anew
    await load('/present/d1'); await t.wait(500); eq('loaded anew: the same words, still for Auto', [(await store()).slice(1), await sign()], [['Refused. Said since', true], 'To Auto']);
    await js(`${V}.setMicMode('muted');0`); await go('/summary'); await auto(); eq('paused away from it: the words stand in the box, nothing listens', [await box(), await store(), await sign()], [['Refused. Said since', false], ['idle', '', false], '']);
    // they are silent for a moment, and open a page then
    await talk(); await js(`${V}.setMicMode('vad_paused');0`); await go('/design'); eq('left in a moment of silence: it goes on too', [(await store())[2], await sign()], [true, 'To Auto']); await js(`${V}.setMicMode('listening');0`); await go('/summary'); await auto(); eq('and is in the box again', await box(), ['Refused. Said since', true]); await talk(); await t.wait(900);
    // somebody else is chosen
    await talk(); await go('/sessions'); await js(`getSessionStore('s2').isLive=true;${V}.retargetDelivery('s2');0`); await t.wait(100); eq('somebody else is chosen: they have the words, Auto\'s box none', [await store(), await sign(), await draft(), await js(`${V}.deliverySessionId`)], [['listening', 'Refused. Said since', false], 'Dictation', '', 's2']); await js(`${V}.endSession();0`);
    // the session it is recorded for ends
    await go('/summary'); await auto(); await talk(); await words('Kept'); await go('/sessions'); await js(`${V}.clearPendingRebindIfSessionEnded(${V}.boundSessionId);0`); await t.wait(100); eq('its session ends: the words wait for the box', [await store(), await draft()], [['idle', '', false], 'Kept']); await go('/summary'); await auto(); eq('and are there', await box(), ['Kept', false]); await js(`${BOX}.value='';0`);
    // a session's own words waited in the capsule
    await go('/sessions'); await js(`${V}.bindSession('s9@alpha');${V}.setBufferText('Look at the shed',{update:'final'});0`); await go('/summary'); await auto(); await talk(); await words('Look at the shed for Auto'); eq('a session\'s words are not the box\'s', await box(), ['for Auto', true]);
    await go('/design'); eq('nor do they go with it', await store(), ['listening', 'for Auto', true]); await words('for Auto too'); await go('/summary'); await auto(); eq('back: the box has its own', await box(), ['for Auto too', true]); await talk(); await t.wait(900); eq('and the session has its words again', await js(`[${V}.boundSessionId,${V}.bufferText,${V}.micMode]`), ['s9@alpha', 'Look at the shed', 'muted']);
    // a link on Auto's page
    await js(`${V}.endSession();${BOX}.value='';window.same=1;(W=>{const o=W.AutoFrame.open;W.AutoFrame.open=function(p,c){W.went_=c.went;return o.apply(this,arguments)};W.AutoPage.close();W.AutoPage.show()})(${F});0`); await t.wait(500); await talk(); await words('See this'); await js(`${F}.went_('/present/d1');0`); await t.wait(700);
    eq('a link on Auto\'s page opens inside the app, and it goes on', [await js('[location.pathname,window.same]'), await store()], [['/present/d1', 1], ['listening', 'See this', true]]);
    eq('no errors', await js('slips'), []);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true).map(x => x[0]); assert.deepEqual(failed, []); console.log('PASS a dictation goes on through the app (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); try { mock('stop', '--port', String(port)); } catch (_) {} f.closeAllConnections(); f.close(); fs.rmSync(home, {recursive: true, force: true}); }
})().catch(e => { console.error(e); process.exitCode = 1; });
