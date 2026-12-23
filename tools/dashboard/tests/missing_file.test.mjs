// A picture or file another computer has named and that hasn't come here yet:
// its place says what it is and why it isn't there, never a broken picture.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const script = name => readFileSync(new URL('../static/js/' + name, import.meta.url), 'utf8');
const settle = () => new Promise(done => setTimeout(done, 20));

// The page's markdown directive, drawing `html` with `replies` from the server.
async function drawn(t, html, replies) {
  const dom = new JSDOM('<body><div id="note"></div></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  const w = dom.window;
  let directive;
  w.Alpine = { directive: (name, fn) => { directive = fn; } };
  w.marked = { parse: text => text, use() {}, setOptions() {} };
  w.DOMPurify = { sanitize: text => text, addHook() {} };
  w.hljs = { highlightElement() {} };
  w.fetch = async url => {
    const [status, body] = replies[new URL(url, 'https://example.test').pathname] || [404, { error: 'not found' }];
    return { ok: status < 400, status, json: async () => body };
  };
  w.eval(script('markdown.js'));
  w.document.dispatchEvent(new w.Event('alpine:init'));
  const note = w.document.getElementById('note');
  directive(note, { expression: '', modifiers: ['attachments'] }, { effect: fn => fn(), evaluate: () => html });
  note.querySelectorAll('img').forEach(img => img.dispatchEvent(new w.Event('error')));
  await settle();
  return note;
}
const placed = note => [...note.querySelectorAll('[data-testid=missing-file]')].map(box => [...box.children].map(line => line.textContent));
const waiting = (filename, size_bytes, needs_direct = false) => ({ filename, size_bytes, needs_direct });

test('a picture on its way has its name, its size and that it comes by itself', async t => {
  const note = await drawn(t, '<img src="/api/attachment/aa" alt="The battery">', {
    '/api/attachment/aa': [404, { error: 'attachment not found', waiting: waiting('battery.png', 310000) }],
  });
  assert.equal(note.querySelector('img'), null);
  assert.deepEqual(placed(note), [['The battery', '303 KB · not on this computer yet. It comes by itself.']]);
});

test('a large file says what it waits for', async t => {
  const note = await drawn(t, '![[dddd5555-666]]', {
    '/api/resolve/dddd5555-666': [404, { error: 'not found', waiting: waiting('film.mp4', 20 * 1024 * 1024, true) }],
  });
  assert.deepEqual(placed(note), [['film.mp4',
    '20 MB · not on this computer yet. It’s large, so it comes once the two computers can reach each other directly.']]);
});

test('of a picture nobody knows it promises nothing', async t => {
  const note = await drawn(t, '<img src="/api/attachment/bb" alt="Old photo">', {});
  assert.deepEqual(placed(note), [['Old photo', 'This file isn’t on this computer.']]);
});

test('a name is text, whatever it holds', async t => {
  const note = await drawn(t, '![[dddd5555-666]]', {
    '/api/resolve/dddd5555-666': [404, { waiting: waiting('<img src=x onerror=alert(1)>.png', 10) }],
  });
  assert.equal(note.querySelector('img'), null);
  assert.equal(placed(note)[0][0], '<img src=x onerror=alert(1)>.png');
});

test("a member's photo that isn't here leaves the letter", t => {
  const dom = new JSDOM('<body></body>', { url: 'https://example.test', runScripts: 'outside-only' });
  t.after(() => dom.window.close());
  dom.window.AutonomyOrgSettings = { register() {} };
  dom.window.eval(script('org-membership.js'));
  const doc = dom.window.document;
  doc.body.innerHTML = '<span class="mem-avatar online" data-initial="S" data-color="#123456"><img src="/api/attachment/aa" alt=""></span>';
  doc.querySelector('img').dispatchEvent(new dom.window.Event('error'));
  assert.equal(doc.querySelector('.mem-avatar').innerHTML, 'S');
  assert.equal(doc.querySelector('.mem-avatar').style.background, 'rgb(18, 52, 86)');
});
