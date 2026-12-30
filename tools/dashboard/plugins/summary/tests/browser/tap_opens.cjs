/* A tap on a card opens the card, whatever stands on it; the conversation opens only by what says so. One "Dismiss" under a card leaves nothing older. */
'use strict';
const http = require('http'), assert = require('assert/strict'), {page, inOrder} = require('./served.cjs'), part = process.env.TAP_PART, ago = s => new Date(Date.now() - s * 1e3).toISOString();
const ref = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'}, opt = (id, label) => ({id, label, then: {title: 'Doing it', steps: []}}), long = 'People ask for it at the desk every day, and nobody knows what to tell them. '.repeat(14);
const lines = (n, more = []) => Array.from({length: n}, (_, i) => ({id: 'msg:' + i, who: i % 2 ? 'them' : 'you', text: (i % 2 ? 'Answer ' : 'Question ') + i, at: ago(9000 - i * 60), state: 'replied'})).concat(more);
const talk = (l, unread) => ({lines: l, seen_key: 'msg:last', seen_at: unread ? null : ago(0)});
const work = {state: 'working', title: 'Printing the sign', headline: 'x', steps: [{text: 'Choose the paper', state: 'done'}, {text: 'Print it', state: 'active'}, {text: 'Put it up', state: 'next'}], at: ago(100)};
const ASKED = ago(9e3);        // one moment for all of them: of two questions the newer one is on top
const ask = (id, q, more = {}) => ({id, ask: q, why: long, default: 'y', ref, options: [opt('y', 'Yes'), opt('n', 'No')], detail: [], asked_at: ASKED, state: 'ask', updated_at: ASKED, seen_at: ago(1), ...more});
const CARDS = {question: ask('k:1', 'Tell them about the change?', {talk: talk(lines(4))}), answered: ask('k:1', 'Print the sign?', {answer: {option: 'y', label: 'Yes, print it', text: 'Yes, print it', at: ago(200), work}, talk: talk(lines(34))}),
  unread: ask('k:1', 'Print the sign?', {answer: {option: 'y', label: 'Yes, print it', text: 'Yes, print it', at: ago(200), work}, talk: talk(lines(6), true)}), words: ask('k:1', 'What should it say?', {answer: {option: 'own-words', label: 'Open on Saturdays.', text: 'Open on Saturdays.', at: ago(200), work: {state: 'queued', title: 'Sent to the session', title_ours: true, steps: [], at: ago(200)}}, talk: talk(lines(2))}),
  silent: ask('k:1', 'Print the sign?', {answer: {option: 'y', label: 'Yes, print it', text: 'Yes, print it', at: ago(200), work}}), status: null};
const five = p => Array.from({length: 5}, (_, i) => ({id: 'msg:m' + i, place: p, to: ref, text: 'Older ' + i, at: ago(500 - i * 60), state: 'replied', reply: {text: 'Said ' + i, at: ago(490 - i * 60)}, updated_at: ago(490 - i * 60), seen_at: ago(1), ...(i === 4 ? {behind: {'msg:x1': '2026-12-01T00:00:00Z', 'msg:x2': '2026-12-02T00:00:00Z'}, unread: ['msg:x2']} : {})})).reverse();
const state = (name, msgs) => ({version: 'x', generated_at: ago(0), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: ago(1), messages: msgs, topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref,
  ...(name === 'status' ? {status: {where: 'The desk is ready for Saturday.', note: long, at: ago(60), seen_at: ago(1), changed: Array.from({length: 9}, (_, i) => ({text: 'Shelf ' + i + ' is up'})), next: [{text: 'The sign'}], risks: [], decided: []}, talk: talk(lines(6))} : {}), asks: name === 'status' ? [] : [CARDS[name], ask('k:2', 'Another one?', {talk: undefined})]}]}]});
const server = http.createServer((q, r) => { const [name, m] = q.url.slice(1).split('/'); r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(inOrder(state(name, m ? five(name === 'status' ? {kind: 'section', ref: 'a', about: ''} : {kind: 'card', ref: 'k:1', about: 'x'}) : [])))
  + ';localStorage.clear();window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.away=[];window.SUMMARY_TRANSPORT={seen:()=>Promise.resolve(),dismissMessage:m=>(away.push(m),Promise.resolve({ok:true})),message:m=>(sent.push(m),Promise.resolve({ok:true,delivered:true}))};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-tap-opens-' + process.pid), Q = JSON.stringify;
  const id = n => n === 'status' ? 'status:a' : 'k:1', go = async n => { await t.go(url + n, 390, 844); await t.wait(500); }, at = () => t.js(`document.querySelector('.ct:not(.off)')?'talk':document.querySelector('.sheet.open')?'card open':'card'`);
  const tap = async s => { if (!await t.js(`(e=>!!e&&(e.scrollIntoView({block:e.closest('.sheet')?'center':'nearest'}),true))(document.querySelector(${Q(s)}))`)) throw new Error('not there: ' + s + ' after ' + Object.keys(out).pop()); await t.wait(60); await t.tap(s); await t.wait(620); }, TOP = n => `.card[data-id="${id(n)}"] ${n === 'words' ? '.was' : 'h2'}`, X = async () => { await t.js(`dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))`); await t.wait(620); };
  const panel = () => t.js(`(e=>e?e.innerText.replace(/\\s+/g,' ').trim():'')(document.querySelector('.say .th'))`), body = () => t.js(`document.querySelector('.sheet .body').innerText`), shot = async n => { if (process.env.PICTURES) await t.shot('/workspace/output/asked-chat/tap-' + n + '.png'); };
  try {
    if (part !== 'dismiss') {
    for (const n of ['question', 'answered', 'unread', 'words', 'silent', 'status']) { const o = (k, v) => { out[n + ': ' + k] = v; }, talks = n === 'silent' ? 'Talk about this' : n === 'unread' ? 'New reply' : 'Go on talking';
      await go(n); await tap(TOP(n)); o('a tap opens the card', await at() === 'card open'); await shot(n); const b = await body();
      o('all of it, and the way to talk', b.includes(n === 'status' ? 'Shelf 8 is up' : n === 'question' ? long.trim().slice(-30) : n === 'words' ? 'Open on Saturdays.' : 'Put it up') && b.includes(talks) && (n === 'question' || n === 'status' || b.includes(CARDS[n].ask)));
      await X(); o('back is the card', await at() === 'card'); await tap(TOP(n)); await X(); o('as often as they like', await at() === 'card' && await t.js('!document.querySelector(".ct")'));
      await tap(`.card[data-id="${id(n)}"] .talk-in`); o('its link opens the talk', await at() === 'talk'); await tap('.ct-back'); await tap(`.card[data-id="${id(n)}"] .bub`); o('and its bubble', await at() === 'talk');
      if (n === 'question' || n === 'silent' || n === 'words') continue;      // the way through is the same for all of them
      await tap('.ct-name'); o('in the talk its name opens the same full view', await at() === 'card open' && await body() === b); await X(); o('one step back is the talk', await at() === 'talk'); await tap('.ct-back'); o('and one more the card', await at() === 'card');
      await tap(TOP(n)); await tap('.sheet .talk-in'); o('from the full view too', await at() === 'talk'); await tap('.ct-back'); o('back is the full view', await at() === 'card open'); await X(); o('then the card', await at() === 'card');
      await tap(`.card[data-id="${id(n)}"] .talk-in`); await tap('.ct-name'); await tap('.sheet .talk-in'); await tap('.ct-back'); o('never round in circles', await at() === 'card'); }
    // pulling is no tap
    for (const n of ['answered', 'status']) { await go(n); const p = await t.at(TOP(n)); await t.drag([p[0] + 40, 520], [0, -160], 260); await t.wait(700); out[n + ': scrolling it opens nothing'] = await at() === 'card'; await t.drag([p[0] + 40, 420], [0, 24], 120); await t.wait(700); out[n + ': nor a short pull'] = await at() === 'card'; }
    } else {       // one_dismiss.cjs: a check has 80 seconds
    // the box in the full view writes into the same talk, and what was sent stands there
    for (const n of ['answered', 'status']) { await go(n); await tap(TOP(n)); await t.js(`(b=>{b.textContent='By when?';b.dispatchEvent(new Event('input',{bubbles:true}));b.closest('.ed').querySelector('.send').click()})(document.querySelector('.sheet .foot .tx'))`); await t.wait(500);
      out[n + ': written in the full view'] = await t.js(`sent.length===1&&sent[0].inside===true&&${n === 'status' ? "sent[0].topic==='a'" : "sent[0].ask==='k:1'"}`) && /By when\?/.test(await body()) && await at() === 'card open'; }
    // under the card: the newest alone, and one Dismiss for all
    for (const n of ['answered', 'status']) { await go(n + '/five'); const first = await panel(); await shot(n + '-five'); out[n + ': only what moved last stands under it'] = /^Older 4 .*Said 4/.test(first) && /and 1 more reply$/.test(first) && !/Older 3/.test(first);
      await tap('.say .th .me'); out[n + ': a tap on it opens the talk'] = await at() === 'talk'; await tap('.ct-back'); await t.js(`[...document.querySelectorAll('.say .th .put')].find(b=>b.textContent==='Dismiss').click()`); await t.wait(500);
      out[n + ': one Dismiss, none left'] = await panel() === '' && await t.js(`away.length===1&&away[0].id==='msg:m4'&&Object.keys(away[0].with).length===6&&away[0].with['msg:x1']==='2026-12-01T00:00:00Z'&&away[0].with['msg:m3']===FIXTURE.orgs[0].messages[1].updated_at&&away[0].at===FIXTURE.orgs[0].messages[0].updated_at`);
      await t.js(`SUMMARY_VIEW.replace((s=>(s.orgs[0].messages=[{...FIXTURE.orgs[0].messages[4]||${Q(five({kind: 'card', ref: 'k:1', about: 'x'})[4])},place:${Q(n === 'status' ? {kind: 'section', ref: 'a', about: ''} : {kind: 'card', ref: 'k:1', about: 'x'})},reply:{text:'A new answer.',at:new Date().toISOString()},updated_at:new Date().toISOString(),seen_at:null}],s))(JSON.parse(JSON.stringify(FIXTURE))))`); await t.wait(1400);
      out[n + ': a new answer after it shows'] = /^Older 0 .*A new answer\./.test(await panel()); }
    }
    out['no errors'] = await t.js('bad.length') === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); if (failed.length) console.error(await panel(), await at(), await t.js('JSON.stringify(bad)')); assert.deepEqual(failed.map(x => x[0]), []);
    console.log('PASS ' + (part === 'dismiss' ? 'one Dismiss for all' : 'a tap opens the card') + ' (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
