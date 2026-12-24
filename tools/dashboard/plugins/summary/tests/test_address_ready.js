/** "Your address is ready" on the front page: where Open it leads, and what the line promises. */
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');

const page = fs.readFileSync(path.join(__dirname, '../page/summary-view.html'), 'utf8');
const from = page.indexOf(' function address_(){');
const source = page.slice(from, page.indexOf(' function addressLook_(){', from));
const AT = 'https://maya.example.net';

function line(onboarding, here = 'http://localhost:8080') {
  const p = { parts: [], append(...a) { this.parts.push(...a); }, set textContent(_v) { this.parts = []; } };
  const did = [], top = { location: { origin: here, href: '' }, AutonomyOnboarding: onboarding };
  const link_ = (text, onclick) => ({ text, onclick, className: 'link_', disabled: false });
  const run = new Function('$', 'window', 'location', 'state', 'awaited_', 'addressEnd_', 'addressLook_', 'el', 'link_', 'say', 'setInterval', 'clearInterval', source + ';address_();');
  run(() => p, { top }, top.location, { address_waiting: AT }, { live: AT, timer: 1 }, () => did.push('end'), () => {}, (_t, _c, text) => text, link_, (s) => did.push(s), () => 1, () => {});
  return { said: p.parts.filter((x) => typeof x === 'string').join(''), open: p.parts.find((x) => x.text === 'Open it'), did, top };
}
const settled = () => new Promise((r) => setImmediate(r));

test('with the link that does not sign in, the password is asked for there and may be saved', async () => {
  const { said, open, did, top } = line({ openAddress: async () => AT + '/in#once' });
  assert.equal(said, 'Your address is ready: maya.example.net. Sign in there with the same password, and let your browser save it there too. ');
  open.onclick();
  await settled();
  assert.equal(top.location.href, AT + '/in#once');
  assert.deepEqual([did, open.disabled], [[], false]);        // the line stays until this page is opened there
});

test('opened at the address itself, the line is put away', () => {
  assert.deepEqual(line({ openAddress: async () => '' }, AT).did, ['end']);
});

test('a link that cannot be made is said, and the line stays for the next tap', async () => {
  let tries = 0;
  const { open, did, top } = line({ openAddress: async () => { tries++; throw new Error('Not now.'); } });
  open.onclick(); open.onclick();
  await settled();
  assert.deepEqual([did, top.location.href, tries, open.disabled], [['Not now.'], '', 1, false]);
});

test('without that link it opens the address and promises nothing', () => {
  const { said, open, top } = line(undefined);
  assert.equal(said, 'Your address is ready: maya.example.net');
  open.onclick();
  assert.equal(top.location.href, AT);
});
