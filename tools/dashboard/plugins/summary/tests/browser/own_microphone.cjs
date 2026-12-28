/* The front page has its own microphone (front_page.own_microphone): in the real app, coming in from another page with the capsule at work. Nothing of the
 * capsule is there, what listened is paused, and a session's words are its own before, while and after the page's box is spoken into. Words are put into the
 * app's real voice store; no microphone is opened, so this says nothing about speech itself. */
'use strict';
const assert = require('assert/strict'), fs = require('fs'), os = require('os'), path = require('path'), http = require('http'), net = require('net');
const {execFileSync} = require('child_process'), root = path.resolve(__dirname, '../../../../../..');
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'own-mic-')), env = {...process.env, AUTONOMY_ORGS_DIR: path.join(home, 'orgs')};
for (const k of ['GRAPH_DB', 'GRAPH_ORG', 'GRAPH_API']) delete env[k];
const mock = (...a) => execFileSync(process.env.PYTHON || 'python3', ['-m', 'tools.dashboard.mock_server', ...a], {cwd: root, env, stdio: 'ignore', timeout: 60000});
const free = () => new Promise(ok => { const s = net.createServer().listen(0, '127.0.0.1', () => { const {port} = s.address(); s.close(() => ok(port)); }); });
const D = new Date().toISOString(), src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'}, q = {id: 'q1', ask: 'May the drill go out for a week?', why: 'Two members asked, and the rule says three days.', default: 'y', detail: [], ref: src, asked_at: D, updated_at: D, seen_at: D, state: 'ask', options: [{id: 'y', label: 'A week', then: {title: 'x', steps: []}}, {id: 'n', label: 'Three days', then: {title: 'x', steps: []}}]};
const page = {version: 'x', generated_at: D, selected: {org: 'o', topic: 'a'}, look: {}, orgs: [{id: 'o', name: 'Library', updated_at: D, messages: [], topics: [{id: 'a', label: 'Lending', title: 'Lending', now: '', source: src, asks: [q]}]}]};
let own = true; const front = port => http.createServer((q, a) => {
  const flags = {'voice.client_enabled': true, 'voice.voiceover_enabled': true, 'voice.reset_suppression': true, 'front_page.own_microphone': own}, url = decodeURIComponent(q.url), json = x => { a.writeHead(200, {'content-type': 'application/json'}); a.end(JSON.stringify(x)); };
  if (url.startsWith('/api/summary/state')) return json(page);
  if (url.startsWith('/api/feature-flags')) return json({flags});             // the operator's own page asks here; anybody else reads the list below
  if (url.startsWith('/api/graph/settings-key/autonomy.schema?key=dashboard.feature_flags#')) return json({payload: {set_id: 'dashboard.feature_flags', schema_revision: 1}});
  if (url.startsWith('/api/graph/settings/dashboard.feature_flags')) return json({members: Object.keys(flags).map(key => ({key, payload: {enabled: flags[key]}}))});
  const up = http.request({port, host: '127.0.0.1', path: q.url, method: q.method, headers: q.headers}, r => { a.writeHead(r.statusCode, r.headers); r.pipe(a); }); up.on('error', () => a.destroy()); a.on('close', () => up.destroy()); q.pipe(up); });
(async () => {
  const port = await free(), out = {}, t = await require('./touch.cjs').open('front-page-own-mic-' + process.pid), f = front(port), js = e => t.js(e);
  const eq = (n, a, b) => { out[n] = JSON.stringify(a) === JSON.stringify(b); if (!out[n]) console.log(n, JSON.stringify(a)); };
  const until = async (e, ms = 8000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(50)) if (await js(`(()=>{try{return !!(${e})}catch(_){return false}})()`).catch(() => false)) return true; return false; };
  const V = `Alpine.store('voice')`, F = `document.getElementById('summary-frame').contentWindow`, SEEN = `['capsule','caption','sheet','rebind-confirm'].filter(k=>[...document.querySelectorAll('.voice-'+k)].some(e=>e.getClientRects().length))`;
  const state = () => js(`[${V}.micMode,${V}.boundSessionId,${V}.bufferText]`), box = () => js(`${F}.document.querySelector('.say .tx').innerText`), go = p => js(`navigateTo(${JSON.stringify(p)});0`);
  try {
    mock('start', '--port', String(port)); await new Promise(ok => f.listen(0, '127.0.0.1', ok)); const at = 'http://127.0.0.1:' + f.address().port;
    await t.go('data:text/html,<script>SUMMARY_VIEW=1</script>', 402, 874); await t.send('Page.enable'); await t.send('Page.addScriptToEvaluateOnNewDocument', {source: `window.slips=[];addEventListener('error',e=>slips.push(e.message));navigator.mediaDevices&&(navigator.mediaDevices.getUserMedia=()=>{window.top.asked=(window.top.asked||0)+1;return new Promise(()=>{})})`});
    const begin = async () => { await t.send('Page.navigate', {url: at + '/beads'}); assert(await until(`window.Alpine&&${V}&&${V}.enabled&&window.navigateTo`), 'the app is there');
      await js(`${V}.bindSession('s9@alpha');${V}.setBufferText('Please look at the shed',{update:'final'});${V}.deliveryMode='voiceover';0`); await t.wait(200); };
    own = false; await begin(); eq('elsewhere the capsule is there', (await js(SEEN)).includes('capsule'), true); await go('/summary'); await until(`${F}.SUMMARY_VIEW`); await js(`(b=>b&&b.click())(${F}.document.querySelector('.topics [data-id=a]'));0`); await t.wait(700);
    eq('without the switch: as before', [(await js(SEEN)).includes('capsule'), (await state())[0]], [true, 'listening']); if (process.env.SHOT) await t.shot(process.env.SHOT + 'before.png');
    await js(`${F}.document.querySelector('.say .mic').click();0`); await t.wait(200); await js(`${V}.setBufferText('Please look at the shed Buy paint',{update:'final'});0`); await t.wait(80);
    eq('without it the box hears what it always heard', await box(), 'Please look at the shed Buy paint'); await js(`${F}.document.querySelector('.say .mic').click();0`); await t.wait(1100); eq('and leaves the recorder empty', (await state())[2], '');
    await js(`${F}.localStorage.removeItem('autonomy.frontPage.drafts');0`);
    own = true; await begin(); eq('with it, elsewhere: as before', [(await js(SEEN)).includes('capsule'), (await state())[0]], [true, 'listening']);
    await go('/summary'); assert(await until(`${F}.SUMMARY_VIEW&&${F}.document.querySelector('.say .ed.can-talk')`, 6000), 'the front page is there'); await js(`(b=>b&&b.click())(${F}.document.querySelector('.topics [data-id=a]'));0`); await t.wait(700);
    eq('nothing of the capsule on the front page, and nothing listens', [await js(SEEN), await state()], [[], ['muted', 's9@alpha', 'Please look at the shed']]); if (process.env.SHOT) await t.shot(process.env.SHOT + 'after.png');
    await js(`${V}.sheetOpen=true;${V}.pendingRebindTarget='s1@x';0`); await t.wait(200); eq('nor its sheet, nor its question', await js(SEEN), []); await js(`${V}.sheetOpen=false;${V}.pendingRebindTarget='';0`);
    await js(`${V}.setMicMode('listening');0`); await t.wait(200); eq('whatever would make it listen there: it doesn\'t', (await state())[0], 'muted');
    // the page's own microphone
    await js(`${F}.document.querySelector('.say .mic').click();0`); await t.wait(200); eq('a tap in the box: that listens, and only that is seen', [(await state())[0], await js(`${F}.document.querySelector('.say .ed').classList.contains('talking')`), await js(SEEN), await box()], ['listening', true, [], '']);
    await js(`${V}.setBufferText('Please look at the shed and',{update:'partial'});0`); await t.wait(80); await js(`${V}.setBufferText('Please look at the shed Buy the blue paint',{update:'final'});0`); await t.wait(80);
    eq('the box has what was said into it, and nothing of the session\'s', await box(), 'Buy the blue paint');
    await js(`${V}.setBufferText('Please look at the shack Buy the blue paint',{update:'final'});0`); await t.wait(80); eq('also when a word before it is corrected', await box(), 'Buy the blue paint');
    await js(`${F}.document.querySelector('.say .mic').click();0`); await t.wait(1100); eq('paused: the words are in the box, the session has its own back', [await box(), await state(), await js(SEEN)], ['Buy the blue paint', ['muted', 's9@alpha', 'Please look at the shed'], []]);
    eq('nothing went to voiceover or a session', [await js(`${V}.voiceoverHistory.length`), await js(`${V}.voiceoverBusy`)], [0, false]);
    await js(`${F}.document.querySelector('.say .mic').click();0`); await t.wait(200); await js(`${V}.setBufferText('Please look at the shed and the brushes',{update:'final'});0`); await t.wait(80); await go('/beads'); await t.wait(700);
    eq('left while it listens: it goes on with the box\'s words, and the capsule is its sign', [await state(), (await js(SEEN)).includes('capsule')], [['listening', 's9@alpha', 'Buy the blue paint and the brushes'], true]);
    await js(`Autonomy.voice.setDown();0`); await t.wait(300); eq('ended: the session has its words again', await state(), ['muted', 's9@alpha', 'Please look at the shed']);
    // opened anew on the front page while it listened
    await js(`${V}.setMicMode('listening');window.top.asked=0;0`); await t.send('Page.navigate', {url: at + '/summary'}); assert(await until(`window.Alpine&&${V}&&${V}.enabled&&${F}.SUMMARY_VIEW`), 'opened anew'); await t.wait(900);
    eq('opened anew there: it never asks for the microphone', [await js('window.asked||0'), (await state()).slice(0, 2), await js(SEEN)], [0, ['muted', 's9@alpha'], []]);
    eq('no errors', await js('slips'), []);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true).map(x => x[0]); assert.deepEqual(failed, []); console.log('PASS front page own microphone (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); try { mock('stop', '--port', String(port)); } catch (_) {} f.closeAllConnections(); f.close(); fs.rmSync(home, {recursive: true, force: true}); }
})().catch(e => { console.error(e); process.exitCode = 1; });
