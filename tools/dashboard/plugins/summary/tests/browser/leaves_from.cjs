/* Dictating in each of the front page's boxes, and then leaving it: the dictation goes on, Send elsewhere sends exactly what the box would have sent, and
 * back on the page it is in its box again. And the way back leads to where they were, not to a document they had closed. In the real app; words are put
 * into the app's real voice store and no microphone is opened. PLACE=... runs a part. */
'use strict';
const assert = require('assert/strict'), fs = require('fs'), os = require('os'), path = require('path'), http = require('http'), net = require('net');
const {execFileSync} = require('child_process'), root = path.resolve(__dirname, '../../../../../..');
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'leaves-')), env = {...process.env, AUTONOMY_ORGS_DIR: path.join(home, 'orgs')};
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
const got = []; let refuse = 0; const front = port => http.createServer((q, a) => {
  const flags = {'voice.client_enabled': true, 'voice.voiceover_enabled': true, 'voice.reset_suppression': true, 'front_page.own_microphone': true}, url = decodeURIComponent(q.url), json = (x, s = 200) => { a.writeHead(s, {'content-type': 'application/json'}); a.end(JSON.stringify(x)); };
  if (q.method === 'POST' && /^\/api\/summary\/(message|answer|document\/n1\/say)$/.test(url)) { let b = ''; q.on('data', d => b += d); q.on('end', () => { b = JSON.parse(b); got.push({url, ...b}); if (refuse) setTimeout(json, 500, {error: 'ended'}, refuse); else json({key: 'k', delivered: true}); }); return; }
  if (/^\/api\/summary\/document\/n1(\?|$)/.test(url)) return json(DOC);
  if (url.startsWith('/api/summary/state')) return json(page);
  if (url.startsWith('/api/feature-flags')) return json({flags});
  if (url.startsWith('/api/graph/settings-key/autonomy.schema?key=dashboard.feature_flags#')) return json({payload: {set_id: 'dashboard.feature_flags', schema_revision: 1}});
  if (url.startsWith('/api/graph/settings/dashboard.feature_flags')) return json({members: Object.keys(flags).map(key => ({key, payload: {enabled: flags[key]}}))});
  const up = http.request({port, host: '127.0.0.1', path: q.url, method: q.method, headers: q.headers}, r => { a.writeHead(r.statusCode, r.headers); r.pipe(a); }); up.on('error', () => a.destroy()); a.on('close', () => up.destroy()); q.pipe(up); });
(async () => {
  const port = await free(), out = {}, names = {}, t = await require(process.env.TOUCH || './touch.cjs').open('front-page-leaves-' + process.pid), f = front(port), js = e => t.js(e);
  const eq = (n, a, b) => { out[n] = JSON.stringify(a) === JSON.stringify(b); if (!out[n]) console.log('NOT', n, JSON.stringify(a), JSON.stringify(b)); };
  const until = async (e, ms = 6000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(40)) if (await js(`(()=>{try{return !!(${e})}catch(_){return false}})()`).catch(() => false)) return true; return false; };
  const V = `Alpine.store('voice')`, F = `document.getElementById('summary-frame').contentWindow`, Q = s => `${F}.document.querySelector(${JSON.stringify(s)})`, words = x => js(`${V}.setBufferText(${JSON.stringify(x)},{update:'partial'});0`);
  const store = () => js(`[${V}.micMode,${V}.bufferText,!!${V}.carried]`), plain = m => { if (!m) return m; const x = {...m}; delete x.n; delete x.text; delete x.waited; delete x.written; if (x.to) { x.to = {...x.to}; delete x.to.d; delete x.to.kind; } return Object.fromEntries(Object.entries(x).sort()); };
  const ready = () => until(`${F}.SUMMARY_VIEW&&${F}.AutoPage&&${V}.enabled&&${F}.document.querySelector('.say .ed.can-talk')`), go = async p => { await js(`navigateTo(${JSON.stringify(p)});0`); await t.wait(400); };
  let at = ''; const load = async p => { await js('window.old=1;0').catch(() => 0); await t.send('Page.navigate', {url: at + p}); assert(await until(`!window.old&&window.Alpine&&${V}&&window.navigateTo`, 15000), 'the app is there'); };
  /* a page of its own in the history: loaded again, the same entry would bring its place back */
  const anew = async () => { await load('/sessions'); await js(`localStorage.clear();sessionStorage.clear();0`); await load('/summary?t=' + Math.random()); await js(`history.replaceState(null,'','/summary');0`); };
  const size = (w, h) => t.send('Emulation.setDeviceMetricsOverride', {width: w, height: h, deviceScaleFactor: 1, mobile: w < 900});
  const topic = id => js(`(b=>b&&b.click())(${F}.document.querySelector('.topics [data-id="${id}"]'));0`), key = (s, k) => js(`${Q(s)}.dispatchEvent(new (${F}.KeyboardEvent)('keydown',{key:'${k}',bubbles:true}));0`);
  const pick = () => js(`(()=>{const e=${Q('.dv-s')},r=e.getClientRects()[0],o={bubbles:true,button:0,pointerId:1,clientX:r.left+20,clientY:r.top+8};e.dispatchEvent(new (${F}.PointerEvent)('pointerdown',o));e.dispatchEvent(new (${F}.PointerEvent)('pointerup',o))})();0`);
  const doc = async () => { await js(`${F}.DocumentView.open({note:'n1'});0`); await until(`${F}.DocumentView.shows()?.note==='n1'&&${Q('.dv-any .ed')}`); await t.wait(500); };
  /* every place where one can dictate: how it is opened, and its box */
  const PLACES = {
    'the box under a status': {open: () => topic('a'), box: '.say .ed'},
    'the box under a question': {open: () => topic('b'), box: '.say .ed'},
    'a status, whole': {open: async () => { await topic('a'); await t.wait(300); await key('.stack .card', 'Enter'); await until(Q('.foot .ed')); }, box: '.foot .ed'},
    'a question, whole': {open: async () => { await topic('b'); await t.wait(300); await key('.stack .card', 'Enter'); await until(Q('.foot .ed')); }, box: '.foot .ed', answers: 'q3'},
    'the conversation of a card': {open: async () => { await topic('b'); await t.wait(200); await js(`${F}.CardTalk.open('q3');0`); await until(Q('.ct .ed')); }, box: '.ct .ed'},
    'the overview, on a phone': {open: () => topic('@'), box: '.say .ed'},
    'a comment to nobody in particular': {open: async () => { await js(`${F}.document.querySelector('.orgs [data-id=p]').click();0`); await t.wait(500); await topic('@'); }, box: '.say .ed'},
    'a document, all of it': {open: doc, box: '.dv-any .ed', shuts: '.dv-done'},
    'a sentence of a document': {open: async () => { await doc(); await pick(); await t.wait(500); }, box: '.dv-tray .ed'},
    'Auto\'s page': {open: () => js(`${F}.AutoPage.on()||${F}.AutoPage.show();0`), box: '.au .ed', again: true},
    'a line, on a phone': {open: async () => { await topic('@'); await until(Q('.card.over button.deed')); await js(`${Q('.card.over button.deed')}.click();0`); await until(Q('.sheet .ed')); }, box: '.sheet .ed'},
    'a line, on a computer': {wide: true, open: async () => { if (!await js(`!!${Q('.r .ed')}`)) { await until(Q('button.deed')); await js(`${Q('button.deed')}.click();0`); } await until(Q('.r .ed')); }, box: '.r .ed'},
    'the overview, on a computer': {wide: true, open: () => 0, box: '.first .ed'},
    'a question, on a computer': {wide: true, open: () => js(`${Q('.wall .big.solo:not(.info)')}.scrollIntoView({block:'start'});0`), box: '.wall .big.solo:not(.info) .ed', answers: 'q1'},
  };
  /* its own link, tapped as it stands there */
  const taps = (what, sel, path) => [what, async () => { assert(await until(Q(sel)), 'the link is there: ' + sel); await js(`${Q(sel)}.click();0`); }, path];
  const OWN = {'the box under a question': taps('its card\'s design', '.stack a.peek[href="/design/d1"]', '/design/d1'), 'a question, whole': taps('its design', '.sheet a.peek[href="/design/d1"]', '/design/d1'),
    'the conversation of a card': taps('its design', '.ct a[href="/design/d1"]', '/design/d1'), 'a status, whole': taps('the session behind it', '.foot a.sess', '/session/s1@alpha'), 'a sentence of a document': taps('a link in it', '.dv-tray a.dv-ref', '/present/p1')};
  /* every other kind of way out of the page */
  const WAYS = [['a design', () => go('/design/d1'), '/design/d1'],
    ['a session', () => go('/session/s1'), '/session/s1'], ['a deck', () => go('/present/p1'), '/present/p1'], ['the menu', () => js(`document.querySelector('#app-menu a[href="/sessions"]')?.click()||navigateTo('/sessions');0`), '/sessions'], ['a search', () => go('/search?q=drill'), '/search'], ['Mission Control', () => go('/missions/m1'), '/missions/m1'], ['a task', () => go('/bead/auto-1'), '/bead/auto-1']];
  try {
    mock('start', '--port', String(port)); await new Promise(ok => f.listen(0, '127.0.0.1', ok)); at = 'http://127.0.0.1:' + f.address().port;
    await t.go('data:text/html,<script>SUMMARY_VIEW=1</script>', 402, 874); await t.send('Page.enable'); await t.send('Page.addScriptToEvaluateOnNewDocument', {source: `window.slips=[];addEventListener('error',e=>slips.push(e.message));window.MediaDevices&&Object.defineProperty(MediaDevices.prototype,'getUserMedia',{value:()=>{window.top.asked=(window.top.asked||0)+1;return new Promise(()=>{})}})`});
    const part = (process.env.PLACE || '').split(';').filter(Boolean);
    for (const [name, p] of Object.entries(PLACES)) {
      if (part.length && !part.some(x => name.includes(x))) continue;
      await size(p.wide ? 1280 : 402, p.wide ? 860 : 874);
      const B = Q(p.box), box = () => js(`(b=>b?[b.value,b.classList.contains('talking')]:null)(${B})`), begin = async () => { assert(await ready(), 'the front page is there'); await t.wait(300); await p.open(); assert(await until(`${B}&&${B}.classList.contains('can-talk')&&${B}.getClientRects().length`), name + ': its box is there'); await t.wait(500); };
      await anew(); await begin();
      // what the box itself sends is what has to be sent from elsewhere
      await js(`${B}.value='By hand';${B}.querySelector('.send').click();0`); await until('1'); await t.wait(500); const own = got.pop(); assert(own && own.text === 'By hand', name + ': the box sends');
      await anew(); await begin();
      const [way, leave, path] = OWN[name] || WAYS[Object.keys(PLACES).indexOf(name) % WAYS.length], from = await js('location.pathname+location.search');
      await js(`${B}.querySelector('.mic').click();0`); await t.wait(150); await words('one'); await t.wait(250); await leave(); await until(`location.pathname===${JSON.stringify(path)}`); await t.wait(350); await words('one two');
      eq(`${name}, left by ${way}: it listens on, with its words`, [await js('location.pathname'), await store(), await js('window.asked')], [path, ['listening', 'one two', true], 1]);
      eq(`${name}: a screen reader hears whom it is for, and nothing of it is seen`, await js(`(e=>[/^To \\S/.test(e.getAttribute('aria-label')),e.innerText.replace(/[\\d\\s]/g,'')])(document.querySelector('.voice-capsule'))`), [true, '']); names[name] = await js(`document.querySelector('.voice-capsule').getAttribute('aria-label')`);
      got.length = 0; await js(`${V}.sendBuffer();0`); await t.wait(300); eq(`${name}: Send there sends what the box would`, [got.length, got[0] && got[0].text, plain(got[0])], [1, 'one two', plain(own)]);
      // and back
      if (p.answers) { got.length = 0; await words('one more thing'); await js(`${V}.sendBuffer();0`); await t.wait(300); eq(`${name}: what follows the answer is a message, never a second answer`, [got[0].url, got[0].ask, got[0].text], ['/api/summary/message', p.answers, 'one more thing']);
        await anew(); await begin(); await js(`${B}.querySelector('.mic').click();0`); await t.wait(150); await words('one'); await t.wait(250); await leave(); await t.wait(500); }
      await words('three'); await js('history.back();0'); await t.wait(300); await ready(); if (p.again) await p.open(); await until(`${B}&&${B}.classList.contains('talking')`, 4000); eq(`${name}: back, and it is in its box again`, [await js('location.pathname+location.search'), await box(), (await store())[2]], [from, ['three', true], false]);
      if (p.shuts) { await js(`${Q(p.shuts)}.click();0`); await t.wait(1300); eq(name + ': closed while they speak: it goes on, the capsule is its sign', [await store(), await js(`document.querySelector('.voice-capsule').getClientRects().length`)], [['listening', 'three', true], 1]); }
      eq(name + ': no errors', await js('slips'), []);
    }
    if (!part.length || part.includes('back')) {
      // Back leads to the card, not to a document they had opened before by a link
      await load('/summary'); await js(`localStorage.clear();sessionStorage.clear();0`); await load('/sessions'); await go('/summary?document=n1'); await ready(); await until(`${F}.DocumentView.shows()?.note==='n1'`); await t.wait(400); await js(`${Q('.dv-done')}.click();0`); await t.wait(700);
      eq('closed: the address no longer names it', await js('location.pathname+location.search'), '/summary');
      await topic('b'); await t.wait(400); await js(`${F}.CardTalk.open('q3');0`); await t.wait(400); await go('/design/d1'); await js('Autonomy.goBack();0'); await t.wait(600); await ready(); await t.wait(900);
      eq('Back from a design: the card they were at, and no document', [await js('location.pathname+location.search'), await js(`${F}.DocumentView.shows()`), await js(`(p=>[p.topic,p.card,p.talk])(${F}.SUMMARY_VIEW.place())`)], ['/summary', null, ['b', 'q3', true]]);
      await go('/summary?document=n1'); await ready(); await until(`${F}.DocumentView.shows()?.note==='n1'`); await go('/design/d1'); await js('Autonomy.goBack();0'); await t.wait(600); await ready(); eq('left while it was open: Back opens it again', await until(`${F}.DocumentView.shows()?.note==='n1'`), true);
      await js(`${Q('.dv-done')}.click();0`); await t.wait(700); await doc(); await go('/design/d1'); await js('Autonomy.goBack();0'); await t.wait(600); await ready(); eq('opened from a card and left: Back opens it again', await until(`${F}.DocumentView.shows()?.note==='n1'`), true);
      await js(`${Q('.dv-done')}.click();0`); await t.wait(700); await go('/design/d1'); await js('history.back();0'); await t.wait(600); await ready(); await t.wait(900); eq('and closed again it stays closed, also by the browser\'s own way back', await js(`${F}.DocumentView.shows()`), null);
      await go('/summary?document=n1'); await t.wait(600); eq('the same link opens it a second time', await until(`${F}.DocumentView&&${F}.DocumentView.shows()?.note==='n1'`), true);
    }
    if (process.env.NAMES) console.log(JSON.stringify(names)); const failed = Object.entries(out).filter(([, ok]) => ok !== true).map(x => x[0]); assert.deepEqual(failed, []); console.log('PASS dictation from every box, and the way back (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); try { mock('stop', '--port', String(port)); } catch (_) {} f.closeAllConnections(); f.close(); fs.rmSync(home, {recursive: true, force: true}); }
})().catch(e => { console.error(e); process.exitCode = 1; });
