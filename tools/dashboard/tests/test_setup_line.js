// The line over the set-up when its dashboard doesn't answer.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { JSDOM } = require('jsdom');
const source = fs.readFileSync(require.resolve('../static/js/setup-line.js'), 'utf8');

function page(url, platform) {
  const dom = new JSDOM('<input id="typed">', { url: url || 'http://localhost:8080/welcome', runScripts: 'outside-only' });
  const w = dom.window, state = { there: true, now: 1000, asked: 0 }, every = {};
  w.setTimeout = (f, ms) => { if (ms < 5000) setImmediate(f); return 0; };
  w.setInterval = (f, ms) => { every[ms] = f; return ms; };
  w.clearInterval = (ms) => { delete every[ms]; };
  w.Date.now = () => state.now;
  if (platform) Object.defineProperty(w.navigator, 'platform', { value: platform });
  w.fetch = async (path) => { assert.equal(path, '/api/ping'); state.asked += 1; if (!state.there) throw new w.TypeError('Failed to fetch'); return { status: state.status || 200 }; };
  w.eval(source); w.AutonomyLine.start();
  const box = () => w.document.getElementById('setup-line');
  return { w, state, line: w.AutonomyLine, second: () => every[1000](), button: () => box().querySelector('button'),
    said: () => (box() ? [...box().querySelectorAll('b, span')].map((e) => e.textContent).filter(Boolean) : null) };
}
const settle = () => new Promise((r) => setTimeout(r, 20));

test('a lost connection: the state, real seconds, a button, and nothing once it is back', async () => {
  const p = page(); let went = 0;
  p.w.document.getElementById('typed').value = 'maya';
  assert.equal(await p.line.ask(), true); assert.equal(p.said(), null);
  p.state.there = false;
  assert.equal(await p.line.ask(), false);
  assert.deepEqual(p.said(), ['Connection lost', 'Retrying in 5 seconds']); assert.equal(p.button().textContent, 'Retry now');
  for (const n of ['4 seconds', '3 seconds', '2 seconds', '1 second']) { p.second(); assert.deepEqual(p.said(), ['Connection lost', 'Retrying in ' + n]); }
  const before = p.state.asked; p.second();
  assert.deepEqual(p.said(), ['Connection lost', 'Reconnecting…']); assert.equal(p.button().disabled, true); assert.ok(p.state.asked > before);
  await settle(); assert.deepEqual(p.said(), ['Connection lost', 'Retrying in 5 seconds']);
  assert.ok(p.w.document.documentElement.classList.contains('line-lost'));
  p.line.whenBack(() => { went += 1; });
  p.state.there = true; p.button().click(); await settle(); await p.line.ask();
  assert.equal(p.said(), null); assert.equal(went, 1); assert.equal(p.w.document.getElementById('typed').value, 'maya');
  assert.ok(!p.w.document.documentElement.classList.contains('line-lost'));
});

test('one request without an answer is no lost connection', async () => {
  const p = page(); const ask = p.w.fetch; let first = true;
  p.w.fetch = async (path) => { if (first) { first = false; throw new p.w.TypeError('x'); } return ask(path); };
  assert.equal(await p.line.ask(), true); assert.equal(p.said(), null);
});

test('after a minute: the one step for this system', async () => {
  for (const [url, platform, title, step] of [
    ['http://localhost:8080/welcome', 'MacIntel', 'Autonomy isn’t running', 'Open Docker Desktop'],
    ['http://localhost:8080/welcome', 'Linux x86_64', 'Autonomy isn’t running', 'Run: sudo systemctl start docker'],
    ['https://home.maya.example.net/welcome', 'iPhone', 'Dashboard offline', 'Turn on the computer Autonomy runs on']]) {
    const p = page(url, platform); p.state.there = false;
    await p.line.ask(); p.state.now += 61000; await p.line.ask();
    assert.deepEqual(p.said(), [title, step, 'Retrying in 5 seconds']);
  }
});

test('a gateway without its dashboard is a lost connection too', async () => {
  const p = page(); p.state.status = 502; assert.equal(await p.line.ask(), false);
});

test('an error with words of its own keeps them; the browser’s own never reach the page', async () => {
  const p = page();
  assert.equal(p.line.unanswered(new Error('Name taken')), '');
  assert.equal(p.line.unanswered(new p.w.TypeError('Failed to fetch')), 'Couldn’t connect');
  assert.ok(p.state.asked > 0, 'it looks at once');
});

test('on a page of the set-up the app’s own bar about a restart stays away', () => {
  const html = fs.readFileSync(require.resolve('../templates/base.html'), 'utf8');
  const rule = html.split('\n').find((l) => /body\.front-page \.sse-banner/.test(l));
  assert.match(rule, /body:has\(\[data-testid="welcome"\]\) \.sse-banner \{ display: none !important; \}/);
});
