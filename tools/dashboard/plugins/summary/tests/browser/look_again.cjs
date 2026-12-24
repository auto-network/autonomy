/* What a question showed, a design or a page, can still be found on its card once it is answered: a link on the card, the picture in the full view. */
'use strict';
const http = require('http'), page = require('./served.cjs').page, now = '2026-12-24T07:00:00Z', src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'};
const PIC = 'data:image/svg+xml,' + encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="390" height="260"><rect width="390" height="260" fill="#446"/></svg>');
const shown = {id: 'd1', title: 'The new desk, seen from the door', href: '/design/d1', state: 'ready', image: PIC};
const ask = (id, more, work = {}) => ({id, ask: 'Build the desk like this?', why: 'It is wider.', default: 'y', detail: [], ref: src, options: [{id: 'y', label: 'Build it', then: {title: 'Building the desk', steps: []}}, {id: 'n', label: 'No', then: {title: 'Leaving it', steps: []}}],
  answer: {option: 'y', label: 'Build it', text: 'Build it', at: now, work: {state: 'working', title: 'Building the desk', at: now, steps: [{text: 'Buy wood', state: 'active'}], ...work}}, ...more});
const kinds = {pic: ask('q', {preview: shown}), done: ask('q', {preview: shown}, {state: 'done', done_title: 'The desk stands'}), link: ask('q', {link: {label: 'Read the plan', href: '/graph/n1'}}), none: ask('q', {}),
  told: ask('q', {preview: shown}, {update: {headline: 'Half of it stands', detail: 'The left half.', at: now, preview: shown}})};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); const k = q.url.slice(1);
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: now, selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: now, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [kinds[k]].filter(Boolean)}]}]}) + ';window.SUMMARY_TRANSPORT={seen:()=>Promise.resolve()};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-look-again-' + process.pid);
  const card = () => t.js(`(()=>{const c=document.querySelector('.stack .card'),l=c.querySelector('.look_'),r=l&&l.getBoundingClientRect(),k=c.querySelector('.acts').getBoundingClientRect();return {href:l&&l.getAttribute('href'),text:l&&l.textContent,seen:!!r&&r.height>0&&r.bottom<=k.top+1&&r.right<=innerWidth-20,links:[...c.querySelectorAll('a')].map(a=>a.getAttribute('href')),pics:c.querySelectorAll('.pv').length}})()`);
  const sheet = async () => { await t.js(`document.querySelector('.stack .card h2').click()`); await t.wait(800); return t.js(`[...document.querySelectorAll('.sheet .body .pv')].map(a=>a.getAttribute('href')).concat([...document.querySelectorAll('.sheet .body a.peek')].map(a=>a.getAttribute('href')))`); };
  try {
    for (const k of ['pic', 'done']) { await t.go(url + k, 402, 874); await t.wait(300); const c = await card(); out[k + ': the card links what the question showed'] = c.href === '/design/d1' && c.text.startsWith('See The new desk') && c.seen || c;
      if (process.env.SHOTS) await t.shot(process.env.SHOTS + '/look-' + k + '.png'); const l = await sheet(); out[k + ': the full view has the picture, once'] = l.filter(x => x === '/design/d1').length === 1 || l; }
    await t.go(url + 'link', 402, 874); await t.wait(300); out['a plain link stays as well'] = (await card()).links.includes('/graph/n1') && (await sheet()).includes('/graph/n1');
    await t.go(url + 'told', 402, 874); await t.wait(300); { const c = await card(); out['a report that shows the same: not twice'] = !c.href && c.pics === 1 && (await sheet()).filter(x => x === '/design/d1').length === 1 || c; }
    await t.go(url + 'none', 402, 874); await t.wait(300); { const c = await card(); out['a question that showed nothing: nothing'] = !c.href && c.pics === 0 || c; }
  } catch (e) { out.error = String(e && e.stack || e); }
  await t.close(); server.close();
  const bad = Object.entries(out).filter(([, v]) => v !== true);
  if (bad.length) { console.error(JSON.stringify(bad)); process.exitCode = 1; } else console.log(`PASS front page look again (${Object.keys(out).length} checks)`);
})();
