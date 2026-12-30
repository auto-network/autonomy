// What a person sees around the first set-up: the code page, the sign-in
// page's line about who set it up, and the red bar while sign-in is off.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { createRequire } from 'node:module';

const here = path.dirname(fileURLToPath(import.meta.url));
const require = createRequire(import.meta.url);
const { JSDOM } = require('jsdom');
const read = (...parts) => fs.readFileSync(path.join(here, '..', ...parts), 'utf8');
const settle = () => new Promise((r) => setTimeout(r, 20));
const answer = (status, body) => Promise.resolve({
  ok: status < 400, status, headers: { get: () => null }, json: () => Promise.resolve(body),
});

function codePage(hash, reply) {
  const sent = [];
  const dom = new JSDOM(read('templates', 'first-setup.html').replace('__LINE__', () => read('static', 'js', 'setup-line.js')), {
    url: 'https://192.168.1.20:8080/first-setup' + hash,
    runScripts: 'dangerously',
    beforeParse(w) {
      w.setInterval = () => 0;   // the line that watches the connection has tests of its own
      w.fetch = (url, init) => { sent.push([url, JSON.parse(init.body).code]); return reply(); };
    },
  });
  return { window: dom.window, doc: dom.window.document, where: () => dom.window.location.href, sent };
}

test("the installer's link sends its code at once and leaves the address", async () => {
  const page = codePage('#code=ABCD-EFGH-JKMN', () => new Promise(() => {}));
  assert.deepEqual(page.sent, [['/first-setup', 'ABCD-EFGH-JKMN']]);
  assert.equal(page.where(), 'https://192.168.1.20:8080/first-setup');
});

test('the link works on a page that is already open', async () => {
  const page = codePage('', () => new Promise(() => {}));
  page.window.location.hash = '#code=ABCD-EFGH-JKMN';
  await settle();
  assert.deepEqual(page.sent, [['/first-setup', 'ABCD-EFGH-JKMN']]);
  assert.equal(page.where(), 'https://192.168.1.20:8080/first-setup');
});

test('a wrong code says so and can be tried again', async () => {
  const page = codePage('#something', () => answer(403, { error: "That code isn't right, or it has run out." }));
  assert.deepEqual(page.sent, []);
  page.doc.getElementById('code').value = 'nope';
  page.doc.getElementById('form').requestSubmit();
  await settle();
  assert.match(page.doc.getElementById('error').textContent, /isn't right/);
  assert.equal(page.doc.getElementById('go').disabled, false);
});

async function signInPage(firstSetup, url) {
  const dom = new JSDOM('<!DOCTYPE html><body><div id="unlock-card"></div></body>',
    { url, runScripts: 'outside-only' });
  const w = dom.window;
  w.fetch = (address) => (String(address) === '/api/identity/status'
    ? answer(200, { personal_identity: { display_name: 'Alex' }, passkeys: [], passkeys_for_host: 0,
                    first_setup: firstSetup })
    : answer(404, {}));
  w.eval(read('static', 'js', 'unlock.js'));
  w.document.dispatchEvent(new w.Event('DOMContentLoaded'));
  await settle();
  return w.document;
}
const line = (doc) => doc.querySelector('[data-testid="unlock-first-setup"]')?.textContent;

test('the sign-in page says when and how it was set up', async () => {
  const at = new Date(new Date().getFullYear(), 11, 23, 14, 5).toISOString();
  const local = 'http://localhost/unlock', lan = 'https://192.168.1.20:8080/unlock';
  assert.equal(line(await signInPage({ at, door: 'local' }, local)),
    'Set up on 23 December, 14:05, on this computer');
  assert.equal(line(await signInPage({ at, door: 'local' }, lan)),
    'Set up on 23 December, 14:05, on the computer it runs on');
  assert.equal(line(await signInPage({ at, door: 'code' }, lan)),
    'Set up on 23 December, 14:05, with the code, from another device');
  for (const nothing of [null, { at: 'x', door: 'local' }, { at, door: 'later-kind' }]) {
    assert.equal(line(await signInPage(nothing, lan)), undefined);
  }
});

test('"Not you?" is under Trouble signing in, and says it erases everything', async () => {
  const doc = await signInPage(null, 'https://192.168.1.20:8080/unlock');
  assert.equal(doc.querySelector('[data-testid="unlock-not-you"]'), null);
  doc.getElementById('unlock-trouble-toggle').click();
  const text = doc.querySelector('[data-testid="unlock-not-you"]').textContent;
  assert.match(text, /^Not you\?This erases EVERYTHING stored on this dashboard, for good/);
  // The same commands as README's "Removing it", all of them.
  const readme = fs.readFileSync(path.join(here, '../../../README.md'), 'utf8');
  const [, commands] = readme.slice(readme.indexOf('## Removing it')).match(/```bash\n([^`]*)\n```/);
  assert.equal(doc.querySelector('[data-testid="unlock-not-you"] pre').textContent, commands);
});

async function shell(status) {
  const dom = new JSDOM('<!DOCTYPE html><body><div id="identity-indicator"></div></body>', { url: 'http://localhost/' });
  const w = dom.window;
  w.fetch = (url) => (String(url).startsWith('/api/identity/status') ? answer(200, status) : answer(404, {}));
  global.window = w; global.document = w.document; global.fetch = w.fetch;
  const file = require.resolve('../static/js/identity-indicator.js');
  delete require.cache[file];
  await require(file).refresh();
  return w.document.getElementById('auth-off-bar');
}

test('every screen says in red that sign-in is off, set up or not', async () => {
  for (const personal_identity of [null, { display_name: 'Alex' }]) {
    const bar = await shell({ personal_identity, passkeys: [], gate_disabled: true });
    assert.match(bar.textContent, /Sign-in is switched off.*Anyone who can open this address/);
    assert.equal(await shell({ personal_identity, passkeys: [], gate_disabled: false }), null);
  }
});
