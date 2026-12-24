/* The minute after the set-up: the first session is there and its first question isn't yet. The page says so, and the question takes its place by itself. */
'use strict';
const fs = require('fs'), shots = process.env.FIRST_SHOTS || '';
require('./closed_world.cjs').play('first minute', async w => {
  const {out, t, open, text} = w, at = '2026-12-22T22:00:00Z', S = {kind: 'session', ref: 's1@a', label: 'Your first session'};
  let first = {}, asks = [], lines = [];
  const world = s => { const o = s.orgs[0]; o.id = 'o'; o.name = 'Personal'; o.messages = []; o.overview = null; o.box = null; o.talk = lines.length ? {to: S, lines} : null; delete o.sessions;
    s.selected = {org: 'o', topic: asks.length ? 'g' : 'quiet'}; o.topics = asks.length ? [{id: 'g', label: 'Getting started', title: 'Getting started', now: '', source: S, working: 1, asks}] : [{id: 'quiet', label: 'All', title: 'Nothing waiting', now: 'No session is waiting on you.', source: {kind: 'session', ref: ''}, asks: []}];
    if (asks.length) delete o.quiet; else o.quiet = first ? {lately: [], first} : {lately: []}; return s; };
  const size = (width, height) => t.send('Emulation.setDeviceMetricsOverride', {width, height, deviceScaleFactor: 1, mobile: width < 900}), pull = async () => { await t.js(`document.dispatchEvent(new Event('visibilitychange'))`); await t.wait(1200); };
  const card = () => text('.quiet_'), all = () => text('#sv'), shot = async n => { if (shots) await t.shot(`${shots}/${n}.png`); }, links = () => t.js(`[...document.querySelectorAll('.quiet_ a')].filter(a=>a.offsetHeight).map(a=>[a.textContent,a.getAttribute('href'),a.offsetHeight>=44])`);
  const same = (a, b) => JSON.stringify(a) === JSON.stringify(b), sent = () => w.stored.filter(x => x.path.endsWith('/start')).map(x => x.body);
  for (const [name, W, H] of [['phone', 390, 844], ['small', 320, 568], ['wide', 1280, 860]]) {
    const opens = async () => { await open(); await size(W, H); await t.wait(800); };       // opening sets the size of a phone
    const o = (k, v) => { out[name + ': ' + k] = v; }; asks = []; lines = []; first = {state: 'ready', ref: 's1@a'}; w.more = p => p.endsWith('start') ? {key: 's1@a:1'} : null; await w.fresh(); w.change = world; await opens();
    o('it says what is coming, and the way there', await card() === 'Your first session is getting ready. Its first question comes here. Open the conversation' && same(await links(), [['Open the conversation', '/session/s1@a', true]])); await shot(name + '-ready');
    o('at the size it is tested for', await t.js('innerWidth') === W);
    o('and nothing beside it', !/All quiet|Where do we start|Nothing needs you|Starts a session/.test(await all()) && await t.js(`![...document.querySelectorAll('.ed')].some(e=>e.offsetHeight)&&document.documentElement.scrollWidth<=innerWidth`));
    await opens(); const here = await t.js('location.href'); await pull(); o('closed and opened again: the same, and the page is not left by itself', (await card()).startsWith('Your first session is getting ready.') && await t.js('location.href') === here);
    first = {state: 'late', ref: 's1@a'}; await pull(); o('nothing came: it says so, with a box to that session', await card() === 'Nothing has come yet. Say what you\u2019d like done. Open the conversation' && await t.js(`document.querySelectorAll('.quiet_ .ed').length`) === 1); await shot(name + '-late');
    first = {state: 'late', ref: 's1@a', says: 'Ready to help you begin'}; await pull(); o('its overview came and no question: its own headline, and the same box', await card() === 'Ready to help you begin Say what you\u2019d like done. Open the conversation' && await t.js(`document.querySelectorAll('.quiet_ .ed').length`) === 1); await shot(name + '-says');
    await t.js(`(()=>{const e=document.querySelector('.quiet_ .ed .tx');e.focus();document.execCommand('insertText',false,'Sort my photos.');document.querySelector('.quiet_ .ed .send').click()})()`); await t.wait(500);
    o('what they write goes out once, and stands there', sent().length === 1 && sent()[0].text === 'Sort my photos.' && /Sort my photos\./.test(await card()));
    first = null; lines = [{kind: 'comment', id: 'msg:s1@a:1', text: 'Sort my photos.', files: [], at, updated_at: at, state: 'handed', who: {ref: 's1@a', label: 'Your first session'}, replies: [], can_cancel: false, started: {state: 'has'}}]; await t.wait(900); await pull(); o('and its session has it', (await card()).startsWith('It\u2019s under way. Sort my photos. A session has it.'));
    // the question comes while they look
    lines = []; first = {state: 'ready', ref: 's1@a'}; await w.fresh(); w.change = world; await opens(); asks = [{id: 's1@a:q', ask: 'What could use a hand first?', why: 'I begin with that, and you see here how far it is.', default: 'show', detail: [], ref: S, asked_at: at, state: 'ask', updated_at: at, options: [{id: 'work', label: 'Something at work', then: {title: 'x', steps: []}}, {id: 'show', label: 'Show me what you can do', then: {title: 'y', steps: []}}]}]; await pull(); await t.wait(600);
    if (name === 'wide') await t.js(`[...document.querySelectorAll('.wall button')].find(b=>b.offsetHeight&&/See the question/.test(b.textContent))?.click()`); else await t.js(`[...document.querySelectorAll('.topics button')].find(b=>/Getting started/.test(b.textContent))?.click()`); await t.wait(900);
    o('its question takes the place by itself', /What could use a hand first\?/.test(await all()) && !/getting ready|Nothing has come/.test(await all())); await shot(name + '-question');
    for (const [state, why, says] of [['ended', undefined, 'Your first session has ended. It ended before its first question came. Start another one'], ['failed', 'The assistant isn\'t signed in.', 'Your first session didn\u2019t start. The assistant isn\u2019t signed in. Start another one'], ['failed', undefined, 'Your first session didn\u2019t start. Start another one']]) {
      asks = []; first = {state, ref: 's1@a', why}; await w.fresh(); w.change = world; await opens(); o(state + (why ? ', with why' : '') + ': it says so, with the way on', await card() === says && same(await links(), [['Start another one', '/welcome?start=1', true]])); if (why || state === 'ended') await shot(name + '-' + state); }
  }
  out['no errors'] = !(await t.js('(window.bad||[]).length'));
});
