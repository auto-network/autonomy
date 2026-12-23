/* A page that lost files while it loaded (templates/partials/whole-page.html). */
import test from 'node:test';
import assert from 'node:assert/strict';
import {readFileSync} from 'node:fs';
import {createRequire} from 'node:module';
const {JSDOM} = createRequire(import.meta.url)('jsdom');
const PIECE = readFileSync(new URL('../templates/partials/whole-page.html', import.meta.url), 'utf8');

/* The page with the piece in it, its timers moved by hand, no file really fetched. */
function open({store = {}, body = '', fetch} = {}) {
  const timers = [], reloads = [];
  const dom = new JSDOM(`<!doctype html><head>${PIECE}</head><body>${body}</body>`, {
    url: 'https://dash.test/welcome', runScripts: 'dangerously',
    beforeParse(w) {
      w.setTimeout = (fn, ms) => timers.push({fn, ms}); w.clearTimeout = (n) => { if (timers[n - 1]) timers[n - 1].fn = () => {}; };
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
  return {w, lost, run, stand, says, reloads, timers};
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
