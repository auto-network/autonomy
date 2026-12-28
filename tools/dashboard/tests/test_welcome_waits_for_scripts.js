// A set-up button tapped before the script it needs is there (a slow
// computer, a page just read anew): the tap is kept, the button says it's
// opening, and it goes on once the script comes; if it never comes, the page
// says so. Never a tap that does nothing.
const { it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

global.window = global;
const welcome = require(path.join(__dirname, '..', 'static', 'js', 'pages', 'welcome.js'));
let page, opened;
beforeEach(() => {
  page = welcome.welcomeApp(); opened = [];
  delete global.AutonomyOnboarding; delete global.AutonomyCreateOrg;
  global.document = { getElementById: () => ({}) };   // the screen stands once opened
});
const later = (ms, f) => setTimeout(f, ms);

it('Begin at Secure your account: tap first, script afterwards, opens once', async () => {
  const tap = page.secureAccount();
  assert.equal(page.waiting, 'secure');                       // the button says Opening…
  later(300, () => { global.AutonomyOnboarding = { open: async (o) => { opened.push(o.step); } }; });
  await tap;
  assert.deepEqual(opened, [2]);
  assert.equal(page.waiting, '');
  assert.equal(page.waitError, '');
});
it('a second tap while it waits is not a second opening', async () => {
  const a = page.beginIdentity(), b = page.beginIdentity();
  later(200, () => { global.AutonomyOnboarding = { open: async (o) => { opened.push(o.step); } }; });
  await Promise.all([a, b]);
  assert.deepEqual(opened, [1]);
});
it('Create an organization waits for its screen too', async () => {
  const tap = page.createOrg();
  later(200, () => { global.AutonomyCreateOrg = { open: (o) => { opened.push(o.entry); } }; });
  await tap;
  assert.deepEqual(opened, ['standalone']);
});
it('a script that never comes: the page says so, and the button is free again', async () => {
  page.scriptWait = 400;
  await page.secureAccount();
  assert.match(page.waitError, /^Page didn’t load$/);
  assert.equal(page.waiting, '');
});
it('an opening that ends without its screen is tried once more, then said', async () => {
  let stands = false, calls = 0;
  global.document = { getElementById: () => (stands ? {} : null) };
  global.AutonomyOnboarding = { open: async () => { calls += 1; if (calls === 2) stands = true; } };
  await page.secureAccount();
  assert.equal(calls, 2);                       // once more by itself, and then it stood
  assert.equal(page.waitError, '');
  stands = false; calls = 0;
  global.AutonomyOnboarding = { open: async () => { calls += 1; } };
  await page.secureAccount();
  assert.equal(calls, 2);
  assert.match(page.waitError, /^Page didn’t load$/);
});

it('wherever the address page can say that it didn’t load, Reload stands beside it', () => {
  const html = require('node:fs').readFileSync(path.join(__dirname, '..', 'templates', 'partials', 'welcome-walk.html'), 'utf8');
  const says = html.split('x-text="reachError"').length - 1;
  assert.equal(html.split('data-testid="welcome-reach-reload"').length - 1, says);
  assert.ok(says > 0);
});
