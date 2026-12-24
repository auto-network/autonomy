/* The links on a card stand on one line, whatever each is: a button that opens more, a link to another page, the way into the conversation. */
'use strict';
const http = require('http'), fs = require('fs'), path = require('path'), assert = require('assert/strict'), page = require('./served.cjs').page;
const D = '2026-12-22T21:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'};
const card = (peek, link) => ({id: 'k1', ask: 'Can you switch on two settings?', why: 'Only you can. They let people report a broken tool to you, and send you a mail when they do.', default: 'n', detail: [{id: 'd', type: 'text', title: 'How', body: ['One after the other.']}], ref: src, asked_at: D,
  peek: {label: peek, block: 'd'}, link: {label: link, href: 'https://example.org/settings'}, talk: {lines: [{id: 'm1', who: 'you', text: 'Which ones?', at: D, state: 'delivered'}, {id: 'm1/0', who: 'them', text: 'Both on that page.', at: D}]}, options: [{id: 'y', label: 'Both are on', then: {title: 'x', steps: []}}, {id: 'n', label: 'Later', then: {title: 'y', steps: []}}]});
const kinds = {short: ['What to press', 'Open the settings'], real: ['What to press', 'Open the security settings'], long: ['What to press', 'Open the settings of the whole library and all its branches'], work: ['', 'Open the security settings']};
/* the same card answered and at work, with an answer that wasn't read: its row has the link and "New reply" */
const atWork = a => { delete a.peek; a.talk.seen_key = 'm1'; a.talk.seen_at = null; a.answer = {option: 'y', label: 'Both are on', text: 'Both are on', at: D, work: {state: 'working', title: 'Looking at both', steps: [], at: D}}; return a; };
const server = http.createServer((q, r) => { if (q.url.startsWith('/static/plugins/summary/page/fonts/')) { r.setHeader('Content-Type', 'font/woff2'); return r.end(fs.readFileSync(path.join(__dirname, '../../page/fonts', path.basename(q.url)))); }       // the words are as wide as on a real page
  const k = kinds[q.url.slice(1)] || kinds.short; r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener("error",e=>bad.push(e.message));window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: D, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: D, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [k === kinds.work ? atWork(card(...k)) : card(...k)]}]}]}) + ';window.SUMMARY_TRANSPORT={seen:()=>Promise.resolve()}</script>' + page); });
/* of each link: its words' first line, by the letters themselves, and what a finger has. A new reply has its dot before the words, so a row begins with the link's own edge */
const ROW = `(()=>{const c=document.querySelector('.stack .card'),row=c.querySelector('.row'),why=c.querySelector('.why')||c.querySelector('h2'),words=e=>{const g=document.createRange(),n=[...e.childNodes].find(n=>n.nodeType===3&&n.data.trim())||e;g.selectNodeContents(n);return [...g.getClientRects()]};
  return {left:words(why)[0].left,links:[...row.querySelectorAll('.peek')].map(e=>{const w=words(e),r=e.getBoundingClientRect(),s=getComputedStyle(e);return {t:e.textContent,x:r.left,to:r.right,y:w[0].bottom,last:w[w.length-1].bottom,lines:w.length,h:r.height,font:s.fontSize+s.fontFamily+s.fontWeight,line:s.textDecorationLine}}),right:row.getBoundingClientRect().right}})()`;
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-links-row-' + process.pid), near = (a, b) => Math.abs(a - b) < .05;
  try {
    for (const w of [375, 390, 402, 430]) for (const kind of ['short', 'real', 'long', 'work']) {
      await t.go(url + kind, w, 874); await t.js('document.fonts.ready.then(()=>0)'); await t.wait(500); const r = await t.js(ROW), at = ', ' + kind + ' ' + w, [a, b, c] = r.links; if (process.env.PICTURES) { console.log(at, JSON.stringify(r.links.map(l => [l.t.slice(0, 14), Math.round(l.x * 10) / 10, Math.round(l.y * 10) / 10, l.h, l.font.slice(0, 40) + l.font.slice(-4), l.line]))); if (t.shot) await t.shot(path.join(process.env.PICTURES, 'row-' + kind + '-' + w + '.png')); }
      out['all its links, in one face' + at] = r.links.length === (kind === 'work' ? 2 : 3) && r.links.every(l => l.font === a.font && l.line === 'underline' && l.h >= 43.5 && l.to <= r.right + 1);
      const rows = []; for (const l of r.links) { const row = rows.find(x => Math.abs(x[0].y - l.y) < 20); row ? row.push(l) : rows.push([l]); }
      out['those side by side stand on one line' + at] = rows.every(x => x.every(l => near(l.y, x[0].y)));
      out['each row begins where the text does' + at] = rows.every(x => near(x[0].x, r.left));
      out['the rows have one distance, also around a long one' + at] = rows.slice(1).every((x, i) => near(x[0].y - Math.max(...rows[i].map(l => l.last)), 44));
      if (kind === 'work') out['a link and a new reply' + at] = a.t === 'Open the security settings' && /New reply|Go on talking/.test(b.t);
      if (kind === 'real' && w === 402) out['the first two are side by side there'] = near(a.y, b.y);
    }
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page links on a card (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
