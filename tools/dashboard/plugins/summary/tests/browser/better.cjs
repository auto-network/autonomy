/* "Update these choices" (OD-165): one tap asks the session for better ones. No box opens, nothing is asked back, and the choices stay. */
'use strict';
require('./closed_world.cjs').play('better', async w => {
  const {out, t, names, open, fresh, tap, MIN} = w, Q = s => JSON.stringify(s);
  const link = () => t.js(`(l=>l?(l.tagName==='BUTTON'?'link: ':'')+l.textContent:'')([...document.querySelectorAll('.sheet.show .better_,.card[data-id="k:1"] .better_')].filter(b=>b.offsetParent)[0])`), press = () => t.js(`document.querySelector('.card[data-id="k:1"] .better_').click()`);
  const line = () => t.js(`(l=>l?l.textContent:'')(document.querySelector('.card[data-id="k:1"] .better-line_'))`), begin = async (x) => t.js(`(e=>{e.textContent=${Q(x)};e.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.say .tx'))`);
  const row = s => t.js(`(()=>{const f=document.querySelector(${Q(s)}),r=x=>f.querySelector(x).getBoundingClientRect(),n=r('.never_'),b=r('.better_'),o=[...f.querySelectorAll('.opt')].map(x=>x.getBoundingClientRect()),l=Math.min(...o.map(x=>x.left)),R=Math.max(...o.map(x=>x.right));return Math.abs(n.top+n.height/2-b.top-b.height/2)<2&&n.right+8<b.left&&n.left-l<8&&R-b.right<8&&b.height<=46&&n.top>=Math.max(...o.map(x=>x.bottom))-2&&innerWidth>=R})()`);

  await fresh(); out['the link is there, on one line with Dismiss'] = await link() === 'link: Update these choices' && await row('.card[data-id="k:1"]') && await line() === '';
  await t.wait(800); await press(); await t.wait(60); out['it says at once that they are on the way'] = await link() === 'New choices are on the way' && await row('.card[data-id="k:1"]');
  await t.wait(700); out['one request, with the question they saw'] = names(w.stored) === 'better k:1' && !!w.stored[0].body.asked && !!w.stored[0].body.n && !w.stored[0].body.wrote;
  out['no box opened, nothing is asked back'] = await t.js(`!document.querySelector('.sheet.show')&&!document.activeElement.closest('.ed')`);
  await tap('k:1', 'h2'); await t.wait(800); out['the full view says the same, on one line'] = await link() === 'New choices are on the way' && await row('.sheet.show .foot'); await t.js(`dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))`); await t.wait(700);
  await open(MIN); await t.wait(500); out['and so it does when it is opened again'] = await link() === 'New choices are on the way';
  await tap('k:1', '.opt'); await t.wait(900); out['the old choices still answer'] = names(w.stored) === 'better k:1,answer k:1';

  // from the full view, with words begun under the card
  await fresh(); await t.wait(800); await begin('It depends on the tool.'); await tap('k:1', 'h2'); await t.wait(800); await t.js(`document.querySelector('.sheet.show .better_').click()`); await t.wait(700);
  out['words begun go along'] = w.stored.length === 1 && w.stored[0].body.wrote === 'It depends on the tool.'; await t.js(`dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))`); await t.wait(700); out['and stay in the box'] = await w.box() === 'It depends on the tool.';

  // what the server says of it
  const says = async b => { await fresh(); w.change = s => { s.orgs[0].topics[0].asks[0].better = b; return s; }; await open(); await t.wait(400); };
  await says({fresh: true}); out['the new ones are marked'] = await line() === 'New choices' && await link() === 'link: Update these choices';
  await says({over: true, fresh: true}); out['after two rounds no link, and Dismiss stays'] = await link() === '' && await line() === 'New choices' && await t.js(`!!document.querySelector('.card[data-id="k:1"] .never_')`);
  await says({late: true}); out['none came: it says so, and they can ask again'] = await line() === 'No new choices yet. These still count.' && await link() === 'link: Update these choices';
  await t.wait(800); await press(); await t.wait(700); out['asked again: one more request'] = names(w.stored) === 'better k:1';
  await says({state: 'waiting'}); out['a session that isn\'t running is said'] = /isn.t running\. Whoever carries on its work/.test(await line()) && await link() === 'Asked for better choices';

  // the new choices take the place of the old ones under their finger
  const other = s => { s.orgs[0].topics[0].asks[0].options.forEach((o, i) => { o.label = 'New ' + i; }); return s; }, label = () => t.js(`document.querySelector('.card[data-id="k:1"] .opt').textContent`);
  await fresh(); await t.wait(900); w.change = other;       // seen and tapped in the page itself, in the very frame they are there
  await t.js(`(async()=>{const q=()=>document.querySelector('.card[data-id="k:1"] .opt'),t0=performance.now();while(q().textContent!=='New 0'){if(performance.now()-t0>9000)throw new Error('no new choices');await new Promise(r=>requestAnimationFrame(r))}q().click()})()`);
  await t.wait(500); const early = w.stored.length; out['drawn anew with others'] = await label() === 'New 0';
  await t.wait(800); await tap('k:1', '.opt'); await t.wait(700); out['a tap in that moment counts for nothing, a later one does'] = early === 0 && names(w.stored) === 'answer k:1';
  await fresh(); await t.wait(900); await tap('k:1', '.opt'); await t.wait(500); out['choices that didn\'t change answer at once'] = names(w.stored) === 'answer k:1';

  await fresh(); await t.wait(800); w.mode = 'refuse'; await press(); await t.wait(900); w.mode = 'well'; out['refused: the link is back, and it is said'] = await link() === 'link: Update these choices' && /These choices stand/.test(await t.js(`document.querySelector('.toast').textContent`)) && w.stored.length === 0;
});
