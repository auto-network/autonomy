// The first page of a computer that was started with an install code it couldn't use yet (pages/welcome.js).
const { it, beforeEach } = require('node:test');
const assert = require('node:assert/strict');
const path = require('node:path');

const welcome = require(path.join(__dirname, '..', 'static', 'js', 'pages', 'welcome.js'));
let page, answers, asked, reloaded;
beforeEach(() => {
  page = welcome.welcomeApp(); asked = []; reloaded = 0; answers = [];
  page.fleetEnrollment = { status: 'asking' };
  global.fetch = async (url) => { asked.push(url); const a = answers.shift(); return { ok: !a.http, status: a.http || 200, json: async () => a }; };
  global.location = { reload() { reloaded += 1; } };
});
const say = async (answer) => { answers = [answer]; page.fleetAskedAt = 0; await page.resumeFleetEnrollment(); return page.codeWaiting; };

it('says what it waits for, and keeps asking', async () => {
  assert.equal(page.codeWaiting.title, 'Looking for your other computer.');
  assert.deepEqual(await say({ ok: true, status: 'unreachable', where: '' }), { title: 'Your other computer doesn’t answer.', line: 'Is it on? This one keeps trying.' });
  assert.equal((await say({ ok: true, status: 'unreachable', where: 'auto.network' })).title, 'auto.network doesn’t answer.');
  assert.match((await say({ ok: true, status: 'expired' })).title, /has expired/);
  assert.match((await say({ ok: true, status: 'unreadable' })).line, /Add another computer for a new one\. Then install Autonomy here again with it\.$/);
  assert.equal(asked.length, 4);
});
it('asks nobody again after a no', async () => {
  assert.match((await say({ ok: true, status: 'declined' })).title, /said no/);
  await say({ ok: true, status: 'pending' });
  assert.equal(asked.length, 1);
});
it('goes on by itself with the comparison code once somebody answers', async () => {
  assert.equal(await say({ ok: true, status: 'pending', code: 'A1B2', request_id_prefix: 'ab' }), null);
  assert.equal(page.fleetEnrollment.code, 'A1B2');
});
it('does not ask again within ten seconds', async () => {
  await say({ ok: true, status: 'unreachable', where: '' });
  await page.resumeFleetEnrollment();
  assert.equal(asked.length, 1);
});
it('becomes a new person only by that choice', async () => {
  answers = [{ http: 409 }];
  await page.setUpAsNewPerson();
  assert.ok(page.newPersonError && !reloaded && page.codeWaiting);
  answers = [{ ok: true }];
  await page.setUpAsNewPerson();
  assert.deepEqual([asked.at(-1), reloaded], ['/api/fleet/enrollment/set-aside', 1]);
});
