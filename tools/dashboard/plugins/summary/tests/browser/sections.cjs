/* What the front page shows of a section, in real Chromium at phone and desktop size: a card asks or tells something, sections
 * with neither wait behind their number, and nothing that arrives takes away the card being looked at (OD-104). */
'use strict';
const fs = require('fs'), path = require('path'), http = require('http'), assert = require('assert/strict');
const run = require('util').promisify(require('child_process').execFile);
const page = require('./served.cjs').page;
const server = http.createServer((q, r) => { r.setHeader('Content-Type', 'text/html; charset=utf-8');
  r.end('<!doctype html><meta name="viewport" content="width=device-width"><script>window.FIXTURE=' + JSON.stringify(state(decodeURIComponent(q.url.slice(1)) || 'asks'))
    + ';window.sent=[];window.SUMMARY_TRANSPORT={status:m=>(sent.push(m),Promise.resolve({started:true})),overview:m=>(sent.push(m),Promise.resolve({started:true})),dismiss:m=>(sent.push({gone:m.ask,at:m.at}),Promise.resolve()),seen:()=>Promise.resolve()}</script>' + page); });
const ask = (id) => ({id, ask: 'Question ' + id + '?', why: 'w', default: 'y', detail: [], ref: {kind: 'session', ref: 's@a'}, options: [{id: 'y', label: 'Yes', then: {title: 'Doing it', steps: []}}]});
const written = {where: 'The desk is ready for Saturday.', changed: [], next: [], risks: [], decided: [], at: '2026-12-22T21:00:00Z', seen_at: null};
const idle = {state: 'idle', why: ''}, src = {kind: 'session', ref: 's@a'};
const topic = (id, o) => ({id, label: 'Section ' + id, title: 'Section ' + id, now: '', source: src, asks: [], run: idle, ...o});
function state(kind) {
  const quiet = [topic('c'), topic('d')];
  const topics = kind === 'empty' ? [topic('a'), ...quiet] : kind === 'status' ? [topic('a', {asks: [ask('q1'), ask('q2')], status: written}), ...quiet]
    : kind === 'told' ? [topic('a', {status: written}), topic('b', {asks: [ask('q3')]}), ...quiet]
    : [topic('a', {asks: [ask('q1'), ask('q2')]}), topic('b', {asks: [ask('q3')]}), ...quiet];
  return {version: 'x', generated_at: '2026-12-22T22:00:00Z', selected: {org: 'o', topic: kind === 'wrong-start' ? 'c' : 'a'},
    orgs: [{id: 'o', name: 'Library', updated_at: '2026-12-22T22:00:00Z', messages: [], overview: {where: '', aim: '', at: null, done: [], now: [], next: [], run: idle}, topics}]};
}
const LIB = `const wait=(ms=60)=>new Promise(r=>setTimeout(r,ms)),D=document,$=s=>D.querySelector(s),all=s=>[...D.querySelectorAll(s)],out={};
  for(let n=0;n<60&&!window.SUMMARY_VIEW;n++)await wait(50);const V=SUMMARY_VIEW,row=()=>all('.topics button').map(b=>b.textContent),
  gone=()=>!/No status yet|Write the first|librarian/i.test(D.body.innerText),next=f=>{const s=JSON.parse(JSON.stringify(V.state(),(k,v)=>k==='_info'?undefined:v));f(s.orgs[0].topics);V.replace(s)};`;
const session = 'front-page-sections-' + process.pid;
const browser = async (...a) => (await run('agent-browser', ['--session', session, ...a], {timeout: 40000, maxBuffer: 2e6})).stdout;
const all = {};
async function check(size, kind, code) {
  await browser('set', 'viewport', ...size); await browser('open', '--new', 'http://127.0.0.1:' + server.address().port + '/' + kind);
  const out = JSON.parse(await browser('eval', `(async()=>{${LIB}${code};return out})()`));
  for (const [k, v] of Object.entries(out)) all[size[0] + ' ' + kind + ': ' + k] = v;
}
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const phone = ['402', '874'], desk = ['1440', '900'];
  await check(phone, 'asks', `
    out.questionsFirst=$('.card').dataset.id==='q1'&&all('.card').length===2&&gone();
    out.onlyRealDots=all('.topics [data-id=a] .pips i').length===2;
    out.quietBehindTheirNumber=row().join()==='Section a,Section b,2 quiet';
    const right=e=>innerWidth-e.getBoundingClientRect().right,g=D.createRange();g.selectNodeContents($('.top .aa'));
    out.oneRightEdge=Math.abs(right($('.card'))-20)<1&&Math.abs(right(g)-20)<2&&$('.top .aa').getBoundingClientRect().width>=48;
    // the first status arrives while a card is looked at: that card stays, the status is next
    next(t=>{t[0].status=${JSON.stringify(written)}});await wait(700);
    out.arrivalKeepsTheCard=$('.card').dataset.id==='q1'&&all('.card')[1].dataset.id==='status:a';
    // and while one is open: it stays open, and is still on top once closed
    $('.card').dispatchEvent(new KeyboardEvent('keydown',{key:'Enter',bubbles:true}));await wait(500);next(t=>{t[0].asks.push({...t[0].asks[0],id:'q9'})});await wait(1200);
    out.openCardUntouched=$('.sheet').classList.contains('open')&&!all('.card').some(c=>c.dataset.id==='q9');
    dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));await wait(1500);
    out.afterClosing=$('.card').dataset.id==='q1'&&all('.card')[1].dataset.id==='q9';
    // somewhere the person isn't looking, news goes first
    next(t=>{t[1].status=${JSON.stringify({...written, at: '2026-12-22T21:30:00Z'})}});await wait(1400);
    $('.topics [data-id=b]').click();await wait(400);out.elsewhereFirst=$('.card').dataset.id==='status:b';
    // a quiet section, opened on purpose
    $('.topics .rest').click();await wait();out.showsTheQuiet=row().join()==='Section a,Section b,Section c,Section d';
    $('.topics [data-id=c]').click();await wait(400);const link=$('.stack .plain');
    out.asksInWordsOnly=!all('.stack .opt').length&&$('.clear').innerText.includes('Nothing needs you')&&link.textContent==='Have this written'&&link.offsetHeight>=48;
    link.click();await wait();out.started=sent.length===1&&sent[0].topic==='c'&&!$('.stack .plain')&&/Writing where this stands/.test($('.clear').innerText);
    out.fits=D.documentElement.scrollWidth<=402;`);
  await check(phone, 'status', `out.asToday=$('.card').dataset.id==='status:a'&&$('.card h2').textContent.includes('ready')&&gone();
    next(t=>{t[0].run={state:'writing',why:''}});await wait(1200);out.keptWhileWriting=all('.card').some(c=>c.dataset.id==='status:a');
    out.oneSection=row().join()==='Section a,2 quiet';`);
  for (const size of [phone, ['375', '667']]) for (const kind of ['asks', 'status', 'empty'])
    await check(size, kind, `await wait(200);out.nothingToScroll=D.documentElement.scrollHeight<=innerHeight;scrollTo(0,99);await wait(50);out.staysPut=scrollY===0;out.noLineUnderThePile=!$('.under p');`);
  await check(phone, 'wrong-start', `out.startsWhereSomethingIs=$('.card').dataset.id==='q1'&&$('.topics [aria-selected=true]').dataset.id==='a';`);
  await check(phone, 'empty', `out.saysItOnce=(D.body.innerText.match(/Nothing needs you/g)||[]).length===1&&gone()&&row().join()==='3 quiet';out.andOffersToHaveItWritten=all('.stack .plain').map(b=>b.textContent).join()==='Have this written'&&!all('.stack .opt').length&&!$('.stack .why');
    next(t=>{t[2].asks=[${JSON.stringify(ask('q7'))}]});await wait(1200);out.thenAQuestion=$('.card').dataset.id==='q7'&&row().join()==='Section d,2 quiet';`);
  for (const size of [phone, desk]) await check(size, 'told', `const c=()=>$('.card,.big.info'),b=()=>[...c().querySelectorAll('button')].find(x=>x.textContent==='Good for now');
    // it opens on the section with a question; what is only told comes after it
    if(innerWidth<900){out.aQuestionLeads=$('.card').dataset.id==='q3';$('.topics [data-id=a]').click();await wait(900)}
    out.aStatusCanBeDismissed=!!b()&&b().getBoundingClientRect().height>=44;b().click();await wait(900);
    out.itsSectionIsLeft=!row().includes('Section a')&&D.querySelector('.topics [aria-selected=true], .big.at')!==null&&!/desk is ready/.test($('.stack').textContent+$('.wall').textContent);
    out.andWaitsWithTheQuietOnes=row().pop()==='3 quiet';out.told=sent.some(m=>m.gone==='status:a'&&m.at===${JSON.stringify(written.at)});
    // a refresh that was already on its way still has the card: it stays away; one written since comes back
    next(t=>{t[0].now='x'});await wait(1300);out.aLateRefreshDoesNotBringItBack=!row().includes('Section a');
    next(t=>{t[0].status.at='2026-12-22T23:00:00Z'});await wait(1300);out.aNewerOneDoes=row().includes('Section a');`);
  await check(desk, 'asks', `out.noButton=gone()&&!/Write where/.test(D.body.innerText)&&all('.big').map(c=>c.dataset.id).join()==='org:o,q1,q2,q3';
    out.sameRow=row().join()==='Section a,Section b,2 quiet';$('.topics .rest').click();await wait();$('.topics [data-id=c]').click();await wait(900);
    const q=$('.big[data-id="quiet:c"]');out.quietOpens=!!q&&q.classList.contains('at')&&!!q.querySelector('.plain')&&!q.querySelector('.opt');
    q.querySelector('.plain').click();await wait();out.started=sent[0].topic==='c';`);
  await check(desk, 'empty', `out.saysItOnce=(D.body.innerText.match(/Nothing needs you/g)||[]).length===1&&gone()&&row().join()==='3 quiet';`);
  const failed = Object.entries(all).filter(([, ok]) => ok !== true);
  assert.deepEqual(failed, [], JSON.stringify(all));
  console.log('PASS front page sections (' + Object.keys(all).length + ' checks)');
})().catch(e => { console.error(e); process.exitCode = 1; })
  .finally(async () => { try { await browser('close'); } catch (_) {} server.close(); });
