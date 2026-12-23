/* A document opened from a card, on a phone, with real touches: choose a sentence, talk, get new wording, push back, keep, undo. */
'use strict';
const assert = require('assert/strict'), path = require('path'), {spawn} = require('child_process'), fs = require('fs');
const server = spawn(process.env.PYTHON || 'python3', [path.join(__dirname, 'document_server.py')], {stdio: ['ignore', 'pipe', 'inherit']});
const address = new Promise((ok, no) => { server.stdout.on('data', d => { const m = /"url": "([^"]+)"/.exec(d); if (m) ok(m[1]); }); server.on('exit', c => no(new Error('the server ended: ' + c))); });
(async () => {
  const url = await address, out = {}, t = await require('./touch.cjs').open('front-page-document-' + process.pid);
  const until = async (e, ms = 6000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(50)) if (await t.js('!!(' + e + ')')) return true; return false; };
  const s = w => `[...document.querySelectorAll('.dv-s')].find(e=>e.textContent.startsWith(${JSON.stringify(w)}))`;
  const spot = w => t.js(`(()=>{const r=${s(w)}.getClientRects()[0];return [r.left+Math.min(24,r.width/2),r.top+r.height/2]})()`);
  const see = async w => { await t.js(`${s(w)}.scrollIntoView({block:'center'})`); await t.wait(80); };
  const tap = async w => { const [x, y] = await spot(w); await t.touch('touchStart', x, y); await t.wait(30); await t.touch('touchEnd'); await t.wait(120); };
  const say = w => t.js(`(b=>{b.textContent=${JSON.stringify(w)};b.dispatchEvent(new Event('input',{bubbles:true}));document.querySelector('.dv-tray .send').click()})(document.querySelector('.dv-tray .tx'))`);
  const chosen = () => t.js(`[...document.querySelectorAll('.dv-s.sel')].map(e=>e.textContent)`), words = q => t.js(`document.querySelector(${JSON.stringify(q)}).textContent`);
  const control = q => t.js(`fetch('/control?${q}').then(r=>r.json())`), source = async () => (await control('')).source, escape = () => t.js(`document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}))`);
  const still = `!document.querySelector('w.del')&&!DocumentView.current().state().writing`;
  try {
    await t.go(url, 402, 874); await t.wait(300); await t.tap('.card a[href*="document="]');
    out['a card opens it'] = await until(`document.querySelectorAll('.dv-s').length>10`); await t.wait(480);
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
    await t.tap('.dv-toast button'); out['undone'] = await until(`!document.querySelector('.dv-b.kept')`) && (await source()).includes('so push until you hear the latch.');
    await see('Someone will'); await tap('Someone will'); await say('Who answers?'); await t.wait(400); await control('delay=2.5'); await say('Make it short.'); await control('delay=0.25');
    out['two remarks at once: the first is answered'] = await until(`/until ten/.test(document.querySelector('.dv-line').textContent)`); out['and so is the second'] = await until(`/Half the words/.test(document.querySelector('.dv-line').textContent)&&document.querySelector('.dv-fold.on')&&${still}`);
    await t.tap('.dv-opt:not(.go)'); out['put back'] = await until(`!document.querySelector('.dv-fold.on')&&${s('Someone will read it before nine.')}`) && (await source()).includes('Someone will read it before nine.'); await escape(); await t.wait(400);
    await see('Say what'); await tap('Say what'); await say('Make it short.'); await until(`document.querySelector('.dv-fold.on .go')&&${still}`); await t.wait(300);
    await tap('Someone will'); await control('delay=2'); await say('Say it warmer.'); await control('delay=0.25'); await tap('Its door sticks, so'); await t.tap('.dv-opt.go'); await until(`document.querySelector('.dv-toast.on')`);
    out['keeping one leaves the other on its way'] = await until(`/New wording is ready/.test(document.querySelector('.dv-toast').textContent)`); await t.tap('.dv-toast button'); await t.wait(500); out['and shows it'] = (await chosen()).join() === 'Its door sticks in winter, so give it a good push and listen for the latch.';
    await t.tap('.dv-opt:not(.go)'); await until(`!document.querySelector('.dv-fold.on')`); await escape(); await t.wait(400);
    await see('Its door sticks, so'); await tap('Its door sticks, so'); await t.wait(300); out['a kept change can be undone later'] = await words('.dv-link') === 'Undo the change you kept'; await t.tap('.dv-link'); out['and is'] = await until(s('Say what broke')); await escape(); await t.wait(400);
    await see('Try the'); await tap('Try the'); await tap('Try the'); out['a second tap takes the paragraph'] = (await chosen()).length === 4;
    await tap('Try the'); out['a third goes back to the sentence'] = (await chosen()).length === 1;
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
    await control('live=0'); await say('Warmer.'); out['a writer that is not running'] = await until(`/can\u2019t be reached/.test(document.querySelector('.dv-mode').textContent)`);
    await t.tap('.dv-grab').catch(() => {}); await escape(); await t.wait(400); await t.tap('.dv-done'); await until(`!document.querySelector('.dv')`); await control('gone=1'); await t.tap('.card a[href*="document="]'); await until(s('Say what')); await t.wait(500); await see('Say what'); await tap('Say what');
    out['opened again, it still says so, and that nobody answers'] = await until(`/words are kept, but The keeper isn\u2019t running/.test(document.querySelector('.dv-mode').textContent)`); await control('gone=0');
    await escape(); await t.wait(300);
    await t.js(`(f=>{window.HELD=[];window.fetch=(u,o)=>HELD&&/document\\/[^/]+$/.test(u)?new Promise(r=>HELD.push(()=>r(f(u,o)))):f(u,o)})(window.fetch.bind(window))`);      // no update reaches the page for now
    await see('Then try'); await tap('Then try'); await control('live=1&edit=' + encodeURIComponent('Then try it again.|Then go home.')); await say('Shorter.');
    out['a page that is behind says so'] = await until(`/has changed/.test(document.querySelector('.dv-toast').textContent)`); out['and keeps their words'] = await words('.dv-tray .tx') === 'Shorter.'; await t.js(`(h=>{HELD=null;h.forEach(g=>g())})(HELD)`); out['and catches up'] = await until(s('Then go home.')); await t.wait(200); out['with the same sentence chosen'] = (await chosen()).join() === 'Then go home.';
    out['the notice is above the tray'] = await t.js(`document.querySelector('.dv-toast').getBoundingClientRect().bottom<=document.querySelector('.dv-tray').getBoundingClientRect().top+2`);
    if (process.env.SHOT) fs.writeFileSync(process.env.SHOT, Buffer.from((await t.send('Page.captureScreenshot', {format: 'png'})).data, 'base64'));
    await escape(); await t.wait(400); await t.tap('.dv-done'); out['done goes back to the card'] = await until(`!document.querySelector('.dv')`);
    out['no errors'] = (await t.js('ERR')).length === 0;
    const failed = Object.entries(out).filter(([, ok]) => ok !== true);
    assert.deepEqual(failed, [], JSON.stringify(out));
    console.log('PASS front page document (' + Object.keys(out).length + ' checks)');
  } finally { await t.close(); server.kill(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.kill(); });
