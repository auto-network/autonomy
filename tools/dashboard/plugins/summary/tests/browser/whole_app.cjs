/* The real app with the front page in it: base.html, its scripts in their own order, and /summary opened directly, by a reload and by
 * navigation. The other checks open the front page's document alone, so none of them sees a slip in app.js. A proxy before the server
 * holds Alpine back until the test has looked, however slow the machine is: base.html defers it, so app.js always runs first. It
 * also says whether the switch front_page.words_above is on: then the app's capsule, at rest, is put away on this page. */
'use strict';
const assert = require('assert/strict'), fs = require('fs'), os = require('os'), path = require('path'), http = require('http'), net = require('net');
const {execFileSync} = require('child_process'), root = path.resolve(__dirname, '../../../../../..');
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'whole-app-')), env = {...process.env, AUTONOMY_ORGS_DIR: path.join(home, 'orgs')};
for (const k of ['GRAPH_DB', 'GRAPH_ORG', 'GRAPH_API']) delete env[k];
const mock = (...a) => execFileSync(process.env.PYTHON || 'python3', ['-m', 'tools.dashboard.mock_server', ...a], {cwd: root, env, stdio: 'ignore', timeout: 60000});
const free = () => new Promise(ok => { const s = net.createServer().listen(0, '127.0.0.1', () => { const {port} = s.address(); s.close(() => ok(port)); }); });
const set = {held: null, on: false}, json = (a, body) => { a.writeHead(200, {'content-type': 'application/json'}); a.end(JSON.stringify(body)); };
const proxy = port => http.createServer((q, a) => {
  const pass = () => {
    const up = http.request({port, host: '127.0.0.1', path: q.url, method: q.method, headers: q.headers}, r => { a.writeHead(r.statusCode, r.headers); r.pipe(a); });
    up.on('error', () => a.destroy()); a.on('close', () => up.destroy()); q.pipe(up);
  };
  const url = decodeURIComponent(q.url);
  if (url.startsWith('/api/feature-flags')) return json(a, {flags: {'front_page.words_above': set.on}});       // the operator's own page asks here; anybody else reads the list below
  if (url.startsWith('/api/graph/settings-key/autonomy.schema?key=dashboard.feature_flags#')) return json(a, {payload: {set_id: 'dashboard.feature_flags', schema_revision: 1}});
  if (url.startsWith('/api/graph/settings/dashboard.feature_flags')) return json(a, {members: [{key: 'front_page.words_above', payload: {enabled: set.on}}]});
  if (/\/alpine-[\d.]+\.min\.js/.test(q.url)) { if (set.held) set.held.push(pass); else pass(); } else pass();
});
/* the frame stands right under the header, as wide as it, down to the bottom edge */
const STANDS = `(()=>{const f=document.getElementById('summary-frame').getBoundingClientRect(),h=document.querySelector('header[data-app-chrome]').getBoundingClientRect(),near=(a,b)=>Math.abs(a-b)<1.5;
  return document.body.classList.contains('front-page')&&h.height>20&&near(f.top,h.bottom)&&near(f.left,h.left)&&near(f.right,innerWidth)&&near(f.bottom,innerHeight)&&f.height>innerHeight*.7})()`;
const FILLED = `document.getElementById('summary-frame').contentWindow.SUMMARY_TRANSPORT`, STARTED = `window.Alpine&&Alpine.store('flags')&&Alpine.store('flags').isLoaded`;
(async () => {
  const port = await free(), out = {}, t = await require('./touch.cjs').open('front-page-whole-app-' + process.pid), front = proxy(port);
  try {
    mock('start', '--port', String(port));
    await new Promise(ok => front.listen(0, '127.0.0.1', ok));
    const at = 'http://127.0.0.1:' + front.address().port;
    const until = async (e, ms = 10000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(50)) if (await t.js(`(()=>{try{return !!(${e})}catch(_){return false}})()`).catch(() => false)) return true; return false; };
    const broken = () => Object.values(out).some(v => v !== true);      // every wait runs out then: the first width says enough, within the time a test has
    const hold = () => { set.held = []; }, release = () => { const l = set.held; set.held = null; l.forEach(f => f()); };
    const slips = async () => { const s = await t.js('window.slips'); if (s.length) console.error('errors in the app:', s); return s.length === 0; };
    const size = async (w, h) => { await t.send('Emulation.setDeviceMetricsOverride', {width: w, height: h, deviceScaleFactor: 1, mobile: w < 900}); };
    const load = async (what, ...a) => { await t.js('window.old=1'); await t.send(what, ...a); assert(await until('!window.old&&window.slips&&document.body'), 'the app did not load'); };
    await t.go('data:text/html,<script>SUMMARY_VIEW=1</script>', 402, 874); await t.send('Page.enable');
    await t.send('Network.enable'); await t.send('Network.setCacheDisabled', {cacheDisabled: true});      // from the cache, Alpine would come past the proxy
    await t.send('Page.addScriptToEvaluateOnNewDocument', {source: `if(top===window){window.slips=[];addEventListener('error',e=>{if(e.message)slips.push(e.message)})}`});
    for (const [name, w, h] of [['phone', 402, 874], ['wide', 1280, 800]]) {
      await size(w, h);
      await load('Page.navigate', {url: at + '/summary'});
      out[name + ', opened directly: it stands'] = await until(`${STARTED}&&${FILLED}&&${STANDS}`) && await slips();
      hold(); await load('Page.reload', {ignoreCache: true});
      out[name + ', loaded again: it stands before Alpine is there'] = await until(`!window.Alpine&&${STANDS}`); release();
      out[name + ', and after'] = await until(`${STARTED}&&${FILLED}&&${STANDS}`) && await slips();
      await t.js(`navigateTo('/sessions')`);
      out[name + ', left for another page: nothing of it stays'] = await until(`!document.getElementById('summary-frame')&&!document.body.classList.contains('front-page')`) && await slips();
      await t.js(`navigateTo('/summary')`);
      out[name + ', come to by navigation: it stands'] = await until(`${FILLED}&&${STANDS}`) && await slips();
      if (broken()) break;
    }
    const away = `document.body.classList.contains('front-capsule-away')`;
    out['switched off: the capsule is never put away'] = !await t.js(away);
    set.on = true;
    if (!broken()) for (const [name, w, h] of [['phone', 402, 874], ['wide', 1280, 800]]) {
      await size(w, h); hold(); await load('Page.navigate', {url: at + '/summary'});
      out[name + ', switched on: it stands before Alpine is there'] = await until(`!window.Alpine&&${STANDS}`); release();
      out[name + ', and then the capsule is put away'] = await until(`${STARTED}&&${FILLED}&&${STANDS}&&${away}`) && await slips();
      await t.js(`navigateTo('/sessions')`); await until(`!document.getElementById('summary-frame')`);
      out[name + ', and is back on another page'] = !await t.js(away);
      await t.js(`navigateTo('/summary')`); out[name + ', away again by navigation'] = await until(`${FILLED}&&${STANDS}&&${away}`) && await slips();
      hold(); await load('Page.reload', {ignoreCache: true}); await until(STANDS); await t.js(`navigateTo('/sessions')`);
      const early = await t.js('!window.Alpine'); release(); const started = await until(STARTED); await t.wait(200);
      out[name + ', left before Alpine came: nothing starts'] = early && started && !await t.js(away) && await slips();
      if (broken()) break;
    }
    for (const [k, v] of Object.entries(out)) if (v !== true) console.error('NOT:', k);
    assert(Object.values(out).every(v => v === true));
    console.log(`PASS the front page in the whole app (${Object.keys(out).length} checks)`);
  } finally {
    await t.close(); front.closeAllConnections(); front.close();
    try { mock('stop', '--port', String(port)); } finally { fs.rmSync(home, {recursive: true, force: true}); }
  }
})().catch(e => { console.error(e); process.exit(1); });
