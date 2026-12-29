/* A new user's front page after the set-up: Auto and its cards. A filled card goes out once as one sentence, and the page of the start takes its place. */
'use strict';
const fs = require('fs'), path = require('path'), shots = process.env.FIRST_SHOTS || '';
const cards = require('../../page/first-cards.js');
require('./closed_world.cjs').play('first cards', async w => {
  const {out, t, open, text} = w, at = '2026-12-22T22:00:00Z'; let begin = {name: 'Robin', figure: 'flame', wait: ''}, lines = [];
  const world = s => { const o = s.orgs[0]; o.messages = []; o.overview = null; o.box = null; o.topics = [{id: 'quiet', label: 'All', title: 'Nothing waiting', source: {kind: 'session', ref: ''}, now: '', asks: []}]; o.quiet = {lately: [], start: {can: true}};
    if (lines.length) { s.orgs.push({...o, id: 'personal', name: 'Personal', talk: {to: null, lines}}); o.sessions = 'none'; } else { o.sessions = 'none'; if (begin) s.begin = begin; }
    s.selected = {org: lines.length ? s.orgs[0].id : o.id, topic: 'quiet'}; return s; };
  const size = (width, height) => t.send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: width < 900});
  const pull = async () => { await t.js(`dispatchEvent(new Event('summary:ask'))`); await t.wait(700); }, sent = () => w.stored.filter(x => x.path.endsWith('/start')).map(x => x.body);
  const fill = (card, words) => t.js(`(()=>{const c=document.querySelector('[data-card=${card}]'),i=[...c.querySelectorAll('input')];${JSON.stringify(words)}.forEach((x,n)=>{i[n].focus();i[n].value=x;i[n].dispatchEvent(new Event('input',{bubbles:true}))});return i.map(x=>x.offsetWidth)})()`);
  const go = card => t.js(`document.querySelector('[data-card=${card}] button').click()`), there = () => t.js(`!!document.querySelector('.fc_:not(.over_)')`);
  const fresh = async () => { lines = []; begin = {name: 'Robin', figure: 'flame', wait: ''}; await w.fresh(); w.more = p => p.endsWith('start') ? {key: 's1@a:1'} : null; w.change = world; };
  for (const [name, W, H] of [['phone', 390, 844], ['small', 320, 568], ['wide', 1280, 860]]) {
    const o = (k, v) => { out[name + ': ' + k] = v; }; await fresh(); await open(); await size(W, H); await t.wait(800);
    o('Auto greets them by name', (await text('.fc_ h1')) === 'Hello Robin, I\u2019m Auto');
    o('the cards that lead to a result, and no other', JSON.stringify(await t.js(`[...document.querySelectorAll('.fc_card')].map(c=>c.dataset.card)`)) === JSON.stringify(['trip', 'food', 'party', 'group', 'hike', 'shop']));
    o('nothing over the edge', await t.js(`(e=>e.scrollWidth<=e.clientWidth&&[...e.querySelectorAll('input,button,h3')].every(x=>x.getBoundingClientRect().right<=innerWidth))(document.querySelector('.fc_'))`));
    o('every picture has the same shape, whatever its file has', await t.js(`(async()=>{await Promise.all([...document.querySelectorAll('.fc_pic')].map(p=>{const i=document.createElement('img');i.src='data:image/svg+xml,'+encodeURIComponent('<svg xmlns="http://www.w3.org/2000/svg" width="40" height="90"/>');p.append(i);return i.decode()}));const h=[...document.querySelectorAll('.fc_pic')].map(p=>Math.round(p.offsetWidth/p.offsetHeight*100));return h.every(x=>Math.abs(x-190)<=2)})()`));
    o('the page under it can\u2019t be reached', await t.js(`[...document.querySelector('#sv').children].every(c=>c.classList.contains('fc_')||c.inert)`));
    o('everything to tap is large enough', await t.js(`[...document.querySelectorAll('.fc_ button')].every(b=>b.offsetHeight>=44)`)); if (shots) await t.shot(`${shots}/${name}-cards.png`);
    await go('trip'); await t.wait(150); o('an empty blank is gone to, and nothing is sent', await t.js(`document.activeElement===document.querySelector('[data-card=trip] input')`) && !sent().length);
    const long = 'a very long wish '.repeat(6), narrow = await fill('trip', ['Rio']), broad = await fill('trip', [long]);
    o('the blank is as wide as its words, and stays in the card', narrow[0] < 90 && broad[0] > 200 && await t.js(`(i=>i.getBoundingClientRect().right<=i.closest('.fc_card').getBoundingClientRect().right-10)(document.querySelector('[data-card=trip] input'))`));
    await fill('food', ['vegan', 'Porto <b>x</b>']); begin = {...begin, wait: 'Preparing sessions. About 8 minutes left.'}; await pull(); await t.wait(1200);
    o('what is prepared is said, and what was typed stays', (await text('.fc_wait')) === begin.wait && await t.js(`document.querySelector('[data-card=food] input').value`) === 'vegan');
    w.more = p => p.endsWith('start') ? {code: 409, body: {status: 'cannot', error: 'No assistant is connected yet.'}} : null; await go('food'); await t.wait(700);
    o('it can\u2019t start: why, on the card, and the words are still there', (await text('.fc_no')) === 'No assistant is connected yet.' && await t.js(`document.querySelector('[data-card=food] input').value`) === 'vegan' && await there()); if (shots) await t.shot(`${shots}/${name}-refused.png`);
    w.more = p => p.endsWith('start') ? {key: 's1@a:1'} : null;
    lines = [{kind: 'comment', id: 'msg:s1@a:1', text: 'Your first app: Discover a new vegan place in Porto <b>x</b>', files: [], at, updated_at: at, state: 'waiting', who: {ref: 's1@a', label: 'Auto'}, replies: [], can_cancel: false, started: {state: 'starting', wait: 'Preparing sessions. About 8 minutes left.'}}];
    await t.js(`(b=>{b.click();b.click()})(document.querySelector('[data-card=food] button'))`); await t.wait(2600);
    o('one start, for their own space, with the whole sentence', sent().length === 1 && sent()[0].org === 'personal' && sent()[0].text === 'Your first app: Discover a new vegan place in Porto <b>x</b>');
    const all = await text('#sv'); o('then the page says what starts, in their words', !await there() && /Starting\u2026 Discover a new vegan place in Porto <b>x<\/b> Preparing sessions\. About 8 minutes left\./.test(all) && !/Your first app|Nothing needs you/.test(all));
    o('and it can be used', await t.js(`![...document.querySelector('#sv').children].some(c=>c.inert)`)); if (shots) await t.shot(`${shots}/${name}-started.png`);
  }
  await fresh(); await open(); await size(390, 844); await t.wait(700);
  await t.js(`(()=>{const i=document.querySelector('.fc_ask input');i.value='Water the plants';i.form.requestSubmit()})()`); await t.wait(400);
  out['their own words go out as they are'] = sent().length === 1 && sent()[0].text === 'Water the plants';
  await fresh(); begin = {name: '', figure: '', wait: ''}; await open(); await t.wait(500); out['without a name'] = (await text('.fc_ h1')) === 'Hello, I\u2019m Auto';
  await fresh(); begin = null; await open(); await t.wait(500); out['somebody who has worked here never sees them'] = !await there();
  out['every card has its picture'] = cards.cards.every(c => fs.existsSync(path.resolve(__dirname, '../../page/pictures/' + c.id + '.jpg')));
  out['every picture still says where it comes from'] = cards.cards.every(c => fs.readFileSync(path.resolve(__dirname, '../../page/pictures/' + c.id + '.jpg')).includes('c2pa'));
  out['an invented view of a real place says so'] = cards.cards.find(c => c.id === 'trip').note === 'AI-generated image';
  out['no errors'] = !(await t.js('(window.bad||[]).length'));
});
