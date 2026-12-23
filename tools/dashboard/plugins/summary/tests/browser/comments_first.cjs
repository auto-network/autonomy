/* The comment box where a new person meets it (the played trial of 23 December): an organization without an overview, nobody at work,
 * and a sign-in that has ended while words stand in the box. */
'use strict';
require('./closed_world.cjs').play('comments first', async w => {
  const {out, t, open, text, box, type, MIN} = w, at = '2026-12-22T22:00:00Z', S = [['s1@a', 'The lending desk'], ['s2@a', 'Repairs']].map(([ref, label]) => ({ref, label}));
  const BOX = {looks: true, at_work: 2, now_names: S, named: S[0], holder: S[0]}; let boxed = BOX, written = null, cards = true;
  const line = x => ({kind: 'comment', id: 'msg:' + x.body.n, text: x.body.text, files: [], at, offered: 2, left_s: 500, state: 'looking', who: null, replies: [], updated_at: at, can_cancel: true});
  const world = s => { const o = s.orgs[0]; o.box = boxed; o.messages = []; o.overview = written; if (!cards) o.topics[0].asks = []; o.talk = {to: null, lines: w.stored.filter(x => x.path.endsWith('message')).map(line)}; return s; };
  const clean = async () => { boxed = BOX; written = null; cards = true; w.more = (p, b) => p.endsWith('message') && b.overview ? {comment: line({body: b})} : null; await w.fresh(); w.change = world; };
  const over = () => t.js(`!!document.querySelector('.card.over')`), go = async () => { await t.js(`document.querySelector('.topics [data-id="@"]').click()`); await t.wait(600); }, to = () => text('.say .reach'), posts = () => w.stored.filter(x => x.path.endsWith('message')).map(x => x.body);
  const seen = q => t.js(`(e=>!!e&&!!e.offsetParent&&(r=>r.top>=0&&r.bottom<=innerHeight+1&&r.right<=innerWidth+1)(e.getBoundingClientRect()))(document.querySelector(${JSON.stringify(q)}))`), at390 = () => t.send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true});
  await clean(); await at390(); await open(); await t.wait(500);
  out['no overview, but questions: the page opens on them, as before'] = !await over() && await t.js(`document.querySelectorAll('.card').length`) > 0;
  await go(); out['its place is there all the same'] = await over() && /^No overview yet\./.test(await text('.card.over')); out['and the box under it, whole'] = await seen('.say .ed') && await seen('.say .reach') && await to() === 'To everybody at work';
  await type('We open at nine.'); await t.wait(800); out['what they write there goes out, once'] = posts().length === 1 && posts()[0].overview === true && /We open at nine\./.test(await text('.say .th'));
  await clean(); cards = false; await open(); await t.wait(500); out['no overview and no question: it opens there'] = await over() && await seen('.say .ed');
  await clean(); boxed = null; await open(); await t.wait(500); out['no session either: nothing, as before'] = !await t.js(`!!document.querySelector('.topics [data-id="@"]')`) && !await over() && await to() === '';
  await clean(); written = {where: 'The desk is ready.', at, now: [], next: [], done: [], waiting: []}; await open(); await t.wait(500); out['with an overview it opens there, as before'] = await over() && /The desk is ready/.test(await text('.card.over'));

  await clean(); written = {where: 'The desk is ready.', at, now: [], next: [], done: [], waiting: []}; boxed = {...BOX, at_work: 0, one: S[1]}; await open(); await t.wait(500);
  out['nobody at work: the one that will be woken, by name'] = await to() === 'To Repairs'; await type('Anybody?'); await t.wait(700); out['it is still for whoever it concerns'] = posts()[0].everybody === true && posts()[0].to === undefined;
  await t.js(`document.querySelector('.say .reach').click()`); await t.wait(200); out['nor does the list say that somebody works'] = /^Repairs/.test(await text('.who_')) && !/Everybody/.test(await text('.who_')); await t.js(`document.querySelector('.who_ button').click()`);
  boxed = {...BOX, at_work: 1}; await open(); await t.wait(500); out['one is at work: to everybody again'] = await to() === 'To everybody at work';

  // one Dismiss takes what is older, leaves what still looks for its one, and one Undo brings all of it back
  await clean(); written = {where: 'The desk is ready.', at, now: [], next: [], done: [], waiting: []}; const T = m => `2026-12-22T22:0${m}:00Z`, off = new Set(), L = [
    {...line({body: {n: 'a', text: 'Oldest, answered.'}}), at: T(1), updated_at: T(4), state: 'answered', who: S[0], can_cancel: false, replies: [{text: 'Done.', at: T(4)}]}, {...line({body: {n: 'b', text: 'Still looking.'}}), at: T(2), updated_at: T(2)},
    {...line({body: {n: 'c', text: 'Newest, answered.'}}), at: T(3), updated_at: T(5), state: 'answered', who: S[1], can_cancel: false, replies: [{text: 'I have it.', at: T(5)}]}];
  w.change = s => { world(s); s.orgs[0].talk = {to: null, lines: L.filter(x => !off.has(x.id))}; return s; };
  w.more = (p, b) => { const l = [b.id, ...Object.keys(b.with || {})]; if (p.endsWith('dismiss')) l.forEach(i => off.add(i)); if (p.endsWith('putback')) l.forEach(i => off.delete(i)); return null; };
  await open(); await t.wait(500); const under = () => text('.say .th:not(.ghost_)'), press = x => t.js(`[...document.querySelectorAll('.say button')].find(b=>b.offsetParent&&b.textContent==='${x}').click()`), lines = () => t.js(`SUMMARY_VIEW.state().orgs[0].talk.lines.map(l=>l.id).join()`);
  out['the newest stands under the overview'] = /Newest, answered\./.test(await under()); await press('Dismiss'); await t.wait(700);
  const told = w.stored.filter(x => x.path.endsWith('dismiss')).map(x => x.body);
  out['one Dismiss: the older answered one goes along, by name and time'] = told.length === 1 && told[0].id === 'msg:c' && told[0].at === T(5) && JSON.stringify(told[0].with) === JSON.stringify({'msg:a': T(4)});
  out['the one still looking stays'] = /Still looking\./.test(await under()) && await lines() === 'msg:b';
  off.clear(); await open(); await t.wait(500); await press('Dismiss'); await t.wait(100);      // the page's waits run twentyfold: six seconds are 0.3
  out['it is gone at once'] = await lines() === 'msg:b'; await t.js(`document.querySelector('.toast.on button').click()`); await t.wait(700); out['one Undo brings both back, in their order'] = await lines() === 'msg:a,msg:b,msg:c' && /Newest, answered\./.test(await under()) && off.size === 0;
  await t.wait(2500); await open(); await t.wait(500); out['also when it is opened again'] = await lines() === 'msg:a,msg:b,msg:c';

  const gone = () => t.js(`location.pathname`), note = () => text('.say .signed_:not([hidden])');
  await clean(); written = {where: 'The desk is ready.', at, now: [], next: [], done: [], waiting: []}; await open(); await t.wait(500); out['signed in: no word about it'] = await note() === '' && !await t.js(`window.SUMMARY_SIGNED_OUT||SUMMARY_WAITING()`);
  w.mode = 'signed out'; await type('Oil the lathe.'); await t.wait(1500); const said = await note(), words = await box();
  out['signed out: said at the box, with the way in, and the words are there'] = said === 'You\u2019re signed out. Your words are kept. Sign in' && words === 'Oil the lathe.' && await seen('.say .signed_ button') && await seen('.say .ed');
  out['and the header is told so, not that the server is away'] = await t.js(`!!SUMMARY_WAITING()&&SUMMARY_SIGNED_OUT===true`);
  out['they are not taken away to sign in'] = await gone() === '/'; await t.wait(2500); out['also later'] = await gone() === '/' && await note() === said && posts().length === 0;
  await t.js(`document.querySelector('.say .signed_ button').click()`); await t.wait(600); out['Sign in goes there'] = await gone() === '/unlock';
  w.mode = 'well'; await open(MIN); await t.wait(2500); out['back again: the words stand there and wait for Send'] = await box() === 'Oil the lathe.' && posts().length === 0 && await note() === '';
  await t.js(`document.querySelector('.say .send').click()`); await t.wait(800); out['sent when they want it, once'] = posts().length === 1 && posts()[0].text === 'Oil the lathe.' && await box() === '';
  w.mode = 'signed out'; await t.js(`sessionStorage.clear();0`); await open(MIN).catch(() => 0); await t.wait(2500); out['with nothing written it goes to sign in by itself, as before'] = await gone() === '/unlock'; w.mode = 'well'; await open();
});
