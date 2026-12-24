// What Synchronization says of a first copy (plugins/fleet/page.js).
const { it } = require('node:test');
const assert = require('node:assert');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const context = vm.createContext({ window: {}, document: { addEventListener() {} }, console, Date, setInterval() {}, clearInterval() {} });
vm.runInContext(fs.readFileSync(path.join(__dirname, '../plugins/fleet/page.js'), 'utf8') + '\nglobalThis.page = fleetPage();', context);
const line = (row) => context.page.copyLine({ bytes: 48_000_000, rate: null, quiet_s: 0, share: null, left_s: null, ...row });

it('says the share, the speed and about how long', () =>
  assert.match(line({ share: 51, rate: 3_400_000, left_s: 70 }), /^51% · [\d.]+ MB\/s · about a minute left$/));
it('says only the amount and the speed when an older computer sends', () => {
  assert.match(line({ rate: 3_400_000 }), /^[^%]+ here so far · .+\/s$/);
  assert.doesNotMatch(line({ rate: 3_400_000 }), /left|%/);
});
it('says from the first full minute on that nothing new came', () => {
  assert.doesNotMatch(line({ share: 51, quiet_s: 59 }), /Nothing/);
  assert.equal(line({ share: 51, quiet_s: 60 }), '51% · Nothing new for 1 minute.');
  assert.match(line({ quiet_s: 96 }), /here so far · Nothing new for 1 minute\.$/);
});
it('stands still with its share', () =>
  assert.match(line({ share: 51, quiet_s: 430 }), /^51% · Nothing new for 7 minutes\.$/));
it('names the attachments that follow', () => {
  assert.equal(line({ attachments: 1 }), '1 attachment is still to come.');
  assert.equal(line({ attachments: 12 }), '12 attachments are still to come.');
});
it('says the time in round words', () => {
  const said = [5, 89, 200, 9.4 * 60, 9.6 * 60, 23 * 60, 54 * 60, 56 * 60, 100 * 60, 24 * 3600, 60 * 3600].map((s) => context.page.leftLabel(s));
  assert.deepEqual(said, ['about a minute left', 'about a minute left', 'about 3 minutes left', 'about 9 minutes left', 'about 10 minutes left',
    'about 25 minutes left', 'about 55 minutes left', 'about an hour left', 'about 2 hours left', 'about 24 hours left', 'more than a day left']);
});
it('names the step that is left, and nothing of a copy that can\u2019t come', () =>
  assert.equal(context.page.copyLine({ one_step: true, bytes: 848_000, quiet_s: 540, share: null }, 'Harbor Library'),
    'One step is left: your password or passkey once, then everything of Harbor Library arrives here.'));
it('leaves the step standing when the sign-in was closed or failed', async () => {
  const page = context.page; let loads = 0; page.load = async () => { loads += 1; };
  for (const [answer, after, error] of [[async () => false, 0, ''], [async () => { throw new Error('no'); }, 0, 'That didn’t work. Please try it again.'], [async () => true, 1, '']]) {
    context.window.AutonomyProfileSheet = { finishJoining: answer };
    await page.finishJoining('Harbor Library');
    assert.deepEqual([loads, page.finishError, page.finishing], [after, error, '']);
  }
});
