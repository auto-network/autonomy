/* Coming back to the front page: it starts where the person left it, and what is gone meanwhile never breaks it. The app keeps the
 * place in the history entry and hands it over as FRONT_PAGE_PLACE (app.js); here the page around the frame does. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page, app = fs.readFileSync(path.resolve(__dirname, '../../../../static/app.js'), 'utf8');
const keep = app.slice(app.indexOf('function _frontPagePlace()'), app.indexOf('function navigateTo(path'));      // the app's own reader
const ask = id => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [{id: 'd', type: 'text', title: 'Why', body: Array(30).fill('A paragraph long enough to have to be scrolled past on a phone.')}], ref: {kind: 'session', ref: 's@a'}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const topics = kind => 'abcd'.split('').filter(t => !(kind === 'no-section' && t === 'c')).map(id => ({id, label: 'A section by name ' + id, title: 'Section ' + id, now: '', source: {kind: 'session', ref: 's@a'}, asks: [1, 2, 3].map(n => ask(id + n)).filter(a => !(kind === 'no-card' && a.id === 'c2'))}));
const board = kind => kind === 'new' ? {onboarding: {state: 'ready', name: 'Robin', figure: 'flame', ref: 's@a'}} : {};       // a new user, who has Auto's cards
const inner = kind => '<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: kind === 'new' ? 'quiet' : 'a'},
  orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [], ...board(kind), topics: kind === 'new' ? [{id: 'quiet', label: 'All', title: 'Nothing waiting', now: '', source: {kind: 'session', ref: ''}, asks: []}] : topics(kind)}]}) + ';window.glides=[];(S=>{Element.prototype.scrollTo=function(o){if(this.classList.contains("topics"))glides.push(o.behavior);return S.apply(this,arguments)}})(Element.prototype.scrollTo);window.bad=[];addEventListener("error",e=>bad.push(e.message));window.SUMMARY_TRANSPORT={}</script>' + page;
const outer = kind => `<!doctype html><meta name="viewport" content="width=device-width"><style>*{margin:0}</style><script>${keep};window.SUMMARY_VIEW=1;try{window.FRONT_PAGE_PLACE=JSON.parse(sessionStorage.place||'null')}catch(e){}</script>
  <iframe id="summary-frame" src="/in/${kind}" style="border:0;width:100vw;height:100vh"></iframe>`;
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); const [, a, b] = q.url.split('/'); r.end(a === 'in' ? inner(b) : outer(a)); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, W = `document.getElementById('summary-frame').contentWindow`;
  const t = await require('./touch.cjs').open('front-page-place-' + process.pid);
  const place = () => t.js(`_frontPagePlace().front`), press = (what, key) => t.js(`(w=>{const c=[...w.document.querySelectorAll('.card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0];(${what})(w,c).dispatchEvent(new w.KeyboardEvent('keydown',{key:'${key}',bubbles:true}))})(${W})`);
  const go = async (kind, w, h) => { await t.go(url + kind, w, h); for (let i = 0; i < 60 && !await t.js(`!!${W}.SUMMARY_VIEW`); i++) await t.wait(50); await t.wait(500); };
  try {
    for (const [w, h] of [[402, 874], [1440, 900]]) {
      const n = w + ': '; await t.js(`try{sessionStorage.clear()}catch(e){}`).catch(() => {}); await go('all', w, h);
      out[n + 'a first visit starts as usual'] = (await place()).topic === 'a';
      await t.js(`${W}.document.querySelector('.topics [data-id=c]').click()`); await t.wait(900); if (w < 900) out[n + 'going there it glides'] = await t.js(`${W}.glides.pop()`) === 'smooth';
      if (w < 900) { await press('(w,c)=>c', 'ArrowRight'); await t.wait(1300); await press('(w,c)=>c', 'Enter'); await t.wait(700); await t.js(`${W}.document.querySelector('.scroll').scrollTop=333`); }
      else { await press('(w)=>w.document.body', 'ArrowDown'); await t.wait(1000); await t.js(`${W}.document.querySelector('.big.at .r').scrollTop=222`); }
      await t.wait(200); const left = await place();
      assert.deepEqual([left.topic, left.card, left.open], ['c', 'c2', w < 900], JSON.stringify(left));
      await t.js(`sessionStorage.place=${JSON.stringify(JSON.stringify(left))}`);
      await go('all', w, h); if (w < 900) out[n + 'the row of sections is there at once, it doesn’t slide'] = await t.js(`${W}.glides.length>0&&${W}.glides.every(x=>x==='auto')&&${W}.document.querySelector('.topics').scrollLeft>0`); out[n + 'comes back to it'] = JSON.stringify(await place()) === JSON.stringify(left);
      if (w < 900) { const is = o => t.js(`(s=>s.classList.contains('open')===${o}&&s.classList.contains('show')===${o})(${W}.document.querySelector('.sheet'))`), open = await is(true); await t.tap('body'); await t.wait(700); out[n + 'open, and a tap closes it as ever'] = open && await is(false) && (await place()).card === 'c2'; }
      await go('no-card', w, h); let p = await place(); out[n + 'the card is gone: its section'] = (w < 900 ? p.topic === 'c' && !p.open && p.card === 'c1' : p.card === 'org:o');
      await go('no-section', w, h); p = await place(); out[n + 'the section is gone: as usual'] = p.topic === 'a' && !p.open;
      await t.js(`sessionStorage.place='{"org":7,"topic":{},"at":"x","open":true}'`); await go('all', w, h); out[n + 'nonsense: as usual'] = (await place()).topic === 'a' && await t.js(`${W}.bad.length`) === 0;
    }
    // a new user comes back to Auto's cards, to the one they left; on a phone these stand where the overview stands
    const top = () => t.js(`(d=>{const c=[...d.querySelectorAll('.card')].find(c=>!c.inert);return c?c.dataset.id:''})(${W}.document)`);
    await t.js(`sessionStorage.clear()`); await go('new', 402, 874); out['new: Auto\u2019s card first'] = await top() === 'board:hello';
    await t.js(`sessionStorage.place=JSON.stringify(_frontPagePlace().front)`); await go('new', 402, 874); out['new: it is there again when they come back'] = await top() === 'board:hello';
    await t.js(`${W}.document.querySelector('.board_ .acts .opt').click()`); await t.wait(1300); const second = await top(); out['new: the next card is another one'] = !!second && second !== 'board:hello';
    await t.js(`sessionStorage.place=JSON.stringify(_frontPagePlace().front)`); await go('new', 402, 874); out['new: and so is the card they left'] = await top() === second;
    await t.js(`sessionStorage.place='{"org":"o","topic":"quiet","card":null}'`); await go('new', 402, 874); out['new: whoever had an empty section sees Auto\u2019s cards as well'] = await top() === 'board:hello';
    await go('all', 402, 874); out['new: once the onboarding is over, the page opens as usual'] = (await place()).topic === 'a' && !!await top() && await t.js(`${W}.bad.length`) === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page place (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
