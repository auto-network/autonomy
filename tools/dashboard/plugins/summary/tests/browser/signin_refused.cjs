/* A sign-in that an assistant's company no longer accepts: said once for each account in place of "All quiet.", with the way to renew it, and after that the way to start its sessions again. */
'use strict';
const shots = process.env.STOP_SHOTS || '';
require('./closed_world.cjs').play('signin refused', async w => {
  const {out, t, open, text} = w, S = {kind: 'session', ref: 's1@a', label: 'The lending desk'}, at = '2026-12-24T21:21:00.000Z', href = '/welcome?assistant=1&renew=claude&account=a1';
  const one = (more = {}) => ({id: 'a1', harness: 'claude', name: 'Claude', account: '', shared: false, renewed: false, sessions: [{ref: 's1@a', title: 'Lending desk'}, {ref: 's2@b', title: 'Garden website'}], href, ...more});
  let l = [], asks = [], start = true;
  const world = s => { const o = s.orgs[0]; o.id = 'o'; o.name = 'Tool Library'; o.messages = []; o.overview = null; o.box = null; o.talk = null; delete o.sessions; s.look = {}; s.selected = {org: 'o', topic: asks.length ? 'g' : 'quiet'};
    o.topics = asks.length ? [{id: 'g', label: 'Desk', title: 'Desk', now: '', source: S, working: 1, asks}] : [{id: 'quiet', label: 'All', title: 'Nothing waiting', now: '', source: {kind: 'session', ref: ''}, asks: []}];
    if (asks.length) delete o.quiet; else o.quiet = {lately: [], ...(start ? {start: {can: true, workspace: 'x'}} : {})}; delete o.stopped; if (l.length) s.signins = l; else delete s.signins; return s; };
  const pull = async () => { await t.js(`document.dispatchEvent(new Event('visibilitychange'))`); await t.wait(1300); }, all = async () => (await text('#sv')).replace(/\u2011/g, '-'), posts = () => w.tries.filter(x => x.path.endsWith('/restart')).map(x => decodeURIComponent(x.path));
  const begin = async (list, q = []) => { l = list; asks = q; w.more = p => p.endsWith('/restart') ? {} : null; await w.fresh(); w.change = world; await open(); await t.send('Emulation.setDeviceMetricsOverride', {width: 390, height: 844, deviceScaleFactor: 1, mobile: true}); await t.wait(800); };
  const button = () => t.js(`(b=>b?[b.textContent,b.getAttribute('href'),b.offsetHeight>=44]:null)([...document.querySelectorAll('.refused_ .opt')].find(b=>b.offsetHeight))`), same = (a, b) => JSON.stringify(a) === JSON.stringify(b), shot = async n => { if (shots) await t.shot(`${shots}/${n}.png`); };

  await begin([one()]); out['said in place of "All quiet.", with who can\'t answer'] = /Claude no longer accepts your sign-in\. Two sessions can.t answer: Lending desk and Garden website\./.test(await all()) && !/All quiet/.test(await all());
  out['one button, to exactly that account'] = same(await button(), ['Sign in to Claude again', href, true]) && await t.js(`document.querySelectorAll('.refused_ .opt').length`) === 1 && await t.js('innerWidth>=document.documentElement.scrollWidth'); await shot('refused-one');
  l = [one({account: 'Work'}), one({id: 'a2', account: 'Private', sessions: [{ref: 's3@a', title: 'Harvest planner'}], href: href.replace('a1', 'a2')})]; await pull();
  out['a second one: seen without anything else changing, each by its name'] = /Two sign-ins are no longer accepted\. Claude \(Work\) Two sessions.*Claude \(Private\) One session can.t answer: Harvest planner\./.test(await all()) && await t.js(`[...document.querySelectorAll('.refused_ a.opt')].map(a=>a.getAttribute('href').slice(-2)).join()`) === 'a1,a2';
  l = [one({id: 'a2', account: 'Private', href: href.replace('a1', 'a2')}), one({account: 'Work', renewed: true, href: undefined})]; await pull();
  out['one of two renewed: only the other is refused, each says what it needs'] = /^T Tool Library Aa Claude \(Private\) no longer accepts your sign-in\. Claude \(Private\) Two sessions can.t answer:.*Sign in to Claude again Claude \(Work\) Two sessions still use the old sign-in:.*Start them again/.test(await all());
  l = [one({account: 'Work', renewed: true, href: undefined}), one({id: 'a2', account: 'Private', renewed: true, href: undefined})]; await pull(); out['both renewed: signed in again'] = /You.re signed in again\. Claude \(Work\)/.test(await all());
  l = [one({shared: true, href: undefined})]; await pull(); out['one that somebody shares has no button'] = /Claude no longer accepts a shared sign-in\..*Only whoever shared it can renew it\./.test(await all()) && await button() === null;
  l = [one({renewed: true, href: undefined})]; await pull(); out['signed in again: its sessions still have the old one'] = /You.re signed in to Claude again\. Two sessions still use the old sign-in: .*Started again, they go on where they stopped\./.test(await all()) && same(await button(), ['Start them again', null, true]); await shot('refused-renewed');
  out['nothing starts by itself'] = posts().length === 0;
  await t.js(`document.querySelector('.refused_ button.opt').click()`); await t.wait(400); out['one tap starts each of them once, wherever it runs'] = same(posts().sort(), ['/api/session/s1@a/restart', '/api/session/s2@b/restart']);
  l = []; await pull(); out['they answer: the line is gone by itself'] = /All quiet\./.test(await all()) && !/sign-in/.test(await all());
  await begin([one({renewed: true, href: undefined})]); w.more = p => /s2.*restart$/.test(decodeURIComponent(p)) ? {code: 409, body: {error: 'x'}} : p.endsWith('/restart') ? {} : null;
  await t.js(`document.querySelector('.refused_ button.opt').click()`); await t.wait(900); out['one didn\'t start: said, and it can be tried again'] = same(await button(), ['Try again', null, true]);
  await begin([one()], [{id: 'k:9', ask: 'Lend the drills?', why: 'w', default: 'y', detail: [], ref: S, asked_at: at, state: 'ask', updated_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}, {id: 'n', label: 'No', then: {title: 'x', steps: []}}]}]);
  out['a question goes first; one line beneath it leads there'] = /Lend the drills\?/.test(await all()) && /^Claude no longer accepts your sign.in\.$/.test(await text('.stopped_')); await shot('refused-question');
  await t.js(`document.querySelector('.stopped_ button,.stopped_ a').click()`); await t.wait(900); out['and there is the button'] = same(await button(), ['Sign in to Claude again', href, true]);
  start = false; await begin([one()]); out['where a new session would be refused too there is no box to begin one'] = !/Starts a session|What should happen next/.test(await all()) && same(await button(), ['Sign in to Claude again', href, true]); await shot('refused-one'); start = true;
  await begin([one()], [{id: 'k:9', ask: 'Lend the drills?', why: 'w', default: 'y', detail: [], ref: S, asked_at: at, state: 'ask', updated_at: at, options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}, {id: 'n', label: 'No', then: {title: 'x', steps: []}}]}]);
  await t.send('Emulation.setDeviceMetricsOverride', {width: 1280, height: 860, deviceScaleFactor: 1, mobile: false}); await t.wait(900);
  out['wide: beside the question'] = /Claude no longer accepts your sign-in\..*Sign in to Claude again/.test(await all()) && /Lend the drills\?/.test(await all()) && !/Nothing needs you/.test(await all()); await shot('refused-wide');
});
