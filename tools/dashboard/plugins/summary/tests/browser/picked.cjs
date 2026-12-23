/* What they answered stands in the conversation: "You selected, ..." at its time, taken back, changed; words of theirs that were taken back stay. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page, now = Date.now(), ago = m => new Date(now - m * 6e4).toISOString();
const ref = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'}, opt = (id, label) => ({id, label, then: {title: 'Doing it', steps: []}});
const talk = {lines: [{id: 'msg:1', who: 'you', text: 'Who needs to know?', at: ago(50), state: 'replied'}, {id: 'msg:1/0', who: 'them', text: 'The people with a tool at home.', at: ago(40)}], seen_key: 'msg:1', seen_at: null};
const ask = (id, more = {}) => ({id, ask: 'Tell them about ' + id.slice(2) + '?', why: 'It changes on Monday.', default: 'y', ref, options: [opt('y', 'Yes, tell them'), opt('n', 'No, they needn\u2019t know')], detail: [], asked_at: ago(90), state: 'ask', updated_at: ago(90), seen_at: ago(1), talk, ...more});
const state = () => ({version: 'x', generated_at: new Date(now).toISOString(), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: ago(1), messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref, asks: [
  ask('k:1'), ask('k:2', {talk: undefined}), ask('k:3', {earlier: [{at: ago(45), how: 'back', own: false, text: 'Yes, tell them'}, {at: ago(30), how: 'changed', own: true, text: 'Only the old ones.'}], answer: {option: 'n', label: 'No, they needn\u2019t know', text: 'x', at: ago(20), work: {state: 'working', title: 'x', steps: [], at: ago(20)}}})]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state())
  + ';localStorage.clear();window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.SUMMARY_TRANSPORT={};["message","answer","revert","seen"].forEach(k=>SUMMARY_TRANSPORT[k]=m=>(sent.push([k,m]),window.fails&&k!=="seen"?Promise.reject(new Error("HTTP 503")):Promise.resolve({status:"ok",at:new Date().toISOString()})));</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-picked-' + process.pid), Q = JSON.stringify;
  const said = () => t.js(`[...document.querySelectorAll('.ct:not(.off) .ct-in_>*')].map(e=>e.className.split(' ')[0]+': '+(e.querySelector('h2')||e.querySelector('span')||e).textContent)`), is = async (...l) => Q(await said()) === Q(l);
  const open = async id => { await t.js(`CardTalk.close(true);CardTalk.open('${id}')`); await t.wait(400); }, press = async x => { await t.js(`[...document.querySelectorAll('.ct:not(.off) button')].find(b=>b.textContent===${Q(x)}&&b.offsetHeight).click()`); await t.wait(700); };
  const kinds = () => t.js(`sent.map(x=>x[0]).filter(k=>k!=='seen').join()`), TALK = ['me: Who needs to know?', 'ln: The people with a tool at home.'], YES = 'me: You selected, \u201cYes, tell them\u201d', NO = 'me: You selected, \u201cNo, they needn\u2019t know\u201d';
  const change = async () => { await t.js(`[...document.querySelectorAll('.ct button')].find(b=>b.textContent==='Change your answer').click()`); await t.wait(700); };       // its session is at work: with a queued one it is edited
  const comes = async f => { await t.js(`SUMMARY_VIEW.replace((s=>((${f})(s.orgs[0].topics[0].asks),s))(JSON.parse(JSON.stringify(FIXTURE))))`); await t.wait(500); };
  const shot = async n => { if (process.env.PICTURES) await t.shot('/workspace/output/asked-chat/picked-' + n + '.png'); };
  try {
    for (const [w, h, name] of [[390, 844, 'phone'], [1440, 900, 'wide']]) {
      const o = (k, v) => { out[name + ': ' + k] = v; }, wide = w > 900; await t.go(url, w, h); await t.wait(300); await open('k:1');
      await press('No, they needn\u2019t know'); o('a tapped answer is a line of theirs, with its time and without waiting', await is(...TALK, NO, 'got: Just now')); o('sent once, as an answer', await kinds() === 'answer'); await shot(name + '-1');
      await t.wait(1400); o('a reply above it still counts as read', (await t.js(`sent.filter(x=>x[0]==='seen').map(x=>x[1].ask).join()`)) === 'msg:1');
      await comes(`l=>{l[0].answer={option:'n',label:'No, they needn\u2019t know',text:'x',at:new Date().toISOString(),work:{state:'working',title:'x',steps:[],at:new Date().toISOString()}}}`); await change(); if (!wide) await open('k:1');
      o('taken back it stays, and says so', await is(...TALK, NO, 'got: Just now, taken back')); await press('Yes, tell them'); o('the next choice is a line of its own', await is(...TALK, NO, 'got: Just now, taken back', YES, 'got: Just now') && await kinds() === 'answer,revert,answer'); await shot(name + '-2');
      // their own words, taken back
      await t.go(url, w, h); await t.wait(300); await comes(`l=>{l[0].answer={other:true,option:'own-words',label:'First, the picture is cut off.',text:'First, the picture is cut off.',at:'${ago(5)}',work:{state:'working',title:'Looking at the picture',steps:[],at:'${ago(5)}'}}}`); await open('k:1');
      o('their own words stand as before', await is(...TALK, 'me: First, the picture is cut off.', 'got: Sent 5 minutes ago, waiting for an answer'));
      await change(); if (!wide) await open('k:1');
      o('taken back they stay, at once', await is(...TALK, 'me: First, the picture is cut off.', 'got: Taken back as an answer') && await t.js(`!SUMMARY_VIEW.find('k:1').a.answer`)); await shot(name + '-3');
      await comes(`l=>{l[0].talk.lines.push({id:'msg:9',who:'you',text:'First, the picture is cut off.',at:'${ago(0)}',state:'delivered',back:true})}`); o('and once, when they come as a message', await is(...TALK, 'me: First, the picture is cut off.', 'got: Taken back as an answer. Sent just now, waiting for an answer'));
      await comes(`l=>{l[0].talk.lines.push({id:'msg:9',who:'you',text:'First, the picture is cut off.',at:'${ago(1)}',state:'replied',back:true},{id:'msg:9/0',who:'them',text:'That is being repaired.',at:'${ago(0)}'})}`); o('also under a reply', await is(...TALK, 'me: First, the picture is cut off.', 'got: Taken back as an answer', 'now_: That is being repaired.'));
      // it didn't get through: it stands, and nothing is said to be taken back
      await t.go(url, w, h); await t.wait(300); await open('k:3'); const three = ['me: Who needs to know?', YES, 'got: 45 minutes ago, taken back', 'ln: The people with a tool at home.', 'me: Only the old ones.', 'got: 30 minutes ago, changed since', NO, 'got: 20 minutes ago'];
      o('after a reload every one stands at its time', await is(...three)); await shot(name + '-4'); await t.js('window.fails=1'); await change(); if (!wide) await open('k:3'); o('a taking back that fails leaves it as it was', await is(...three));
      // nothing said yet
      await t.js('window.fails=0'); await open('k:2'); await press('Yes, tell them'); o('beside the whole card it opens no conversation by itself; on a phone it is the only sign of it', wide ? (await said()).every(x => /^ct-who/.test(x)) : await is(YES, 'got: Just now'));
      await comes(`l=>{l[1].answer={option:'y',label:'Yes, tell them',text:'x',at:'${ago(9)}',work:{state:'queued',title:'x',steps:[],at:'${ago(9)}'}};l[1].talk={lines:[{id:'msg:5',who:'you',text:'By letter?',at:'${ago(2)}',state:'delivered'}]}}`); o('and stands there once one begins', await is(YES, 'got: 9 minutes ago', 'me: By letter?', 'got: Sent 2 minutes ago, waiting for an answer') && !await t.js('bad.length'));
    }
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); if (failed.length) console.error(await said(), await t.js('JSON.stringify(bad)')); assert.deepEqual(failed.map(x => x[0]), []);
    console.log('PASS what they answered (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
