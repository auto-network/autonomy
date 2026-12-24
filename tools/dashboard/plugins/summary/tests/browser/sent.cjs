/* What was written under the cards on a phone: one line of it, however long it was, and it can be dismissed before anybody has answered. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page;
const long = 'I do not want to see my whole message filling the screen. '.repeat(20).trim(), at = '2026-12-22T22:00:00Z';
const msg = (id, more) => ({id: 'msg:' + id, place: {kind: 'section', ref: 'a'}, to: {label: 'Spring 1905 study: coordinator (2), and a name longer than any phone is wide'}, text: long, at, updated_at: at, seen_at: at, state: 'delivered', ...more});
const html = messages => '<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'},
  orgs: [{id: 'o', name: 'Library', updated_at: at, messages, topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's@a', label: 'The lending desk'},
    asks: [{id: 'q', ask: 'Block them?', why: 'w', default: 'y', ref: {kind: 'session', ref: 's@a'}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]}]}]}]})
  + ';window.sent=[];window.SUMMARY_TRANSPORT={dismissMessage:m=>{sent.push(m);return Promise.resolve({ok:true})},message:()=>Promise.resolve({ok:true,delivered:true})}</script>' + page;
const pages = {open: [msg('1')], answered: [msg('1', {reply: {text: long, at}})], none: [], photo: [msg('1', {text: '', files: [{name: 'shed.png', href: '/shed.png', image: true}]})], file: [msg('1', {text: '', files: [{name: 'drills.pdf', href: '/d', image: false}]})]};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end(html(pages[q.url.slice(1)] || [])); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-sent-' + process.pid);
  const go = async p => { await t.go(url + p, 402, 874); for (let i = 0; i < 60 && !await t.js('!!window.SUMMARY_VIEW'); i++) await t.wait(50); await t.wait(400); };
  const high = s => t.js(`document.querySelector('.say ${s}').getBoundingClientRect().height`), put = () => t.js(`document.querySelector('.say .th .put:not(.more_):not(.reply_)').click()`), gone = async () => { for (const z = Date.now(); Date.now() - z < 1000; await t.wait(20)) if (await t.js(`!document.querySelector('.say .th')`)) return true; return false; };      // it fades for 180 ms; on a busy machine that is a little more
  try {
    await go('open');
    out['the box names who is written to'] = await t.js(`document.querySelector('.say .tx').dataset.hint.replace(/^(Reply to|Message) /,'')==='The lending desk'`); out['mine is one line'] = await high('.me') < 50; out['the line below is one line, its name cut, nothing past the edge'] = await high('.st_') < 46 && await t.js(`(p=>p.scrollWidth<=p.clientWidth+1&&p.getBoundingClientRect().right<=402)(document.querySelector('.say .st_'))&&!document.querySelector('.say .st_ i')`); out['the word is Dismiss'] = await t.js(`document.querySelector('.say .th .put').textContent==='Dismiss'`); out['the whole of it stays low'] = await high('.th') < 110;
    await put(); await t.wait(200); out['dismissed unanswered'] = await gone() && await t.js(`sent.length===1&&sent[0].id==='msg:1'`);
    await go('answered');
    out['answered: one line of mine, three of theirs'] = await high('.me') < 50 && await high('.you p') < 80;
    out['on a surface of its own'] = await t.js(`(c=>c.alpha===undefined&&/^(oklch|rgb)\\([^/]*\\)$/.test(c)&&!/rgba/.test(c))(getComputedStyle(document.querySelector('.say .th')).backgroundColor)`);
    if (process.env.SHOT) fs.writeFileSync(process.env.SHOT + '-short.png', Buffer.from((await t.send('Page.captureScreenshot', {format: 'png'})).data, 'base64'));
    // it has no room under the card, so it opens large (whole_reply.cjs has both ways)
    const large = () => t.js(`(f=>{if(!f||f.hidden)return null;const w=f.querySelector('.words_'),p=w.querySelector('p:not(.me)');return {whole:p.scrollHeight<=p.clientHeight+1,high:p.offsetHeight,scrolls:w.scrollHeight>w.clientHeight||p.getBoundingClientRect().bottom<=innerHeight}})(document.querySelector('.file_'))`);
    const low = await high('.you p'); await t.js(`document.querySelector('.say .more_').click()`); await t.wait(200); const l1 = await large(); out['a tap opens the whole reply, over the page'] = !!l1 && l1.whole && l1.high > 150 && l1.scrolls;
    await t.js(`(s=>{s.orgs[0].updated_at='2026-12-22T22:01:00Z';SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`); await t.wait(1200); const l2 = await large(); out['and stays open through a refresh'] = !!l2 && l2.high === l1.high;
    await t.js(`document.querySelector('.file_ .back_').click()`); await t.wait(200); out['and closes, back to its first lines'] = await large() === null && await high('.you p') === low;
    await put(); await t.wait(200); out['dismissed answered'] = await gone();
    await go('photo');
    out['only a photo: it shows, and says so, on one line'] = await high('.me') < 50 && await t.js(`(p=>p.textContent==='A photo'&&p.querySelector('img').getAttribute('src')==='/shed.png')(document.querySelector('.say .me'))`);
    await go('file'); out['only a file: its name'] = await t.js(`document.querySelector('.say .me').textContent==='drills.pdf'`);
    await go('none');
    await t.js(`(b=>{b.textContent=${JSON.stringify(long)};b.dispatchEvent(new Event('input',{bubbles:true}));b.closest('.ed').querySelector('.send').click()})(document.querySelector('.say .tx'))`); await t.wait(400);
    out['just sent: one line'] = await high('.me') < 50;
    await t.js(`(s=>{s.orgs[0].messages=[${JSON.stringify(msg('2'))}];s.orgs[0].messages[0].at=s.orgs[0].messages[0].updated_at=new Date().toISOString();SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`); await t.wait(600);
    await put(); await t.wait(200); out['dismissed, the copy of this page does not come back'] = await gone();
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page sent (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
