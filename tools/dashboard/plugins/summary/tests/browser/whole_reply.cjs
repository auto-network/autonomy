/* Every reply to one message can be read: a later one stands below the one before, and what is cut off has "More". On a phone, with the keyboard up, and on a wide window. */
'use strict';
require('./closed_world.cjs').play('whole reply', async w => {
  const {out, t, open} = w, at = '2026-12-22T22:00:00Z', later = '2026-12-22T22:05:00Z', S = {ref: 's1@a', label: 'The lending desk'};
  const LONG = 'The two tables stand by the window and the lamps above them work again. ' + 'What is still missing is the shelf for the large books, which the joiner brings on Friday. '.repeat(3) + 'After that the room can open.', SHORT = 'The shelf has come.', THIRD = 'And it is fixed to the wall.';
  let texts = [], where = 'talk'; const replies = () => texts.map(text => ({text, at: later}));
  w.change = s => { const o = s.orgs[0], l = replies(); o.messages = []; o.box = {looks: true, now_names: [S], named: S, holder: S};
    o.overview = {where: 'The desk is ready.', at, now: [], next: [], done: [{text: 'Overdue tools are listed', topic: 'a', at, session: S}], waiting: [], run: {state: 'idle', why: ''}};
    if (where === 'talk') o.talk = {to: S, state: 'idle', lines: [{kind: 'comment', id: 'msg:1', text: 'Can the room open?', files: [], at, offered: 1, until: later, left_s: 0, state: 'answered', who: S, replies: l, updated_at: later + l.length, seen_key: 'msg:1', seen_at: later + 9, can_cancel: false}]};
    else { o.messages = [{id: 'msg:1', place: {kind: 'section', ref: 'a', about: '', on: 'Moving the lamp'}, to: {kind: 'session', ...S}, text: 'Can the room open?', at, state: 'replied', reply: l[l.length - 1], ...(l.length > 1 ? {earlier: l.slice(0, -1)} : {}), updated_at: later + l.length, seen_at: later + 9}]; }
    return s; };
  const size = (width, height) => t.send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: width < 700});
  // what of each reply a person can read now: 'whole', 'begins' or 'not there'
  const read = () => t.js(`(()=>{const y=[...document.querySelectorAll('.th .you')].find(y=>y.getClientRects().length);if(!y)return 'no reply';return [...y.querySelectorAll('p')].map(p=>!p.getClientRects().length?'not there':p.scrollHeight>p.clientHeight+1?'begins':'whole').join()})()`);
  const said = () => t.js(`[...document.querySelectorAll('.th .you')].filter(y=>y.getClientRects().length).map(y=>[...y.querySelectorAll('p')].map(p=>p.textContent).join('|')).join('#')`);
  const buttons = () => t.js(`[...document.querySelectorAll('.th .you button')].filter(b=>b.offsetParent&&!b.hidden).map(b=>b.textContent).join()`);
  const inside = () => t.js(`(()=>{const h=[...document.querySelectorAll('.th')].find(h=>h.getClientRects().length&&h.querySelector('.you')),r=h.getBoundingClientRect(),B=document.querySelector('.say .field,.say .tx').getBoundingClientRect();return [...h.querySelectorAll('.you button')].filter(b=>b.offsetParent&&!b.hidden).every(b=>{const q=b.getBoundingClientRect();return q.top>=r.top-1&&q.bottom<=r.bottom+1&&q.bottom<=B.top+1&&q.top>=0})})()`);
  const press = x => t.js(`(b=>{if(!b)throw new Error('no '+${JSON.stringify(x)});b.click();return 1})([...document.querySelectorAll('.th button')].find(b=>b.offsetParent&&b.textContent===${JSON.stringify(x)}))`);
  const go = async (l, width = 390) => { texts = l; await open(); await size(width, 844); await t.wait(400); if (width < 700) await t.js(`(b=>b&&b.click())(document.querySelector('.topics [data-id="${where === 'talk' ? '@' : 'a'}"]'))`); await t.wait(700); };

  for (where of ['talk', 'section']) { const on = where === 'talk' ? 'the overview' : 'a section';
    await go([LONG, SHORT]); out['two replies on ' + on + ': both stand there, in their order'] = await said() === LONG + '|' + SHORT && await read() === 'begins,whole';
    out['with "More" for the one that is cut off, on ' + on] = /More/.test(await buttons()) && await inside();
    await press('More'); await t.wait(500); out['"More" shows all of both, on ' + on] = await read() === 'whole,whole' && /Less/.test(await buttons()) && await inside();
    await press('Less'); await t.wait(500); out['and "Less" goes back, on ' + on] = await read() === 'begins,whole' && /More/.test(await buttons());
    await go([SHORT, SHORT]); out['the same sent again stands once, on ' + on] = await said() === SHORT;
    await go([SHORT, THIRD]); out['two short ones on ' + on + ' need no "More"'] = await read() === 'whole,whole' && !/More/.test(await buttons());
    await go([LONG, SHORT, THIRD]); await press('More'); await t.wait(500); out['three on ' + on + ': "More" shows every one'] = await said() === [LONG, SHORT, THIRD].join('|') && await read() === 'whole,whole,whole';
    await go([SHORT, THIRD, SHORT + ' ' + THIRD]); out['the first of three short ones is behind "More" on ' + on] = await read() === 'not there,whole,whole' && /More/.test(await buttons());
    await go([LONG]); out['one long reply on ' + on + ' begins, with "More"'] = await read() === 'begins' && /More/.test(await buttons()); }

  // the keyboard takes most of the height: the last reply begins, and every button can be reached
  where = 'talk'; await go([LONG, SHORT]); await t.js(`document.querySelector('.say .tx').focus()`); await size(390, 500); await t.wait(700);
  out['with the keyboard up the buttons are whole'] = /More/.test(await buttons()) && /Dismiss/.test(await buttons()) && await inside();
  out['and the last reply is there'] = /(whole|begins)$/.test(await read());
  await size(390, 844); await t.wait(700); out['the keyboard gone: both again'] = await read() === 'begins,whole';
  // it was whole, and the window got narrower
  await go([LONG.slice(0, 118)]); await size(690, 844); await t.wait(600); const broad = await buttons(); await size(320, 844); await t.wait(600);
  out['"More" comes when a reply is cut off later'] = !/More/.test(broad) && (await read() === 'begins') === /More/.test(await buttons()) && await read() === 'begins';
  // a second reply arrives while the page is open
  await go([LONG]); texts = [LONG, SHORT]; await t.js(`document.dispatchEvent(new Event('visibilitychange'))`); await t.wait(900); out['a second reply that arrives joins the first'] = await said() === LONG + '|' + SHORT;
  // wide: nothing is cut off
  where = 'talk'; await go([LONG, SHORT], 1280); out['on a wide window both are whole'] = await said() === LONG + '|' + SHORT && await read() === 'whole,whole';
});
