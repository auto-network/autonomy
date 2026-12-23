/* The text box as words over one row of buttons (OD-144, behind its flag), with real touches: the served page and dictate.js in a frame over the
 * app's real voice store. Words and the engine's states are put into the store; no microphone is opened, so nothing here is about a phone's. */
'use strict';
const fs = require('fs'), path = require('path'), assert = require('assert/strict'), {open} = require('./touch.cjs');
const {server} = require('./row_page.cjs');
const THREE = 'Block them from Monday on, but give everyone who has a drill at home a week to bring it back first.', LONG = (THREE + ' Tell the volunteers at the desk as well, so nobody is surprised on Saturday. ').repeat(4).trim(), out = {};
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const t = await open('front-page-row-' + process.pid), url = 'http://127.0.0.1:' + server.address().port + '/';
  const js = code => t.js(`(async()=>{const F=document.getElementById('f'),W=F.contentWindow,D=F.contentDocument,v=Alpine.store('voice'),$=s=>D.querySelector(s),say=$('.say .ed'),wait=ms=>new Promise(r=>setTimeout(r,ms));${code}})()`);
  const mid = s => js(`const r=$(${JSON.stringify(s)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]`), tap = async s => { const [x, y] = await mid(s); await t.touch('touchStart', x, y); await t.wait(40); await t.touch('touchEnd'); await t.wait(120); };
  const go = async () => { await t.go(url, 402, 874); await js(`Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_above'&&window.row});for(let i=0;i<60&&!say.classList.contains('row_');i++)await wait(50)`); await t.wait(300); };
  const hears = x => js(`v.setBufferText(${JSON.stringify(x)});v.captureStatus='live';v.transportStatus='flowing';await wait(320)`);
  const box = () => js(`const r=e=>{const q=e.getBoundingClientRect();return {l:q.left,r:q.right,t:q.top,b:q.bottom,h:q.height,w:q.width}},b=r(say);return {box:b,words:r(say.box),lines:(say.clip.getBoundingClientRect().height-4)/24,row:['.pic','.name_','.keys','.mic','.send'].map(s=>r(say.querySelector(s))),rest:say.box.scrollHeight-say.box.scrollTop-say.box.clientHeight,edit:say.box.contentEditable,focus:D.activeElement===say.box,on:v.micMode==='listening'&&!!v.surfaceClaim,text:say.innerText,cls:say.className}`);
  const shot = async n => { if (process.env.SHOTS) fs.writeFileSync(path.join(process.env.SHOTS, n + '.png'), Buffer.from((await t.send('Page.captureScreenshot')).data, 'base64')); };
  const nothing = async (name, on) => { for (const s of ['.say .tx', '.say .name_']) { await tap(s); const b = await box(); out[name + ': a tap on ' + s.slice(5) + ' does nothing'] = b.edit === 'false' && !b.focus && b.on === on; } };
  try {
    await js; await go(); let b = await box(); await shot('1-rest');
    out['at rest it is one row'] = b.box.h === 48 && b.row.every(x => Math.abs((x.t + x.b) / 2 - (b.box.t + b.box.b) / 2) < 1);
    out['in this order'] = b.row.every((x, i) => !i || x.l >= b.row[i - 1].r - .5) && b.row[4].r <= b.box.r + .5; out['the buttons are big enough'] = b.row.filter((x, i) => i !== 1).every(x => x.w >= 44 && x.h >= 44);
    out['the session has its name in the space'] = b.text.trim() === 'Lending desk'; await tap('.say .name_'); b = await box(); out['a tap on the row opens nothing'] = b.edit === 'false' && !b.focus && !b.on;
    // the microphone: its button, and its state in the icon alone
    await tap('.say .mic'); b = await box(); out['getting it: the icon says so, no word does'] = /waiting/.test(b.cls) && b.text.trim() === 'Lending desk' && b.box.h === 48; out['the label says it'] = await js(`return /Getting/.test(say.mic.getAttribute('aria-label'))`); await shot('2a-getting');
    await hears('Block them'); b = await box(); out['listening'] = b.on && /talking/.test(b.cls) && !/waiting/.test(b.cls) && b.text.replace(/\s+/g, ' ').replace('Clear', '').trim() === 'Block them Lending desk'; await shot('2-listening');
    await hears(THREE); b = await box(); await shot('3-three-lines');
    out['three lines, whole'] = Math.abs(b.lines - 3) < .05; out['the words have the full width, nothing beside them'] = b.words.w >= b.box.w - 1 && b.row.every(x => x.t >= b.words.b - .5);
    await nothing('listening', true); await tap('.card h2'); await js(`$('.sheet .x').click();await wait(700)`);
    await js(`v.connState='reconnecting';await wait(260)`); b = await box(); out['trouble is an icon as well'] = /trouble/.test(b.cls) && b.on && !/Reconnect/.test(b.text); await shot('2b-trouble'); await js(`v.connState='ok';await wait(260)`);
    // its size
    await hears(LONG); b = await box(); out['five lines, then it scrolls to the newest'] = Math.abs(b.lines - 5) < .05 && b.rest < 2;
    let g = await mid('.say .grip_'); await t.drag(g, [0, -150], 260, {still: true, hold: true}); const held = await box(); await t.touch('touchEnd'); await t.wait(500); b = await box(); await shot('4-large');
    out['it follows the finger'] = Math.abs(held.lines * 24 - 270) < 14; out['and stays where they leave it, in whole lines'] = b.lines >= 10 && Math.abs(b.lines - Math.round(b.lines)) < .05 && b.on; const left = b.lines;
    await hears(LONG + ' And one more.'); b = await box(); out['new words don\'t change it, and stay in view'] = b.lines === left && b.rest < 2;
    g = await mid('.say .grip_'); await t.drag(g, [0, -700], 260); await t.wait(600); b = await box(); out['never more than half the screen'] = b.lines * 24 <= 437 && b.lines >= 17;
    g = await mid('.say .grip_'); await t.drag(g, [0, 500], 260); await t.wait(600); b = await box(); out['down to one line'] = Math.abs(b.lines - 1) < .05 && b.on && b.rest < 2; await shot('5-one-line');
    g = await mid('.say .name_'); await t.drag(g, [0, -72], 260, {still: true}); await t.wait(500); b = await box(); out['the row pulls as well'] = Math.abs(b.lines - 4) < .05 && b.on;
    const p = await mid('.say .tx'); await t.drag(p, [0, 40], 200); await t.wait(300); b = await box(); out['a pull on words that scroll scrolls them'] = Math.abs(b.lines - 4) < .05 && b.rest > 20 && b.on;
    // paused: the words stay as untouchable; then the keyboard button
    await tap('.say .mic'); await t.wait(800); await nothing('paused', false);
    await tap('.say .keys'); b = await box(); out['only the keyboard button makes it editable'] = b.edit === 'true' && b.focus && !b.on; await t.send('Input.insertText', {text: ' Thanks.'}); await t.wait(60); out['at the end'] = await js(`return say.value.endsWith('Thanks.')`); await shot('6-typing');
    await tap('.say .keys'); b = await box(); out['the same button ends it'] = b.edit === 'false' && !b.focus;
    await tap('.say .keys'); await tap('.say .send'); await t.wait(200); b = await box(); out['sending ends it'] = b.edit === 'false' && !b.focus && b.box.h === 48 && await js(`return W.sent.length===1&&W.sent[0].text.endsWith('Thanks.')&&W.sent[0].to.ref==='s1@alpha'`);
    // the size is remembered; the next words grow up to it
    await go(); await tap('.say .mic'); await hears('Short'); b = await box(); out['a new message starts small'] = Math.abs(b.lines - 1) < .05; await hears(LONG); b = await box(); out['and grows to the size they left, also after a reload'] = Math.abs(b.lines - 4) < .05;
    await tap('.say .mic'); await t.wait(800);
    // nothing of the card is ever under the box (OD-143): it gives way by each new line, gliding, and its text doesn't run anew while they talk
    const N = [1, 3, 5].map(n => Array.from({length: n}, (_, i) => 'Line number ' + (i + 1)).join('\n'));
    const card = () => js(`const c=$('.stack .card').getBoundingClientRect(),b=say.getBoundingClientRect(),h=$('.stack .card h2');return {gap:b.top-c.bottom,h:c.height,title:h.getBoundingClientRect().top>=c.top-1&&h.getBoundingClientRect().height>0,size:W.getComputedStyle(h).fontSize,lines:(say.clip.getBoundingClientRect().height-4)/24,acts:[...D.querySelectorAll('.stack .card .opt')].slice(0,2).every(o=>o.getBoundingClientRect().bottom<=b.top+.5)}`);
    for (const [w, h] of [[402, 874], [375, 667]]) {
      await t.go(url, w, h); await js(`Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_above'&&window.row});localStorage.setItem('autonomy.frontPage.boxLines',5);for(let i=0;i<60&&!say.classList.contains('row_');i++)await wait(50);say.value='';await wait(300)`);
      await tap('.say .mic'); let was = await card(); const size = was.size, name = w + ' wide, ';
      for (const [i, words] of N.entries()) {
        const lines = [1, 3, 5][i]; await js(`v.captureStatus='live';v.transportStatus='flowing';v.setBufferText(${JSON.stringify(words)})`);
        const gaps = []; for (let k = 0; k < 8; k++) { gaps.push((await card()).gap); await t.wait(16); } await t.wait(320); const c = await card();
        out[name + lines + ' lines: the card ends above them'] = Math.abs(c.lines - lines) < .05 && c.gap >= 0 && c.title && c.acts || c; out[name + lines + ' lines: also on the way'] = Math.min(...gaps) >= -1 || gaps;
        out[name + lines + ' lines: its type stays'] = c.size === size; if (lines === 3) { await js(`v.setBufferText(${JSON.stringify(words + '.')})`); await t.wait(40); out[name + 'a changed word moves nothing'] = (await card()).h === c.h; } was = c;
      }
      await tap('.say .mic'); await t.wait(1000); let c = await card(); out[name + 'paused: nothing under it'] = c.gap >= 0 && c.title && c.acts || c; if (process.env.SHOTS) await shot('8-five-' + w);
      let q = await mid('.say .grip_'); await t.drag(q, [0, -60], 200, {still: true, hold: true}); c = await card(); out[name + 'pulled: the card follows the hand'] = c.gap >= -1 && c.gap < 30 || c; await t.touch('touchEnd'); await t.wait(500);
      q = await mid('.say .grip_'); await t.drag(q, [0, -600], 260); await t.wait(700); c = await card(); out[name + 'pulled large: nothing under it, the title stays'] = c.gap >= 0 && c.title && c.h >= 120 || c; await shot('9-large-' + w);
      await tap('.say .mic'); out[name + 'the first tap after a quick pull counts'] = (await box()).on; await hears(N[2]); await t.wait(250); c = await card(); out[name + 'and listening at that size'] = c.gap >= 0 && c.title || c; await tap('.say .mic'); await t.wait(800); out[name + 'and it is off again'] = !(await box()).on;
    }
    // on the overview, with the conversation between its card and the box (OD-117)
    await js(`say.value='';localStorage.setItem('autonomy.frontPage.boxLines',5);await wait(300);const s=JSON.parse(JSON.stringify(W.SUMMARY_VIEW.state())),o=s.orgs[0];o.overview={where:'The new lending rules are live.',at:'2026-12-22T21:50:00Z',note:'Two questions are open.'};o.talk={to:{ref:'s9@alpha',label:'Front desk lead'},state:'idle',seen_key:'k',seen_at:'2026-12-22T21:59:00Z',lines:[{who:'them',n:1,text:'The bench is repaired and stands in the workshop again.',more:'Robin tried it this morning.',at:'2026-12-22T21:58:00Z'}]};W.SUMMARY_VIEW.replace(s);await wait(1500);$('.topics .home').click();await wait(500)`);
    { let c = await js(`return {over:!!$('.stack .card.over'),ex:!!$('.say .ex'),name:say.querySelector('.name_').textContent,row:say.classList.contains('row_')}`); out['on the overview the row names who reads it'] = c.over && c.ex && c.row && c.name === 'Front desk lead' || c;
      const over = () => js(`const k=$('.stack .card.over').getBoundingClientRect(),x=$('.say .ex').getBoundingClientRect(),b=say.getBoundingClientRect();return {card:x.top-k.bottom,ex:b.top-x.bottom,h:k.height}`);
      await tap('.say .mic'); await hears(N[2]); await t.wait(250); c = await over(); out['its words cover neither the card nor the conversation'] = c.card >= 0 && c.ex >= 0 && c.h > 120 || c; await tap('.say .mic'); await t.wait(1000);
      const q = await mid('.say .grip_'); await t.drag(q, [0, -600], 260); await t.wait(700); c = await over(); out['nor pulled large'] = c.card >= 0 && c.ex >= 0 && c.h > 110 || c; await shot('10-overview'); await js(`say.value='';await wait(300)`); }
    // a photo takes its room from the card as well, and gives it back
    await go(); { const has = () => js(`const c=$('.stack .card').getBoundingClientRect(),b=say.getBoundingClientRect();return {gap:b.top-c.bottom,h:c.height,n:say.querySelectorAll('.strip span').length}`); await js(`say.value='';await wait(300)`); const p0 = await has();
      await js(`const d=new W.DataTransfer();d.items.add(new W.File([new Uint8Array(9)],'shed.png',{type:'image/png'}));const i=say.querySelector('input');i.files=d.files;i.dispatchEvent(new W.Event('change'));await wait(600)`); const p1 = await has(); out['a photo: the card ends above it'] = p1.n === 1 && p1.gap >= 0 && p1.h < p0.h - 50 || [p0, p1];
      await tap('.say .strip button'); await t.wait(500); const p2 = await has(); out['taken off, the card is as it was'] = p2.n === 0 && p2.h === p0.h || [p0, p2]; }
    // the app has its flags before it opens the page: the page comes up with the row in it, words kept from before included
    await js(`say.value='Kept from before';await wait(1200);F.contentWindow.location.reload();await wait(300);for(let i=0;i<60&&!F.contentWindow.SUMMARY_VIEW;i++)await wait(50);await wait(500)`);
    { const l = await js(`return {view:!!W.SUMMARY_VIEW,cards:D.querySelectorAll('.stack .card').length,row:!!say&&say.classList.contains('row_'),text:say&&say.value,gap:say&&say.getBoundingClientRect().top-$('.stack .card').getBoundingClientRect().bottom,h:say&&say.clip.getBoundingClientRect().height}`); out['opened with the flag on, the page is all there'] = l.view && l.cards > 0 && l.row && l.text === 'Kept from before' && l.gap >= 0 && l.h === 28 || l; }
    // the note about a photo that is gone has its own line over the words, and the card makes room for it
    await js(`say.value='Words';await wait(300);const l=say.querySelector('.lost_');l.textContent='The photo is not here any more, please add it again.';l.hidden=false;say.fit();await wait(400)`);
    { const l = await js(`const q=s=>say.querySelector(s).getBoundingClientRect(),n=q('.lost_'),c=q('.clip_'),m=q('.mic');return {note:n.height,over:n.bottom<=c.top+1,row:c.bottom<=m.top+1,gap:say.getBoundingClientRect().top-$('.stack .card').getBoundingClientRect().bottom}`); out['a note over the words, and nothing under it'] = l.note > 20 && l.over && l.row && l.gap >= 0 || l; await js(`say.querySelector('.lost_').hidden=true;say.value='';await wait(300)`); }
    // under a finger on an answer nothing moves; it comes when the finger is gone
    await t.go(url, 402, 874); await js(`Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_above'&&window.row});localStorage.setItem('autonomy.frontPage.boxLines',4);for(let i=0;i<60&&!say.classList.contains('row_');i++)await wait(50);say.value='';await wait(300)`); await tap('.say .mic'); await hears('One'); await t.wait(250);
    { const c0 = await card(), [x, y] = await mid('.stack .card .opt'); await t.touch('touchStart', x, y); await hears(N[1]); const c1 = await card(); out['under a finger on an answer nothing moves'] = c1.h === c0.h && c1.gap === c0.gap; await t.touch('touchCancel'); await t.wait(500); const c2 = await card(); out['then it does'] = Math.abs(c2.lines - 3) < .05 && c2.gap >= 0; await tap('.say .mic'); await t.wait(800); await js(`say.value='';await wait(300)`); }
    // an opened card has the same; and without the flag nothing changes
    await tap('.topics [data-id=b]'); await t.wait(400); await tap('.card h2'); await t.wait(800); await tap('.foot .name_'); out['the same on an opened card'] = await js(`const f=$('.foot .ed');return f.classList.contains('row_')&&f.box.contentEditable==='false'&&D.activeElement!==f.box&&f.querySelector('.name_').textContent==='Your answer'`); await shot('7-card');
    // the conversation view of a card is drawn anew while they talk, pull or type, and nothing of it is lost
    await js(`$('.sheet .x').click();await wait(700)`); await tap('.topics [data-id=c]'); await t.wait(400); await tap('.card h2'); await t.wait(800);
    const foot = code => js(`{const say=$(".ct .ed");${code}}`), again = 'W.was=$(".ct .ed");W.SUMMARY_VIEW.work("q3",{note:"n"+Math.random()});await wait(260);', now = () => foot(`return {same:W.was===say,lines:(say.clip.getBoundingClientRect().height-4)/24,on:v.micMode==='listening'&&!!v.surfaceClaim&&say.classList.contains('talking'),edit:say.box.contentEditable,focus:D.activeElement===say.box,text:say.value,rest:say.box.scrollHeight-say.box.scrollTop-say.box.clientHeight}`);
    await tap('.ct .mic'); await hears(LONG); g = await mid('.ct .grip_'); await t.drag(g, [0, -96], 260, {still: true}); await t.wait(500); const before = await now(); await js(again); let n = await now();
    out['drawn anew it keeps its size'] = before.lines > 6 && n.lines === before.lines && n.rest < 2; out['and goes on listening'] = n.on; await hears(LONG + ' More.'); out['and writes on'] = (await now()).text === LONG + ' More.';
    g = await mid('.ct .grip_'); await t.drag(g, [0, 72], 260, {still: true, hold: true}); await js(again); await t.touch('touchEnd'); await t.wait(400); n = await now(); out['in the middle of a pull: the size it had, in whole lines'] = Math.abs(n.lines - (before.lines - 3)) < .05 && n.on;
    await tap('.ct .mic'); await t.wait(800); await js(`W.slow=500`); await tap('.ct .send'); await t.wait(100); await tap('.ct .keys'); await t.wait(60); await js(`W.was=$('.ct .ed')`); await t.wait(700); n = await now();
    out['what was sent has left it'] = n.text === '' && await js(`return W.sent.filter(m=>m.text===${JSON.stringify(LONG + ' More.')}).length===1`);
    await js(`W.slow=400`); if (n.edit !== 'true') await tap('.ct .keys'); await t.send('Input.insertText', {text: 'First'}); await tap('.ct .send'); await t.wait(150); await tap('.ct .keys'); await t.wait(700); if ((await now()).edit !== 'true') await tap('.ct .keys'); await t.send('Input.insertText', {text: 'Second'}); await t.wait(60); n = await now();
    out['typing goes on in the same card'] = n.text === 'Second' && n.edit === 'true' && n.focus;
    await js(`$('.ct .ed').value='';$('.ct .ct-back').click();await wait(400)`);
    await js(`$('.foot .ed').value='';window.row=false;await wait(1300)`); out['without the flag it is today\'s box'] = await js(`const b=$('.foot .ed');return !b.classList.contains('row_')&&b.box.contentEditable==='true'&&W.getComputedStyle(b.keys).display==='none'&&b.getBoundingClientRect().height===48&&b.box.getBoundingClientRect().width>200&&W.getComputedStyle(b.box).padding==='12px 0px 12px 6px'`);
    // the app's capsule: out of the way at rest, never while it listens or holds words, and back on the session's page
    const seen = () => js(`await wait(60);const c=document.querySelector('.voice-capsule');return !!c.getClientRects().length`);
    const arrive = (mic, words) => js(`if(window.back)back();document.body.classList.remove('front-page');window.row=true;Alpine.store('flags',Alpine.reactive({row:true,get(k){return k==='voice.client_enabled'||k==='front_page.words_above'&&this.row}}));if(v.boundSessionId)v.endSession();v.bindSession('mine');v.setMicMode(${JSON.stringify(mic)});v.setBufferText(${JSON.stringify(words)});await wait(60)`);
    const enter = () => js(`document.body.classList.add('front-page');window.back=_quietCapsuleOnFrontPage()`), leave = () => js(`back();window.back=null;document.body.classList.remove('front-page')`);
    await arrive('muted', ''); out['on a session page the capsule is there'] = await seen(); await enter(); out['at rest it is out of the way'] = !await seen();
    out['and nothing of it was touched'] = await js(`return v.boundSessionId==='mine'&&v.micMode==='muted'&&!v.surfaceClaim`); await leave(); out['it is back on the session page'] = await seen();
    await arrive('listening', ''); await enter(); out['arriving while it listens it stays'] = await seen() && await js(`return v.micMode==='listening'`); await js(`v.setMicMode('muted')`); out['until it is off'] = !await seen();
    await arrive('muted', 'not sent yet'); await enter(); out['arriving with words it stays'] = await seen(); await leave(); out['words and all on the session page'] = await seen() && await js(`return v.bufferText==='not sent yet'`);
    await enter(); await js(`v.setBufferText('')`); out['until it is empty'] = !await seen(); await js(`Alpine.store('flags').row=false`); out['with the flag off it is as today'] = await seen(); await leave();
    // on a big screen a card that changes gets a new box: the same words, size and microphone, and typing goes on
    await t.go(url, 1440, 900); await js(`window.row=true;Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_above'&&window.row});for(let i=0;i<60&&!$('.big[data-id=q3] .ed.row_');i++)await wait(50);$('.big[data-id=q3]').scrollIntoView();await wait(900)`);
    const big = code => js(`{const e=$('.big[data-id=q3] .ed');${code}}`), look = () => big(`return {same:W.was===e,on:v.micMode==='listening'&&!!v.surfaceClaim&&e.classList.contains('talking'),text:e.value,h:e.clip.getBoundingClientRect().height,edit:e.box.contentEditable,focus:D.activeElement===e.box,rest:e.box.scrollHeight-e.box.scrollTop-e.box.clientHeight}`);
    await big(`e.mic.click();await wait(100)`); await hears(LONG); const b0 = await look(); await big(`W.was=e;W.SUMMARY_VIEW.work('q3',{note:'again'});await wait(400)`); const b1 = await look();
    out['big screen: a new box takes over words, size and microphone'] = !b1.same && b1.on && b1.text === LONG && b1.h === b0.h && b1.h > 24 && b1.rest < 2 || [b0, b1]; await hears(LONG + ' More.'); out['big screen: and the next words'] = (await look()).text === LONG + ' More.'; await big(`e.mic.click();await wait(900);e.value=''`);
    // with the flag off from the start there is nothing of the row: no element, and the text field stands where it always did
    await t.go(url, 402, 874); await js(`window.row=false;Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_above'&&window.row});for(let i=0;i<60&&!say.classList.contains('can-talk');i++)await wait(50);await wait(1200)`);
    out['with the flag off nothing of the row exists'] = await js(`return !D.querySelector('.clip_,.grip_,.name_,.keys,.clr_,.row_,.fitted')&&say.box.parentNode===say&&!say.keys&&!say.clip`);
    await js(`say.box.focus();window.row=true;await wait(1300)`); out['switched on while they type, it waits'] = await js(`return !say.classList.contains('row_')&&D.activeElement===say.box&&!say.clip`); await js(`say.box.blur();await wait(1300)`); out['and comes when they are done'] = await js(`return say.classList.contains('row_')&&!!say.clip&&say.getBoundingClientRect().height===48`);
    const failed = Object.entries(out).filter(([, ok]) => ok !== true); assert.deepEqual(failed, [], JSON.stringify(failed)); console.log('PASS front page row (' + Object.keys(out).length + ' checks)');
  } catch (e) { console.error(JSON.stringify(Object.entries(out).filter(([, ok]) => ok !== true))); throw e; } finally { await t.close(); server.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; server.close(); });
