/* A person's second computer: one quiet line under the organization's name says that one more sign-in is needed here. It goes by itself. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const at = '2026-12-22T22:00:00Z', src = {kind: 'session', ref: 's1@a', label: 'The garden desk'};
const ask = n => ({id: 'q:' + n, ask: ['Open the gate before the frost?', 'Paint the shed green?', 'Order more seed?'][n], why: 'The delivery comes at eight and nobody is there to let it in.', default: 'y', detail: [], ref: src, asked_at: at, state: 'ask', updated_at: at, seen_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}, {id: 'n', label: 'No', then: {title: 'Leaving it', steps: []}}]});
const org = (id, name, color) => ({id, name, color, updated_at: at, messages: [], topics: ['Desk', 'Shed'].map((l, i) => ({id: id + i, label: l, title: l, now: '', source: src, working: 1, asks: i ? [ask(2)] : [ask(0), ask(1)]}))});
const state = (on, v = '') => ({version: 'x' + v, generated_at: at, look: {}, writer_needs: '', ...(on ? {sign_in: ['birch']} : {}), selected: {org: 'acorn', topic: 'acorn0'}, orgs: [org('acorn', 'Acorn', '#F4A261'), org('birch', 'Birch', '#7a5cc8')]});
// the page's own font, for the number of rows
const server = http.createServer((q, r) => { const f = /\/fonts\/([a-z-]+\.woff2)$/.exec(q.url); if (f) return r.end(require('fs').readFileSync(__dirname + '/../../page/fonts/' + f[1])); r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end(`<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={seen:()=>Promise.resolve()};window.FIXTURE=${JSON.stringify(state(q.url === '/on'))}</script>` + page); });
const TEXT = 'Sign in here once more, so your other computers can see this one’s sessions. Sign in';
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const out = {}, t = await require('./touch.cjs').open('front-page-sign-in-' + process.pid), url = 'http://127.0.0.1:' + server.address().port + '/';
  const line = () => t.js(`(p=>p.offsetHeight?p.textContent:'')(document.querySelector('.signin_'))`), replace = (on, v) => t.js(`(s=>{s.selected=SUMMARY_VIEW.state().selected;SUMMARY_VIEW.replace(s)})(${JSON.stringify(state(on, v))})`), B = `document.querySelector('.signin_ .link_')`;
  const below = w => t.js(`document.querySelector('${w < 900 ? '.stack' : '.wall'}').getBoundingClientRect().top`);
  try {
    for (const [w, h] of [[390, 844], [320, 568], [1280, 860]]) {
      const at_ = ', ' + w;
      await t.go(url + 'off', w, h); await t.wait(400); out['no line without need' + at_] = await line() === ''; const top = await below(w);
      await t.go(url + 'on', w, h); await t.wait(400); out['it says what to do, once' + at_] = await line() === TEXT && await t.js(`document.querySelectorAll('.signin_').length`) === 1;
      if (process.env.PICTURES) await t.shot('/workspace/output/play/sign-in-' + w + '.png');
      out['between the name and everything else, whole, over nothing' + at_] = await t.js(`(()=>{const p=document.querySelector('.signin_'),r=p.getBoundingClientRect(),g=document.createRange(),x=(g.selectNodeContents(p),g.getBoundingClientRect()),o=document.querySelector('.orgs').getBoundingClientRect(),n=document.querySelector('.topics').getBoundingClientRect();return r.top>=o.bottom-1&&r.bottom<=n.top+1&&x.top>=r.top&&x.bottom<=r.bottom&&x.right<=innerWidth-20&&document.documentElement.scrollWidth<=innerWidth&&r.height<${w < 390 ? 90 : 64}})()`);
      out['room for the thumb' + at_] = await t.js(`(()=>{const r=${B}.getBoundingClientRect(),x=r.left+r.width/2,y=r.top+r.height/2,hit=d=>{const e=document.elementFromPoint(x,y+d);return e===${B}};return hit(-21)&&hit(21)})()`);
      await t.js(`document.querySelector('.orgs [data-id=birch]').click()`); await t.wait(1100); out['the same in another organization' + at_] = await line() === TEXT;
      await t.js(`window.AutonomyProfileSheet={signInAgain:()=>(window.asked=(window.asked||0)+1,new Promise((ok,no)=>{window.ok=ok;window.no=no}))};0`);
      await t.js(`${B}.click()`); await t.wait(150); out['one tap asks once' + at_] = await t.js(`(${B}.click(),asked)`) === 1 && await t.js(`${B}.textContent`) === 'Signing in';
      await t.js('ok(false)'); await t.wait(150); out['closed without it: it can be tapped again' + at_] = await t.js(`${B}.textContent+${B}.disabled`) === 'Sign infalse';
      await t.js(`${B}.click()`); await t.js(`no(new Error('[object Object]'))`); await t.wait(200); out['it didn’t work: said in words' + at_] = /That didn’t work\. Please try it again\./.test(await t.js(`document.querySelector('.toast').textContent`)) && await t.js(`${B}.disabled`) === false;
      await t.js(`window.again=0;addEventListener('summary:ask',()=>again++);${B}.click()`); await t.js('ok(true)'); await t.wait(1300); out['it asks the server at once' + at_] = await t.js('again') === 1; out['signed in: it stands until the server says so' + at_] = await t.js(`${B}.textContent`) === 'Signing in' && /Signing in$/.test(await line());
      // it goes by itself, and what is below glides
      const from = await below(w); await t.js(`window.way=[];(function f(){way.push(document.querySelector('${w < 900 ? '.stack' : '.wall'}').getBoundingClientRect().top);if(way.length<240)requestAnimationFrame(f)})()`); await replace(false, 'gone'); await t.wait(1600);
      const way = await t.js('way'), steps = way.slice(1).map((y, i) => Math.abs(y - way[i]));
      out['cured: it goes by itself' + at_] = await line() === ''; out['and the rest is where it was without it' + at_] = Math.abs(await below(w) - top) < 1 && from > top + 20;
      out['gliding, not in one jump' + at_] = Math.max(...steps) < (from - top) * .7 && steps.filter(d => d > .2).length > 3;
      await replace(true, 'back'); await t.wait(1600); out['and comes the same way' + at_] = await line() === TEXT && await t.js(`(p=>!p.style.overflow&&!p.hidden)(document.querySelector('.signin_'))`);
      if (w < 900) { // not while they write
        await t.js(`(b=>{b.textContent='Is the';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.say .tx'))`); await t.wait(1000); await replace(false, 'typing'); await t.wait(1500); out['not while they write' + at_] = await line() === TEXT;
        await t.js(`(b=>{b.textContent='';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.say .tx'))`); await t.wait(2200); out['but once the box is empty' + at_] = await line() === '';
      }
    }
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS one more sign-in here (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(String(e && e.message || e).slice(0, 700)); process.exit(1); });
