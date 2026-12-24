/* Sessions that stopped while they were at work: the page names them in place of "All quiet.", each with "Resume", until it runs again or they are put away. */
'use strict';
const shots = process.env.STOP_SHOTS || '';
require('./closed_world.cjs').play('stopped', async w => {
  const {out, t, open, text} = w, at = m => `2026-12-22T21:${String(m).padStart(2, '0')}:00.000Z`, S = {kind: 'session', ref: 's1@a', label: 'The lending desk'}, same = (a, b) => JSON.stringify(a) === JSON.stringify(b);
  const one = (n, title, more = {}) => ({ref: `s${n}@a`, title, at: at(n), restart: true, state: 'stopped', ...more}), TITLES = ['Sorting the shed', 'The new opening hours', 'Letters to the late borrowers', 'A sign for the door', 'Counting the ladders', 'The spring fair', 'A map of the shelves'];
  let l = [], asks = [], light, more = {};
  const world = s => { const o = s.orgs[0]; o.id = 'o'; o.name = 'Tool Library'; o.messages = []; o.overview = null; o.box = null; o.talk = null; delete o.sessions; s.look = light === undefined ? {} : {light}; s.selected = {org: 'o', topic: asks.length ? 'g' : 'quiet'};
    o.topics = asks.length ? [{id: 'g', label: 'Desk', title: 'Desk', now: '', source: S, working: 1, asks}] : [{id: 'quiet', label: 'All', title: 'Nothing waiting', now: 'No session is waiting on you.', source: {kind: 'session', ref: ''}, asks: []}];
    if (asks.length) delete o.quiet; else o.quiet = {lately: [], start: {can: true, workspace: 'x'}}; if (l.length) o.stopped = l; else delete o.stopped; Object.assign(o, more); return s; };
  const size = (width, height) => t.send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: width < 900}), pull = async () => { await t.js(`document.dispatchEvent(new Event('visibilitychange'))`); await t.wait(1300); };
  const all = () => text('#sv'), rows = () => t.js(`[...document.querySelectorAll('.stop_')].filter(r=>r.offsetHeight).map(r=>r.innerText.replace(/\\s+/g,' ').trim())`), shot = async n => { if (shots) await t.shot(`${shots}/${n}.png`); };
  const click = x => t.js(`(b=>{if(!b)throw new Error('no '+${JSON.stringify(x)});b.click();return 1})([...document.querySelectorAll('.stops_ button')].find(b=>b.offsetHeight&&!b.disabled&&b.textContent===${JSON.stringify(x)}))`), posts = end => w.stored.filter(x => x.path.endsWith(end));
  for (const [name, W, H] of [['phone', 390, 844], ['small', 320, 568], ['wide', 1280, 860]]) {
    const o = (k, v) => { out[name + ': ' + k] = v; }, begin = async (list, q = [], m = {}) => { l = list; asks = q; more = m; w.more = p => p.endsWith('/resume') || p.endsWith('/away') ? {} : null; await w.fresh(); w.change = world; await open(); await size(W, H); await t.wait(800); };
    await begin([one(1, TITLES[0])]);
    o('one: what stopped, and one button', /The computer restarted\. Sorting the shed stopped\./.test(await all()) && same(await rows(), ['Resume']) && await t.js('innerWidth') === W); await shot(name + '-one');
    o('nothing is quiet beside it, and it is no question', !/All quiet|All clear|Nothing needs you|No overview yet|Starts a session/.test(await all()) && await t.js(`!document.querySelector('.orgs sup')`));
    o('room for the thumb, nothing over the edge', await t.js(`[...document.querySelectorAll('.stops_ button')].every(b=>b.offsetHeight>=44)&&document.documentElement.scrollWidth<=innerWidth`));
    await click('Resume'); await t.wait(250); o('while it starts the button says so', same(await rows(), ['Starting\u2026']) && posts('/resume').length === 1 && /s1(@|%40)a\/resume$/.test(posts('/resume')[0].path));
    l = [one(1, TITLES[0], {state: 'starting'})]; await pull(); o('and still after the page has news of it', same(await rows(), ['Starting\u2026']));
    l = [one(1, TITLES[0], {state: 'failed'})]; await pull(); o('it did not start: said, and it can be tried again', same(await rows(), ['That didn\u2019t start. Try again. Resume'])); await shot(name + '-failed');
    await click('Resume'); await t.wait(250); o('tried again', w.tries.filter(x => x.path.endsWith('/resume')).length === 2 && same(await rows(), ['Starting\u2026'])); l = [one(1, TITLES[0], {state: 'starting'})]; await pull();
    l = []; await pull(); o('it runs: the line is gone by itself', !/stopped|restarted/.test(await all()) && /All quiet\./.test(await all()));
    await begin([one(1, TITLES[0])]); w.more = p => p.endsWith('/resume') ? {code: 409, body: {error: 'x'}} : null; await click('Resume'); await t.wait(700); o('refused at once: the same words, never into nothing', same(await rows(), ['That didn\u2019t start. Try again. Resume']));
    // several
    await begin(TITLES.slice(0, 3).map((x, i) => one(9 - i, x))); o('three: each with its own button', /The computer restarted\. 3 sessions stopped\./.test(await all()) && same(await rows(), TITLES.slice(0, 3).map(x => x + ' Resume'))); await shot(name + '-three');
    await t.js(`document.querySelectorAll('.stop_ button')[1].click()`); await t.wait(250); o('only the one that was tapped starts', same(await rows(), [TITLES[0] + ' Resume', TITLES[1] + ' Starting\u2026', TITLES[2] + ' Resume']));
    await click('Put away'); await t.wait(600); const put = posts('/stopped/away'); o('put away: all of it at once, as it stood', !/stopped/.test(await all()) && put.length === 1 && same(Object.keys(put[0].body.stood), ['s9@a', 's8@a', 's7@a']) && put[0].body.stood['s9@a'] === at(9));
    await begin(TITLES.slice(0, 3).map((x, i) => one(9 - i, x))); w.more = p => p.endsWith('/away') ? {code: 400, body: {error: 'x'}} : null; await click('Put away'); await t.wait(900); o('that did not work: it is back', (await rows()).length === 3);
    await begin(TITLES.map((x, i) => one(20 - i, x))); o('seven: the newest five, and the way to all', /7 sessions stopped\./.test(await all()) && same(await rows(), TITLES.slice(0, 5).map(x => x + ' Resume'))); await shot(name + '-seven');
    await click('Show all'); await t.wait(400); o('all of them', (await rows()).length === 7 && !await t.js(`[...document.querySelectorAll('.stops_ button')].some(b=>b.textContent==='Show all')`));
    if (W < 900) o('the last one and its row can be reached', await t.js(`(async()=>{const e=[...document.querySelectorAll('.stops_ .ends_')].pop();e.scrollIntoView({block:'end'});await new Promise(r=>setTimeout(r,300));const r=e.querySelector('button').getBoundingClientRect(),h=document.elementFromPoint(r.left+5,r.top+r.height/2);return h===e.querySelector('button')})()`));
    // the cause is said only when it is known
    await begin([one(1, TITLES[0], {restart: false})]); o('cause not known: only that it stopped', /Sorting the shed stopped\./.test(await all()) && !/restarted/.test(await all()));
    await begin([one(2, TITLES[0]), one(1, TITLES[1], {restart: false})]); o('known for one of two: not said for both', /(^|\s)2 sessions stopped\./.test(await all()) && !/restarted/.test(await all()));
    // beside a question, and beside an overview
    const q = {id: 's1@a:q', ask: 'Can people keep a tool for two weeks?', why: 'The sign has to be printed by Thursday.', default: 'y', detail: [], ref: S, asked_at: at(1), state: 'ask', updated_at: at(1), options: [{id: 'y', label: 'Yes', then: {title: 'x', steps: []}}, {id: 'n', label: 'No', then: {title: 'y', steps: []}}]};
    await begin([one(2, TITLES[0]), one(1, TITLES[1])], [q]); const first = await all(); await shot(name + '-question');
    if (W < 900) { o('a question comes first, the line beneath it', first.indexOf('Can people keep') >= 0 && first.indexOf('2 sessions stopped.') > first.indexOf('Can people keep') && !(await rows()).length); await t.js(`document.querySelector('.stopped_ .link_').click()`); await t.wait(900); o('a tap on it leads there', (await rows()).length === 2); await shot(name + '-question-there'); }
    else o('a question comes first, the line beneath it', await t.js(`(()=>{const c=document.querySelector('.big.first'),a=[...c.querySelectorAll('button')].find(b=>/question/.test(b.textContent)),s=c.querySelector('.stops_');return !!a&&!!s&&a.getBoundingClientRect().bottom<=s.getBoundingClientRect().top})()`) && (await rows()).length === 2);
    o('it is not counted as a question', await t.js(`(e=>e&&e.textContent)(document.querySelector('.orgs sup'))`) === '1');
    await begin([one(1, TITLES[0])], [], {overview: {where: 'The fair is being prepared.', at: at(1), done: [], now: [], waiting: [], next: []}}); o('beside an overview it stands beneath, with its own headline', /The fair is being prepared\..*The computer restarted\. Sorting the shed stopped\./.test((await all()).replace(/\s+/g, ' ')) && (await rows()).length === 1 && !/What should happen next|Starts a session/.test(await all()) && await t.js(`(()=>{const s=document.querySelector('${W < 900 ? '.card.over' : '.big.first'} .stops_').getBoundingClientRect(),h=document.querySelector('${W < 900 ? '.card.over h2' : '.big.first h2'}').getBoundingClientRect();return s.top>=h.bottom&&s.top-h.bottom<60})()`)); await shot(name + '-overview');
  }
  l = []; asks = []; light = 1; for (const [n, W, H] of [['phone', 390, 844], ['wide', 1280, 860]]) { more = {}; l = TITLES.slice(0, 3).map((x, i) => one(9 - i, x, i === 1 ? {state: 'failed'} : {})); await w.fresh(); w.change = world; await open(); await size(W, H); await t.wait(900); await shot(n + '-light'); }
  out['no errors'] = !(await t.js('(window.bad||[]).length'));
});
