/* They edit an answer they have given (OD-163). What they sent stands until another is sent: opening it, leaving it and closing the page change nothing. */
'use strict';
require('./closed_world.cjs').play('edit', async w => {
  const {out, t, names, open, fresh, text, box, left, type, tap, card, MIN} = w;
    const queued = s => { s.orgs[0].topics[0].asks.forEach(a => { if (a.answer) a.answer.work = {...a.answer.work, state: 'queued', title: 'Passing it on', steps: []}; }); return s; };
    const press = x => t.js(`(b=>{if(!b)throw new Error('no '+${JSON.stringify(x)});b.click();return 1})([...document.querySelectorAll('.sheet.show button,.card[data-id="k:1"] button,.ct button')].filter(b=>b.offsetParent&&b.textContent.trim()===${JSON.stringify(x)})[0])`), sees = x => t.js(`[...document.querySelectorAll('.sheet.show button,.card[data-id="k:1"] button,.ct button')].some(b=>b.offsetParent&&b.textContent.trim()===${JSON.stringify(x)})`);
    const esc = async () => { await t.js(`dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));0`); await t.wait(600); }, said = () => t.js(`document.querySelector('.toast').innerText.trim()`), stands = () => t.js(`(a=>a&&a.text)(SUMMARY_VIEW.find('k:1').a.answer)`), foot = () => text('.foot .tx');
    const answers = async o => { await fresh(); w.change = queued; if (o === 'own') { await tap('k:1', 'h2'); await t.wait(700); await type('Only on Saturdays.', '.foot'); } else await tap('k:1', '.opt'); await t.wait(1600); };
    const full = async () => { if (!await sees('Edit your answer')) { await tap('k:1', 'h2'); await t.wait(700); } await press('Edit your answer'); await t.wait(700); };

    // an option
    await answers(); await full(); out['the question again, with what they chose marked'] = await t.js(`[...document.querySelectorAll('.foot .opt')].map(b=>b.textContent+b.getAttribute('aria-pressed')).join()`) === 'Yestrue,Nofalse' && /Your answer stands until you send another/.test(await text('.body')) && await sees('Keep it as it is');
    out['no keyboard by itself'] = await t.js(`!document.activeElement.closest('.ed')`); await press('Keep it as it is'); await t.wait(700); out['kept: nothing goes out'] = names(w.stored) === 'answer k:1' && await stands() === 'Yes';
    await full(); await esc(); out['left: nothing goes out'] = names(w.stored) === 'answer k:1' && await stands() === 'Yes'; await full(); await press('Yes'); await t.wait(700); out['the same one again: nothing goes out'] = names(w.stored) === 'answer k:1';
    await full(); await press('No'); await t.wait(1500); const sent = w.stored[1].body; out['another one: in one step, naming the one it replaces'] = names(w.stored) === 'answer k:1,answer k:1' && sent.option === 'n' && (sent.instead.only === w.stored[0].body.n || sent.instead.at === '2026-12-22T22:00:00Z' + w.stored[0].body.n) && await stands() === 'No' && await left() === 0;

    // their own words
    await answers('own'); await full(); out['their words are in the box'] = await foot() === 'Only on Saturdays.'; await press('Keep it as it is'); await t.wait(700); await full(); await t.js(`(e=>{e.textContent='Only on Saturdays, from January.';e.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.foot .tx'))`); await esc();
    out['edited words wait as a draft, and the first ones stand'] = await stands() === 'Only on Saturdays.' && names(w.stored) === 'answer k:1'; await full(); out['and are there again'] = await foot() === 'Only on Saturdays, from January.'; await t.js(`document.querySelector('.foot .send').click()`); await t.wait(1500);
    out['sent: these stand'] = await stands() === 'Only on Saturdays, from January.' && w.stored.length === 2 && w.stored[1].body.text === 'Only on Saturdays, from January.'; await full(); out['the next edit begins with them'] = await foot() === 'Only on Saturdays, from January.'; await esc();

    await full(); await t.js(`document.querySelector('.foot .send').click()`); await t.wait(700); out['sent unchanged: nothing goes out'] = w.stored.length === 2 && await stands() === 'Only on Saturdays, from January.';

    // the session has begun meanwhile; the page doesn't know yet
    await answers('own'); await full(); w.change = s => s.orgs[0].topics[0].asks.some(a => a.answer) ? (s.orgs[0].topics[0].asks.forEach(a => { if (a.answer) a.answer.work = {state: 'working', title: 'Doing it', steps: []}; }), s) : s;
    await t.js(`(e=>{e.textContent='And tell the volunteers.';e.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.foot .tx'))`); await t.js(`document.querySelector('.foot .send').click()`); await t.wait(900);
    out['it has begun: the first answer stays, and they are told what became of it'] = await stands() === 'Only on Saturdays.' && /is already working on your answer\. This went to it as a message\./.test(await said()) && names(w.stored) === 'answer k:1';

    // without a connection, closed, opened again
    await answers('own'); await full(); w.mode = 'away'; await t.js(`(e=>{e.textContent='Never on Sundays.';e.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.foot .tx'))`); await t.js(`document.querySelector('.foot .send').click()`); await t.wait(500); await open(5 * MIN); w.mode = 'well'; await t.wait(1800);
    out['no connection, and closed: it goes out by itself, once, for that answer'] = names(w.stored) === 'answer k:1,answer k:1' && w.stored[1].body.text === 'Never on Sundays.' && !!w.stored[1].body.instead && await stands() === 'Never on Sundays.' && await left() === 0;
    // edited before the first had gone out at all
    await fresh(); w.change = queued; w.mode = 'away'; await tap('k:1', '.opt'); await t.wait(400); await full(); await press('No'); await t.wait(400); w.mode = 'well'; await t.wait(2000); out['edited before it had gone out: both in order, the last one stands'] = await stands() === 'No' && w.stored[w.stored.length - 1].body.option === 'n';
    // the other device was quicker
    await answers(); await full(); w.stored.push({path: '/api/summary/revert', body: {ask: 'k:1', n: 'desk-0000000001'}}, {path: '/api/summary/answer', body: {ask: 'k:1', option: 'own-words', text: 'Ask me in March.', n: 'desk-0000000002'}}); await press('No'); await t.wait(1500); out['the other device was quicker: that one stands, and it says so'] = await stands() === 'Ask me in March.' && /Another answer of yours stands/.test(await said());
    // refused
    await answers('own'); await full(); w.mode = 'refuse'; await t.js(`(e=>{e.textContent='Other words.';e.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.foot .tx'))`); await t.js(`document.querySelector('.foot .send').click()`); await t.wait(1200); w.mode = 'well'; out['refused: the first stands'] = await stands() === 'Only on Saturdays.' && /Your earlier answer stands/.test(await said()); await full(); out['and the new words are in the box'] = await foot() === 'Other words.';
});
