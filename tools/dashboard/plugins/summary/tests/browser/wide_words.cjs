/* The words of the text box over its full width once they need a second line (behind front_page.words_wide), with real touches: the served page and
 * dictate.js in a frame over the app's real voice store. Words are put into the store as the engine does; no microphone is opened. */
'use strict';
const fs = require('fs'), path = require('path'), assert = require('assert/strict'), {open} = require('./touch.cjs');
const {server} = require('./row_page.cjs');
const ONE = 'Block them from', TWO = 'Block them from Monday on, but give', THREE = 'Block them from Monday on, but give everyone who has a drill at home a week to bring it back first.';
const LONG = (THREE + ' Tell the volunteers at the desk as well, so nobody is surprised. ').repeat(4).trim(), out = {};
(async () => {
  await new Promise(r => server.listen(0, '127.0.0.1', r));
  const t = await open('front-page-wide-words-' + process.pid), url = 'http://127.0.0.1:' + server.address().port + '/';
  const js = code => t.js(`(async()=>{const F=document.getElementById('f'),W=F.contentWindow,D=F.contentDocument,v=Alpine.store('voice'),$=s=>D.querySelector(s),say=$(window.which||'.say .ed'),wait=ms=>new Promise(r=>setTimeout(r,ms));${code}})()`);
  const mid = s => js(`const r=$(${JSON.stringify(s)}).getBoundingClientRect();return [r.left+r.width/2,r.top+r.height/2]`), tap = async s => { const [x, y] = await mid(s); await t.touch('touchStart', x, y); await t.wait(40); await t.touch('touchEnd'); await t.wait(120); };
  const go = async (w = 402, h = 874, on = true) => { await t.go(url, w, h); await t.js('localStorage.clear();0'); await t.go(url, w, h); await js(`window.row=false;window.wide=${on};Alpine.store('flags',{get:k=>k==='voice.client_enabled'||k==='front_page.words_wide'&&window.wide||k==='front_page.words_above'&&!!window.row});say.value='';await wait(1300);window.el=say.box;1`); };
  const hears = (x, ms = 320) => js(`v.setBufferText(${JSON.stringify(x)});v.captureStatus='live';v.transportStatus='flowing';await wait(${ms})`);
  const box = () => js(`const r=e=>{const q=e.getBoundingClientRect();return {l:q.left,r:q.right,t:q.top,b:q.bottom,h:q.height,w:q.width}},b=r(say),x=say.box,c=($('.stack .card')||say).getBoundingClientRect(),g=W.getSelection(),e=D.createRange();e.selectNodeContents(x);
    const l=[...e.getClientRects()].filter(q=>q.width>1),s=r(x);return {box:b,words:s,first:l.length?Math.min(...l.map(q=>q.left)):0,last:l.length?Math.max(...l.map(q=>q.right)):0,cut:x.scrollTop%24,rest:x.scrollHeight-x.scrollTop-x.clientHeight,lines:Math.round(x.scrollHeight/24),wide:say.classList.contains('wide_'),
      btn:['.pic','.mic','.send'].map(q=>r(say.querySelector(q))),gap:b.t-c.bottom,same:x===window.el&&x.isConnected&&x.parentNode===say,focus:D.activeElement===x,edit:x.contentEditable,end:g.rangeCount?(()=>{const a=g.getRangeAt(0).cloneRange();a.selectNodeContents(x);a.setStart(g.focusNode,g.focusOffset);return x.contains(g.focusNode)&&!a.toString()})():null,text:say.value,on:say.classList.contains('talking'),high:W.innerHeight}`);
  const near = (a, b) => Math.abs(a - b) < .6, stays = (a, b) => a.btn.every((x, i) => near(x.l, b.btn[i].l) && near(x.b, b.btn[i].b));
  const shot = async n => { if (process.env.SHOTS) fs.writeFileSync(path.join(process.env.SHOTS, n + '.png'), Buffer.from((await t.send('Page.captureScreenshot')).data, 'base64')); };
  const full = (name, b, a) => {
    out[name + ': the words have the width of the box, 18 from both edges'] = b.wide && near(b.first, b.box.l + 18) && b.last <= b.box.r - 17 && near(b.words.w, b.box.w) || b;
    out[name + ': the buttons stand under them, where they were'] = b.btn.every(x => x.t >= b.words.b - .6) && stays(a, b) || b;
    out[name + ': no line is cut, and the newest is seen'] = b.cut === 0 && b.rest < 2 && near(b.words.h % 24, 0) || b;
    out[name + ': the same element, all its words'] = b.same;
  };
  try {
    // off, as everybody has it
    await go(402, 874, false); await tap('.say .mic'); await hears(THREE); let b = await box(); out['switched off: as today'] = !b.wide && b.words.w < b.box.w - 100 && !(await js('return !!say.wide'));
    await tap('.say .mic');
    // dictated: one line, two, three, long, and back
    await go(); const rest = await box(); out['empty: one line'] = rest.box.h === 48 && !rest.wide;
    await tap('.say .mic'); await hears(ONE); const one = await box(); out['one line: beside the buttons, as today'] = !one.wide && one.box.h === 48 && stays(rest, one) || one;
    await hears(TWO); b = await box(); full('two lines', b, rest); out['two lines: the card ends above'] = b.gap >= 0 || b.gap; await shot('1-two');
    await hears(THREE); b = await box(); full('three', b, rest); out['three: ' + 'all its lines are seen'] = near(b.words.h, 24 * b.lines) && b.lines === 3 || b; out['three: the card ends above'] = b.gap >= 0 && b.on || b.gap; await shot('2-three');
    // a card drawn anew while they talk has a new box: it is wide in the first picture of it
    out['drawn anew: wide at once'] = await js(`const s=JSON.parse(JSON.stringify(W.SUMMARY_VIEW.state()));s.version='y';s.orgs[0].topics[0].asks[0].why='Five members have overdue drills.';W.SUMMARY_VIEW.replace(s);await new Promise(r=>W.requestAnimationFrame(r));const e=$('.say .ed');return e.classList.contains('wide_')&&e.value===${JSON.stringify(THREE)}`); await js(`window.el=$('.say .ed').box;1`);
    // on the way, 180 ms: the buttons stay, the words don't jump
    await hears(ONE); await t.wait(300); b = await box(); out['back to one line'] = !b.wide && b.box.h === 48 && stays(rest, b) || b;
    const way = await js(`const y=[],q=()=>{const e=D.createRange();e.selectNodeContents(say.box);const l=e.getClientRects();return [l[0].left,l[0].top,say.querySelector('.send').getBoundingClientRect().top,say.querySelector('.mic').getBoundingClientRect().left]};y.push(q());v.setBufferText(${JSON.stringify(TWO)});for(let i=0;i<40;i++){await new Promise(r=>W.requestAnimationFrame(r));y.push(q())}return y`);
    const steps = way.slice(1).map((x, i) => Math.hypot(x[0] - way[i][0], x[1] - way[i][1])), far = Math.hypot(way.at(-1)[0] - way[0][0], way.at(-1)[1] - way[0][1]);
    out['on the way: the first word glides there'] = far > 30 && Math.max(...steps) < far * .6 && steps.filter(x => x > .5).length >= 4 || {far, steps: steps.map(x => +x.toFixed(1))};
    out['on the way: no button moves'] = way.every(x => near(x[2], way[0][2]) && near(x[3], way[0][3]));
    // at the edge: a word more, a word less, and it doesn't go to and fro
    const edge = []; for (const x of ['Block them from Monday', 'Block them from Monday on', TWO, 'Block them from Monday on', TWO, 'Block them from Monday on']) { await hears(x, 260); edge.push((await box()).wide); }
    out['at the edge it changes at most once'] = edge.slice(1).filter((x, i) => x !== edge[i]).length <= 1 || edge;
    await hears(LONG); b = await box(); full('long', b, rest); out['long: not higher than today'] = b.box.h <= 262 && b.gap >= 0 || b; await shot('3-long');
    await js(`say.files([{name:'list.pdf',file:null,image:false,meta:{}}]);await wait(400)`); b = await box(); const strip = await js(`const s=say.querySelector('.strip').getBoundingClientRect();return {t:s.top,b:s.bottom,h:s.height}`);
    out['with a photo or a file over the words: no higher, and nothing over anything'] = strip.h > 40 && b.box.h <= 262 && strip.t >= b.box.t - .6 && b.words.t >= strip.b - .6 && b.cut === 0 && b.rest < 2 && b.gap >= 0 && stays(rest, b) || {strip, b}; await shot('8-photo'); await js(`say.files([]);await wait(400)`);
    // sent in the middle of it: the arrow is where the thumb is, every word goes, and the box is one line at once
    const [sx, sy] = await mid('.say .send'); await js(`v.setBufferText(${JSON.stringify(THREE)});return 1`); await t.touch('touchStart', sx, sy); await t.wait(40); await t.touch('touchEnd'); await t.wait(60); b = await box();
    out['sent while words came in: one line at once'] = !b.wide && b.box.h === 48 && b.text === '' && stays(rest, b) || b; await t.wait(300);
    out['sent: every word, once'] = await js(`return W.sent.length===1&&W.sent[0].text===${JSON.stringify(THREE)}`) || await js('return W.sent');
    // typed, with a keyboard over the lower half
    await go(); await t.send('Emulation.setDeviceMetricsOverride', {width: 402, height: 505, deviceScaleFactor: 1, mobile: true}); await t.wait(200); await tap('.say .tx'); const typed = await box(); out['typing: the field has the cursor'] = typed.focus;
    let kept = true, ends = true; for (const w of THREE.split(' ')) { await t.send('Input.insertText', {text: (w === 'Block' ? '' : ' ') + w}); await t.wait(30); const c = await box(); kept = kept && c.focus && c.same && c.edit === 'true'; ends = ends && c.end; }
    await t.wait(250); b = await box(); full('typed, with the keyboard', b, typed); out['typed: the cursor is never lost, and stands at the end'] = kept && ends && b.text === THREE || {kept, ends, text: b.text}; out['typed: the card ends above'] = b.gap >= -.5 || b.gap; await shot('4-keyboard-dark');
    if (process.env.SHOTS) { await js(`const s=JSON.parse(JSON.stringify(W.SUMMARY_VIEW.state()));s.look={...s.look,light:.9};W.SUMMARY_VIEW.replace(s);await wait(500)`); await shot('5-keyboard-light'); }
    // a keyboard's own dictation holds its words as a composition: the change goes on under it
    await js(`say.value='';1`); await tap('.say .tx'); for (const x of [ONE, TWO, THREE]) { await t.send('Input.imeSetComposition', {text: x, selectionStart: x.length, selectionEnd: x.length}); await t.wait(220); }
    b = await box(); out['words still being composed: wide, whole and in one piece'] = b.wide && b.text === THREE && b.focus && b.same || b; await t.send('Input.insertText', {text: THREE}); await t.wait(60); b = await box(); out['and kept once, when they are done'] = b.text === THREE && b.end || b.text;
    await t.send('Input.insertText', {text: '\n'}); await t.wait(250); b = await box(); out['an empty new line counts'] = b.lines === 4 && b.rest < 2 || b;
    // the box on an open card, and one that stands in the page and grows downwards, as in "All quiet."
    await go(); await tap('.stack .card h2'); await t.wait(900); await js(`window.which='.foot .ed';1`); await js(`window.el=say.box;1`); const f0 = await box(); await js(`say.box.focus();1`); await t.send('Input.insertText', {text: THREE}); await t.wait(300); b = await box(); full('on an open card', b, f0); out['on an open card: the cursor stays'] = b.focus && b.end; await shot('7-open');
    await js(`const d=D.createElement('div');d.className='start_ x_';d.style.cssText='position:fixed;z-index:99;left:16px;width:370px;top:200px';d.appendChild(W.SUMMARY_VIEW.editor(()=>Promise.resolve()));$('#sv').appendChild(d);window.which='.x_ .ed';await wait(1300)`); await js(`window.el=say.box;say.box.focus();1`); const s0 = await js('return say.getBoundingClientRect().top'); await t.send('Input.insertText', {text: THREE}); await t.wait(300); b = await box();
    out['in the page: wide, and its upper edge stays'] = b.wide && near(b.first, b.box.l + 18) && b.box.t === s0 && b.cut === 0 && b.focus && b.end || b; await js(`$('.x_').remove();window.which='';1`);
    // a finger on an answer holds everything until it lifts
    await go(); await tap('.say .mic'); await hears(ONE); const [ax, ay] = await mid('.stack .card .opt'); await t.touch('touchStart', ax, ay); await hears(TWO); b = await box(); out['a finger on an answer: nothing moves'] = !b.wide; await t.touch('touchMove', ax + 90, ay); await t.touch('touchCancel'); await t.wait(500); b = await box(); out['and it comes when it lifts'] = b.wide || b;
    // switched off while it is wide, and beside the row of buttons
    await js(`window.wide=false;await wait(1300)`); b = await box(); out['switched off without an update: as today, no word lost'] = !b.wide && b.text === TWO && !(await js('return say.box.style.maxHeight')) || b;
    await tap('.say .mic'); await t.wait(900); await js(`say.value='';say.box.blur();window.wide=window.row=true;await wait(1300)`); await tap('.say .mic'); await hears(THREE); out['with the row of buttons it stands aside'] = await js(`return say.classList.contains('row_')&&!say.classList.contains('wide_')&&!say.wide`);
    // the wide page
    await go(1280, 900); await js(`window.which='.wall .first .ed, .wall .ed';1`); await js(`window.el=say.box;say.box.focus();1`); const w0 = await box(); await t.send('Input.insertText', {text: LONG}); await t.wait(300); b = await box(); out['the wide page: the same'] = b.wide && near(b.first, b.box.l + 18) && b.focus && b.same && b.end && b.cut === 0 || b; await shot('6-page');
  } catch (e) { out.error = String(e && e.stack || e); }
  await t.close(); server.close();
  const bad = Object.entries(out).filter(([, v]) => v !== true);
  if (bad.length) { console.error(JSON.stringify(bad)); process.exitCode = 1; } else console.log(`PASS front page wide words (${Object.keys(out).length} checks)`);
  void assert;
})();
