/* Every kind of link on a card, tapped in the real app: a page of the app, a picture, another file, another website, and one that isn't there. */
'use strict';
const assert = require('assert/strict'), fs = require('fs'), os = require('os'), path = require('path'), http = require('http'), net = require('net');
const {execFileSync} = require('child_process'), root = path.resolve(__dirname, '../../../../../..');
const home = fs.mkdtempSync(path.join(os.tmpdir(), 'links-')), env = {...process.env, AUTONOMY_ORGS_DIR: path.join(home, 'orgs')};
for (const k of ['GRAPH_DB', 'GRAPH_ORG', 'GRAPH_API']) delete env[k];
const mock = (...a) => execFileSync(process.env.PYTHON || 'python3', ['-m', 'tools.dashboard.mock_server', ...a], {cwd: root, env, stdio: 'ignore', timeout: 60000});
const free = () => new Promise(ok => { const s = net.createServer().listen(0, '127.0.0.1', () => { const {port} = s.address(); s.close(() => ok(port)); }); });
const now = '2026-12-24T07:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Desk'}, OUT = '/api/session/s1@alpha/output/';
const LINKS = {page: '/sessions', picture: OUT + 'desk.png', file: OUT + 'plan.txt', site: 'https://library.example/plan', gone: OUT + 'gone.png', lost: OUT + 'gone.txt'};
const card = (k, href) => ({id: 'q-' + k, ask: 'About the ' + k + '?', why: 'w', default: 'y', detail: [], ref: src, updated_at: now, link: {label: 'Open the ' + k, href}, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}]});
const state = () => ({version: 'x', generated_at: now, selected: {org: 'autonomy', topic: 't-page'}, orgs: [{id: 'autonomy', name: 'Library', updated_at: now, messages: [], topics: [
  ...Object.entries(LINKS).map(([k, href]) => ({id: 't-' + k, label: k, title: k, now: '', source: src, asks: [card(k, href)]})),
  {id: 'p-status', label: 'status', title: 'Status', now: '', source: src, asks: [], status: {where: 'The desk stands.', at: now, changed: [{text: 'It has a second table.', refs: [{label: 'See the picture', href: LINKS.picture}]}], next: [], risks: [], decided: []}}]}]});
const PNG = Buffer.from('iVBORw0KGgoAAAANSUhEUgAAAWgAAADwCAIAAACixWkYAAACTklEQVR42u3UMREAMAgEQdS9CKREC2LRQOqdWQVXXKUH4KQkAIwDMA7AOADjAIwDwDgA4wCMAzAOwDgAjAMwDsA4AOMAjAPAOADjAIwDMA7AOADjADAOwDgA4wCMAzAOAOMAjAMwDsA4AOMAMA7AOADjAIwDMA4A4wCMAzAOwDgA4wCMA8A4AOMAjAMwDsA4AIwDMA7AOADjAIwDwDgA4wCMAzAOwDgAjAMwDsA4AOMAjAMwDgDjAIwDMA7AOADjADAOwDgA4wCMAzAOAOMAjAMwDsA4AOMAMA7AOADjAIwDMA7AOACMAzAOwDgA4wCMA8A4AOMAjAMwDsA4AIwDMA7AOADjAIwDMA4VAOMAjAMwDsA4AOMAMA7AOADjAIwDMA4A4wCMAzAOwDgA4wAwDsA4AOMAjAMwDsA4AIwDMA7AOADjAIwDwDgA4wCMAzAOwDgAjAMwDsA4AOMAjAPAOADjAIwDMA7AOADjADAOwDgA4wCMAzAOAOMAjAMwDsA4AOMAMA7AOADjAIwDMA4A4wA+xjEvACfGARgHYByAcQDGARgHgHEAxgEYB2AcgHEAGAdgHIBxAMYBGAeAcQDGARgHYByAcQDGoQJgHIBxAMYBGAdgHADGARgHYByAcQDGAWAcgHEAxgEYB2AcAMYBGAdgHIBxAMYBGAeAcQDGARgHYByAcQAYB2AcgHEAxgEYB4BxAMYBGAdgHIBxABgHYByAcQDGARgHYBwAxgEYB2AcgHEAxgFgHIBxAMYBGAdgHADGARgHYByAcQDGAZAFg4LDMzjXTKMAAAAASUVORK5CYII=', 'base64'), asked = [];
const proxy = port => http.createServer((q, a) => {
  const url = decodeURIComponent(q.url), say = (code, type, body) => { a.writeHead(code, {'content-type': type}); a.end(q.method === 'HEAD' ? undefined : body); };
  if (url.startsWith('/api/summary/state')) return say(200, 'application/json', JSON.stringify(state()));
  if (url.startsWith(OUT)) { asked.push(q.method + ' ' + url.slice(OUT.length)); return url.endsWith('desk.png') ? say(200, 'image/png', PNG) : url.endsWith('plan.txt') ? say(200, 'text/plain', 'The plan') : say(404, 'application/json', '{"error":"file not found"}'); }
  const up = http.request({port, host: '127.0.0.1', path: q.url, method: q.method, headers: q.headers}, r => { a.writeHead(r.statusCode, r.headers); r.pipe(a); });
  up.on('error', () => a.destroy()); a.on('close', () => up.destroy()); q.pipe(up);
});
(async () => {
  const port = await free(), out = {}, t = await require('./touch.cjs').open('front-page-links-' + process.pid), front = proxy(port);
  const F = `const f=document.getElementById('summary-frame'),W=f.contentWindow,D=f.contentDocument;`, js = x => t.js(`(()=>{${F}${x}})()`);
  const until = async (x, ms = 6000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(50)) if (await js('return !!(' + x + ')').catch(() => false)) return true; return false; };
  const tabs = async () => (await t.send('Target.getTargets', {}, '')).targetInfos.filter(x => x.type === 'page').map(x => x.url);
  const shut = async () => { for (const x of (await t.send('Target.getTargets', {}, '')).targetInfos) if (x.type === 'page' && /plan\.txt|library\.example/.test(x.url)) await t.send('Target.closeTarget', {targetId: x.targetId}, ''); await t.send('Page.bringToFront'); };
  const tap = async sel => { const [x, y] = await js(`const e=[...D.querySelectorAll(${JSON.stringify(sel)})].find(e=>e.getClientRects().length),r=e.getBoundingClientRect(),o=f.getBoundingClientRect();return [o.left+r.left+Math.min(r.width/2,30),o.top+r.top+r.height/2]`); await t.touch('touchStart', x, y); await t.wait(40); await t.touch('touchEnd'); };
  const show = async k => { await js(`D.querySelector('.topics [data-id="t-${k}"]').click()`); await until(`D.querySelector('.stack .card h2')&&/About the ${k}/.test(D.querySelector('.stack .card h2').textContent)`); await t.wait(350); };
  const over = () => js(`const e=D.querySelector('.file_');return e&&!e.hidden?{text:e.textContent,pic:!!e.querySelector('img'),frame:(e.querySelector('iframe')||{}).src||'',w:(e.querySelector('img')||{}).naturalWidth||0}:null`);
  const back = async what => { await tap('.file_ .back_'); await t.wait(200); out[what + ': and back to the same card'] = !await over() && await js(`return D.activeElement.className.includes('peek')`) && await t.js(`location.pathname`) === '/summary'; };
  const words = async name => { for (let i = 0; i < 40; i++, await t.wait(50)) { const x = (await t.send('Target.getTargets', {}, '')).targetInfos.find(x => x.type === 'iframe' && x.url.endsWith(name)); if (!x) continue;
    const {sessionId} = await t.send('Target.attachToTarget', {targetId: x.targetId, flatten: true}, ''); const v = (await t.send('Runtime.evaluate', {expression: 'document.body.innerText', returnByValue: true}, sessionId)).result.value; if (v) return v.trim(); } return (await t.send('Target.getTargets', {}, '')).targetInfos.map(x => x.type + ' ' + x.url); };
  const shot = async n => { if (process.env.SHOTS) await t.shot(path.join(process.env.SHOTS, n + '.png')); };
  try {
    mock('start', '--port', String(port)); await new Promise(ok => front.listen(0, '127.0.0.1', ok));
    const at = 'http://127.0.0.1:' + front.address().port, go = async () => { await t.send('Page.navigate', {url: at + '/summary'}); assert(await until(`W.SUMMARY_VIEW&&D.querySelector('.topics [data-id="t-page"]')`, 15000), 'the front page came'); await t.wait(300); };
    await t.go('data:text/html,<script>SUMMARY_VIEW=1</script>', 402, 874); await t.send('Page.enable'); await go(); const before = (await tabs()).length;
    await show('picture'); await tap('.stack .card a.peek'); out['a picture opens over the page'] = await until(`D.querySelector('.file_ img').naturalWidth>0`) && /Open the picture/.test((await over()).text) && (await tabs()).length === before || await over(); await shot('picture'); await back('the picture');
    await show('gone'); await tap('.stack .card a.peek'); out['a picture that is gone says so'] = await until(`/can.t be shown/.test(D.querySelector('.file_').textContent)`) || await over(); await shot('gone'); await back('the one that is gone');
    await show('file'); await tap('.stack .card a.peek'); await t.wait(900); out['another file opens in a tab of its own, and the page stays'] = (await tabs()).some(u => u.endsWith('plan.txt')) && !await over() && await t.js('location.pathname') === '/summary' || await tabs(); await shut();
    await show('lost'); await tap('.stack .card a.peek'); out['a file that is gone says so, without a tab'] = await until(`/can.t be opened/.test(D.querySelector('.file_').textContent)`) && (await tabs()).length === before || await over(); await back('the file that is gone');
    await show('site'); await tap('.stack .card a.peek'); await t.wait(900); out['another website opens in a tab of its own, and the page stays'] = (await tabs()).some(u => u.includes('library.example')) && await t.js('location.pathname') === '/summary' || await tabs(); await shut();
    // installed on a phone a tab has no way back
    await js(`Object.defineProperty(W.navigator,'standalone',{value:true,configurable:true})`); await show('file'); await tap('.stack .card a.peek'); out['in the installed app a file opens over the page'] = await until(`/plan\\.txt$/.test((D.querySelector('.file_ iframe')||{}).src||'')`) && (await tabs()).length === before || await over(); out['and its words are there'] = await words('plan.txt') === 'The plan' || await words('plan.txt'); await shot('file'); await back('the file');
    // a line of a status, in the opened card
    await js(`D.querySelector('.topics [data-id="p-status"]').click()`); await until(`D.querySelector('.card.info')`); await t.wait(400); await js(`D.querySelector('.card.info h2').click()`); await until(`D.querySelector('.sheet.open .lines a')`); await t.wait(500); await tap('.sheet .lines a'); out['a line of a status as well'] = await until(`D.querySelector('.file_ img').naturalWidth>0`) || await over();
    await js(`W.dispatchEvent(new W.KeyboardEvent('keydown',{key:'Escape'}))`); await t.wait(150); out['Escape closes the picture only'] = !await over() && await js(`return D.querySelector('.sheet').classList.contains('open')`);
    await js(`W.dispatchEvent(new W.KeyboardEvent('keydown',{key:'Escape'}))`); await t.wait(700);       // the page comes back to where it was left, an opened card too
    await go(); await show('page'); await tap('.stack .card a.peek'); out['a page of the app opens in the app'] = await (async () => { for (let i = 0; i < 80; i++) { if (await t.js(`location.pathname==='/sessions'&&!document.getElementById('summary-frame')`)) return true; await t.wait(50); } return false; })() && (await tabs()).length === before || [await t.js('location.pathname'), await t.js(`!!document.getElementById('summary-frame')`), await tabs(), before];
  } catch (e) { out.error = String(e && e.stack || e); }
  finally { await t.close(); front.closeAllConnections(); front.close(); try { mock('stop', '--port', String(port)); } finally { fs.rmSync(home, {recursive: true, force: true}); } }
  const bad = Object.entries(out).filter(([, v]) => v !== true);
  if (bad.length) { console.error(JSON.stringify(bad)); process.exitCode = 1; } else console.log(`PASS front page links (${Object.keys(out).length} checks)`);
})();
