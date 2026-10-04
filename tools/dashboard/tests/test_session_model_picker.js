const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');
const source = fs.readFileSync(path.join(__dirname, '../static/js/lib/session-model-picker.js'), 'utf8');
const option = {label: 'Haiku', argument: 'haiku', command: '/model', model: 'claude-haiku-4-5-20251001'};
function setup(send) {
  const calls = [], store = {isLive: true, activityState: 'idle', model: 'claude-opus-4-8'};
  const window = {getSessionStore: () => store};
  const fetch = async (url, args) => {
    calls.push({url, args});
    if (!args.method) return {ok: true, json: async () => ({models: [option], efforts: [{label: 'Low', argument: 'low', command: '/effort'}, {label: 'High', argument: 'high', command: '/effort'}]})};
    return send ? send() : {ok: true, json: async () => ({ok: true})};
  };
  vm.runInNewContext(source, {window, fetch, setTimeout, CustomEvent: class {}});
  const picker = window.sessionModelPicker();
  picker.$refs = {dialog: {showModal() {}, close() {}}};
  const row = {session_id: 'test-session', is_live: true, harness: 'claude', model: store.model};
  return {picker, row, store, calls};
}
test('send success stays pending until the observed model confirms it', async () => {
  const {picker, row, store, calls} = setup();
  await picker.open(row);
  await picker.choose(option);
  assert.match(picker.message, /awaiting model confirmation/);
  store.model = 'claude-sonnet-4-6'; picker.observe();
  assert.ok(picker.pending);
  store.model = option.model; picker.observe();
  assert.equal(picker.pending, null);
  assert.match(picker.message, /Confirmed/);
  assert.deepEqual(JSON.parse(calls[1].args.body), {tmux_session: 'test-session', message: '/model haiku'});
});
test('HTTP failures are visible and never confirmed', async () => {
  const {picker, row} = setup(() => ({ok: false, json: async () => ({error: 'Session not found'})}));
  await picker.open(row); await picker.choose(option);
  assert.equal(picker.error, 'Session not found');
  assert.equal(picker.pending, null);
  assert.equal(picker.sending, false);
});
test('double click does not send twice', async () => {
  let resolve;
  const {picker, row, calls} = setup(() => new Promise(r => {resolve = r;}));
  await picker.open(row);
  const first = picker.choose(option);
  await picker.choose(option);
  assert.equal(calls.filter(c => c.args.method).length, 1);
  resolve({ok: true, json: async () => ({ok: true})}); await first;
});
test('busy sessions do not get blind input', async () => {
  const {picker, row, store, calls} = setup();
  await picker.open(row);
  store.activityState = 'thinking'; await picker.choose(option);
  assert.match(picker.error, /Wait for the session/);
  assert.equal(calls.filter(c => c.args.method).length, 0);
});
test('a choice that asks to confirm is answered with its Settings key (Fable)', async () => {
  const {picker, row, calls} = setup();
  await picker.open(row);
  await picker.choose({label: 'Fable', argument: 'fable', command: '/model', model: 'claude-fable-5-1', confirm_key: '1'});
  const sent = calls.filter(c => c.args.method).map(c => JSON.parse(c.args.body).message);
  assert.deepEqual(sent, ['/model fable', '1']);
  assert.match(picker.message, /awaiting model confirmation/);
});
test('effort is sent as one typed command and confirmed from harness state', async () => {
  const high = {label: 'High', argument: 'high', command: '/effort'};
  const {picker, row, store, calls} = setup();
  await picker.open(row);
  assert.deepEqual(picker.efforts.map(e => e.argument), ['low', 'high']);
  assert.equal(picker.observedEffort, '');
  await picker.choose(high);
  assert.equal(JSON.parse(calls[1].args.body).message, '/effort high');
  assert.ok(picker.pending);
  store.harnessState = {effort: 'high'}; picker.observe();
  assert.equal(picker.pending, null);
  assert.match(picker.message, /Confirmed: High effort/);
  assert.equal(picker.matches(high), true);
  assert.equal(picker.matches({...high, argument: 'low'}), false);
});
test('remote identity is retained in the existing send contract', async () => {
  const {picker, row, calls} = setup();
  row.machine = 'SJC'; row.machine_pub = 'machine-public-key';
  await picker.open(row); await picker.choose(option);
  assert.equal(JSON.parse(calls[1].args.body).tmux_session, 'test-session@machine-public-key');
});
test('closing a pending request prevents late results from replacing another selection', async () => {
  let resolve;
  const {picker, row} = setup(() => new Promise(r => {resolve = r;}));
  await picker.open(row); const pending = picker.choose(option);
  picker.close(); await picker.open({...row, session_id: 'other-session'});
  resolve({ok: true, json: async () => ({ok: true})}); await pending;
  assert.equal(picker.pending, null);
  assert.equal(picker.message, '');
});
test('Claude aliases match the actual installed model version', async () => {
  const {picker, row, store} = setup(); await picker.open(row);
  store.model = 'claude-opus-5-5';
  assert.equal(picker.matches({argument: 'opus', model: 'claude-opus-4-8'}), true);
  assert.equal(picker.matches(option), false);
});
