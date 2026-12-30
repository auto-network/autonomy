/* What was sent inside a conversation or a full view isn't shown under the cards when they leave; an answer to it is, and that it doesn't get through. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page, ago = s => new Date(Date.now() - s * 1e3).toISOString();
const ref = {kind: 'session', ref: 's1@alpha', label: 'Lending desk'}, opt = (id, label) => ({id, label, then: {title: 'Doing it', steps: []}});
/* asked at one moment: of two the newer one is on top, and a millisecond between them made that the second card */
const ASKED = ago(9e3);
const ask = (id, more = {}) => ({id, ask: 'Tell them about ' + id.slice(2) + '?', why: 'It changes on Monday.', default: 'y', ref, options: [opt('y', 'Yes'), opt('n', 'No')], detail: [], asked_at: ASKED, state: 'ask', updated_at: ASKED, seen_at: ago(1), ...more});
const msg = (place, more = {}) => ({id: 'msg:1', place, to: ref, text: 'What happens to the old ones?', at: ago(20), state: 'delivered', updated_at: ago(20), seen_at: ago(20), ...more});
const CARD = {kind: 'card', ref: 'k:1', about: 'x', inside: true}, DESK = {kind: 'section', ref: 'a', about: '', inside: true}, R_AT = ago(5), REPLY = {state: 'replied', reply: {text: 'They stay as they are.', at: R_AT}, updated_at: R_AT, seen_at: null};
/* the pages a device may open: what the server has at that moment */
const AT = () => ({plain: [], card: [msg(CARD)], section: [msg(DESK)], outside: [msg({...CARD, inside: undefined})], reply: [msg(CARD, REPLY)], 'reply-section': [msg(DESK, REPLY)], read: [msg(CARD, {...REPLY, seen_at: R_AT})],
  waiting: [msg(CARD, {state: 'waiting', at: ago(58)})], stuck: [msg(CARD, {state: 'waiting', at: ago(70)})], quiet: [msg(CARD, {state: 'quiet', at: ago(900)})], line: [msg({kind: 'line', ref: 'a', about: 'Gone from the overview', inside: true})]});
const talkOf = l => l.length ? {lines: l.flatMap(m => [{id: m.id, who: 'you', text: m.text, at: m.at, state: m.state}, ...(m.reply ? [{id: m.id + '/0', who: 'them', text: m.reply.text, at: m.reply.at}] : [])]), seen_key: 'msg:1', seen_at: l[0].seen_at} : undefined;
const state = (l, status) => ({version: 'x', generated_at: ago(0), selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', color: '#7a5cc8', updated_at: ago(1), messages: l, topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: ref,
  ...(status ? {status: {where: 'The desk is ready.', at: ago(60), seen_at: ago(1), changed: [], next: [], risks: [], decided: []}, talk: talkOf(l)} : {}), asks: status ? [] : [ask('k:1', {talk: talkOf(l)}), ask('k:2')]}]}]});
const server = http.createServer((q, r) => { const name = q.url.slice(1), section = /section|status|line/.test(name); r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(AT()[name] || [], section))
  + ';localStorage.clear();window.bad=[];addEventListener("error",e=>bad.push(e.message));window.sent=[];window.seen_=[];window.SUMMARY_TRANSPORT={seen:m=>(seen_.push(m.ask),Promise.resolve()),message:m=>(sent.push(m),window.hang?new Promise(()=>{}):Promise.resolve({ok:true,delivered:!window.away}))};</script>' + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-inside-' + process.pid), Q = JSON.stringify;
  const panel = () => t.js(`(e=>e&&e.offsetHeight?[...e.querySelectorAll('.me,.you p,.st_ span')].map(x=>x.textContent).join(' / '):'')(document.querySelector('.say .th'))`), go = async n => { await t.go(url + n, 402, 874); await t.wait(400); };
  const write = async (s, x) => { await t.js(`(b=>{b.textContent=${Q(x)};b.dispatchEvent(new Event('input',{bubbles:true}));b.closest('.ed').querySelector('.send').click()})(document.querySelector('${s} .tx'))`); await t.wait(250); };
  const talk = async id => { await t.js(`CardTalk.open('${id}')`); await t.wait(400); };
  /* back to the card; whatever stood under it on the way counts, not only what stands there in the end */
  const leave = async (how = 'CardTalk.close()') => { await t.js(`window.LOOK=[];(function f(){const e=document.querySelector('.say .th');LOOK.push(e&&e.offsetHeight?e.innerText:'');LOOK.length<70&&requestAnimationFrame(f)})();${how};0`); await t.wait(1500); return t.js(`LOOK.filter(Boolean).length`); };
  const comes = async (l, section) => { await t.js(`SUMMARY_VIEW.replace(${Q(state(l, section))})`); await t.wait(1300); };
  /* what has to appear may take a moment longer on a busy machine; that it stays away is checked after a fixed time */
  const shows = async f => { for (let i = 0; i < 15; i++) { if (await f()) return true; await t.wait(200); } return false; };
  try {
    for (const [where, id, section] of [['plain', 'k:1'], ['status', 'status:a', true]]) {
      const o = (k, v) => { out[where + ': ' + k] = v; }; await go(where); await talk(id); await write('.ct', 'What happens to the old ones?');
      o('the message says that it was sent inside', await t.js('sent[0].inside===true')); if (process.env.PICTURES && !section) await t.shot('/workspace/output/asked-chat/inside-1.png');
      o('left: nothing at the bottom, not for a moment', await leave() === 0 && await panel() === ''); if (process.env.PICTURES && !section) await t.shot('/workspace/output/asked-chat/inside-2.png');
      const mine = msg(section ? DESK : CARD); await comes([mine], section); o('nor when the server has it', await panel() === '');
      await comes([{...mine, ...REPLY}], section); o('the answer shows, under their own words', await panel() === 'What happens to the old ones? / They stay as they are.'); if (process.env.PICTURES && !section) await t.shot('/workspace/output/asked-chat/inside-3.png');
      await t.wait(1500); o('seen there', await t.js(`seen_.includes('msg:1')`)); await comes([{...mine, ...REPLY, seen_at: R_AT}], section); o('and it stays while they are there', /They stay/.test(await panel()));
      if (!section) { await t.js(`document.querySelector('.stack .card').parentNode.querySelectorAll('.card').length`); await t.js(`(c=>c.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowRight',bubbles:true})))([...document.querySelectorAll('.stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0])`); await t.wait(1300);
        await t.js(`(c=>c.dispatchEvent(new KeyboardEvent('keydown',{key:'ArrowLeft',bubbles:true})))([...document.querySelectorAll('.stack .card')].sort((a,b)=>b.style.zIndex-a.style.zIndex)[0])`); await t.wait(1300); o('once: not when they come back to the card', await panel() === ''); }
      // the answer comes while they are in the conversation: it was read there
      await go(where); await talk(id); await write('.ct', 'What happens to the old ones?'); await comes([{...mine, ...REPLY}], section); await t.wait(1500); o('read inside: not once more at the bottom', await t.js(`/They stay/.test(document.querySelector('.ct-lines').textContent)`) && await leave() === 0 && await panel() === ''); await comes([{...mine, ...REPLY, text: 'What happens to the old ones?', at: ago(19)}], section); o('nor from a state that is older than that', await panel() === '');
      // from the box at the bottom
      await go(where); await write('.say', 'Sent from below.'); o('from the box at the bottom it stands there, as before', /^Sent from below\. \/ Delivered to Lending desk$/.test(await panel()) && await t.js('!("inside" in sent[0])')); }
    // after a reload, and on another device
    for (const n of ['card', 'section', 'line', 'read', 'quiet']) { await go(n); out['opened anew, ' + n + ': nothing'] = await panel() === ''; }
    await go('outside'); out['opened anew, sent from below: there'] = await shows(async () => /Delivered to/.test(await panel()));
    for (const n of ['reply', 'reply-section']) { await go(n); out['opened anew, ' + n + ': the answer, new'] = await shows(async () => await panel() === 'What happens to the old ones? / They stay as they are.' && await t.js(`!!document.querySelector('.say .you.new_')`)); }
    // it doesn't get through
    await go('stuck'); out['not delivered for over a minute: they learn it'] = await shows(async () => /Not delivered yet/.test(await panel())); await go('waiting'); const early = await panel(); await t.wait(2600); out['not before, and then by itself'] = early === '' && await shows(async () => /Not delivered yet/.test(await panel()));
    await go('plain'); await t.js('window.hang=1'); await talk('k:1'); await write('.ct', 'Still here?'); out['left while it is being sent: nothing'] = await leave() === 0; await t.wait(4200); out['also when it takes a while'] = await panel() === '';
    // a desk: everything stands in its card, as before
    await t.go(url + 'section', 1440, 900); await t.wait(500); out['on a desk it stands in its card, as before'] = await t.js(`/What happens to the old ones/.test(document.querySelector('.big[data-id="status:a"]').textContent)&&!bad.length`);
    await t.go(url + 'read', 1440, 900); await t.wait(400); out['no errors'] = await t.js('bad.length') === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); if (failed.length) console.error(await panel(), await t.js('JSON.stringify(bad)')); assert.deepEqual(failed.map(x => x[0]), []);
    console.log('PASS sent inside (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
