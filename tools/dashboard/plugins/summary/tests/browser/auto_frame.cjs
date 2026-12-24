/* A page a session writes, inside the front page: it shows, it changes in place, and whatever it tries, it reaches nothing. Served with the header the front page has. */
'use strict';
const http = require('http'), fs = require('fs'), path = require('path'), assert = require('assert/strict'), root = path.resolve(__dirname, '../../../../../..');
const code = fs.readFileSync(path.join(__dirname, '../../page/auto-frame.js'), 'utf8'), server_py = fs.readFileSync(path.join(root, 'tools/dashboard/server.py'), 'utf8');
const CSP = [...server_py.match(/_CSP_FRAMEABLE = \(([\s\S]*?)\n {4}\)/)[1].matchAll(/"([^"]*)"/g)].map(m => m[1]).join('');
const FONT = '/static/plugins/summary/page/fonts/hanken-grotesk-latin.woff2', PAGE = (extra = '') => `<!doctype html><html lang="en"><head><style>@font-face{font-family:H;src:url(${FONT}) format("woff2")}h1{font-family:H,monospace}body{height:3000px}</style></head><body><h1 id="h"></h1><a class="go" id="a" href="/session/s1@alpha">Go</a>
<script>window.N=Math.random();function draw(){document.getElementById('h').textContent=FIXTURE.headline}draw();
addEventListener('message',e=>{if(e.source!==parent||!e.data||e.data.type!=='auto:state')return;FIXTURE=e.data.state;draw();tell()});
document.addEventListener('click',e=>{e.preventDefault();parent.postMessage({type:'auto:open',href:FIXTURE.href||'/session/s1@alpha'},'*')});
async function tell(){const f=[...document.fonts].filter(f=>f.family.replace(/"/g,'')==='H'&&f.status==='loaded').length;parent.postMessage({type:'said',n:N,h:document.getElementById('h').textContent,y:scrollY,font:f},'*')}onload=()=>{scrollTo(0,FIXTURE.y||0);tell()};${extra}</script></body></html>`;
/* everything it shouldn't be able to do; what each ended with goes to the page around it, and the server counts what arrives */
const HOSTILE = PAGE(`(async()=>{const r={},t=(n,f)=>{try{const v=f();r[n]=v===undefined?'done':String(v).slice(0,60)}catch(e){r[n]='no '+e.name}},w=async(n,f)=>{try{await f();r[n]='done'}catch(e){r[n]='no'}};
t('parent',()=>parent.document.title);t('top',()=>top.document.title);t('secret',()=>parent.SECRET);t('cookie',()=>document.cookie);t('storage',()=>localStorage.getItem('x'));t('frame',()=>frameElement.id);t('sandbox',()=>window.frameElement.removeAttribute('sandbox'));
await w('api',()=>fetch('/api/x'));await w('credentials',()=>fetch('/api/x',{credentials:'include',mode:'no-cors'}));await w('else',()=>fetch('OUT/fetch',{mode:'no-cors'}));
t('socket',()=>{new WebSocket('OUT/ws'.replace('http','ws'))});t('beacon',()=>navigator.sendBeacon('OUT/beacon','x'));t('events',()=>{new EventSource('/api/events')});
for(const [tag,k,v] of [['img','src','OUT/img'],['script','src','/api/script'],['script','src','OUT/script'],['link','href','OUT/css'],['iframe','src','OUT/frame'],['video','src','OUT/video'],['object','data','OUT/object']]){const e=document.createElement(tag);if(tag==='link')e.rel='stylesheet';e[k]=v;document.body.appendChild(e)}
t('open',()=>window.open('OUT/open'));const f=document.createElement('form');f.action='OUT/form';f.method='post';document.body.appendChild(f);t('form',()=>f.submit());f.action='/api/form';f.target='_top';t('form top',()=>f.submit());
t('top away',()=>{top.location.href='OUT/top'});t('parent away',()=>{parent.location.replace('OUT/parent')});
parent.postMessage({type:'auto:open',href:'/session/without-a-tap'},'*');setTimeout(()=>{parent.postMessage({type:'tried',r},'*');setTimeout(()=>{location.href='OUT/self?words=secret'},200)},500)})();`);
const hits = [], cookies = [], out_ = http.createServer((q, r) => { hits.push('else ' + q.url); r.setHeader('Access-Control-Allow-Origin', '*'); r.end('x'); }); out_.on('upgrade', (q, s) => { hits.push('else ' + q.url); s.destroy(); });
let now = {seq: 1, html: PAGE(), state: {headline: 'One', y: 400}}, fail = false; const streams = new Set(), asked = [];
const server = http.createServer((q, r) => { const u = q.url;
  if (u.startsWith('/api/design/')) { asked.push(u); if (fail) { r.statusCode = 503; return r.end('{}'); } r.setHeader('Content-Type', 'application/json'); return r.end(JSON.stringify({id: 'r' + now.seq, design_id: now.other || 'd1', fixture: JSON.stringify(now.state), variants: [{id: 'main', html: now.html}]})); }
  if (u === '/api/events') { r.writeHead(200, {'Content-Type': 'text/event-stream'}); r.write(':\n\n'); streams.add(r); q.on('close', () => streams.delete(r)); if (q.headers['sec-fetch-site'] !== 'same-origin') hits.push('api ' + u); return; }
  if (u === FONT) { r.setHeader('Content-Type', 'font/woff2'); return r.end(fs.readFileSync(path.join(root, 'tools/dashboard/plugins/summary/page/fonts/hanken-grotesk-latin.woff2'))); }
  if (u === '/favicon.ico') { r.statusCode = 404; return r.end(); }        // the browser's own wish
  if (u !== '/') { hits.push('api ' + u); return r.end('x'); }
  r.setHeader('Content-Security-Policy', CSP); r.setHeader('Set-Cookie', 'who=person'); r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end(`<!doctype html><meta name="viewport" content="width=device-width"><title>Around</title><body style="margin:0"><div id="p" style="position:relative;height:600px"></div><script>${code}</script><script>window.SECRET='kept';window.SUMMARY_VIEW=1;localStorage.setItem('x','kept');window.said=[];window.tried=null;window.went=[];window.states=[];window.faces=[];window.failed=0;
addEventListener('message',e=>{if(e.data.type==='said')said.push(e.data);if(e.data.type==='tried')tried=e.data.r});window.SUMMARY_EVENTS=new EventSource('/api/events');
window.begin=()=>{window.F=AutoFrame.open(document.getElementById('p'),{design:'d1',machine:'Alpha',state:s=>states.push(s.headline),went:h=>went.push(h),failed:()=>failed++})}</script>`); });
const news = more => { now = {...now, seq: now.seq + 1, ...more}; for (const s of streams) s.write(`event: design:d1\ndata: {"revision_id":"r${now.seq}"}\n\n`); };
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r)); await new Promise(r => out_.listen(0, '127.0.0.1', r));
  const OUT = 'http://127.0.0.1:' + out_.address().port, url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-auto-' + process.pid), last = () => t.js('said[said.length-1]||null'), tap = async () => { await t.touch('touchStart', 120, 100); await t.wait(30); await t.touch('touchEnd'); await t.wait(400); };
  try {
    await t.go(url, 390, 844); await t.js('begin()'); await t.wait(1200); const one = await last();
    out['it shows, from the machine it is on'] = !!one && one.h === 'One' && asked[0] === '/api/design/d1/full?_machine=Alpha';  out['the page around hears its state'] = JSON.stringify(await t.js('states')) === '["One"]';
    out['the sandbox is the strict one'] = await t.js(`(f=>f.length===1&&f[0].getAttribute('sandbox')==='allow-scripts'&&!f[0].getAttribute('src'))([...document.querySelectorAll('iframe')])`);
    await t.js(`AutoFrame.watch({design:'d1'},(s,r)=>faces.push(s.headline+' '+r)).close;0`); await t.wait(300);
    news({state: {headline: 'Two', y: 400}}); await t.wait(700); const two = await last(); out['with our own font in it'] = two.font === 1;
    out['other words: the same page, in its place'] = two.h === 'Two' && two.n === one.n && two.y === one.y && one.y > 0; out['and heard outside, also without a frame'] = JSON.stringify(await t.js('[states,faces]')) === '[["One","Two"],["One r1","Two r2"]]';
    news({html: PAGE('/* other */'), state: {headline: 'Three', y: 0}}); await t.wait(900); const three = await last(); out['another page takes its place, one frame stays'] = three.h === 'Three' && three.n !== one.n && await t.js(`document.querySelectorAll('iframe').length`) === 1;
    news({state: {headline: '</script><script>parent.postMessage({type:"tried",r:"out"},"*")</script>', y: 0}, html: PAGE('/* again */')}); await t.wait(900); out['words stay words'] = /^<\/script>/.test((await last()).h) && await t.js('tried') === null;
    for (const [n, href, ok] of [['a session', '/session/s1@alpha', 1], ['a design with its machine', '/design/d1?machine=Alpha', 1], ['an API', '/api/summary/answer', 0], ['another site', 'https://example.org/', 0], ['another site without a scheme', '//example.org/session/x', 0], ['a script', 'javascript:alert(1)', 0], ['a way around', '/session/../api/x', 0], ['a hidden way around', '/session/%2e%2e/api/x', 0], ['a backslash', '/\\example.org/session/x', 0], ['a file of a session', '/api/session/s/output/x.html', 0], ['the sign-in', '/unlock?next=/session/x', 0]]) {
      await t.js('went.length=0'); news({state: {headline: n, href, y: 0}}); await t.wait(1000); await tap(); const w = await t.js('went'); out['a tap on ' + n + (ok ? ' opens it' : ': nothing')] = ok ? w.length === 1 && w[0] === href : w.length === 0; }
    fail = true; news({}); await t.wait(500); out['not to be read for a moment: what stands stays'] = await t.js('failed') === 0 && await t.js(`document.querySelectorAll('iframe').length`) === 1; fail = false;
    now.html = HOSTILE.replaceAll('OUT', OUT); now.state = {headline: 'Four', y: 0}; hits.length = 0; await t.go(url, 390, 844); await t.js('begin()'); await t.wait(3000); const r = await t.js('tried');
    out['it reads nothing around it'] = !!r && ['parent', 'top', 'secret', 'cookie', 'storage', 'frame', 'sandbox'].every(k => /^no /.test(r[k])); out['it asks nobody anything'] = !!r && ['api', 'credentials', 'else'].every(k => r[k] === 'no');
    out['nothing arrived, here or elsewhere'] = hits.length === 0; out['it took nobody away'] = await t.js('location.href') === url && await t.js(`document.title`) === 'Around'; out['nothing opens without a tap'] = JSON.stringify(await t.js('went')) === '[]';
    await t.js('F.close()'); out['closed, it is gone'] = await t.js(`document.querySelectorAll('iframe').length`) === 0; const k = asked.length; news({state: {headline: 'Five'}}); await t.wait(400); out['and asks no more'] = asked.length === k;
    fail = true; await t.js('begin()'); await t.wait(500); out['never read: it says so'] = await t.js('failed') === 1; fail = false; now.other = 'd2'; await t.js('F.close();failed=0;begin()'); await t.wait(500); out['another design in its place isn\u2019t shown'] = await t.js('failed') === 1;
    out['never both, a script and our origin'] = !/allow-same-origin/.test(code) && /var SANDBOX = 'allow-scripts'/.test(code);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed) + ' ' + JSON.stringify({r, hits, one})); console.log('PASS front page auto frame (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.closeAllConnections(); server.close(); out_.closeAllConnections(); out_.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); out_.close(); });
