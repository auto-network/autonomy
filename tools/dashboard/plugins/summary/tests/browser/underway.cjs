/* While what they did is still being tried, the page keeps showing it, whatever state comes in; everything else on the card is the server's. Once it
 * is settled, the first state asked for after that counts, with what another device did meanwhile (auto-5459p). The phone, a big screen, an open card. */
'use strict';
require('./closed_world.cjs').play('underway', async w => {
  const {out, t, names, fresh, text, line, type, tap, card} = w;
  const press = words => t.js(`(b=>{b.click();return 1})([...document.querySelectorAll('.ct button,.sheet.show button,.card[data-id="k:1"] button,.big[data-id="k:1"] button')].filter(b=>b.offsetParent&&b.textContent.trim()===${JSON.stringify(words)})[0])`), change = async () => { await tap('k:1', 'h2'); await t.wait(900); await press('Change my answer'); await t.wait(900); };
  const open1 = async () => /Yes No/.test(await card('k:1')), desk = (text_, n) => w.stored.push({path: '/api/summary/revert', body: {ask: 'k:1', n: n + '-r'}}, {path: '/api/summary/answer', body: {ask: 'k:1', option: 'own-words', text: text_, n}}), saidAll = () => t.js(`(window.said||[]).join('|')`);
  const listen = () => t.js(`window.said=[];new MutationObserver(()=>{const e=document.querySelector('.toast');if(e.classList.contains('on'))said.push(e.innerText.trim())}).observe(document.querySelector('.toast'),{attributes:true,childList:true,subtree:true});0`);
  // an answer
  await fresh(); w.mode = 'hang'; await tap('k:1', '.opt'); await t.wait(3200); out['an answer under way stays on the card'] = /Waiting for the server\./.test(await card('k:1')) && !await open1();
  w.change = s => { s.orgs[0].topics[0].asks[0].why = 'Something new about it.'; s.orgs[0].topics[0].asks[1].ask = 'Quite another one?'; return s; }; await t.wait(1500); out['what is not theirs is the server\'s, on this card and the others'] = await t.js(`(a=>a.why+'|'+!!a.answer)(SUMMARY_VIEW.find('k:1').a)`) === 'Something new about it.|true' && /Quite another one/.test(await text('.stack'));
  w.change = s => s; w.mode = 'well'; await t.wait(2600); out['settled: the server\'s state counts again'] = names(w.stored) === 'answer k:1' && /Turning the block on/.test(await card('k:1')) && !await t.js(`SUMMARY_VIEW.held()`);
  // taking it back (alone it is given up after 50 s, two and a half on this clock; with a no behind it, not)
  await fresh(); await tap('k:1', '.opt'); await t.wait(2600); w.mode = 'hang'; await change(); await t.wait(700); out['taken back: the old answer does not come back'] = await open1(); await press('No'); await t.wait(3000); out['and no stays no'] = /Waiting for the server/.test(await card('k:1')) && /You said “No”/.test(await card('k:1')); w.mode = 'well'; await t.wait(3500); out['all three arrive'] = names(w.stored) === 'answer k:1,revert k:1,answer k:1' && /“No”/.test(await card('k:1'));
  // their own words
  await fresh(); await tap('k:1', 'h2'); await t.wait(700); w.mode = 'hang'; await type('Only on Saturdays.', '.foot'); await t.wait(3800); out['their own words as well'] = /Only on Saturdays\./.test(await card('k:1')) && !await open1();
  // another device, meanwhile; told when theirs is settled
  await fresh(); await listen(); w.mode = 'hang'; await tap('k:1', '.opt'); await t.wait(1500); desk('Maybe.', 'desk-0000000007'); await t.wait(1500); const hidden = /You said “Yes”/.test(await card('k:1')); w.mode = 'well'; await t.wait(3000); out['answered elsewhere meanwhile: it shows as soon as theirs is settled'] = hidden && /Maybe\./.test(await card('k:1')) && /Another answer of yours stands/.test(await saidAll());
  // the question goes
  await fresh(); await listen(); w.mode = 'hang'; await tap('k:1', '.opt'); await t.wait(500); w.change = s => { s.orgs[0].topics[0].asks = s.orgs[0].topics[0].asks.filter(a => a.id !== 'k:1'); return s; }; await t.wait(1800); const there = /You said “Yes”/.test(await card('k:1')); w.mode = 'well'; await t.wait(2600); out['the question goes: the card does not vanish under it, and they are told'] = there && !await card('k:1') && /was sent\. The question is no longer there/.test(await saidAll());
  // refused: free at once
  await fresh(); await listen(); w.mode = 'hang'; await tap('k:1', '.opt'); await t.wait(1500); w.mode = 'refuse'; await t.wait(2200); out['refused: the question is back at once'] = await open1() && /The question is back/.test(await saidAll());
  // a state asked for before the tap, and there after it
  await fresh(); const old = await t.js(`JSON.stringify(SUMMARY_VIEW.state())`); w.mode = 'hang'; await tap('k:1', '.opt'); await t.wait(200); await t.js(`SUMMARY_VIEW.replace(${old},0);0`); await t.wait(1500); out['an older state that comes late changes nothing'] = /You said “Yes”/.test(await card('k:1'));
  // a big screen
  await fresh(); await t.js('localStorage.clear();0'); await t.go('http://127.0.0.1:' + w.port + '/?ahead=0&big', 1440, 900); await t.wait(700); w.mode = 'well'; await t.wait(500); const big = () => text('.big[data-id="k:1"]'); w.mode = 'hang'; await press('Yes'); await t.wait(3200); out['on a big screen'] = /You said “Yes”/.test(await big()); w.mode = 'well'; await t.wait(2600); out['and settled there'] = /Turning the block on/.test(await big());
}).catch(e => { console.error(e); process.exitCode = 1; });
