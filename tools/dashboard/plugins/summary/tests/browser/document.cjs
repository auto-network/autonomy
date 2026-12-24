/* A document opened from a card, on a phone, with real touches: choose a sentence, talk, get new wording, push back, keep, undo. Who answers has its own
 * run, started by document_answers.cjs: nobody yet, somebody starting, somebody who ended. */
'use strict';
const assert = require('assert/strict'), path = require('path'), {spawn} = require('child_process'), fs = require('fs');
const server = spawn(process.env.PYTHON || 'python3', [path.join(__dirname, 'document_server.py')], {stdio: ['ignore', 'pipe', 'inherit']});
const address = new Promise((ok, no) => { server.stdout.on('data', d => { const m = /"url": "([^"]+)"/.exec(d); if (m) ok(m[1]); }); server.on('exit', c => no(new Error('the server ended: ' + c))); });
(async () => {
  const url = await address, out = {}, t = await require('./touch.cjs').open('front-page-document-' + process.pid);
  const until = async (e, ms = 6000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(50)) if (await t.js('(()=>{try{return !!(' + e + ')}catch(_){return false}})()')) return true; return false; };
  const s = w => `[...document.querySelectorAll('.dv-s')].find(e=>e.textContent.startsWith(${JSON.stringify(w)}))`;
  const spot = w => t.js(`(()=>{const r=${s(w)}.getClientRects()[0];return [r.left+Math.min(24,r.width/2),r.top+r.height/2]})()`);
  const see = async w => { await t.js(`${s(w)}.scrollIntoView({block:'center'})`); await t.wait(80); };
  const press = async w => { const [x, y] = await spot(w); await t.touch('touchStart', x, y); await t.wait(30); await t.touch('touchEnd'); await t.wait(120); };
  const tap = async w => { if (!await t.js(`${s(w)}.classList.contains('sel')`)) await press(w); };      // choose it; pressing what is chosen lets it go
  const say = w => t.js(`(b=>{b.textContent=${JSON.stringify(w)};b.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('.dv-tray .send').click()})(document.querySelector('.dv-tray .tx'))`);
  const chosen = () => t.js(`[...document.querySelectorAll('.dv-s.sel')].map(e=>e.textContent)`), words = q => t.js(`document.querySelector(${JSON.stringify(q)}).textContent`);
  const control = q => t.js(`fetch('/control?${q}').then(r=>r.json())`), source = async () => (await control('')).source, escape = () => t.js(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))`);
  const still = `!document.querySelector('w.del')&&!DocumentView.current().state().writing`;
  try {
    if (process.env.DOCUMENT_PART !== 'answers') {
    await t.go(url, 402, 874); await t.wait(300); await t.tap('.card a[href*="document="]');
    out['a card opens it'] = await until(`document.querySelectorAll('.dv-s').length>10`); await t.wait(480);
    out['reading starts nobody'] = (await control('')).asked === 0;
    const any = q => `document.querySelector('.dv-any ${q}')`, sayAll = w => t.js(`(b=>{b.textContent=${JSON.stringify(w)};b.dispatchEvent(new Event('input',{bubbles:true}));${any('.send')}.click()})(${any('.tx')})`), allIs = r => until(`${r}.test(document.querySelector('.dv-all').textContent)`);
    out['a box stands beside Done before anything is chosen'] = await t.js(`(a=>(b=>a.width>200&&b.width>60&&a.right<=b.left&&Math.abs(a.bottom-b.bottom)<3)(document.querySelector('.dv-done').getBoundingClientRect()))(${any('.ed')}.getBoundingClientRect())`);
    await sayAll('Who answers?'); out['what is said there goes out with nothing chosen'] = await allIs('/The keeper has it/') && (await chosen()).length === 0 && /talks about the whole of it/.test((await control('')).heard);
    out['and the answer stands above it'] = await allIs('/until ten/') && await words('.dv-any .tx') === '';
    await t.js(`${any('.tx')}.focus()`); out['while they write it has the whole width'] = await t.js(`document.querySelector('.dv-done').offsetWidth===0&&${any('.ed')}.offsetWidth>330`); await escape(); out['Escape leaves the box, not the document'] = await t.js(`!!document.querySelector('.dv.open')&&!document.querySelector('.dv-any :focus')`);
    await see('Its door'); await tap('Its door'); out['choosing a sentence takes its place'] = await until(`document.querySelector('.dv-bar').inert&&!document.querySelector('.dv-tray').inert`); await t.wait(400); await t.tap('.dv-x'); await t.wait(500);
    out['letting go brings it back, with the answer'] = await allIs('/until ten/') && await t.js(`!document.querySelector('.dv-bar').inert`); await t.tap('.dv-all .dv-x'); out['which can be put away'] = await until(`!document.querySelector('.dv-all').offsetHeight`);
    out['the text and nothing else'] = !/\*\*|`|graph:|\|---/.test((await words('.dv-text')).replace(/\| Day[^]*/, ''));
    await see('Its door'); await tap('Its door'); out['a tap takes one sentence'] = (await chosen()).length === 1; await t.wait(400);
    await say('Say it warmer.'); out['it says at once who has it'] = await until(`document.querySelector('.dv-mode').textContent==='The keeper has it'`, 1500);
    out['the new words arrive one by one'] = await until(`document.querySelectorAll('w.add.on').length>2&&document.querySelector('w.add:not(.on)')`);
    out['one line from the session'] = /sounds like help/.test(await words('.dv-line')) && /latch/.test(await words('.dv-line p+p'));
    out['the new wording is in place'] = await until(still) && await words('.dv-s.sel') === 'Its door sticks in winter, so give it a good push and listen for the latch.';
    out['above the tray'] = await t.js(`document.querySelector('.dv-s.sel').getBoundingClientRect().bottom<document.querySelector('.dv-tray').getBoundingClientRect().top`);
    await t.tap('.dv-link'); out['the old wording is a tap away'] = await until(s('Its door sticks in winter, so push')); await t.tap('.dv-link'); await t.wait(300);
    out['nothing is changed before they keep it'] = (await source()).includes('so push until you hear the latch.');
    await say('Make it short.'); out['push back'] = await until(`${s('Its door sticks, so push until it')}&&${still}`); await t.wait(400);
    await t.tap('.dv-opt.go'); out['kept'] = await until(`document.querySelector('.dv-toast.on')&&document.querySelectorAll('.dv-b.kept').length===1`) && (await source()).includes('Its door sticks, so push until it latches. If it');
    await t.wait(300); out['it goes on to the next sentence'] = (await chosen()).join() === 'If it won\'t close, call the desk with desk 4 and wait.' && await t.js(`document.querySelector('.dv-toast').getBoundingClientRect().bottom<=document.querySelector('.dv-tray').getBoundingClientRect().top+2`);
    await t.tap('.dv-toast button'); out['undone'] = await until(`!document.querySelector('.dv-b.kept')`) && (await source()).includes('so push until you hear the latch.');
    out['and its wording waits again, with redo'] = await until(`document.querySelector('.dv-toast.on button').textContent==='Redo'&&document.querySelector('.dv-s.sel').textContent==='Its door sticks, so push until it latches.'&&document.querySelector('.dv-fold.on .go')`);
    await t.tap('.dv-toast button'); out['redo'] = await until(`document.querySelectorAll('.dv-b.kept').length===1&&document.querySelector('.dv-toast.on button').textContent==='Undo'`) && (await source()).includes('Its door sticks, so push until it latches. If it'); await t.wait(500);
    const undoAll = async () => { await t.tap('.dv-toast button'); await until(`document.querySelector('.dv-toast.on button').textContent==='Redo'&&document.querySelector('.dv-fold.on .go')`); await t.wait(300); await say('Put it back.'); await until(`!document.querySelector('.dv-fold.on')`); await t.wait(300); }; await undoAll();
    await see('Someone will'); await tap('Someone will'); await say('The whole rule, please.'); out['one tap, and the whole paragraph is reworded'] = await until(`${s('Leave a note. What broke')}&&${still}`) && (await chosen()).length === 1 && !await t.js(`!!${s('Say what broke and')}`); await t.wait(300);
    await t.tap('.dv-opt.go'); out['and kept as one'] = await until(`document.querySelector('.dv-toast.on')&&!document.querySelector('.dv-s.sel')`) && (await source()).includes('3. **Leave a note.** What broke, what ran out: somebody reads it before nine.\n'); await undoAll();
    await see('Someone will'); await tap('Someone will'); await say('Who answers?'); await t.wait(400); await control('delay=3.5'); await say('Make it short.'); await t.wait(600); await control('delay=0.25');
    out['two remarks at once: the first is answered'] = await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`); out['and so is the second'] = await until(`/Half the words/.test(document.querySelector('.dv-line').textContent)&&document.querySelector('.dv-fold.on')&&${still}`);
    await t.tap('.dv-opt:not(.go)'); out['put back'] = await until(`!document.querySelector('.dv-fold.on')&&${s('Someone will read it before nine.')}`) && (await source()).includes('Someone will read it before nine.'); await escape(); await t.wait(400);
    await see('Say what'); await tap('Say what'); await say('Make it short.'); await until(`document.querySelector('.dv-fold.on .go')&&${still}`); await t.wait(300);
    await tap('Someone will'); await control('delay=2'); await say('Say it warmer.'); await t.wait(500); await control('delay=0.25'); await tap('Its door sticks, so'); await t.tap('.dv-opt.go'); await until(`document.querySelector('.dv-toast.on')`);
    out['keeping one goes on to the other, whose answer was on its way'] = await until(`document.querySelector('.dv-s.sel').textContent==='Its door sticks in winter, so give it a good push and listen for the latch.'&&/sounds like help/.test(document.querySelector('.dv-line').textContent)&&${still}`); await t.wait(300);
    await say('Put it back.'); await until(`!document.querySelector('.dv-fold.on')&&${s('Someone will read')}`); await escape(); await t.wait(400);
    await see('Its door sticks, so'); await tap('Its door sticks, so'); await t.wait(300); out['a kept change can be undone later'] = await words('.dv-link') === 'Undo the change you kept'; await t.tap('.dv-link'); out['and is'] = await until(`document.querySelector('.dv-toast.on button').textContent==='Redo'`); await say('Put it back.'); await until(s('Say what broke')); await t.wait(300); await escape(); await t.wait(400);
    await see('Someone will'); await tap('Someone will'); await say('Make it a paragraph.'); out['a new paragraph shows as one'] = await until(`document.querySelector('.dv-s.sel w.brk')&&${still}`) && await t.js(`(e=>{const w=[...e.querySelectorAll('w')],b=w.findIndex(x=>x.classList.contains('brk'));return w[b+1].getBoundingClientRect().top>w[b-1].getBoundingClientRect().bottom+4})(document.querySelector('.dv-s.sel'))`);
    await say('put it back'); out['put it back, by voice'] = await until(`!document.querySelector('.dv-fold.on')&&${s('Someone will read it before nine.')}`);
    await see('Say what'); await tap('Say what'); await say('In three.'); await until(`${s('Say what broke. Say')}&&${still}`); await t.wait(500);
    const word = async w => { const [x, y] = await t.js(`(e=>{const r=e.getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]})([...document.querySelectorAll('.dv-s.sel w')].find(e=>e.textContent===${JSON.stringify(w)}))`); await t.touch('touchStart', x, y); await t.wait(30); await t.touch('touchEnd'); await t.wait(120); }, lit = () => t.js(`[...document.querySelectorAll('.dv-s.sel.aimed w.in')].map(e=>e.textContent).join(' ')`);
    await word('ran'); out['a tap in new wording points at one sentence of it'] = await lit() === 'Say what ran out.'; await word('ran'); out['that one again lets go of it all'] = await until(`!document.querySelector('.dv-s.sel')`); await t.wait(500);
    { const [x, y] = await spot('Someone will'), [a, b] = await spot('Say what broke. Say'); await t.touch('touchStart', x, y); await t.wait(380); for (let i = 1; i <= 6; i++) { await t.touch('touchMove', x + (a - x) * i / 6, y + (b - y) * i / 6); await t.wait(20); } await t.touch('touchEnd'); await t.wait(400); }
    const both = (await chosen()).length; await press('Say what broke. Say'); out['among several, a tap on the new wording lets go as well, and points at nothing'] = both === 2 && await until(`!document.querySelector('.dv-s.sel')&&!document.querySelector('.dv-s.aimed')`, 1500); await t.wait(500);
    await tap('Say what broke. Say'); out['chosen anew, it is the whole'] = await lit() === ''; await t.wait(400); await word('plainly.');
    await say('Who answers?'); out['the writer is told which'] = await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`) && /point at this sentence:\n~+\nSay it plainly\.\n/.test((await control('')).heard);
    await say('Make it short.'); await until(`document.querySelector('.dv-s.sel').textContent.startsWith('Its door')&&document.querySelector('.dv-fold.on .go')&&${still}`);
    await control('delay=0.25'); await t.js(`(b=>{const f=w=>{b.textContent=w;b.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('.dv-tray .send').click()};f('Keep it.');setTimeout(()=>f('Put it back.'),40)})(document.querySelector('.dv-tray .tx'))`);
    out['put it back, said right after keep it, undoes it'] = await until(`document.querySelector('.dv-toast.on button')&&document.querySelector('.dv-toast.on button').textContent==='Redo'`) && (await source()).includes('Say what broke and what ran out.') && !await t.js(`!!document.querySelector('.dv-b.kept')`); await t.wait(300);
    await say('Okay, proceed.'); out['proceed keeps it and goes on'] = await until(`document.querySelector('.dv-toast.on')&&[...document.querySelectorAll('.dv-s.sel')].map(e=>e.textContent).join()==='Someone will read it before nine.'`) && (await source()).includes('**Leave a note.** Its door sticks, so push');
    await undoAll(); await until(s('Say what broke')); await escape(); await t.wait(400);
    await see('Try the'); await tap('Try the'); out['the panel says who answers'] = /^The keeper answers$/.test(await words('.dv-head span')); await press('Try the'); out['a tap on what is chosen lets it go'] = await until(`!document.querySelector('.dv-s.sel')&&document.querySelector('.dv-tray').inert`); await t.wait(400);
    const more = `document.querySelector('.dv-more')`; await see('Try the'); await tap('Try the'); await t.wait(500); await t.tap('.dv-more'); out['the panel takes the whole paragraph'] = (await chosen()).length === 4 && await t.js(more + '.textContent') === 'One sentence';
    await t.tap('.dv-more'); out['and goes back to the sentence they had'] = (await chosen()).join() === 'Try the handle after you turn the key.';
    await t.js(`(b=>{b.textContent='Half a thought';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.dv-tray .tx'))`); await t.tap('.dv-x'); out['the X lets go'] = await until(`!document.querySelector('.dv-s.sel')&&document.querySelector('.dv-tray').inert`); await t.wait(400);
    await see('Try the'); await tap('Try the'); await t.wait(400); out['and what they wrote is still there'] = await words('.dv-tray .tx') === 'Half a thought'; await t.js(`(b=>{b.textContent='';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.dv-tray .tx'))`);
    await say('Next.'); await t.wait(300); out['next goes on without keeping anything'] = (await chosen()).join() === 'Then try it again.' && !/Next/.test((await control('')).heard) && await words('.dv-tray .tx') === ''; await tap('Try the'); await t.wait(500);
    await say('Who answers?'); await t.js(`window.LIT=0;(function f(){const e=document.querySelector('.dv-s.sel');if(!e||getComputedStyle(e).opacity<1)LIT++;requestAnimationFrame(f)})()`);
    out['a question changes nothing'] = await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`) && await t.js(`!document.querySelector('.dv-fold.on')`);
    out['and the sentence stays lit'] = await t.js('LIT') === 0;
    const g = await t.at('.dv-grab'); await t.drag(g, [0, 40], 160, {hold: true}); out['the tray follows the finger'] = /translateY\((2|3|4)\d/.test(await t.js(`document.querySelector('.dv-tray').style.transform`));
    await t.touch('touchMove', g[0], g[1] + 190); await t.touch('touchEnd'); out['and can be put away'] = await until(`!document.querySelector('.dv-s.sel')`); await t.wait(400);
    await see('Say what'); { const [x, y] = await spot('Say what'), [a, b] = await spot('Someone will'), y0 = await t.js(`document.querySelector('.dv-scroll').scrollTop`);
      await t.touch('touchStart', x, y); await t.wait(380); for (let i = 1; i <= 6; i++) { await t.touch('touchMove', x + (a - x) * i / 6, y + (b - y) * i / 6); await t.wait(20); }
      out['hold and sweep takes several'] = (await chosen()).length === 2; out['without scrolling'] = await t.js(`document.querySelector('.dv-scroll').scrollTop`) === y0; await t.touch('touchEnd'); await t.wait(300); }
    const photo = n => t.js(`(d=>{d.items.add(new File(['x'],${JSON.stringify(n)},{type:'image/png'}));const i=document.querySelector('.dv-tray input[type=file]');Object.defineProperty(i,'files',{value:d.files,configurable:true});i.dispatchEvent(new Event('change'))})(new DataTransfer())`);
    await photo('door.png'); await t.wait(60); await t.js(`document.querySelector('.dv-tray .send').click()`); out['a photo alone goes to the writer'] = await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`) && /door\.png/.test((await control('')).heard) && /Say what broke/.test((await control('')).heard);
    await t.js('window.FAIL=1'); await photo('gone.png'); await t.wait(300); await say('With this.'); await t.wait(500); out['one that did not upload keeps the words'] = await words('.dv-tray .tx') === 'With this.' && !/gone/.test((await control('')).heard) && await t.js(`!document.querySelector('.dv-mode').textContent`);
    await t.js(`window.FAIL=0;document.querySelector('.dv-tray .strip button').click()`); await t.wait(100);
    await escape(); await t.wait(300);
    await t.js(`(f=>{window.HELD=[];window.fetch=(u,o)=>HELD&&/document\\/[^/]+$/.test(u)?new Promise(r=>HELD.push(()=>r(f(u,o)))):f(u,o)})(window.fetch.bind(window))`);      // no update reaches the page for now
    await see('Then try'); await tap('Then try'); await control('live=1&edit=' + encodeURIComponent('Then try it again.|Then go home.')); await say('Shorter.');
    out['a page that is behind says so'] = await until(`/has changed/.test(document.querySelector('.dv-toast').textContent)`); out['and keeps their words'] = await words('.dv-tray .tx') === 'Shorter.'; await t.js(`(h=>{HELD=null;h.forEach(g=>g())})(HELD)`); out['and catches up'] = await until(s('Then go home.')); await t.wait(200); out['with the same sentence chosen'] = (await chosen()).join() === 'Then go home.';
    out['the notice is above the tray'] = await t.js(`document.querySelector('.dv-toast').getBoundingClientRect().bottom<=document.querySelector('.dv-tray').getBoundingClientRect().top+2`);
    if (process.env.SHOT) fs.writeFileSync(process.env.SHOT, Buffer.from((await t.send('Page.captureScreenshot', {format: 'png'})).data, 'base64'));
    await see('Say what'); await tap('Say what'); await say('Make it short.'); await until(`document.querySelector('.dv-fold.on .go')&&${still}`); await t.wait(300); const was = await source(); await control('refuse=1'); await t.tap('.dv-opt.go');
    out['not saved: it says why, all of it on the screen'] = await until(`/^Not saved: another computer's clock is about 5 seconds ahead.*try again\\.$/.test(document.querySelector('.dv-toast.on span').textContent)`) && await t.js(`(r=>r.left>=0&&r.right<=innerWidth&&r.top>=0)(document.querySelector('.dv-toast').getBoundingClientRect())&&(e=>e.scrollWidth<=e.clientWidth+1)(document.querySelector('.dv-toast'))`);
    if (process.env.SHOT) { await t.wait(300); fs.writeFileSync(process.env.SHOT, Buffer.from((await t.send('Page.captureScreenshot', {})).data, 'base64')); }
    out['and nothing has changed, the wording still waits'] = await source() === was && await until(`document.querySelector('.dv-fold.on .go')&&${still}`); await control('refuse=0'); await t.wait(300);
    await t.tap('.dv-opt.go'); out['the second try keeps it'] = await until(`document.querySelector('.dv-toast.on button').textContent==='Undo'`) && await source() !== was; await undoAll();
    await escape(); await t.wait(400); await t.tap('.dv-done'); out['done goes back to the card'] = await until(`!document.querySelector('.dv')`);
    } else {
    const {note} = await (await fetch(url + '/control?')).json(); await t.go(url, 402, 874); await t.send('Page.navigate', {url: url + '/summary?late=1&document=' + note});
    out['opened by its address, before the page is there: a box all the same'] = await until(`document.querySelectorAll('.dv-s').length>10&&document.querySelector('.dv-tray .dv-tx')&&!window.SUMMARY_VIEW`);
    await t.js(`['.dv-tray','.dv-any'].forEach(q=>{const b=document.querySelector(q+' .dv-tx');b.textContent='Half a '+q;b.dispatchEvent(new Event('input',{bubbles:true}))})`);
    out['then the page\u2019s own take their places, with what was typed'] = await until(`!document.querySelector('.dv-tx')&&['.dv-tray','.dv-any'].every(q=>document.querySelectorAll(q+' .ed .pic').length===1&&document.querySelector(q+' .tx').textContent==='Half a '+q)`);
    await t.js(`document.querySelectorAll('.dv .tx').forEach(b=>{b.textContent='';b.dispatchEvent(new Event('input',{bubbles:true}))})`);
    await t.go(url, 402, 874); await t.wait(300); await t.tap('.card a[href*="document="]');
    await until(`document.querySelectorAll('.dv-s').length>10`); await t.wait(480); await see('Say what'); await tap('Say what'); await t.wait(300);
    await control('live=0'); await say('Warmer.'); out['a writer that is not running'] = await until(`/can\u2019t be reached/.test(document.querySelector('.dv-mode').textContent)`);
    await t.tap('.dv-grab').catch(() => {}); await escape(); await t.wait(400); await t.tap('.dv-done'); await until(`!document.querySelector('.dv')`); await control('gone=1&cannot=1'); await t.tap('.card a[href*="document="]'); await until(s('Say what')); await t.wait(500); await see('Say what'); await tap('Say what');
    out['nobody can be started: it says why, and the text is there'] = await until(`document.querySelector('.dv-mode').textContent==='No session can answer you here.'`);
    const before = (await control('cannot=0&slow=1.5')).starts; await escape(); await t.wait(400); await see('Try the handle'); await tap('Try the handle'); await t.wait(250);
    out['the next tap tries again, and the box stands there at once'] = await t.js(`document.querySelector('.dv-tray .tx').offsetHeight>0&&/just starting\\. You can talk already/.test(document.querySelector('.dv-mode').textContent)`);
    await say('Who answers?'); out['the first words wait for them, before anybody is even there'] = await until(`/just starting and gets this first/.test(document.querySelector('.dv-mode').textContent)`, 400);
    await t.js(`DocumentView.close()`); await until(`!document.querySelector('.dv')`); await t.tap('.card a[href*="document="]'); await until(s('Lock both')); await t.wait(500); await see('Try the handle'); await tap('Try the handle');
    out['closed before anybody was there and opened again: the words are there'] = await until(`/gets this first/.test(document.querySelector('.dv-mode').textContent)`);
    await t.wait(2500); out['and go on waiting, one session for all of it'] = await t.js(`/just starting and gets this first/.test(document.querySelector('.dv-mode').textContent)`) && (await control('slow=0')).starts === before + 1;
    await control('runs=1'); out['and are answered once they run'] = await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`);
    await control('live=0&gone=0'); await say('Warmer.'); await until(`/can\u2019t be reached/.test(document.querySelector('.dv-mode').textContent)`); const other = `[...document.querySelectorAll('.dv-tray .dv-link')].find(e=>/answer here/.test(e.textContent))`;
    out['no answer: at first nothing is offered'] = !await t.js(`${other}.offsetHeight`); await t.js(`(n=>{Date.now=()=>n()+130000})(Date.now)`);
    out['after two minutes, somebody here'] = await until(`${other}.offsetHeight>0`); await t.js(`${other}.click()`); await until(`/just starting/.test(document.querySelector('.dv-mode').textContent)`); await control('runs=1');
    out['who gets what the other never answered'] = await until(`document.querySelector('.dv-fold.on .go')`); await say('Put it back.'); await t.wait(400);
    const had = (await control('live=0&gone=1')).starts; await say('Who answers?'); let now_ = had; for (let i = 0; i < 60 && now_ === had; i++) { await t.wait(100); now_ = (await control('')).starts; }
    await control('runs=1'); out['it ended while they talked: the next one is started without another tap'] = now_ === had + 1 && await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`);
    const then = (await control('live=0&gone=1&dies=1')).starts; await say('Who answers?'); await until(`${other}.offsetHeight>0&&/isn\u2019t running/.test(document.querySelector('.dv-mode').textContent)`, 9000); await t.wait(5000);
    out['each one ends at once: one start by itself, then it is offered'] = (await control('')).starts === then + 1 && await t.js(`${other}.offsetHeight>0`);
    await t.js(`${other}.click()`); await t.wait(2500); out['asked for, one more and no other'] = (await control('')).starts === then + 2;
    await control('dies=0'); await t.js(`${other}.click()`); await until(`/just starting/.test(document.querySelector('.dv-mode').textContent)`); await control('runs=1'); out['and then somebody stays and answers'] = await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`);
    }
    out['no errors'] = (await t.js('ERR')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page document' + (process.env.DOCUMENT_PART ? ', who answers' : '') + ' (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.kill(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.kill(); });
