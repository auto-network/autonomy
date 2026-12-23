/* What they did is on its way, with the conversation beside the card open: it shows the same as the page, on the phone and on a big screen.
 * An older state brings nothing back, another device's answer shows once theirs is settled, a refused one gives the question back (OD-146, auto-5459p). */
'use strict';
require('./closed_world.cjs').play('underway talk', async w => {
  const {out, t, names, fresh, text} = w;
  const press = words => t.js(`(b=>{if(!b)throw new Error('no button '+${JSON.stringify(words)});b.click();return 1})([...document.querySelectorAll('.ct .ct-card button')].filter(b=>b.offsetParent&&b.textContent.trim()===${JSON.stringify(words)})[0])`);
  const said = () => text('.ct'), buttons = () => t.js(`[...document.querySelectorAll('.ct-acts .opt')].map(b=>b.textContent.trim()).join()`), held = () => t.js(`SUMMARY_VIEW.held('k:1')`);
  const desk = (text_, n) => w.stored.push({path: '/api/summary/revert', body: {ask: 'k:1', n: n + '-r'}}, {path: '/api/summary/answer', body: {ask: 'k:1', option: 'own-words', text: text_, n}});
  for (const [wide, height] of [[402, 874], [1440, 900]]) {
    const k = wide + ': ', open = async () => { await fresh(); await t.js('localStorage.clear();0'); await t.go('http://127.0.0.1:' + w.port + '/?ahead=0&talk' + wide, wide, height); await t.wait(700); w.mode = 'well'; await t.js(`CardTalk.open('k:1',true);0`); await t.wait(500); };
    await open(); const before = await buttons(); w.mode = 'hang'; await press('Yes'); await t.wait(1800); out[k + 'an answer under way stays beside the conversation'] = /^Yes,No/.test(before) && /You (said|selected,) “Yes”/.test(await said()) && await held();
    desk('Maybe.', 'desk-0000000007'); await t.wait(1200); const mine = /You (said|selected,) “Yes”/.test(await said()); w.mode = 'well'; await t.wait(3000); out[k + 'answered elsewhere meanwhile: it shows once theirs is settled'] = mine && /Maybe\./.test(await said()) && !await held();
    w.stored.push({path: '/api/summary/revert', body: {ask: 'k:1', n: 'desk-0000000008-r'}}); await t.wait(1500); out[k + 'taken back elsewhere: the question is there'] = /^Yes,No/.test(await buttons()) && !/Maybe/.test(await said());
    await open(); await t.js(`window.said=[];new MutationObserver(()=>{const e=document.querySelector('.toast');if(e.classList.contains('on'))said.push(e.innerText.trim())}).observe(document.querySelector('.toast'),{attributes:true,childList:true,subtree:true});0`);
    w.mode = 'hang'; await press('Yes'); await t.wait(1500); w.mode = 'refuse'; await t.wait(2200); const told = await t.js(`said.join('|')`); out[k + 'refused: the question is back, and that is what is said'] = /^Yes,No/.test(await buttons()) && !await held() && /The question is back/.test(told) && !/stands/.test(told);
    await open(); w.mode = 'hang'; await press('Yes'); await t.wait(500); w.change = s => { s.orgs[0].topics[0].asks = s.orgs[0].topics[0].asks.filter(a => a.id !== 'k:1'); return s; }; await t.wait(1500); const there = /You (said|selected,) “Yes”/.test(await said()); w.mode = 'well'; await t.wait(2600);
    await t.js(`document.querySelector('.ct-back').click();0`); await t.wait(2500); out[k + 'the question goes: nothing vanishes under it, and it is gone afterwards'] = there && !await t.js(`!!document.querySelector('.card[data-id="k:1"],.big[data-id="k:1"]')`); w.change = s => s;
  }
  // a big screen stays in the conversation when an answer is taken back
  await fresh(); await t.js('localStorage.clear();0'); await t.go('http://127.0.0.1:' + w.port + '/?ahead=0&back', 1440, 900); await t.wait(700); w.mode = 'well'; await t.js(`CardTalk.open('k:1',true);0`); await t.wait(400); await press('Yes'); await t.wait(2600);
  const old = await t.js(`window.asked_=SUMMARY_VIEW.asking();JSON.stringify(SUMMARY_VIEW.state())`); w.mode = 'hang'; await press('Change your answer'); await t.wait(300); await t.js(`SUMMARY_VIEW.replace(${old},asked_);0`); await t.wait(1200); out['taken back: an older state does not bring it back'] = /"answer"/.test(old) && /^Yes,No/.test(await buttons());
  await press('No'); await t.wait(1500); const no = /You (said|selected,) “No”/.test(await said()); w.mode = 'well'; await t.wait(3500); out['and no stays no'] = no && /“No”/.test(await said()) && names(w.stored) === 'answer k:1,revert k:1,answer k:1';
}).catch(e => { console.error(e); process.exitCode = 1; });
