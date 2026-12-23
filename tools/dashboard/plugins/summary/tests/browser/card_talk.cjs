/* Talking about a card beside it (OD-146): a message on an open question leaves it open, its buttons still answer,
   a reply that arrives shows without a jump, and closing comes back to the same card. Phone, then a big screen. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const dir = path.resolve(__dirname, '../../page'), read = f => fs.readFileSync(path.join(dir, f), 'utf8'), at = '2026-12-22T22:00:00Z';
const ref = {kind: 'session', ref: 's@a', label: 'The lending desk'}, opt = (id, label) => ({id, label, then: {title: 'Doing it', steps: []}});
const ask = (id, q, more) => ({id, ask: q, why: 'The desk opens on Saturday, and the sign has to be printed by Thursday.', default: 'y', ref, options: [opt('y', 'Yes, two weeks'), opt('n', 'No, one week')], detail: [{id: 'b', type: 'text', title: 'What other desks do', body: ['Most give two weeks and one reminder.']}], ...more});
const long = 'I would rather not decide this before I know what happens to the people who already have a tool at home, and there are quite a few of them. '.repeat(3).trim();
const html = '<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify({version: 'x', generated_at: at, selected: {org: 'o', topic: 'a'},
  orgs: [{id: 'o', name: 'Library', updated_at: at, messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref, asks: [
    ask('s@t:q1', 'Can people keep a tool for two weeks?', {look_first: true}), ask('s@t:q2', 'Open on Sundays too?'),
    ask('s@t:q3', 'Print the sign?', {answer: {option: 'y', label: 'Yes', text: 'Yes', at, work: {state: 'working', title: 'Printing the sign', done_title: 'The sign is up', steps: [{text: 'Choose the paper', state: 'done'}, {text: 'Print it', state: 'active'}]}},
      talk: {lines: [{id: 'say:s@t/1', who: 'them', text: 'The printer has only yellow paper.', more: 'White comes on Wednesday.', at, n: 1}], seen_key: 'say:s@t:card/s@t:q3', seen_at: null}})]}]}]})
  + `;window.sent=[];window.SUMMARY_TRANSPORT={};['message','answer','seen','dismiss','revert','dismissMessage'].forEach(k=>SUMMARY_TRANSPORT[k]=m=>{sent.push([k,m]);return window.failNext?(window.failNext=0,Promise.reject(1)):Promise.resolve({ok:true,delivered:true})});</script>`
  + require('./served.cjs').page;
const over = {where: 'The desk opens on Saturday.', aim: 'Lend tools to the street.', at, now: [{text: 'Printing the sign'}], done: [{text: 'The shelves are up', at}], waiting: [], next: []};
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end(q.url === '/status' ? html.replace('"label":"Desk"', '"status":{"where":"The desk is ready.","at":"' + at + '","changed":[{"text":"The shelves are up"}],"next":[],"risks":[],"decided":[]},"label":"Desk"') : q.url === '/over' ? html.replace('"messages":[]', '"overview":' + JSON.stringify(over) + ',"messages":[]') : html); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-card-talk-' + process.pid);
  const js = t.js, q = s => JSON.stringify(s), until = async e => { for (let i = 0; i < 60; i++) { if (await js(e)) return true; await t.wait(50); } return false; };
  const shot = async n => { if (process.env.SHOT) fs.writeFileSync(process.env.SHOT + n + '.png', Buffer.from((await t.send('Page.captureScreenshot', {format: 'png'})).data, 'base64')); };
  const write = w => js(`(b=>{b.textContent=${q(w)};b.dispatchEvent(new Event('input',{bubbles:true}));b.closest('.ed').querySelector('.send').click()})(document.querySelector('.ct .tx'))`);
  const talk = lines => js(`(s=>{const l=${q(lines)};s.orgs[0].topics[0].asks.find(a=>a.id==='s@t:q1').talk={lines:l,seen_key:'msg:1',seen_at:null};s.orgs[0].updated_at=l[l.length-1].at;SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`);
  const top = `[...document.querySelectorAll('.stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0]`, soon = n => new Date(Date.now() + n).toISOString();
  const line = (id, who, text, more) => ({id, who, text, at: soon(who === 'you' ? 0 : 1000), ...more});
  try {
    /* ---- a phone ---- */
    await t.go(url, 402, 874); await t.wait(400);
    const card = await js(`${top}.dataset.id`); await shot('-0-card-402');
    await js(`${top}.querySelector('.talk-in').click()`); await t.wait(300);
    out['it opens beside the card'] = card === 's@t:q1' && await js(`!!document.querySelector('.ct')&&document.querySelector('.ct-name b').textContent==='Can people keep a tool for two weeks?'`);
    out['no text box is focused by itself'] = await js(`!document.activeElement.closest('.ed')`);
    out['the box says what it is'] = await js(`document.querySelector('.ct .tx').dataset.hint==='Talk about this'`);
    out['it says that answering can wait'] = await js(`/whenever you like/.test(document.querySelector('.ct-when').textContent)`);
    out['the page holds still behind it'] = await js('SUMMARY_VIEW.busy()'); await shot('-1-open-402');
    await write(long); await t.wait(250);
    const m = await js('sent[0]');
    out['what is written is a message about this card'] = m[0] === 'message' && m[1].ask === 's@t:q1' && m[1].about === 'Can people keep a tool for two weeks?' && m[1].to.ref === 's@a' && m[1].text === long && m[1].showing.ask === 's@t:q1';
    out['and does not answer it'] = await js(`sent.every(x=>x[0]!=='answer')&&!SUMMARY_VIEW.find('s@t:q1').a.answer&&document.querySelectorAll('.ct-acts .opt').length===2`);
    const tall = n => js(`document.querySelectorAll('.ct .me')[${n}].getBoundingClientRect().height`);
    out['the newest of theirs has three lines'] = await tall(0) > 70 && await tall(0) < 95; await t.tap('.ct .me'); await t.wait(150); out['a tap shows it whole'] = await tall(0) > 180 && await js(`!!document.querySelector('.ct')`); await t.tap('.ct .me'); await t.wait(150); out['and cuts it again'] = await tall(0) < 95;
    out['it says when it was sent'] = await js(`document.querySelector('.ct .got').textContent==='Sent just now, waiting for an answer'`);
    await talk([line('msg:1', 'you', long, {state: 'delivered'})]); out['shown once when the server has it'] = await until(`document.querySelectorAll('.ct .me').length===1&&!!document.querySelector('.ct .got')`);
    await js(`window.TOPS=[];(function f(){const e=document.querySelector('.ct .me');if(e)TOPS.push(document.querySelector('.ct-box').getBoundingClientRect().top);window.TOPS.length<400&&requestAnimationFrame(f)})()`);
    await js(`(b=>{b.textContent='And ';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.ct .tx'))`);
    await talk([line('msg:1', 'you', long, {state: 'replied'}), line('msg:1/0', 'them', 'They keep their old date.'), line('say:s@t/2', 'them', 'Only new loans get two weeks.', {more: 'Nine people have a tool now.', n: 2})]);
    out['a reply shows while it is open'] = await until(`(h=>h&&h.textContent==='Only new loans get two weeks.')(document.querySelector('.ct .now_ h2'))&&[...document.querySelectorAll('.ct .ln')].some(e=>e.textContent==='They keep their old date.')`);
    await t.wait(400); out['the box has not moved'] = await js('Math.max(...TOPS)-Math.min(...TOPS)<1'); out['and what was being written is still there'] = await js(`document.querySelector('.ct .tx').textContent==='And '`);
    out['the newest is large, and in view'] = await js(`(h=>parseFloat(getComputedStyle(h).fontSize)>25&&h.getBoundingClientRect().bottom<document.querySelector('.ct-box').getBoundingClientRect().top+2)(document.querySelector('.ct .now_ h2'))`);
    out['nothing is wider than the screen'] = await js(`[...document.querySelectorAll('.ct *')].every(e=>e.getBoundingClientRect().right<=402.5)`); await shot('-2-talk-402');
    out['read once it was there for a moment'] = await until(`sent.some(x=>x[0]==='seen'&&x[1].ask==='msg:1')`);
    await js(`document.querySelector('.ct-name').click()`); await t.wait(250); out['the strip opens to the whole card'] = await js(`document.querySelector('.ct-whole').getBoundingClientRect().height>60&&/Most give two weeks/.test(document.querySelector('.ct-whole').textContent)`); await shot('-3-whole-402');
    await js(`document.querySelector('.ct-name').click()`); await js(`document.querySelector('.ct .tx').textContent='';document.querySelector('.ct .tx').dispatchEvent(new Event('input',{bubbles:true}))`);
    await talk([line('msg:1', 'you', long, {state: 'replied'}), line('msg:1/0', 'them', 'They keep their old date.'), {...line('msg:2', 'you', 'Good.', {state: 'delivered'}), at: soon(2000)}]); await until(`document.querySelectorAll('.ct .me').length===2`); out['an older one has one line'] = await tall(0) < 50;
    await js('window.failNext=1'); await write('This one fails.'); await t.wait(300); out['a message that does not arrive stays in the box'] = await js(`document.querySelector('.ct .tx').textContent==='This one fails.'&&document.querySelectorAll('.ct .me').length===2`);
    await js(`document.querySelector('.ct .tx').textContent='';document.querySelector('.ct .tx').dispatchEvent(new Event('input',{bubbles:true}))`);
    await js(`document.querySelector('.ct-back').click()`); await t.wait(400); out['closing comes back to the same card'] = await js(`!document.querySelector('.ct')&&${top}.dataset.id==='s@t:q1'`);
    await js(`${top}.querySelector('.talk-in').click()`); await t.wait(250); await js(`document.querySelector('.ct-acts .opt').click()`); await t.wait(900);
    out['its buttons still answer'] = await js(`(a=>a&&a[1].option==='y'&&a[1].ask==='s@t:q1')(sent.find(x=>x[0]==='answer'))`) && await js(`!document.querySelector('.sheet.show')`);
    out['and the talk goes on beside the answer'] = await js(`!!document.querySelector('.ct')&&/Doing it/.test(document.querySelector('.ct-name b').textContent)&&document.querySelector('.ct-when').textContent===''&&document.querySelectorAll('.ct .ln').length===0+1`); await shot('-4-answered-402');
    await js(`document.querySelector('.ct-acts .opt').click()`); await t.wait(700); out['dismissing the card closes it'] = await js(`!document.querySelector('.ct')`);
    await js(`(s=>{s.orgs[0].topics[0].asks.find(a=>a.id==='s@t:q2').answer={option:'own-words',label:'Only in summer.',text:'Only in summer.',at:new Date(Date.now()-125000).toISOString(),undelivered:true,work:{state:'queued',title:'Passing on your answer',title_ours:true,steps:[]}};s.orgs[0].updated_at='z';SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`); await t.wait(1500);
    await js(`CardTalk.open('s@t:q2')`); await t.wait(300); out['an answer in their own words stands once, on the card, with where it is'] = await js(`!document.querySelector('.ct .me')&&/Only in summer\\./.test(document.querySelector('.ct-whole .own_').textContent)&&/Not delivered yet; it keeps trying/.test(document.querySelector('.ct-whole').textContent)`);
    await write('Until September.'); await t.wait(300); out['once more is said, it begins the conversation'] = await js(`(m=>m.length===2&&m[0].textContent==='Only in summer.'&&m[1].textContent==='Until September.')([...document.querySelectorAll('.ct .me')])`); await js(`CardTalk.close(true)`);
    await t.go(url + 'over', 402, 874); await t.wait(400); out['the overview card has no session to talk with, so no way in'] = await js(`(c=>/opens on Saturday/.test(c.textContent)&&!c.querySelector('.talk-in'))(${top})&&!!document.querySelector('.stack .card .talk-in')`);
    /* ---- how many messages, beside the bubble ---- */
    await t.go(url + '?n', 402, 874); await t.wait(400); const C3 = '.card[data-id="s@t:q3"]';
    out['a card without a conversation shows no number'] = await js(`(c=>!c.querySelector('.cnt')&&!!c.querySelector('.bub'))(document.querySelector('.card[data-id="s@t:q1"]'))`); out['nothing on a card leads to the session by its bubble'] = await js(`!document.querySelector('.stack a[href^="/session/"]')`);
    out['the number is on the bubble, green while unread'] = await js(`(b=>b.querySelector('.cnt').textContent==='1'&&!!b.querySelector('svg')&&b.classList.contains('new_')&&b.offsetHeight>=44&&b.offsetWidth>=48)(document.querySelector('${C3} .bub'))`);
    await js(`SUMMARY_NEXT&&document.querySelectorAll('.stack .card').forEach(c=>{if(c.dataset.id==='s@t:q3'){c.style.zIndex=99;c.style.transform='none'}})`); await shot('-9-count-402'); out['and beside it, on one line'] = await js(`(b=>{const n=b.querySelector('.cnt').getBoundingClientRect(),v=b.querySelector('svg').getBoundingClientRect();return n.right<=v.left&&Math.abs(n.top+n.height/2-v.top-v.height/2)<2})(document.querySelector('${C3} .bub'))`);
    await js(`document.querySelector('${C3} .bub').click()`); await t.wait(1900); await js(`document.querySelector('.ct-back').click()`); await t.wait(1300);
    out['it opens the conversation, and is quiet once read'] = await js(`sent.some(x=>x[0]==='seen')&&!document.querySelector('${C3} .bub').classList.contains('new_')&&document.querySelector('${C3} .cnt').textContent==='1'`);
    /* ---- where a section stands: talked about with the session behind it ---- */
    await t.go(url + 'status', 402, 874); await t.wait(400); await js(`document.querySelector('.card[data-id="status:a"] .talk-in').click()`); await t.wait(300);
    out['a status card has the way in, and no answers'] = await js(`document.querySelector('.ct-name b').textContent==='The desk is ready.'&&!document.querySelector('.ct-acts .opt')&&document.querySelector('.ct-when').textContent===''`);
    await write('Will it rain?'); await t.wait(250); out['what is written goes to its section'] = await js(`(m=>m[1].topic==='a'&&m[1].to.ref==='s@a'&&!m[1].ask&&!m[1].showing)(sent.find(x=>x[0]==='message'))`);
    await js(`(s=>{const now=new Date(Date.now()+1000).toISOString();s.orgs[0].topics[0].talk={lines:[{id:'msg:5',who:'you',text:'Will it rain?',at:new Date().toISOString(),state:'replied'},{id:'msg:5/0',who:'them',text:'Not on Saturday.',at:now}],seen_key:'msg:5',seen_at:null};s.orgs[0].updated_at=now;SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`);
    out['and its reply shows'] = await until(`(h=>h&&h.textContent==='Not on Saturday.')(document.querySelector('.ct .now_ h2'))&&document.querySelectorAll('.ct .me').length===1`); await shot('-8-status-402');
    /* ---- the box under the cards: the same conversation, small ---- */
    await t.go(url + '?box', 402, 874); await t.wait(400);
    const ubox = '.say .ed', put = w => js(`(b=>{b.textContent=${q(w)};b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.say .tx'))`), tapSend = () => js(`document.querySelector('.say .send').click()`), owner = `document.querySelector('.say .tx').dataset.hint.replace(/^(Reply to|Message) /,'')`, last = `sent.filter(x=>x[0]==='message').pop()[1]`;
    const finger = id => js(`(c=>{const o={bubbles:true,button:0,pointerId:7,clientX:200,clientY:300};['pointerdown','pointerup'].forEach(n=>c.dispatchEvent(new PointerEvent(n,o)));c.click()})(document.querySelector('.card[data-id="${id}"] h2'))`);      // a press first: the page ignores a click that ends a swipe
    const next = async () => { const was = await js(`${top}.dataset.id`); await t.drag([300, 400], [-260, 0], 120); await until(`${top}.dataset.id!==${q(was)}`); await t.wait(700); return js(`${top}.dataset.id`); };
    await js(`SUMMARY_VIEW.state().orgs[0].topics[0].asks[1].ref={kind:'session',ref:'other@a',label:'The Sunday desk'}`);
    await put('Which tools?'); await tapSend(); await t.wait(300);
    out['written under a card, it is said about that card, and answers nothing'] = await js(`(m=>m.ask==='s@t:q1'&&m.about==='Can people keep a tool for two weeks?'&&m.showing.ask==='s@t:q1'&&m.to.ref==='s@a')(${last})&&sent.every(x=>x[0]!=='answer')`);
    out['it stays where it is, with their line in the small panel'] = await js(`!document.querySelector('.ct')&&document.querySelector('.say .th .me').textContent==='Which tools?'`); await shot('-11-panel-402');
    await js(`document.querySelector('.say .th .me').click()`); await t.wait(400); out['a tap on the panel opens the conversation, with it inside'] = await js(`!!document.querySelector('.ct')`); await js(`document.querySelector('.ct-back').click()`); await t.wait(500);
    const second = await next(); out['another card on top: the box is its session\'s'] = second === 's@t:q2' && await js(`${owner}==='The Sunday desk'&&!document.querySelector('.say .th')`);
    await put('Begun here'); const third = await next(); out['words begun stay with the card they were begun on'] = third === 's@t:q3' && await js(`${owner}==='The Sunday desk'&&document.querySelector('.say .tx').textContent==='Begun here'`);
    out['and the box says so'] = await js(`document.querySelector('.whose_').textContent==='To The Sunday desk'&&document.querySelector('.say .ed').classList.contains('away_')`); await shot('-13-away-402');
    await js(`document.querySelector('.whose_').click()`); await t.wait(500); out['its name leads back to that card'] = await js(`${top}.dataset.id==='s@t:q2'&&!document.querySelector('.whose_')&&document.querySelector('.say .tx').textContent==='Begun here'`); await next();
    await tapSend(); await t.wait(500); out['and are sent to it; then the box is the top card\'s'] = await js(`(m=>m.ask==='s@t:q2'&&m.to.ref==='other@a')(${last})&&${owner}==='The lending desk'`);
    /* flipped back, the box is that card's again, and forward once more */
    await t.drag([140, 400], [230, 0], 120); await until(`${top}.dataset.id==='s@t:q2'`); out['flipped back, the box is that card\'s again'] = await until(`${owner}==='The Sunday desk'&&document.querySelector('.say .ed').key_()==='talk:s@t:q2'`); await t.wait(500); await next();
    await put('A word'); await put(''); await t.wait(200); out['emptied, it is the top card\'s too'] = await js(`${owner}==='The lending desk'`);
    await js(`(s=>{s.orgs[0].messages=[{id:'msg:77',place:{kind:'card',ref:'s@t:q3',about:'x'},to:{ref:'s@a',label:'The lending desk'},text:'How long?',at:${q(at)},updated_at:${q(at)},seen_at:${q(at)},state:'delivered'}];s.orgs[0].updated_at='m';SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`);
    out['the panel can be dismissed, answered or not'] = await until(`[...document.querySelectorAll('.say .th .put')].some(b=>b.textContent==='Dismiss')`); await js(`[...document.querySelectorAll('.say .th .put')].find(b=>b.textContent==='Dismiss').click()`); await t.wait(300);
    out['dismissing it opens nothing'] = await js(`!document.querySelector('.ct')&&!document.querySelector('.say .th')&&sent.some(x=>x[0]==='dismissMessage'||x[0]==='dismiss'||x[1]&&x[1].id==='msg:77')`);
    /* listening, and nothing said yet */
    await js(`document.querySelector('${ubox}').classList.add('talking')`); const fourth = await next(); await js(`window.HINT=${owner}`); await js(`document.querySelector('${ubox} .mic').click();document.querySelector('${ubox}').classList.remove('talking')`); await t.wait(200);        // their own tap ends it
    out['while the microphone is on, the box does not change hands'] = fourth === 's@t:q1' && await js(`HINT==='The lending desk'`) && await js(`document.querySelector('${ubox}').key_()==='talk:s@t:q1'`);
    await next(); await next(); await finger('s@t:q3'); await t.wait(500);
    out['an answered card opens as card and conversation, closed to its title when something was said'] = await js(`!!document.querySelector('.ct')&&!document.querySelector('.sheet.show')&&!document.querySelector('.ct-card.all')&&/yellow paper/.test(document.querySelector('.ct .now_ h2').textContent)`); await shot('-12-opened-402');
    await js(`document.querySelector('.ct-back').click()`); await t.wait(500); await next(); await finger('s@t:q1'); await t.wait(900); out['an open question opens as before, with its evidence'] = await js(`!document.querySelector('.ct')&&!!document.querySelector('.sheet.show')&&/Most give two weeks/.test(document.querySelector('.sheet').innerText)`);
    /* an answer begun there stays when the card is closed, whatever is drawn meanwhile */
    await js(`(b=>{b.innerHTML='Half an answer<br>on two lines';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.foot .tx'))`); await js(`document.querySelector('.sheet .x').click()`); await t.wait(700); await js('SUMMARY_VIEW.again()'); await finger('s@t:q1'); await t.wait(900);
    out['an answer begun on a card is there when it is opened again'] = await js(`document.querySelector('.foot .tx').innerText.trim()==='Half an answer\\non two lines'`);
    /* another answer of theirs stands: the opened card says so, and taking it back there closes it on the question */
    await t.go(url + '?stands', 402, 874); await t.wait(400); await js(`(s=>{s.orgs[0].topics[0].asks.find(a=>a.id==='s@t:q1').answer={option:'y',label:'Yes, two weeks',text:'Yes, two weeks',at:${q(at)},other:true,work:{state:'working',title:'Doing it',steps:[]}};s.orgs[0].updated_at='st';SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`);
    await until(`/Doing it/.test(${top}.innerText)`); await js(`CardTalk.open('s@t:q1',true)`); await t.wait(400); out['the opened card says which answer stands'] = await js(`/Your answer “Yes, two weeks” stands\\. Change your answer/.test(document.querySelector('.ct-whole').innerText.replace(/\\s+/g,' '))`);
    await js(`document.querySelector('.ct-whole .unsent_ button').click()`); await t.wait(900); out['taken back there, it closes on the question'] = await js(`!document.querySelector('.ct')&&${top}.dataset.id==='s@t:q1'&&/Yes, two weeks/.test(${top}.querySelector('.opt').textContent)&&sent.some(x=>x[0]==='revert'&&x[1].ask==='s@t:q1')`);
    /* two unread replies on one card: the one opened by "1 more reply" stays while the page is drawn again */
    await js(`document.querySelectorAll('.ed').forEach(e=>e.value='')`); await t.wait(1200); await js('localStorage.clear()'); await t.go(url + '?two', 402, 874); await t.wait(400);
    const reply = (id, text, said, min) => ({id, place: {kind: 'card', ref: 's@t:q1', about: 'x'}, to: {ref: 's@a', label: 'The lending desk'}, text, at: `2026-12-22T21:${min}:00Z`, updated_at: `2026-12-22T21:${min + 1}:00Z`, seen_at: null, state: 'replied', reply: {text: said, at: `2026-12-22T21:${min + 1}:00Z`}});
    const both = extra => js(`(s=>{s.orgs[0].messages=${q([reply('msg:81', 'How many drills?', 'There are nine drills.', 10), reply('msg:82', 'Which key?', 'The one for the side door.', 20)])};s.orgs[0].updated_at=${q(extra)};SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`);
    const small = `(document.querySelector('.say .th')||{innerText:''}).innerText`; await both('two'); out['of two replies on a card the newest shows, and that there is one more'] = await until(`/side door/.test(${small})&&!/nine drills/.test(${small})&&/1 more reply/.test(${small})`);
    await js(`document.querySelector('.say .rest_').click()`); await t.wait(200); const older = await js(`/nine drills/.test(${small})&&!/side door/.test(${small})&&!document.querySelector('.ct')`);
    await both('two again'); await t.wait(1300); out['the older one opens there, and stays when the page is drawn again'] = older && await js(`/nine drills/.test(${small})&&!/side door/.test(${small})`);
    /* ---- a big screen ---- */
    await t.go(url + '?wide', 1440, 900); await t.wait(500);
    await js(`document.querySelector('.big[data-id="s@t:q3"]').scrollIntoView()`); await t.wait(500); await shot('-10-count-1440');
    out['wide: the session is opened by its name'] = await js(`(l=>l.getAttribute('href')==='/session/s@a'&&!l.querySelector('svg')&&/The lending desk/.test(l.textContent))(document.querySelector('.big[data-id="s@t:q3"] .asker'))`);
    const beside = c => `(b=>{const n=b.querySelector('.cnt').getBoundingClientRect(),v=b.querySelector('svg').getBoundingClientRect();return n.right<=v.left&&Math.abs(n.top+n.height/2-v.top-v.height/2)<2})(document.querySelector('${c} .bub'))`; out['wide: the number is beside the bubble, not over it'] = await js(beside('.big[data-id="s@t:q3"]'));
    out['wide: a new line is announced on its card'] = await js(`(b=>b&&b.textContent==='New reply')(document.querySelector('.big[data-id="s@t:q3"] .talk-in'))`);
    await js(`document.querySelector('.big[data-id="s@t:q3"] .talk-in').click()`); await t.wait(300);
    const box = s => js(`(r=>[r.left,r.top,r.right,r.bottom])(document.querySelector(${q(s)}).getBoundingClientRect())`), c = await box('.ct-card'), w = await box('.ct-talk');
    out['wide: card left, conversation right'] = c[2] < w[0] && Math.abs(c[1] - w[1]) < 3 && Math.abs(c[3] - w[3]) < 3; out['wide: what its session said'] = await js(`document.querySelector('.ct .now_ h2').textContent==='The printer has only yellow paper.'&&/White comes/.test(document.querySelector('.ct .now_ p').textContent)`);
    await js(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape',bubbles:true}))`); await t.wait(400); out['wide: Escape closes it'] = await js(`!document.querySelector('.ct')`);
    await js(`document.querySelector('.big[data-id="s@t:q1"] .talk-in').click()`); await t.wait(300);
    /* a real key press: the box gets every key but Escape, and the page behind gets none */
    const press = async (key, code, text, m = 0) => { await t.send('Input.dispatchKeyEvent', {type: text ? 'keyDown' : 'rawKeyDown', key, code: key, windowsVirtualKeyCode: code, modifiers: m, ...(text ? {text} : {})}); await t.send('Input.dispatchKeyEvent', {type: 'keyUp', key, code: key, windowsVirtualKeyCode: code}); await t.wait(60); };
    await js(`window.matchMedia=(m=>q=>/hover/.test(q)?{matches:true}:m(q))(window.matchMedia.bind(window))`);       // this browser has no mouse; with one, Enter sends
    await js(`window.sent.length=0;window.LEAK=0;addEventListener('keydown',()=>LEAK++);document.querySelector('.ct .tx').focus()`); await t.send('Input.insertText', {text: 'What about'}); await press('Enter', 13, '\r', 8); await t.send('Input.insertText', {text: 'old loans?'});
    out['wide: Shift and Enter is a new line'] = await js(`sent.length===0&&/^What about\\n+old loans\\?$/.test(document.querySelector('.ct .tx').innerText.trim())`); await press('ArrowDown', 40); await press('Enter', 13, '\r'); await t.wait(200);
    out['wide: Enter sends'] = await js(`sent.length===1&&sent[0][0]==='message'&&/old loans/.test(sent[0][1].text)&&!document.querySelector('.ct .tx').innerText.trim()`); out['wide: no key reaches the page behind'] = await js('LEAK===0');
    await talk([line('msg:9', 'you', await js('sent[0][1].text'), {state: 'replied'}), line('msg:9/0', 'them', 'They keep their old date.', {})]); await t.wait(500); await shot('-5-talk-1440');
    out['wide: the whole card, one text box, its answers'] = await js(`document.querySelectorAll('.ct .ed').length===1&&document.querySelectorAll('.ct-acts .opt').length===2&&/Most give two weeks/.test(document.querySelector('.ct-card').textContent)`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page card talk (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
