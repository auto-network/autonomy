/* Somebody new, before their first session: what the page is for and the way to begin, and nothing else; summaries of projects are offered once there is a
 * project. Only when the server knows it: a field that is missing changes nothing. */
'use strict';
const http = require('http'), assert = require('assert/strict'), page = require('./served.cjs').page;
const at = '2026-12-22T22:00:00Z', src = {kind: 'session', ref: 's1@a', label: 'The garden desk'};
const quiet = {id: 'quiet', label: 'All', title: 'Nothing waiting', source: {kind: 'session', ref: ''}, now: 'No session is waiting on you.', asks: []};
const ask = {id: 'q:1', ask: 'Open the gate?', why: 'w', default: 'y', detail: [], ref: src, asked_at: at, state: 'ask', updated_at: at, seen_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'Opening it', steps: []}}]};
const desk = asks => ({id: 'a', label: 'Desk', title: 'Desk', now: '', source: src, working: 1, asks});
const PERSONAL = {id: 'personal', name: 'Personal', color: '#7a5cc8', updated_at: at, messages: [], topics: [{...quiet, id: 'quiet'}]};
const kinds = {joining: {joining: true, sessions: 'none', topics: [quiet]}, joinedwork: {joining: true, topics: [desk([ask])]}, elsewhere: {sessions: 'none', topics: [quiet], more: [PERSONAL]}, left: {setup: {open: true}, sessions: 'none', projects: 'none', topics: [quiet]}, nobody: {setup: {open: false}, sessions: 'none', projects: 'none', topics: [quiet]}, new: {sessions: 'none', projects: 'none', topics: [quiet]}, unknown: {topics: [quiet]}, worked: {projects: 'none', topics: [desk([])]}, project: {topics: [desk([])]}, asks: {sessions: 'none', projects: 'none', topics: [desk([ask])]}, own: {id: 'personal', name: 'Personal', unattended: undefined, topics: [desk([])]}, lost: {sessions: 'none', trouble: 'unreadable', topics: [{...quiet, now: 'This organization can’t be read right now.'}]}};
const state = k => ({version: k, ...(kinds[k].setup ? {setup: kinds[k].setup} : {}), generated_at: at, look: {}, writer_needs: '', selected: {org: kinds[k].id || 'acorn', topic: kinds[k].topics[0].id}, orgs: [{id: 'acorn', name: 'Acorn', color: '#F4A261', updated_at: at + k, messages: [], unattended: false, ...kinds[k]}, ...(kinds[k].more || [])]});
const server = http.createServer((q, r) => { const addressed = q.url === '/new-with-address'; if (addressed) q.url = '/new'; if (!kinds[q.url.slice(1)]) { r.statusCode = 404; return r.end(); } r.setHeader('Content-Type', 'text/html; charset=utf-8'); r.end(`<!doctype html><meta name="viewport" content="width=device-width"><script>window.bad=[];addEventListener('error',e=>bad.push(e.message));window.SUMMARY_TRANSPORT={seen:()=>Promise.resolve()};window.FIXTURE=${JSON.stringify(state(q.url.slice(1)))}</script>` + (addressed ? page.replace(/START_='[^']*'/, "START_='/begin'") : page)); });
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const out = {}, t = await require('./touch.cjs').open('front-page-first-session-' + process.pid), url = 'http://127.0.0.1:' + server.address().port + '/', LINE = 'What you ask them to do, and what they ask you, will stand here.';
  const sheet = () => t.js(`(document.querySelector('.aa').click(),document.querySelector('.look').innerText)`), all = () => t.js(`document.querySelector('#sv').innerText.replace(/\\s+/g,' ').replace(/\\u2011/g,'-').trim()`);
  try {
    for (const [w, h] of [[402, 874], [320, 568], [1280, 860]]) {
      const go = async k => { await t.go(url + k, w, h); await t.wait(400); return all(); }, at_ = ', ' + w;
      const first = await go('new'), b = await t.js(`(b=>b?[b.textContent,b.getAttribute('href'),b.target,b.offsetHeight>=48]:null)(document.querySelector('a.opt'))`);
      out['one sentence and nothing else' + at_] = first.replace(' Start a session', '') === 'A Acorn Aa No sessions yet ' + LINE;
      out['the button, if there is one, leads somewhere' + at_] = b === null || b[0] === 'Start a session' && /^\/\w/.test(b[1]) && b[2] === '_top' && b[3];
      out['no box that writes to nobody' + at_] = await t.js(`!document.querySelector('.say').offsetHeight`);
      out['not known: as before' + at_] = /Nothing (needs you|is running here)/.test(await go('unknown')) && !/No sessions yet/.test(await all());
      out['worked, and no project: no summaries offered' + at_] = !/Write summaries|No sessions yet/.test(await go('worked'));
      out['a project: they are offered' + at_] = /See where each project stands.*Write summaries/.test(await go('project'));
      out['a question is there after all: it stands' + at_] = /Open the gate\?/.test(await go('asks')) && !/No sessions yet/.test(await all());
      out['can’t be read: that comes first' + at_] = /can’t be read right now/.test(await go('lost')) && !/No sessions yet/.test(await all());
    }
    // the set-up was left half-way
    for (const [w, h] of [[402, 874], [320, 568], [1280, 860]]) {
      const go = async k => { await t.go(url + k, w, h); await t.wait(400); return all(); }, at_ = ', ' + w, way = () => t.js(`(b=>b?[b.textContent,b.getAttribute('href'),b.target,b.offsetHeight>=48].join('|'):'')([...document.querySelectorAll('a.opt')].find(b=>b.offsetHeight))`), counts = () => t.js('SUMMARY_COUNTS().setup');
      out['left half-way: it says so, with what is missing and one way on' + at_] = await go('left') === 'A Acorn Aa Your set-up isn’t finished No assistant is connected yet, so no session can start. Go on' && await way() === 'Go on|/welcome?return=summary|_top|true' && await counts() === true;
      if (process.env.PICTURES) await t.shot('/workspace/output/onboarding/left-' + w + '.png');
      out['finished, and no assistant' + at_] = await go('nobody') === 'A Acorn Aa No assistant is connected yet A session can’t start without one. Connect an assistant' && await way() === 'Connect an assistant|/welcome?assistant=1|_top|true' && await counts() === false;
      out['nothing over the edge' + at_] = await t.js('document.documentElement.scrollWidth<=innerWidth');
    }
    // let in while they weren't looking; and a session that runs in another space of theirs
    for (const [w, h] of [[402, 874], [1280, 860]]) {
      const go = async k => { await t.go(url + k, w, h); await t.wait(400); return all(); }, at_ = ', ' + w, FIN = `[...document.querySelectorAll('button')].find(b=>/^Finish(ing| joining)$/.test(b.textContent)&&b.offsetHeight)`;
      out['let in, one step left: that comes first' + at_] = await go('joining') === 'A Acorn Aa You’re in. One step is left. Your password or passkey once, then everything of Acorn arrives here. Finish joining';
      if (process.env.PICTURES) await t.shot('/workspace/output/onboarding/joining-' + w + '.png');
      await t.js(`window.AutonomyProfileSheet={finishJoining:n=>(window.asked=(window.asked||[]).concat(n),new Promise((ok,no)=>{window.ok=ok;window.no=no}))};0`); await t.js(`${FIN}.click()`); await t.wait(150);
      out['one tap asks for the one unlock, once' + at_] = await t.js(`(${FIN}.click(),asked.join())`) === 'Acorn' && await t.js(`${FIN}.textContent`) === 'Finishing';
      await t.js(`ok(false)`); await t.wait(300); out['closed without it: it still stands' + at_] = await t.js(`${FIN}.textContent`) === 'Finish joining' && !await t.js(`${FIN}.disabled`);
      await t.js(`${FIN}.click()`); await t.wait(100); await t.js(`no(new Error('[object Object]'))`); await t.wait(300); out['it didn’t work: said in words' + at_] = /That didn’t work\. Please try it again\./.test(await t.js(`document.querySelector('.toast').textContent`)) && await t.js(`${FIN}.textContent`) === 'Finish joining';
      await t.js(`${FIN}.click()`); await t.wait(100); await t.js(`ok(true)`); await t.wait(600); out['done: it is gone at once' + at_] = !/One step is left/.test(await all());
      const work = await go('joinedwork'); out['with something there already it is one line above' + at_] = /You’re in Acorn\. One step is left: ?Finish joining/.test(work) && /Open the gate\?/.test(work);
      out['a session runs elsewhere: it says where' + at_] = (await go('elsewhere'), / No sessions here yet Your session is in Personal\.$/.test(await all()));
      await t.js(`[...document.querySelectorAll('.rest_')].find(b=>b.offsetHeight&&/Personal/.test(b.textContent)).click()`); await t.wait(900); out['and a tap goes there' + at_] = await t.js(`SUMMARY_VIEW.state().selected.org`) === 'personal' && !/No sessions/.test(await all());
    }
    await t.go(url + 'left', 402, 874); await t.js(`SUMMARY_VIEW.replace(${JSON.stringify(state('new'))})`); await t.wait(1400); out['finished meanwhile: it is gone by itself'] = /No sessions yet/.test(await all()) && !/set-up/.test(await all()) && await t.js('SUMMARY_COUNTS().setup') === false;
    // the button as it will stand once its address is known
    for (const [w, h] of [[402, 874], [1280, 860]]) { await t.go(url + 'new-with-address', w, h); await t.wait(400);
      out['the button stands right under the sentence, as wide as its words, ' + w] = await t.js(`(()=>{const b=document.querySelector('a.opt'),q=b.getBoundingClientRect(),p=[...document.querySelectorAll('.why')].find(e=>e.offsetHeight).getBoundingClientRect();return b.textContent==='Start a session'&&b.getAttribute('href')==='/begin'&&b.target==='_top'&&q.top-p.bottom>8&&q.top-p.bottom<60&&q.width<260&&q.height>=48})()`); }
    await t.go(url + 'new', 402, 874); await t.js(`SUMMARY_VIEW.replace(${JSON.stringify(state('asks'))})`); await t.wait(1400); out['the first question comes by itself'] = /Open the gate\?/.test(await all()) && !/No sessions yet/.test(await all());
    out['the sheet still has the switch'] = await sheet().then(x => /Project summaries for Acorn/.test(x));
    await t.go(url + 'own', 402, 874); out['a space that can’t have projects: no offer, and no line in the sheet'] = !/summar/i.test(await all()) && !/summar/i.test(await sheet());
    out['no errors'] = (await t.js('bad')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page first session (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.close(); }
})().catch(e => { console.error(String(e && e.message || e).slice(0, 700)); process.exit(1); });
