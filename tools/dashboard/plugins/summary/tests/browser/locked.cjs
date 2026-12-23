/* The dashboard can't take what they do, and says why (auto-y5vsm): with a locked vault nothing they did is lost, refused or given another reason. */
'use strict';
require('./closed_world.cjs').play('locked', async w => {
  const {out, t, names, open, fresh, text, box, line, left, type, tap, card} = w;
    const begin = async () => { await fresh(); await t.js(`window.quick=1;window.said=[];new MutationObserver(()=>{const e=document.querySelector('.toast');if(e.classList.contains('on'))said.push(e.innerText.trim())}).observe(document.querySelector('.toast'),{attributes:true,childList:true,subtree:true});0`); w.mode = 'locked'; }, toast = () => t.js(`said.join('|')`);
    const waits = 'Your vault is locked. It goes out when you open it.';
    await begin(); await type('Is the lamp there?'); await tap('k:1', '.opt'); await t.wait(900);
    out['card and line say what they wait for'] = await line() === waits && (await card('k:1')).includes(waits) && w.stored.length === 0; out['and not that the server is away'] = await t.js('SUMMARY_WAITING()') === false && w.tries.length < 25;
    w.mode = 'well'; await t.wait(1500); out['opened: both are there, once'] = names(w.stored).split(',').sort().join() === 'answer k:1,message k:1' && /^Delivered/.test(await line()) && /Turning the block on/.test(await card('k:1')) && await left() === 0;

    await begin(); await type('Is the lamp there?'); await tap('k:1', '.opt'); await t.wait(5600); const back = await card('k:1'), note = await text('.say .lost_');
    out['an hour later the words are in their box, with the reason'] = await box() === 'Is the lamp there?' && note === 'Your vault was locked, so that wasn’t sent.';
    out['the card is open, says why, and offers the answer'] = /Your vault was locked\. Your answer “Yes” from \d+:\d\d( [AP]M)? wasn’t sent\. Send it now/.test(back) && /Yes No/.test(back); out['it is kept on the device'] = await left() === 1;
    w.mode = 'well'; await t.js(`(s=>{s.version='q';s.orgs[0].updated_at='z';SUMMARY_VIEW.replace(s)})(JSON.parse(JSON.stringify(SUMMARY_VIEW.state())))`); await t.wait(700); out['a refresh leaves both there'] = /Your vault was locked/.test(await card('k:1')) && await text('.say .lost_') === note;
    await tap('k:1', '.unsent_ .link_'); await t.wait(700); await t.js(`document.querySelector('.say .send').click()`); await t.wait(1300);
    out['sent from there: once each, and the reason is gone'] = names(w.stored).split(',').sort().join() === 'answer k:1,message k:1' && !/vault/.test(await card('k:1') + await text('.say')) && await left() === 0;       /* the toast keeps its last words, unseen */

    await begin(); await tap('k:1', 'h2'); await t.wait(700); await type('Only on Saturdays.', '.foot'); await t.wait(5600); await tap('k:1', 'h2'); await t.wait(700); out['own words to a question: in its box, with the reason'] = await text('.foot .tx') === 'Only on Saturdays.' && /Your vault was locked/.test(await text('.foot')) && await left() === 0;
    await t.js(`(()=>{const e=document.querySelector('.foot .tx');e.focus();document.execCommand('selectAll');document.execCommand('delete')})()`); await t.wait(200); await t.js(`document.execCommand('insertText',false,'Other words')`); await t.wait(200); out['other words don\u2019t carry it'] = !/vault/.test(await text('.foot'));

    await begin(); w.mode = 'answers locked'; await type('Is the lamp there?'); await tap('k:1', '.opt'); await t.wait(900); out['each says its own reason'] = (await card('k:1')).includes(waits) && await line() === 'Waiting for the server.';

    await begin(); await t.wait(500);       /* a tap right after a card came up is ignored, against dismissing the wrong one */
    await tap('k:1', '.never_'); await t.wait(4300); out['a dismissal comes back with the reason'] = /Your vault was locked, so that wasn’t sent\. The card is back\./.test(await toast()) && w.stored.length === 0;
});
