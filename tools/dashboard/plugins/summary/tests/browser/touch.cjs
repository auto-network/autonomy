/* Real touches for the browser tests: the page's events and the browser's own scrolling, over the DevTools protocol. */
'use strict';
const run = require('util').promisify(require('child_process').execFile);
exports.open = async function (session) {
  const browser = async (...a) => (await run('agent-browser', ['--session', session, ...a], {timeout: 40000, maxBuffer: 2e6})).stdout;
  let ws, n = 0, id; const waiting = new Map();
  const send = (method, params = {}, sessionId = id) => new Promise((ok, no) => { const i = ++n, late = setTimeout(() => no(new Error('no reply in 8 s: ' + method + ' ' + JSON.stringify(params).slice(0, 160))), 8000); waiting.set(i, [v => { clearTimeout(late); ok(v); }, e => { clearTimeout(late); no(e); }]); ws.send(JSON.stringify({id: i, method, params, ...(sessionId ? {sessionId} : {})})); });
  const t = {
    wait: ms => new Promise(r => setTimeout(r, ms)), send,
    async go(url, w, h) {
      if (!ws) {
        await browser('open', '--new', 'about:blank');
        ws = new WebSocket((await browser('get', 'cdp-url')).trim());
        await new Promise((ok, no) => { ws.onopen = ok; ws.onerror = no; });
        ws.onmessage = m => { const d = JSON.parse(m.data), p = waiting.get(d.id); if (p) { waiting.delete(d.id); d.error ? p[1](new Error(d.error.message)) : p[0](d.result); } };
        const {targetInfos} = await send('Target.getTargets', {}, '');
        ({sessionId: id} = await send('Target.attachToTarget', {targetId: targetInfos.find(x => x.type === 'page').targetId, flatten: true}, ''));
      }
      const phone = w < 900;
      await send('Emulation.setDeviceMetricsOverride', {width: w, height: h, deviceScaleFactor: 1, mobile: phone});
      await send('Emulation.setTouchEmulationEnabled', {enabled: phone, maxTouchPoints: 5});
      await send('Page.navigate', {url});
      for (let i = 0; i < 80 && !(await t.js('!!window.SUMMARY_VIEW').catch(() => false)); i++) await t.wait(50);
      await send('Page.bringToFront');         // a touch sent before the page has drawn is never answered
      await t.js(`document.fonts.ready.then(()=>new Promise(r=>requestAnimationFrame(()=>requestAnimationFrame(()=>requestAnimationFrame(r)))))`); await t.wait(150);
    },
    async js(expression) {
      const r = await send('Runtime.evaluate', {expression, awaitPromise: true, returnByValue: true});
      if (r.exceptionDetails) throw new Error(JSON.stringify(r.exceptionDetails.exception || r.exceptionDetails));
      return r.result.value;
    },
    at: s => t.js(`(()=>{const r=document.querySelector(${JSON.stringify(s)}).getBoundingClientRect();return [Math.min(innerWidth-8,Math.max(8,r.left+Math.min(r.width/2,20))),r.top+r.height/2]})()`),
    touch: (type, x, y, at) => send('Input.dispatchTouchEvent', {type, ...(at ? {timestamp: at / 1000} : {}), touchPoints: type === 'touchEnd' || type === 'touchCancel' ? [] : [{x, y}]}),
    /* from one point to another in *ms*, a move every 16 ms; hold: the finger stays down */
    async drag([x, y], [dx, dy], ms, {hold, still} = {}) {
      const steps = Math.max(2, Math.round(ms / 16)), t0 = Date.now(); await t.touch('touchStart', x, y, t0);
      for (let i = 1; i <= steps; i++) { await t.touch('touchMove', x + dx * i / steps, y + dy * i / steps, t0 + i * 16); await t.wait(Math.max(0, t0 + i * 16 - Date.now())); }
      if (still) for (let i = 0; i < 8; i++) { await t.touch('touchMove', x + dx, y + dy); await t.wait(16); }
      if (!hold) await t.touch('touchEnd', 0, 0, still ? 0 : t0 + steps * 16 + 4);
    },
    async tap(s) { const [x, y] = await t.at(s); await t.touch('touchStart', x, y); await t.wait(30); await t.touch('touchEnd'); },
    async shot(file) { require('fs').writeFileSync(file, Buffer.from((await send('Page.captureScreenshot', {format: 'png'})).data, 'base64')); },
    async close() { try { ws && ws.close(); await browser('close'); } catch (_) {} },
  };
  return t;
};
