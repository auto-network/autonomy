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
  assert.equal(page.codeWaiting.title, 'Connecting to your other computer');
  assert.deepEqual(await say({ ok: true, status: 'unreachable', where: '' }), { title: 'Your other computer isn’t responding', line: 'Make sure it’s on' });
  assert.equal((await say({ ok: true, status: 'unreachable', where: 'auto.network' })).title, 'auto.network isn’t responding');
  assert.equal(asked.length, 2);
});
for (const [status, title] of [['expired', /expired$/], ['unreadable', /incomplete$/], ['declined', /declined$/], ['mismatch', /match$/]]) it('says how to get a new code and asks nobody again: ' + status, async () => {
  const said = await say({ ok: true, status });
  assert.ok(title.test(said.title) && said.newCode && !said.line);
  await say({ ok: true, status: 'pending' });
  assert.equal(asked.length, 1);
});
it('keeps asking about a code that is only not known right now', async () => {
  const said = await say({ ok: true, status: 'unknown' });
  assert.ok(/not accepted$/.test(said.title) && said.again === 60000 && !said.newCode && !said.line);
  page.fleetAskedAt = Date.now() - 59000; await page.resumeFleetEnrollment();
  assert.equal(asked.length, 1);
  page.fleetAskedAt = Date.now() - 61000; answers = [{ ok: true, status: 'pending', code: 'A1B2' }]; await page.resumeFleetEnrollment();
  assert.equal(page.fleetEnrollment.code, 'A1B2');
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
