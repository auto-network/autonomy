/* An answer in their own words is their message, not a receipt (OD-148): the words, one quiet line about where they are, and the way to take
 * them back until the session has begun. What the session reports comes above it. An answer by a button keeps its receipt. */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const page = require('./served.cjs').page;
const TEXT = 'Block them, but not the drill.\nThe volunteers need that one on Saturday, and there is only one of it.', SENT = 'Sent. Waiting for the session to read it.';
const work = o => ({state: 'queued', title_ours: !o.done_title && (!o.title || /^(The session has read|Passing on)/.test(o.title)), title: SENT, done_title: '', note: '', by: '', steps: [], ...o});
const kinds = {
  sent: work({}), slow: work({by: 'No word from the session yet', note: 'Delivered 9 min ago; the session hasn\'t said it started.'}),
  off: work({by: 'Not delivered yet; it keeps trying', note: 'Not delivered yet; it keeps trying. Your answer is saved.'}),
  read: work({state: 'working', title: 'The session has read your answer'}),
  told: work({state: 'working', title: 'The session has read your answer', update: {headline: 'The drill stays out of it.', detail: 'Only overdue tools are blocked now.', at: '2026-12-22T21:59:00Z'}, updates: []}),
  done: work({state: 'done', title: 'Blocking', done_title: 'Overdue tools are blocked, the drill is not', update: {headline: 'It works since noon.', detail: '', at: '2026-12-22T21:59:00Z'}, updates: []}),
  late: work({title: 'Passing on your answer', update: {headline: 'The session had just taken this question back. Your answer goes to it anyway.', detail: '', at: '2026-12-22T21:58:00Z'}}),
  named: work({state: 'working', title: 'Sent the invitations to all members', steps: [{text: 'Wait for replies', state: 'active'}]}),
  button: work({title: 'Turning the block on', steps: [{text: 'Add the check', state: 'next'}]})};
const ask = k => ({id: 'q1', ask: 'Should overdue tools block new checkouts?', why: 'Four are late.', default: 'y', detail: [], ref: {kind: 'session', ref: 's1@SJC', label: 'Desk'}, options: [{id: 'y', label: 'Block them', then: {title: 'Turning the block on', steps: []}}],
  ...(k === 'open' ? {} : {answer: k === 'button' ? {option: 'y', label: 'Block them', text: 'Block them', at: '2026-12-22T21:58:00Z', work: kinds[k]} : {option: 'own-words', label: 'In your words', text: TEXT, at: '2026-12-22T21:58:00Z', work: kinds[k]}})});
const state = k => ({version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: 'a'}, orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [], topics: [{id: 'a', label: 'Desk', title: 'Desk', now: '', source: {kind: 'session', ref: 's1@SJC', label: 'Desk'}, asks: [ask(k)]}]}]});
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(q.url.slice(1).split('?')[0])) + `;window.sent=[];window.SUMMARY_TRANSPORT={answer:m=>(sent.push(['answer',m]),Promise.resolve()),revert:m=>(sent.push(['revert',m]),Promise.resolve()),dismiss:m=>(sent.push(['dismiss',m]),Promise.resolve())}</script>` + page); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const url = 'http://127.0.0.1:' + server.address().port + '/', out = {}, t = await require('./touch.cjs').open('front-page-own-' + process.pid);
  const shot = async n => { if (process.env.SHOT) fs.writeFileSync(process.env.SHOT + n + '.png', Buffer.from((await t.send('Page.captureScreenshot', {format: 'png'})).data, 'base64')); };
  const text = s => t.js(`(e=>e?e.innerText:'')(document.querySelector('${s}'))`), btn = (s, w) => `[...document.querySelectorAll('${s} button')].find(b=>b.textContent==='${w}')`;
  const NOISE = /You said|Waiting for the session|has read your answer|Changed your mind|“|No word|Delivered/;
  const LINE = {sent: 'Sent 2 minutes ago, waiting for an answer', slow: 'Sent 2 minutes ago, waiting for an answer', read: 'Sent 2 minutes ago, waiting for an answer', off: 'Sent 2 minutes ago. Not delivered yet; it keeps trying.', told: 'Sent 2 minutes ago', late: 'Sent 2 minutes ago, waiting for an answer', named: 'Sent 2 minutes ago', done: 'Sent 2 minutes ago'};
  const into = async where => { if (where !== '.sheet' && where !== '.ct') return; if (where === '.sheet') await t.tap('.card .own_'); else await t.js(`CardTalk.open('q1')`); await t.wait(700); };
  try {
    for (const [w, h, wide] of [[402, 874], [1440, 900, true]]) for (const k of Object.keys(LINE)) {
      const n = `${w} ${k}: `, card = wide ? '.big[data-id=q1]' : '.card'; await t.go(url + k, w, h); await t.wait(250);
      for (const where of wide ? [card] : [card, '.sheet', '.ct']) {
        const p = n + (where === '.ct' ? 'beside the talk, ' : where === '.sheet' ? 'opened, ' : ''); await into(where);
        if (where === '.ct') {       // the card is a strip there: the words are the first message
          out[p + 'their words are where the talk begins'] = await t.js(`[...document.querySelectorAll('.ct .me span')].some(e=>e.textContent===${JSON.stringify(TEXT)}&&e.scrollHeight<=e.clientHeight+1)`) && /^Sent .* ago(, waiting for an answer$|\. Not delivered yet)/.test(await t.js(`document.querySelector('.ct .got').textContent`));       // it counts from the real time, the page from its own
          out[p + 'Dismiss is a small link, Edit until the session has begun'] = await t.js(`(b=>b.classList.contains('link_')&&b.getBoundingClientRect().height>=44)(${btn(where, 'Good for now')})`) && await t.js(`!!${btn(where, 'Edit your answer')}`) === ['sent', 'slow', 'off', 'late'].includes(k);
          await shot(w + '-' + k + '-ct'); continue; }
        const all = await text(where); out[p + 'their words, whole and plain'] = all.includes(TEXT) && !NOISE.test(all) && await t.js(`(e=>parseFloat(getComputedStyle(e).fontSize)>=17&&e.scrollHeight<=e.clientHeight+1)(document.querySelector('${where} .own_'))`);
        out[p + 'one quiet line'] = await t.js(`document.querySelector('${where} .sent_ span').textContent`) === LINE[k]; out[p + 'the question is small on top'] = await t.js(`document.querySelector('${where} .was').textContent==='Should overdue tools block new checkouts?'`);
        const told = ['told', 'done', 'named'].includes(k); out[p + 'a headline only from the session, above their words'] = await t.js(`(w=>{const n=w.querySelector('.news .head'),h=w.querySelector('h2'),o=w.querySelector('.own_').getBoundingClientRect().top;const above=e=>!!e&&e.getBoundingClientRect().top<o;return ${told}?above(n)===${k !== 'named'}&&above(h)===${k !== 'told'}:!!n===${k === 'late'}&&!h})(document.querySelector('${where}'))`);
        out[p + 'it can be edited until the session has begun'] = await t.js(`!!${btn(where, 'Edit your answer')}`) === ['sent', 'slow', 'off', 'late'].includes(k);
        out[p + 'Dismiss is a link until something is answered, and always beside the conversation'] = await t.js(`(b=>b.classList.contains('link_')===${!told}&&b.getBoundingClientRect().height>=44)(${btn(where, 'Good for now')})`);
        if (!told) out[p + 'one line in the foot: Dismiss at the left, Edit at the right'] = await t.js(`((d,e)=>{const c=(document.querySelector('${where} .low')||document.querySelector('${where} .ct-card')||document.querySelector('${where}')).getBoundingClientRect(),D=d.getBoundingClientRect(),E=e&&e.getBoundingClientRect();return D.left-c.left<=26&&(!E||c.right-E.right<=26&&E.left>D.right&&Math.abs(E.top-D.top)<2)})(${btn(where, 'Good for now')},${btn(where, 'Edit your answer')})`);
        if (wide && k !== 'done') out[p + 'the overview names no ceremony'] = !NOISE.test(await text('.first')) && (k !== 'told' || /The drill stays out of it/.test(await text('.first'))) && (k !== 'read' || /Should overdue tools/.test(await text('.first')));
        if (wide) { await t.js(`document.querySelector('${card}').scrollIntoView({block:'center'})`); await t.wait(700); }
        await shot(w + '-' + k + (where === card ? '' : '-' + where.slice(1)));
      }
    }
    for (const [w, h, where] of [[402, 874, '.card'], [402, 874, '.sheet'], [402, 874, '.ct'], [1440, 900, '.big[data-id=q1]']]) for (const what of ['Edit your answer', 'Good for now']) {
      await t.go(url + 'sent', w, h); await t.wait(250); await into(where);
      await t.js(`${btn(where, what)}.click()`); await t.wait(1200); out[`${w} ${where} ${what}`] = what === 'Good for now' ? await t.js(`sent.length===1&&sent[0][0]==='dismiss'`) : await t.js('sent.length') === 0 && await t.js(`(e=>e.innerText.trim())(document.querySelector('${w < 900 ? '.foot' : where} .tx'))`) === TEXT;
    }
    // talking about it goes on from here: the way in stands under their words, on the card and opened, on both sizes
    for (const [w, h, all] of [[402, 874, ['.card', '.sheet']], [1440, 900, ['.big[data-id=q1]']]]) for (const where of all) {
      await t.go(url + 'sent?talk', w, h); await t.wait(250); await into(where);
      out[`${w} ${where}: talking goes on from it`] = await t.js(`(b=>{if(!b)return false;const under=b.getBoundingClientRect().top>=document.querySelector('${where} .own_').getBoundingClientRect().bottom;b.click();return under&&!!document.querySelector('.ct .ed')})(document.querySelector('${where} .talk-in'))`);
    }
    await t.go(url + 'open', 402, 874); await t.tap('.card h2'); await t.wait(700); await t.js(`(e=>{e.value='Ask Robin first.';e.querySelector('.send').click()})(document.querySelector('.foot .ed'))`); await t.wait(1500);
    out['just answered: at once like that'] = /Ask Robin first\.\s+Sent just now, waiting for an answer/.test(await text('.card')) && !NOISE.test(await text('.card'));
    await t.go(url + 'button', 402, 874); out['an answer by a button keeps its receipt'] = /Turning the block on/.test(await text('.card h2')) && /You said/.test(await text('.card')) && !await t.js(`!!document.querySelector('.card .own_')`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(failed));
    console.log('PASS front page own words (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
