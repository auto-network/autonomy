/* The one control over a page that fills the screen, with the closed frame it lies on and a box of the front page's own: pulled down it is gone, a finger from the
 * lower edge brings it back, and whatever else a finger does there stays with the page. Real touches, at two sizes. */
'use strict';
const assert = require('assert/strict'), http = require('http'), fs = require('fs'), path = require('path'), served = require('./served.cjs'), at = '2026-12-22T22:00:00Z';
const PAGE = `<!doctype html><html><head><style>body{margin:0;height:3000px;background:#335;color:#fff}#slide{position:fixed;left:0;right:0;bottom:0;height:120px;background:#557;touch-action:pan-y}</style></head><body><h1></h1><div id="slide"></div>
<script>window.R={taps:0,x:0,cancels:0,scrolls:0};let id=null,x0=0;const s=document.getElementById('slide'),say=()=>parent.postMessage({type:'said',r:{...R,y:scrollY,h:document.querySelector('h1').textContent,room:getComputedStyle(document.documentElement).getPropertyValue('--auto-control')}},'*');
function draw(){document.querySelector('h1').textContent=FIXTURE.h}draw();addEventListener('message',e=>{if(e.data&&e.data.type==='auto:state'){FIXTURE=e.data.state;draw()}if(e.data==='say')say();if(e.data==='lie'){parent.postMessage({type:'auto:pull',what:'begin'},'*');parent.postMessage({type:'auto:pull',key:'guess',what:'begin'},'*');s.dispatchEvent(new Event('touchstart',{bubbles:true}))}if(e.data==='top')scrollTo(0,0)});
s.addEventListener('click',()=>R.taps++);s.addEventListener('pointerdown',e=>{id=e.pointerId;x0=e.clientX});s.addEventListener('pointermove',e=>{if(e.pointerId===id)R.x=Math.round(e.clientX-x0)});s.addEventListener('pointercancel',e=>{if(e.pointerId===id){R.cancels++;id=null}});</script></body></html>`;
let now = {id: 'r1', html: PAGE, state: {h: 'One'}};
const topic = {id: 'a', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's@a'}, asks: []}, FIXTURE = {version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: at, messages: [], topics: [topic]}]};
const server = http.createServer((q, r) => {
  if (q.url.startsWith('/api/design/')) { r.setHeader('Content-Type', 'application/json'); return r.end(JSON.stringify({id: now.id, design_id: 'd1', fixture: JSON.stringify(now.state), variants: [{id: 'main', html: now.html}]})); }
  if (q.url !== '/') { r.statusCode = 404; return r.end('{}'); }
  r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end(`<!doctype html><meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover"><script>window.ERR=[];onerror=(m,s,l)=>{ERR.push(m+':'+l)};window.FIXTURE=${JSON.stringify(FIXTURE)};window.SUMMARY_TRANSPORT={}</script>` + served.page);
});
const START = `(()=>{const p=document.createElement('div');p.id='big';p.style.cssText='position:fixed;inset:0;z-index:50;background:#223;overflow:hidden';document.getElementById('sv').appendChild(p);
  window.SAID=null;addEventListener('message',e=>{if(e.data&&e.data.type==='said')SAID=e.data.r});window.SENT=[];window.LOG=[];window.PULLS=[];const box=SUMMARY_VIEW.editor(v=>{SENT.push(v);return Promise.resolve(true)});box.to=()=>'s@a';box.draft('page:q');box.placeholder='Say it';
  const b=(t,f)=>{const e=document.createElement('button');e.textContent=t;e.onclick=()=>{LOG.push(t);if(f)f()};e.style.cssText='min-width:44px;min-height:44px';return e};window.BOX=box;
  window.C=SlimControl.open(p,{box,left:[b('Small')],right:[b('Before'),b('Now')],moved:(up,h)=>{window.F&&F.control(up,h);LOG.push('moved '+up)}});
  window.F=AutoFrame.open(p,{design:'d1',went(){},pull:(w,d)=>{PULLS.push(w);C.pull(w,d)}});F.control(C.up,document.querySelector('.sc-c').offsetHeight)})()`;
(async () => {
  await new Promise(ok => server.listen(0, '127.0.0.1', ok)); const url = 'http://127.0.0.1:' + server.address().port + '/', all = {}, t = await require('./touch.cjs').open('front-page-control-' + process.pid);
  const until = async (e, ms = 6000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(40)) if (await t.js(`(()=>{try{return !!(${e})}catch(_){return false}})()`)) return true; return false; };
  const swipe = async (x, y, dx, dy, n = 9, end = 'touchEnd') => { await t.touch('touchStart', x, y); for (let i = 1; i <= n; i++) { await t.wait(14); await t.touch('touchMove', x + dx * i / n, y + dy * i / n); } await t.wait(14); if (end) await t.touch(end); };
  const inside = async () => { await t.js(`SAID=null;document.querySelector('#big iframe').contentWindow.postMessage('say','*')`); await until('SAID'); return t.js('SAID'); }, tell = w => t.js(`document.querySelector('#big iframe').contentWindow.postMessage('${w}','*')`);
  const mid = q => t.js(`(r=>[r.left+r.width/2,r.top+r.height/2])(document.querySelector(${JSON.stringify(q)}).getBoundingClientRect())`), tap = async q => { const [x, y] = await mid(q); await t.touch('touchStart', x, y); await t.wait(30); await t.touch('touchEnd'); await t.wait(60); };
  const still = async () => { for (let n = 0, k = 0; n < 40 && k < 3; n++) { await tell('top'); await t.wait(60); k = (await inside()).y === 0 ? k + 1 : 0; } };      // a scroll that still runs out
  const shot = async n => { if (process.env.SHOT_DIR) fs.writeFileSync(path.join(process.env.SHOT_DIR, n + '.png'), Buffer.from((await t.send('Page.captureScreenshot', {format: 'png'})).data, 'base64')); };
  const away = () => until(`!C.up&&getComputedStyle(document.querySelector('.sc-c')).visibility==='hidden'&&document.querySelector('.sc-c').getBoundingClientRect().top>=innerHeight`), here = () => until(`C.up&&document.querySelector('.sc-c').getBoundingClientRect().bottom<=innerHeight&&!document.querySelector('.sc-c').style.transform`), down = async () => { const [x, y] = await mid('.sc-cap'); await swipe(x, y - 20, 3, 70); return away(); };
  try {
    for (const [W, H] of [[402, 874], [390, 664]]) {
      const out = {}, low = H - 50; now = {id: 'r1', html: PAGE, state: {h: 'One'}}; await t.go(url, W, H); await until('window.SUMMARY_VIEW&&window.SlimControl'); await t.js(START); await until(`document.querySelector('#big iframe').style.visibility===''`); await t.wait(200);
      out['it is there when the page opens, and the page knows how high it stands'] = await here() && parseFloat((await inside()).room) >= 60; await shot(W + '-there');
      let [x, y] = await mid('.sc-cap'); await swipe(x, y - 20, 1, 16, 8); await t.wait(400); out['a short pull springs back'] = await here();
      await swipe(x, y - 20, 70, 6); await t.wait(200); out['sideways does nothing'] = await t.js('C.up');
      out['pulled down it is gone, without a pixel'] = await down(); out['and the page has the room'] = (await inside()).room === '0px'; await shot(W + '-gone');
      await t.touch('touchStart', W / 2, low); await t.wait(30); await t.touch('touchEnd'); await t.wait(150); out['a tap at the lower edge is the page\u2019s'] = (await inside()).taps === 1 && await t.js('!C.up');
      await swipe(W / 2 - 60, low, 130, 4); await t.wait(150); let s = await inside(); out['a drag to the side there as well, to its end'] = s.x > 100 && s.cancels === 0 && await t.js('!C.up&&!PULLS.length');
      await swipe(W / 2, H - 200, 0, -150); await t.wait(400); s = await inside(); out['a finger from higher up scrolls the page'] = s.y > 60 && await t.js('!C.up&&!PULLS.length'); await still();
      await swipe(W / 2, low, 2, -90); s = await inside(); out['from the lower edge it comes back, and the page stays where it is'] = await here() && s.y === 0; out['the page was told that the finger isn\u2019t its own'] = s.cancels === 1 && await t.js(`PULLS[0]==='begin'&&PULLS[PULLS.length-1]==='end'`);
      await swipe(W / 2, H - 230, 0, -120); await t.wait(300); out['while it is there nobody listens in the page'] = (await inside()).y > 40; await still();
      await down(); await swipe(W / 2, low, 0, -20, 12); await t.wait(500); out['too short: it stays away'] = await away();
      await t.js('PULLS.length=0'); await tell('lie'); await t.wait(150); out['a page can\u2019t pull it up by itself'] = await t.js('!PULLS.length&&!C.up');
      await swipe(W / 2, low, 0, -60, 6, null); now = {id: 'r2', html: PAGE + '<!-- 2 -->', state: {h: 'Two'}}; await t.js(`dispatchEvent(new Event('x'));document.dispatchEvent(new Event('visibilitychange'))`); out['another page takes its place under the finger: the finger is forgotten'] = await until(`PULLS[PULLS.length-1]==='cancel'`) && await away(); await t.touch('touchEnd');
      await until(`document.querySelectorAll('#big iframe').length===1`); await t.wait(150); await swipe(W / 2, low, 0, -90); out['and the new one brings it back as well'] = await here() && (await inside()).h === 'Two';
      /* one line above */
      await t.js(`C.say('Shorter now, and the second half says what they get for it, in the words you used before.')`); await t.wait(80); const h1 = await t.js(`document.querySelector('.sc-line').offsetHeight`); await shot(W + '-line'); await tap('.sc-line'); out['one line; a tap shows all of it'] = h1 <= 46 && await t.js(`document.querySelector('.sc-line').offsetHeight`) > h1;
      await tap('.sc-x'); out['X puts it away'] = await t.js(`document.querySelector('.sc-over').hidden`);
      await t.js(`C.say('It sounds like help now.',[{label:'Put it back',go(){LOG.push('back')}},{label:'Yes, like this',first:true,go(){LOG.push('yes')}}])`); await t.wait(80); await shot(W + '-two'); await tap('.sc-two .first'); out['its buttons do what they say'] = await t.js(`LOG.includes('yes')&&!LOG.includes('back')`);
      await t.js('LOG.length=0'); [x, y] = await mid('.sc-two .first'); await swipe(x, y, 0, 80); out['a pull that begins on a button presses nothing'] = await away() && await t.js(`!LOG.includes('yes')`);
      await t.js(`C.say('Longer again.')`); await t.wait(100); out['away, a line waits'] = await away(); await t.js(`C.say('Done as you said.',null,{peek:true})`); await t.wait(500); await shot(W + '-peek');
      out['or shows itself alone'] = await t.js(`getComputedStyle(document.querySelector('.sc-cap')).visibility==='hidden'&&getComputedStyle(document.querySelector('.sc-line')).visibility==='visible'&&!C.up`); out['and goes by itself'] = await until(`getComputedStyle(document.querySelector('.sc-c')).visibility==='hidden'`, 8000);
      await t.js('C.show()'); await here(); await t.js('C.quiet()');
      /* the box is the page's own */
      await t.js(`(e=>{e.focus();e.textContent='Say it warmer';e.dispatchEvent(new Event('input',{bubbles:true}))})(BOX.querySelector('.tx'))`); await t.wait(120); out['while they write there is only the box'] = await t.js(`[...document.querySelectorAll('.sc-side')].every(e=>!e.offsetHeight)&&BOX.querySelector('.send').offsetHeight>0`); await shot(W + '-writes');
      const room = h => t.js(`(()=>{Object.defineProperty(visualViewport,'height',{value:${h},configurable:true});visualViewport.dispatchEvent(new Event('resize'));return document.querySelector('.sc-c').style.bottom})()`); out['above the keyboard'] = await room(H - 300) === '308px'; out['a height that can\u2019t be is no keyboard'] = await room(-62) === '' && await room(H) === ''; await t.js('delete visualViewport.height');
      await t.js(`BOX.querySelector('.tx').blur()`); await t.js(`BOX.classList.add('talking')`); out['they speak: busy, and it can\u2019t be pulled away'] = await t.js('C.busy()') && !await (async () => { const [a, b] = await mid('.sc-cap'); await swipe(a, b, 0, 80); await t.wait(450); return t.js('!C.up'); })(); await t.js(`BOX.classList.remove('talking')`);
      out['a draft that lies there holds nothing'] = await until('!C.busy()', 3000) && await t.js(`BOX.value==='Say it warmer'`); await t.js(`BOX.querySelector('.send').click()`); await t.wait(150); out['and Send is the page\u2019s'] = await t.js(`SENT.join()`) === 'Say it warmer';
      /* without a finger */
      const esc = `document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',cancelable:true}))`; await t.js(`document.activeElement.blur();${esc}`); const e1 = await away(); await t.js(esc); out['Escape takes it away and brings it'] = e1 && await here(); await t.js('C.hide()'); await away(); await t.js(`document.querySelector('.sc-bring').click()`); out['a button for whoever sees nothing of it'] = await here() && await t.js(`document.querySelector('.sc-bring').hidden`);
      await t.js(`C.close();F.close()`); out['closed, nothing is left'] = await t.js(`!document.querySelector('.sc-c,.sc-bring,#big iframe')`); out['no errors'] = (await t.js('ERR')).length === 0;
      for (const [k, v] of Object.entries(out)) all[W + ': ' + k] = v;
    }
    assert.deepEqual(Object.entries(all).filter(([, v]) => v !== true), [], JSON.stringify(all)); console.log('PASS the control at the lower edge (' + Object.keys(all).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
