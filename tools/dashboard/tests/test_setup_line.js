// The line over the set-up when its dashboard doesn't answer.
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const { JSDOM } = require('jsdom');
const source = fs.readFileSync(require.resolve('../static/js/setup-line.js'), 'utf8');

function page(url, platform) {
  const dom = new JSDOM('<input id="typed">', { url: url || 'http://localhost:8080/welcome', runScripts: 'outside-only' });
  const w = dom.window, state = { there: true, now: 1000, asked: 0 };
  w.setTimeout = (f, ms) => { if (ms < 5000) setImmediate(f); return 0; };
  w.setInterval = () => 0;
  w.Date.now = () => state.now;
  if (platform) Object.defineProperty(w.navigator, 'platform', { value: platform });
  w.fetch = async (path) => { assert.equal(path, '/api/ping'); state.asked += 1; if (!state.there) throw new w.TypeError('Failed to fetch'); return { status: state.status || 200 }; };
  w.eval(source); w.AutonomyLine.start();
  return { w, state, line: w.AutonomyLine, said: () => { const b = w.document.getElementById('setup-line'); return b ? [b.querySelector('b').textContent, b.querySelector('span').textContent] : null; } };
}

test('a lost connection is said at once, and the page goes on by itself with what was typed', async () => {
  const p = page(); let went = 0;
  p.w.document.getElementById('typed').value = 'maya';
  assert.equal(await p.line.ask(), true); assert.equal(p.said(), null);
  p.state.there = false;
  assert.equal(await p.line.ask(), false);
  assert.deepEqual(p.said(), ['This page has lost its connection to Autonomy.', 'It tries again by itself.']);
  assert.ok(p.w.document.documentElement.classList.contains('line-lost'));
  p.line.whenBack(() => { went += 1; });
  p.state.there = true; await p.line.ask(); await p.line.ask();
  assert.equal(p.said(), null); assert.equal(went, 1); assert.equal(p.w.document.getElementById('typed').value, 'maya');
  assert.ok(!p.w.document.documentElement.classList.contains('line-lost'));
});

test('one request without an answer is no lost connection', async () => {
  const p = page(); const ask = p.w.fetch; let first = true;
  p.w.fetch = async (path) => { if (first) { first = false; throw new p.w.TypeError('x'); } return ask(path); };
  assert.equal(await p.line.ask(), true); assert.equal(p.said(), null);
});

test('after a minute it names the address and the one thing to do there', async () => {
  for (const [url, platform, bold, plain] of [
    ['http://localhost:8080/welcome', 'MacIntel', 'Autonomy isn’t running at localhost:8080.', 'Open Docker Desktop. Autonomy starts with it.'],
    ['http://localhost:8080/welcome', 'Linux x86_64', 'Autonomy isn’t running at localhost:8080.', 'Start Docker in a terminal: sudo systemctl start docker'],
    ['https://home.maya.example.net/welcome', 'iPhone', 'Autonomy isn’t running at home.maya.example.net.', 'Check that the computer it runs on is on.']]) {
    const p = page(url, platform); p.state.there = false;
    await p.line.ask(); p.state.now += 61000; await p.line.ask();
    assert.deepEqual(p.said(), [bold, plain]);
  }
});

test('a gateway without its dashboard is a lost connection too', async () => {
  const p = page(); p.state.status = 502; assert.equal(await p.line.ask(), false);
});

test('an error with words of its own keeps them; the browser’s own never reach the page', async () => {
  const p = page();
  assert.equal(p.line.unanswered(new Error('Choose a name first.')), '');
  assert.equal(p.line.unanswered(new p.w.TypeError('Failed to fetch')), 'That didn’t work. Try again.');
  assert.ok(p.state.asked > 0, 'it looks at once');
});
