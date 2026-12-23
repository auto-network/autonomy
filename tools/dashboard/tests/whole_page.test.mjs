/* A page that lost files while it loaded (templates/partials/whole-page.html). */
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
const {JSDOM} = createRequire(import.meta.url)('jsdom');
const PIECE = readFileSync(new URL('../templates/partials/whole-page.html', import.meta.url), 'utf8');

/* The page with the piece in it, its timers moved by hand, no file really fetched. */
function open({store = {}, body = '', fetch, cut = false} = {}) {
  const timers = [], reloads = [], seconds = new Set();
  const dom = new JSDOM(`<!doctype html><head>${PIECE}</head><body>${body}${cut ? '' : '<template id="page-end"></template>'}</body>`, {
    url: 'https://dash.test/welcome', runScripts: 'dangerously',
    beforeParse(w) {
      w.setTimeout = (fn, ms) => timers.push({fn, ms}); w.clearTimeout = (n) => { if (timers[n - 1]) timers[n - 1].fn = () => {}; };
      w.setInterval = (fn) => { seconds.add(fn); return fn; }; w.clearInterval = (fn) => seconds.delete(fn);
      w.performance.getEntriesByType = () => [];
      w.fetch = fetch;
      for (const [k, v] of Object.entries(store)) w.sessionStorage.setItem(k, v);
    },
  });
  const w = dom.window;
  w.__wholePage.again = () => reloads.push(1);
  const lost = (html) => { const t = w.document.createElement('template'); t.innerHTML = html; const el = w.document.importNode(t.content.firstChild, true);
    w.document.head.appendChild(el); el.dispatchEvent(new w.Event('error')); return el; };
  const run = () => { const due = timers.splice(0); due.forEach(t => t.fn()); return due.map(t => t.ms); };
  const stand = () => w.dispatchEvent(new w.Event('load'));
  const says = () => w.document.getElementById('page-incomplete');
  const pass = (n) => { while (n--) [...seconds].forEach(fn => fn()); };
  return {w, lost, run, stand, says, reloads, timers, pass};
}
const KEY = 'autonomy:page-loaded-again';

for (const [what, html] of [['script', '<script src="/static/a.js"></script>'], ['style', '<link rel="stylesheet" href="/static/a.css">'],
  ['module', '<script type="module" src="/static/m.mjs"></script>']]) {
  test(`a ${what} lost while the page loads: it is loaded again, once, two seconds later`, () => {
    const p = open();
    p.lost(html); p.lost(html);
    assert.equal(p.reloads.length, 0);
    assert.deepEqual(p.run(), [2000]);
    assert.equal(p.reloads.length, 1);
    assert.equal(p.says(), null);
  });
}

test('lost again: once more after eight seconds, then it says so, and does not go round in circles', () => {
  let kept = {}; const lose = (store) => { const p = open({store}); p.lost('<script src="/static/a.js"></script>'); return p; };
  for (const pause of [2000, 8000]) {
    const p = lose(kept);
    assert.deepEqual(p.run(), [pause]);
    assert.equal(p.reloads.length, 1); assert.equal(p.says(), null);
    kept = {[KEY]: p.w.sessionStorage.getItem(KEY)};
  }
  const p = lose(kept);
  assert.deepEqual(p.run(), []); assert.equal(p.reloads.length, 0);
  assert.match(p.says().textContent, /didn’t load completely/);
  p.says().querySelector('button').click();
  assert.equal(p.reloads.length, 1);
  const old = String(Date.now() - 61000);
  assert.deepEqual(lose({[KEY]: old + ',' + old}).run(), [2000], 'a minute later it begins anew');
});

test('where nothing can be remembered it only says so', () => {
  const p = open();
  Object.defineProperty(p.w, 'sessionStorage', {get() { throw new Error('blocked'); }});
  p.lost('<script src="/static/a.js"></script>');
  assert.deepEqual(p.run(), []); assert.ok(p.says());
});

test('a page in a frame counts for itself', () => {
  assert.match(PIECE, /w\.top === w \? '' : ':' \+ w\.location\.pathname/);
});

test('nothing typed is lost: then it only says so', () => {
  const p = open({body: '<input id="name"><input type="checkbox">'});
  p.lost('<script src="/static/a.js"></script>');
  p.w.document.getElementById('name').value = 'Alex';
  p.run();
  assert.equal(p.reloads.length, 0);
  assert.ok(p.says());
});

test('an image, an icon and a file of somebody else are no reason', () => {
  const p = open();
  for (const html of ['<img src="/static/a.png">', '<link rel="icon" href="/i.png">', '<script src="https://other.test/a.js"></script>', '<script>1</script>']) p.lost(html);
  assert.deepEqual(p.run(), []);
});

test('once the page stands, the file alone is fetched again, and who asked for it hears how that ended', () => {
  for (const ends of ['load', 'error']) {
    const p = open(); p.stand();
    const heard = [], el = p.w.document.createElement('script');
    el.src = '/static/plugin.js'; el.onload = () => heard.push('load'); el.onerror = () => heard.push('error');
    p.w.document.head.appendChild(el); el.dispatchEvent(new p.w.Event('error'));
    assert.deepEqual(heard, []);
    assert.deepEqual(p.run(), [2000]);
    const copies = p.w.document.querySelectorAll('script[src="/static/plugin.js"]');
    assert.equal(copies.length, 2);
    copies[1].dispatchEvent(new p.w.Event(ends));
    assert.deepEqual(heard, [ends]);
    assert.equal(p.reloads.length, 0);
    assert.deepEqual(p.run(), [], 'one more try, not many');
  }
});

const failing = (times, seen) => (...args) => { seen.push(args); return seen.length <= times ? Promise.reject(new TypeError('Failed to fetch')) : Promise.resolve('answer'); };

test('a read that fails is asked once more, a write never', async () => {
  let seen = [], p = open({fetch: failing(1, seen)}), answer = p.w.fetch('/api/orgs');
  await new Promise(r => setImmediate(r));
  assert.deepEqual(p.run(), [2000]);
  assert.equal(await answer, 'answer'); assert.equal(seen.length, 2);
  seen = []; p = open({fetch: failing(9, seen)}); answer = p.w.fetch('/api/orgs');
  await new Promise(r => setImmediate(r)); p.run();
  await assert.rejects(answer, /Failed to fetch/); assert.equal(seen.length, 2);
  for (const [input, init] of [['/api/x', {method: 'POST'}], ['/api/x', {method: 'delete'}], ['https://other.test/x', undefined]]) {
    seen = []; p = open({fetch: failing(9, seen)});
    await assert.rejects(p.w.fetch(input, init), /Failed to fetch/); assert.equal(seen.length, 1);
    assert.deepEqual(p.run(), []);
  }
});

test('what was stopped on purpose is not asked again', async () => {
  const seen = [], stop = new AbortController(), p = open({fetch: failing(9, seen)});
  const answer = p.w.fetch('/api/orgs', {signal: stop.signal});
  await new Promise(r => setImmediate(r));
  stop.abort();
  await assert.rejects(answer); p.run();
  assert.equal(seen.length, 1);
});

test('a page cut off before its end is loaded again, though no file failed', async () => {
  const p = open({cut: true}), whole = open(); await new Promise(r => setTimeout(r, 20));
  assert.deepEqual(p.run(), [2000]);
  assert.equal(p.reloads.length, 1);
  assert.deepEqual(whole.run(), []);
});

test('a cut-off page that stays "loading" is loaded again once nothing more is on its way', () => {
  const loading = () => { const p = open(); p.files = []; p.end = 0; p.w.eval('window.state="loading"; Object.defineProperty(document,"readyState",{get:()=>window.state})');
    p.w.performance.getEntriesByType = (kind) => (kind === 'navigation' ? [{responseEnd: p.end}] : p.files.map(name => ({name})));
    p.add = (html) => { p.w.document.head.insertAdjacentHTML('beforeend', html); }; return p; };
  let p = loading(); p.pass(20); assert.deepEqual(p.run(), []);
  p.pass(1); assert.deepEqual(p.run(), [2000]); assert.equal(p.reloads.length, 1);
  p = loading(); // slow, but still coming: an element or a file now and then
  for (let i = 0; i < 6; i++) { p.pass(19); if (i % 2) p.add('<meta>'); else p.files.push('x' + i); }
  p.w.state = 'interactive'; p.pass(40); assert.deepEqual(p.run(), []);
  p = loading(); p.end = 120; p.pass(60); // the document is whole, a file takes a minute
  assert.deepEqual(p.run(), []); assert.equal(p.says(), null);
  p = loading(); p.add('<script src="/static/a.js"></script>'); p.pass(60); // neither is whole, the file is on its way
  assert.deepEqual(p.run(), []);
  p.files.push('https://dash.test/static/a.js'); p.pass(22);
  p.add('<meta>'); assert.deepEqual(p.run(), [2000]); assert.equal(p.reloads.length, 0, 'it came on during the pause');
  p.pass(22); assert.deepEqual(p.run(), [2000]); assert.equal(p.reloads.length, 1);
});

test('every page of ours that has the piece ends with the mark', () => {
  for (const t of ['base', 'unlock', 'bootstrap']) {
    const page = readFileSync(new URL(`../templates/${t}.html`, import.meta.url), 'utf8');
    assert.match(page, /<meta charset="utf-8">\n\s*\{% include "partials\/whole-page.html" %\}/i, t);
    assert.match(page, /<template id="page-end"><\/template>\n<\/body>/, t);
  }
});

test('a part of a page that is cut off is asked for once more', async () => {
  let n = 0; const cut = {ok: true, status: 200, statusText: '', headers: {}, arrayBuffer: () => (n === 1 ? Promise.reject(new TypeError('network error')) : Promise.resolve('all of it'))};
  const p = open({fetch: () => { n += 1; return Promise.resolve(cut); }});
  p.w.Response = function (body, init) { this.body = body; this.status = init.status; };
  const answer = p.w.fetch('/pages/welcome');
  for (let i = 0; i < 4; i++) await new Promise(r => setImmediate(r));
  assert.deepEqual(p.run(), [2000]);
  assert.deepEqual([(await answer).body, n], ['all of it', 2]);
  n = 1; assert.equal(await p.w.fetch('/api/orgs'), cut, 'anything else is handed on as it comes');
});
