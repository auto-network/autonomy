/* One line of "You asked for" as a conversation: what they wrote, "Check this", "Dismiss" and "Open again", closed while it is open, nobody there. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page, PICTURES = !!process.env.PICTURES;
const now = Date.now(), ago = m => new Date(now - m * 6e4).toISOString(), ref = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'};
const LONG = 'The bell hangs at the desk since this morning. It rings in the yard too, because people stand there as often. The line said something else because nobody had closed it after the bell was put up, and that is put right now.';
const wish = (id, line, more = {}) => ({id, line, words: 'Could you please put ' + line.toLowerCase() + ' there, so that people can call somebody?', state: 'making', stands: 'Being built', at: ago(65), since: ago(60), ref, to: ref, ...more});
const state = () => ({version: 'x', generated_at: new Date(now).toISOString(), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: ago(1), messages: [], topics: [
  {id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref, asks: [], asked: {at: 'k1', open: [wish('0000000a', 'A bell at the desk'), wish('0000000b', 'A bench outside', {to: undefined}), wish('0000000c', 'A second key', {check: {state: 'late', at: ago(20)}})], today: [], earlier: [wish('0000000d', 'A robot', {state: 'declined', stands: 'You dismissed this', over: 'you'})]}},
  {id: 'b', label: 'Yard', title: 'Yard', now: '', source: ref, asks: [], asked: {at: 'k2', open: [wish('0000000e', 'A lamp')], today: [], earlier: []}}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state())
  + ';localStorage.clear();window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.calls=[];window.saw=[];window.SUMMARY_TRANSPORT={upload:()=>new Promise(()=>{}),message:m=>(sent.push(m),window.lost?Promise.reject(new Error("HTTP 409")):Promise.resolve({delivered:true})),seen:m=>(saw.push(m),Promise.resolve()),'
  + 'line:m=>(calls.push(m),new Promise((ok,no)=>setTimeout(()=>window.fails?no(new Error("HTTP 503")):ok(m.do==="check"?{status:"asked",check:{state:"asked",at:new Date().toISOString()}}:m.do==="dismiss"?{status:"dismissed",undo_s:6}:{status:"ok"}),60)))};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-line-chat-' + process.pid), Q = JSON.stringify;
  const C = '.ct:not(.off) ', text = s => t.js(`(e=>e&&e.offsetHeight?e.textContent:'')(document.querySelector(${Q(C + s)}))`), said = () => t.js(`[...document.querySelectorAll('${C}.ct-in_>*')].map(e=>(e.className.split(' ')[0]+': '+(e.querySelector('h2')||e.querySelector('span')||e).textContent))`);
  const list = () => t.js(`[...document.querySelectorAll('[data-id="asked:a"] .wish b')].filter(b=>b.offsetHeight).map(b=>b.textContent)`), toast = () => t.js(`(e=>e&&e.classList.contains('on')?e.textContent:'')(document.querySelector('.toast'))`);
  const start = async (w = 390, h = 844) => { await t.go(url, w, h); await t.wait(300); }, open = async (name, at = '[data-id="asked:a"]') => { await t.js(`[...document.querySelectorAll(${Q(at + ' .wish')})].find(b=>b.querySelector('b').textContent===${Q(name)}).click()`); await t.wait(500); };
  const back = async () => { await t.js(`document.querySelector('${C}.ct-back').click()`); await t.wait(500); }, on = () => t.js(`!!document.querySelector('.ct:not(.off)')`), click = async s => { await t.js(`document.querySelector(${Q(C + s)}).click()`); await t.wait(250); };
  // the server's next state; f changes the section
  const comes = async f => { await t.js(`SUMMARY_VIEW.replace((s=>((${f})(s.orgs[0].topics[0].asked,s),s))(JSON.parse(window.server||JSON.stringify(FIXTURE))))`); await t.wait(500); };
  const write = async x => { await t.js(`(()=>{const e=document.querySelector('${C}.tx');e.focus();document.execCommand('insertText',false,${Q(x)});document.querySelector('${C}.send').click()})()`); await t.wait(400); };
  const row = () => t.js(`(()=>{const f=document.querySelector('${C}.ct-foot'),b=[...f.children],r=b.map(x=>x.getBoundingClientRect()),c=f.closest('.ct-card').getBoundingClientRect();return b.length===2&&b[0].textContent==='Dismiss'&&r[0].right<r[1].left&&r[0].left-c.left<60&&c.right-r[1].right<60&&Math.abs(r[0].top+r[0].height/2-r[1].top-r[1].height/2)<3&&b.every(x=>x.tagName!=='BUTTON'||x.offsetHeight>=44)})()`);
  const shot = async n => { if (PICTURES) await t.shot('/workspace/output/asked-chat/built-' + n + '.png'); };
  try {
    for (const [w, h, name] of [[390, 844, 'phone'], [1440, 900, 'wide']]) {
      await start(w, h); await open('A bell at the desk'); const o = (k, v) => { out[name + ': ' + k] = v; };
      o('the line, where it stands, and their words as the first message', (name === 'phone' ? await text('.ct-name b') : await text('h2.q')) === 'A bell at the desk' && await text('.stands') === 'Being built' && Q(await said()) === Q(['me: ' + wish('', 'A bell at the desk').words, 'got: You asked for this an hour ago']));
      o('nothing else to press: one row, the box, the way back', await row() && await text('.ct-foot .better_') === 'Check this' && await t.js(`document.querySelector('${C}.tx').dataset.hint`) === 'Message about this' && !/Not what I meant|You said/.test(await t.js(`document.querySelector('.ct').textContent`)) && await t.js(`!document.querySelector('${C}.ct-name svg')&&document.querySelector('${C}.pic').offsetHeight>=40`));
      o('no keyboard by itself', await t.js(`!document.activeElement.closest('.ed')`)); await shot(name + '-1');
      await write('I think this is there already.');
      o('what they write goes with its line', Q(await t.js('sent.map(m=>[m.text,m.line,m.topic,m.about,m.org])')) === Q([['I think this is there already.', '0000000a', 'a', 'A bell at the desk', 'o']]) && /^me: I think/.test((await said())[1]) && /^got: Sent just now/.test((await said())[2]));
      await click('.ct-foot .better_');; o('one tap asks for a check, at once and once', await text('.ct-foot .better_') === 'Being checked' && await row() && Q(await t.js('calls.map(m=>[m.do,m.line,m.topic,m.org])')) === Q([['check', '0000000a', 'a', 'o']]) && (await said()).length === 3); await shot(name + '-2');
      const talk = `{lines:[{id:'msg:1',who:'you',text:'I think this is there already.',at:'${ago(0)}',state:'replied'},{id:'msg:2/0',who:'them',text:${Q(LONG)},at:'${new Date(now + 6e4).toISOString()}'}],seen_key:'msg:2',seen_at:null}`;
      await comes(`(q)=>{Object.assign(q.open[0],{state:'live',stands:'Live',check:{found:'changed',at:'${new Date(now + 6e4).toISOString()}'},talk:${talk}})}`);
      o('the answer: the line has changed, and one sentence is large', await text('.stands') === 'Live' && await text('.ct-foot .better_') === 'Checked just now' && await text('.now_ h2') === 'The bell hangs at the desk since this morning.' && /^It rings/.test(await text('.now_ p')) && (await said()).filter(x => /^me/.test(x)).length === 2); await shot(name + '-3');
      await t.wait(1700); o('read', Q(await t.js('saw.filter(m=>!m.looked).map(m=>m.ask)')) === Q(['msg:2']));
      await comes(`(q)=>{Object.assign(q.open[0],{state:'making',stands:'Being built',check:{found:'changed',at:'${new Date(now + 6e4).toISOString()}'},talk:${talk}})}`); o('it says something else since: it can be checked again', await text('.ct-foot .better_') === 'Check this');
      await comes(`(q)=>{Object.assign(q.open[0],{state:'live',stands:'Live',check:{found:'changed',at:'${new Date(now + 6e4).toISOString()}'},talk:${talk}})}`); await back(); await t.wait(1200); await open('A bell at the desk'); o('and at the next opening', await text('.ct-foot .better_') === 'Check this' && !await t.js('bad.length')); await back();
      // no answer
      await start(w, h); await open('A second key'); o('no answer yet: it says so, and they can ask again', Q((await said()).slice(1)) === Q(['got: Asked to check 20 minutes ago. No answer yet.']) && await text('.ct-foot .better_') === 'Check again' && !!await text('.ed')); await shot(name + '-4');
      await click('.ct-foot .better_'); o('asked again', await text('.ct-foot .better_') === 'Being checked' && /You asked for this/.test((await said())[1])); await back();
      // it didn't get through
      await t.js('window.fails=1'); await open('A bell at the desk'); await click('.ct-foot .better_'); o('a check that did not get through says so and can be repeated', /didn\u2019t send/.test(await toast()) && await text('.ct-foot .better_') === 'Check this'); await back(); await t.js('window.fails=0');
      // nobody there
      await open('A bench outside'); o('nobody there: no box and no check, Dismiss stays', await text('.ed') === '' && await t.js(`document.querySelector('${C}.ct-foot').textContent`) === 'Dismiss' && (await said()).length === 2); await back();
      // closed while it is open
      await open('A bell at the desk'); await comes(`(q)=>{const x=q.open.shift();Object.assign(x,{state:'declined',stands:'No longer needed: the door has one',over:'it',talk:{lines:[{id:'msg:3/0',who:'them',text:'It is closed.',at:'${ago(0)}'}]}});q.earlier.unshift(x)}`);
      o('closed while they look at it: it stays, says so, and offers nothing more', await on() && await text('.stands') === 'No longer needed: the door has one' && await text('.now_ h2') === 'It is closed.' && await t.js(`document.querySelector('${C}.ct-foot').children.length`) === 0 && !!await text('.ed'));
      await back(); o('and leaves the list when they go back', Q(await list()) === Q(['A bench outside', 'A second key'])); await t.wait(1500); o('for good', Q(await list()) === Q(['A bench outside', 'A second key']) && !await t.js('bad.length'));
      // dismissed, and taken back
      await start(w, h); await open('A bell at the desk'); await click('.ct-foot .link_'); await t.wait(500);
      o('dismissed: out of the conversation and off the list at once', !await on() && Q(await list()) === Q(['A bench outside', 'A second key']) && !/Dismissed|Undo/.test(await toast()) && Q(await t.js('calls.map(m=>[m.do,m.line])')) === Q([['dismiss', '0000000a']]));
      const gone = `s=>{const w=s.open.shift();s.earlier.unshift({...w,over:'you',state:'declined',stands:'You dismissed this'})}`; await comes(gone);
      await t.js(`[...document.querySelectorAll('.rest_')].find(b=>b.offsetHeight&&b.textContent==='Earlier').click()`); await t.wait(700); await open('A bell at the desk', name === 'phone' ? '.body' : undefined);
      o('dismissed it stays readable, and can be opened again', await text('.stands') === 'You dismissed this' && Q(await t.js(`[...document.querySelectorAll('.ct:not(.off) .ct-foot .link_')].map(b=>b.textContent)`)) === Q(['Open again']));
      await t.js('window.fails=1'); await click('.ct-foot .link_'); await t.wait(400); o('it did not get through: it says so, and can be tapped again', /didn\u2019t work/.test(await toast()) && await text('.ct-foot .link_') === 'Open again'); await t.js('window.fails=0');
      await click('.ct-foot .link_'); await t.wait(300); o('one tap opens it again', await t.js('calls[calls.length-1].do') === 'undo' && await text('.ct-foot .link_') === 'Opening it');
      await comes('s=>s'); o('then it is as before, still in its conversation', await text('.ct-foot .link_') === 'Dismiss' && await text('.stands') === 'Being built'); await back(); if (name === 'phone') { await t.js(`document.querySelector('.x').click()`); } await t.wait(1800); o('and back in its place', Q(await list()) === Q(['A bell at the desk', 'A bench outside', 'A second key']));
      await t.js('window.fails=1'); await open('A bell at the desk'); await click('.ct-foot .link_'); await t.wait(500); o('not dismissed after all: it is back and says so', (await list()).length === 3 && /The line is back/.test(await toast()));
      // words begun stay with their line
      await t.js('window.fails=0'); await open('A bell at the desk'); await t.js(`(()=>{document.querySelector('${C}.tx').focus();document.execCommand('insertText',false,'And louder')})()`); await back(); await open('A second key'); const other = await text('.tx'); await back(); await open('A bell at the desk'); o('words begun wait in the box of their line', other === '' && await text('.tx') === 'And louder');
      await t.js('window.lost=1'); await click('.send'); await t.wait(300); o('a message that is refused is in the box again', await text('.tx') === 'And louder' && (await said()).length === 2 && !await t.js('bad.length'));
    }
    await start(); await t.js(`document.querySelector('.topics [data-id=b]').click()`); await t.wait(700); await open('A lamp', '[data-id="asked:b"]'); await click('.ct-foot .link_'); await t.wait(1200);
    out['the only line of a section: its card goes with it'] = await t.js(`!document.querySelector('[data-id="asked:b"]')&&!bad.length`);
    await start(375, 667); await open('A bell at the desk'); out['a small phone: nothing over the edge'] = await t.js(`document.documentElement.scrollWidth<=innerWidth&&document.querySelector('${C}.ct-box').getBoundingClientRect().bottom<=innerHeight+1&&document.querySelector('${C}.ct-lines').offsetHeight>200`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); if (failed.length) console.error(await t.js('JSON.stringify([bad,sent.length])')); assert.deepEqual(failed.map(x => x[0]), []);
    console.log('PASS line chat (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
