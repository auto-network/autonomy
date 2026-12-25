/* A link to a note on Auto's page opens it over that page, as something to talk about, as every link to a note on a card does. Real touches, and the
 * documents' own server; the closed frame is auto_frame.cjs's, here a stand-in says what was tapped in it. */
'use strict';
const assert = require('assert/strict'), path = require('path'), {spawn} = require('child_process'), fs = require('fs');
const server = spawn(process.env.PYTHON || 'python3', [path.join(__dirname, 'document_server.py')], {stdio: ['ignore', 'pipe', 'inherit']});
const address = new Promise((ok, no) => { server.stdout.on('data', d => { const m = /"url": "([^"]+)"/.exec(d); if (m) ok(m[1]); }); server.on('exit', c => no(new Error('the server ended: ' + c))); });
/* that server's page has document.js and not Auto's script: it is added */
const CODE = fs.readFileSync(path.join(__dirname, '../../page/auto.js'), 'utf8') + ';0';
const A = {org: 'lib', to: {ref: 's7@alpha', label: 'Auto'}, state: 'idle', design: '11111111-2222-4333-8444-555555555555', machine: 'alpha', lines: []};
(async () => {
  const url = await address, out = {}, t = await require('./touch.cjs').open('front-page-auto-note-' + process.pid);
  const until = async (e, ms = 6000) => { for (const z = Date.now(); Date.now() - z < ms; await t.wait(50)) if (await t.js('(()=>{try{return !!(' + e + ')}catch(_){return false}})()')) return true; return false; };
  /* the app around the page says where its flame is: FLAME is what it was told last */
  const begin = async (w, h) => { await t.go(url, w, h); await until('window.SUMMARY_VIEW&&window.DocumentView'); await t.js(`window.bad=[];addEventListener('error',e=>bad.push(e.message));window.OPENED=0;window.AutoFrame={watch:()=>({close(){}}),open:(p,o)=>{OPENED++;window.WENT=o.went;p.textContent='AUTOS PAGE';return {close(){}}}};0`); await t.js(CODE); await t.js(`AutoPage.heard(${JSON.stringify(A)});AutoPage.show()`); await until('AutoPage.on()&&window.WENT'); await t.wait(300); };
  const seen = `(e=>!!e&&e.offsetHeight>0&&e.contains(document.elementFromPoint(innerWidth/2,innerHeight/2)))(document.querySelector('.dv.open'))`;
  try {
    for (const [w, h] of [[390, 844], [375, 667], [1280, 860]]) { const k = w + ': '; await begin(w, h);
      const {note} = await t.js(`fetch('/control?').then(r=>r.json())`); await t.js(`WENT('/graph/${note}')`);
      out[k + 'a link to a note opens it, whole and in front'] = await until(`document.querySelectorAll('.dv.open .dv-s').length>10`) && (await t.wait(600), await t.js(seen)) && await t.js(`location.pathname==='/'&&AutoPage.on()`);
      if (process.env.SHOT) await t.shot(process.env.SHOT + w + '.png');
      await t.js(`(b=>{b.textContent='Too long.';b.dispatchEvent(new Event('input',{bubbles:true}))})(document.querySelector('.dv-any .tx'))`);
      out[k + 'and they can say something there'] = await t.js(`(b=>!!b&&b.offsetHeight>0&&!b.disabled)(document.querySelector('.dv-any .send'))`);
      await t.tap('.dv-done'); out[k + 'Done is back on Auto\u2019s page, which stayed as it was'] = await until(`!document.querySelector('.dv')`) && await t.js(`AutoPage.on()&&OPENED===1&&document.querySelector('.au-place').offsetHeight>0&&document.querySelector('.au-place').textContent==='AUTOS PAGE'`);
      out[k + 'no error'] = (await t.js('bad')).length === 0; }
    await begin(390, 844); await t.js(`WENT('/graph/00000000-0000')`); out['a note that can\u2019t be talked about goes where the link always went'] = await until(`location.pathname==='/graph/00000000-0000'`);
    await begin(390, 844); await t.js(`WENT('/design/11111111-2222')`); out['any other page as before'] = await until(`location.pathname==='/design/11111111-2222'`);
    const bad = Object.keys(out).filter(k => !out[k]); if (bad.length) console.log('RED\n' + bad.join('\n')); assert.equal(bad.length, 0); console.log('PASS ' + Object.keys(out).length + ' checks');
  } finally { await t.close(); server.kill(); }
})().catch(e => { console.error(e.message); server.kill(); process.exit(1); });
