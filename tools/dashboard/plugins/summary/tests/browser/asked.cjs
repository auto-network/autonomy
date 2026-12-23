/* "You asked for" (auto-vcpfh), with real touches: the served page over an invented library. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = fs.readFileSync(path.resolve(__dirname, '../../page/summary-view.html'), 'utf8'), seam = fs.readFileSync(path.resolve(__dirname, '../../page/seam.js'), 'utf8');
const ref = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'};
const wish = (id, line, state, stands, more = {}) => ({id, line, words: 'Could you please ' + line.toLowerCase() + '?', state, stands, at: '2026-12-22T21:00:00Z', since: '2026-12-22T21:30:00Z', ref, ...more});
const open = [wish('o1', 'A bell at the desk', 'heard', 'Heard \u00b7 after the door'), wish('o2', 'A door that opens by itself for people with full hands', 'making', 'Being built'), wish('o3', 'Longer hours on Saturday', 'built', 'Built \u00b7 live when the dashboard restarts'),
  wish('o4', 'A bench outside', 'closed', 'Done, not confirmed as built'), wish('o5', 'Letters in two languages', 'undone', 'Taken out again'), wish('o6', 'A second key', 'heard', 'Heard', {ref: null})];
const today = [wish('t1', 'A lamp over the drills', 'live', 'Live'), wish('t2', 'A robot that lends tools', 'declined', 'Not doing it: too heavy for the floor')], earlier = [wish('e1', 'Labels on the shelves', 'live', 'Live')];
const heard = [['h1', 'A bell'], ['h2', 'Longer hours'], ['h3', 'A bench']].map(([id, line]) => ({id, line, state: 'heard', stands: 'Heard'}));
const src = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'};
const topics = kind => kind === 'empty' ? [{id: 'quiet', label: 'All', title: 'Nothing waiting', now: '', source: {kind: 'session', ref: ''}, asks: []}] : [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, asks: [], status: {where: 'The desk is open.', at: '2026-12-22T21:00:00Z', changed: [], next: [], risks: [], decided: []}, ...(kind === 'none' ? {} : {asked: {at: 'k1', open: kind === 'many' ? open.concat(Array.from({length: 12}, (_, i) => wish('m' + i, 'A hook ' + i, 'making', 'Being built'))) : open, today, earlier}})},
  {id: 'b', label: 'Yard', title: 'Yard', now: '', source: null, asks: [], asked: kind === 'done' ? {open: [], today: [wish('d1', 'My card has the wrong times', 'done', 'Done \u00b7 your card has the new times')], earlier: []} : kind === 'old' || kind === 'none' ? {open: [], today: [], earlier} : {open: open.slice(0, 1), today: today.slice(0, 1), earlier: []}}];
const messages = kind => kind === 'none' ? [] : [{id: 'msg:1', place: {kind: 'section', ref: 'a'}, to: src, text: 'Three things', at: '2026-12-22T21:50:00Z', state: 'replied', reply: {text: 'All three are taken.', at: '2026-12-22T21:52:00Z'}, updated_at: '2026-12-22T21:52:00Z', seen_at: '2026-12-22T21:53:00Z', heard}];
const server = http.createServer((q, r) => { const kind = q.url.slice(1); r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: kind === 'empty' ? 'quiet' : 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: '2026-12-22T22:00:00Z', messages: messages(kind), topics: topics(kind)}]})
    + ';window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.dismissed=[];window.SUMMARY_TRANSPORT={message:m=>(sent.push(m),Promise.resolve({delivered:true})),dismiss:m=>(dismissed.push(m),new Promise((ok,no)=>setTimeout(()=>window.answer==="fails"?no(new Error("HTTP 503")):window.answer==="gone"?no(new Error("HTTP 404")):ok({ok:true,changed:window.answer==="changed"}),40)))};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-asked-' + process.pid);
  const TOP = `[...document.querySelectorAll('.stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0]`;
  const rows = s => t.js(`[...document.querySelectorAll('${s} .wish')].filter(b=>b.offsetHeight).map(b=>[b.querySelector('b').textContent,b.querySelector('small').textContent,(b.querySelector('svg')||{innerHTML:''}).innerHTML])`);
  const marks = l => l.map(([, , g]) => /M4\.5 9\.6/.test(g) ? 'check' : /M5\.5 9h7/.test(g) ? 'dash' : /circle/.test(g) ? 'arc' : g ? '?' : 'none').join();
  const next = () => t.js(`${TOP}.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true}))`).then(() => t.wait(1200));
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  try {
    // under a reply: what was heard, two on a phone, then the count of the rest
    await t.go(url + 'all', 402, 874);
    out['heard, two and the rest'] = await t.js(`document.querySelectorAll('.say .heard li').length`) === 2 && await t.js(`document.querySelector('.say .heard .rest_').textContent`) === '1 more';
    out['Dismiss stays with the reply, the list is under it'] = await t.js(`!!document.querySelector('.say .you .put')&&!document.querySelector('.heard .put')&&document.querySelector('.say .you').nextElementSibling.className==='heard'`);
    out['after the status'] = await t.js(`${TOP}.dataset.id`) === 'status:a'; await next(); out['comes the card'] = await t.js(`${TOP}.dataset.id`) === 'asked:a';
    await t.js(`document.querySelector('.say .th .put').click()`); await t.wait(500);
    let l = await rows('.stack .asked'); out['five open ones, newest first, in the server\u2019s words, then today\u2019s'] = same(l.map(x => x.slice(0, 2)), [...open.slice(0, 5), ...today].map(x => [x.line, x.stands]));
    out['above the box'] = await t.js(`${TOP}.getBoundingClientRect().bottom<=document.querySelector('.say .ed').getBoundingClientRect().top&&document.documentElement.scrollWidth<=innerWidth`);
    out['the rest in one line'] = await t.js(`${TOP}.querySelector('.rest_').textContent`) === `${open.length - 5} more`; out['it scrolls in the card'] = await t.js(`(i=>{i.scrollTop=9999;const r=i.querySelector('.rest_').getBoundingClientRect(),c=i.parentNode.getBoundingClientRect();return r.bottom<=c.bottom&&document.scrollingElement.scrollTop===0})(${TOP}.querySelector('.in'))`); out['targets'] = await t.js(`[...${TOP}.querySelectorAll('button')].every(b=>b.offsetHeight>=44)`);
    await t.js(`${TOP}.querySelector('.rest_').click()`); await t.wait(800); l = await rows('.body');
    out['everything'] = l.length === 9 && marks(l) === 'dash,arc,arc,dash,dash,dash,check,none,check' && same(await t.js(`[...document.querySelectorAll('.body .wishes h3')].map(h=>h.textContent)`), ['Today', 'Earlier']) && /^Two being built, three waiting, one taken out again, one live today, one not being done\.$/.test(await t.js(`document.querySelector('.body .why').textContent`));
    await t.js(`document.querySelector('.scroll').scrollTop=120`); await t.js(`document.querySelectorAll('.body .wish')[2].click()`); await t.wait(500);
    out['one, with their own words'] = await t.js(`document.querySelector('.body h2').textContent`) === open[2].line && await t.js(`document.querySelector('.own p').textContent`) === open[2].words && await t.js(`document.querySelector('.has .sess').getAttribute('href')`) === '/session/s1@alpha' && await t.js(`document.querySelector('.body .stands').textContent`) === open[2].stands;
    const write = async x => { await t.js(`(()=>{const e=document.querySelector('.foot .tx');e.focus();document.execCommand('insertText',false,${JSON.stringify(x)});document.querySelector('.foot .send').click()})()`); await t.wait(400); };
    await t.tap('.not_'); await t.wait(200); out['it asks what they meant'] = await t.js(`document.querySelector('.foot .tx').dataset.hint`) === 'What did you mean?' && await t.js(`document.activeElement===document.querySelector('.foot .tx')`);
    await write('Sundays.'); await write('Thank you.');
    out['and says so to its session, once'] = same(await t.js('sent'), ['Not what I meant. Sundays.', 'Thank you.'].map(text => ({to: ref, text, topic: 'a', about: open[2].line}))) && await t.js(`document.querySelectorAll('.body .th .me').length`) === 2;
    await t.tap('.body h2'); await t.wait(500); out['back to its place in the list'] = await t.js(`document.querySelector('.scroll').scrollTop`) === 120 && (await rows('.body')).length === 9;
    await t.js(`document.querySelector('.scroll').scrollTop=0`); await t.tap('.body h2'); await t.wait(800); out['and to the card'] = await t.js(`!document.querySelector('.sheet').classList.contains('show')&&${TOP}.dataset.id`) === 'asked:a';
    await t.js(`${TOP}.querySelector('.wish').click()`); await t.wait(800); await t.tap('.body h2'); await t.wait(800); out['from the card, straight back to it'] = await t.js(`!document.querySelector('.sheet').classList.contains('show')`);
    await t.js(`SUMMARY_VIEW.replace((s=>(s.orgs[0].topics[0].asked.open[0].stands='Being built',s))(JSON.parse(JSON.stringify(FIXTURE))))`); await t.wait(1600); out['news arrives'] = (await rows('.stack .asked'))[0][1] === 'Being built';
    await t.js(`document.querySelector('.topics [data-id=b]').click()`); await t.wait(600); out['a section of its own'] = await t.js(`${TOP}.dataset.id`) === 'asked:b' && same((await rows('.stack .asked')).map(x => x[1]), ['Heard \u00b7 after the door', 'Live']) && await t.js(`${TOP}.querySelector('h3').textContent`) === 'Live today';
    out['a small phone'] = (await t.go(url + 'all', 375, 667), await t.js(`document.querySelector('.say .th .put').click()`), await t.wait(300), await next(), (await rows('.stack .asked')).length >= 2) && await t.js(`${TOP}.getBoundingClientRect().bottom<=document.querySelector('.say .ed').getBoundingClientRect().top+1`);
    await t.go(url + 'empty', 402, 874); out['nothing at all: no box that writes to nobody'] = await t.js(`document.querySelector('.say').hidden&&/Nothing needs you/.test(document.querySelector('.stack').textContent)&&!bad.length`);
    await t.go(url + 'none', 402, 874); out['nothing asked, nothing shown'] = await t.js(`!document.querySelector('.asked,.heard')&&!document.querySelector('.topics [data-id=b]')&&!bad.length`);
    await t.go(url + 'many', 402, 874); out['over twelve, all in numerals'] = await t.js(`document.querySelector('.stack [data-id="asked:a"]').getAttribute('aria-label')`) === 'You asked for: 14 being built, 3 waiting, 1 taken out again, 1 live today, 1 not being done.';
    // every mark is drawn in a color, on the card and in the full list
    await t.go(url + 'all', 402, 874); out['no mark is without its color'] = await t.js(`[...document.querySelectorAll('.stack .wish svg [stroke],.say .heard svg [stroke]')].every(e=>getComputedStyle(e).stroke!=='none')`);
    // dismissed like a status: it stays away through a refresh and another order, and is back when something changed
    const has = id => t.js(`!!document.querySelector('.stack [data-id="asked:${id}"]')`), renew = f => t.js(`SUMMARY_VIEW.replace((s=>((${f})(s.orgs[0].topics),s))(JSON.parse(JSON.stringify(FIXTURE))))`).then(() => t.wait(1700)), gone = () => t.js('dismissed');
    await t.js(`document.querySelector('.topics [data-id=a]').click()`); await t.wait(500); out['it says when, from its lines'] = /Updated \d+ minutes ago/.test(await t.js(`document.querySelector('.stack [data-id="asked:a"] .foot_').textContent`)); await t.js(`document.querySelector('.stack [data-id="asked:a"] .dismiss_').click()`); await t.wait(700);
    out['dismissed, with the server\u2019s mark'] = !await has('a') && same(await gone(), [{ask: 'asked:a', at: 'k1'}]) && await t.js(`${TOP}.dataset.id`) === 'status:a';
    await renew(`t=>{t[0].asked.open.reverse();t[0].asked.open[0].line='A key for the second door'}`); out['another order or wording is no change'] = !await has('a');
    await renew(`t=>{t[0].asked.at='k2';t[0].asked.open[0].stands='Being built'}`); out['a line that moved on brings it back'] = await has('a');
    await t.js(`document.querySelector('.topics [data-id=b]').click()`); await t.wait(600); out['no session, no box'] = await t.js(`document.querySelector('.say').hidden`); await t.js(`${TOP}.querySelector('.dismiss_').click()`); await t.wait(900);
    out['a section with nothing else goes with it'] = await t.js(`!document.querySelector('.topics [data-id=b]')`); await renew(`t=>{t[0].now='x'}`); out['and stays away'] = await t.js(`!document.querySelector('.topics [data-id=b]')`);
    await t.go(url + 'all', 402, 874); await t.js(`document.querySelector('.topics [data-id=a]').click()`); await t.wait(500); await t.js(`document.querySelector('.stack [data-id="asked:a"] .rest_').click()`); await t.wait(800); await t.js(`document.querySelector('.body .dismiss_').click()`); await t.wait(1300);
    out['also from the full list'] = !await has('a') && !await t.js(`document.querySelector('.sheet').classList.contains('show')`);
    await t.go(url + 'all', 1440, 900); await t.js(`document.querySelector('.big[data-id="asked:a"] .dismiss_').click()`); await t.wait(900); out['and on a big screen'] = await t.js(`!document.querySelector('.big[data-id="asked:a"]')&&!!document.querySelector('.big[data-id="status:a"]')&&!bad.length`);
    // not dismissed after all: it is back by itself, and they are where they were
    const none = () => t.js(`(e=>e&&e.classList.contains('on')?e.textContent:'')(document.querySelector('.toast'))`);
    for (const [answer, says] of [['changed', 'Something in it has just changed.'], ['fails', 'That didn\u2019t work. The card is back.']]) for (const id of ['a', 'b']) {
      await t.go(url + 'all', 402, 874); await t.js(`window.answer='${answer}';document.querySelector('.topics [data-id=${id}]').click()`); await t.wait(600); await t.js(`document.querySelector('.stack [data-id="asked:${id}"] .dismiss_').click()`); await t.wait(900);
      out[answer + ', section ' + id + ': back at once, on top'] = await t.js(`${TOP}.dataset.id`) === 'asked:' + id && await none() === says && await t.js(`document.querySelector('.topics [aria-selected=true]').dataset.id`) === id && await t.js(`document.querySelectorAll('.stack [data-id="asked:${id}"]').length`) === 1 && await t.js('bad.length') === 0;
      await t.js(`window.answer='';${TOP}.querySelector('.dismiss_').click()`); await t.wait(900); out[answer + ', section ' + id + ': and can be dismissed again'] = !await has(id);
    }
    await t.go(url + 'all', 1440, 900); await t.js(`window.answer='changed';document.querySelector('.big[data-id="asked:a"] .dismiss_').click()`); await t.wait(1000); out['changed, on a big screen: back'] = await t.js(`document.querySelectorAll('.big[data-id="asked:a"]').length===1&&!bad.length`);
    await t.go(url + 'all', 402, 874); await t.js(`window.answer='gone';document.querySelector('.topics [data-id=a]').click()`); await t.wait(600); await t.js(`document.querySelector('.stack [data-id="asked:a"] .dismiss_').click()`); await t.wait(900); out['already gone there: it stays away'] = !await has('a');
    await t.go(url + 'done', 402, 874); const D = `document.querySelector('.stack [data-id="asked:b"]')`; await t.js(`document.querySelector('.topics [data-id=b]').click()`); await t.wait(600);
    out['done, without code: a check, and counted'] = await t.js(`${D}.getAttribute('aria-label')`) === 'You asked for: One done today.' && marks(await rows('.stack .asked')) === 'check' && await t.js(`${D}.querySelector('h3').textContent`) === 'Today';
    await t.go(url + 'old', 402, 874); out['only old ones make no card'] = await t.js(`!document.querySelector('.topics [data-id=b]')`);
    // a big screen
    await t.go(url + 'all', 1440, 900); const S = '.big[data-id="asked:a"]'; l = await rows(S);
    out['wide: all that is open, earlier behind its word'] = l.length === 8 && await t.js(`[...document.querySelectorAll('${S} .rest_')].map(b=>b.textContent).join()`) === 'Earlier' && await t.js(`document.querySelectorAll('.big .heard li').length`) === 3;
    await t.js(`document.querySelector('${S} .wish').click()`); await t.wait(400); out['wide: opens in place'] = await t.js(`document.querySelector('${S} .wish_ h2').textContent`) === open[0].line;
    await t.js(`(()=>{const e=document.querySelector('${S} .tx');e.focus();document.execCommand('insertText',false,'When?');document.querySelector('${S} .send').click()})()`); await t.wait(500); out['wide: talks to its session'] = (await t.js('sent'))[0].about === open[0].line && await t.js(`document.querySelector('${S} .th .me').textContent`) === 'When?';
    await t.js(`document.querySelector('${S} .up').click()`); await t.wait(400); await t.js(`[...document.querySelectorAll('${S} .wish')].find(b=>/second key/.test(b.textContent)).click()`); await t.wait(400); out['nobody has it: no box'] = await t.js(`!document.querySelector('${S} .ed,${S} .not_')&&!bad.length`);
    // the page is told of a change only through the seam's own summary of the state
    const shape = new Function('return ' + seam.slice(seam.indexOf('function shape(s)'), seam.indexOf('function works(s)')))(), st = {orgs: [{id: 'o', topics: topics('all')}]}, was = shape(st); st.orgs[0].topics[0].asked.open[0].state = 'live'; out['the seam sees a change'] = shape(st) !== was;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS you asked for (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
