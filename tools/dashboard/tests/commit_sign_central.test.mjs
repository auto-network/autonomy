import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');
// auto-fkhq0.8: a Central commit_sign item opens in the Worktrees commit
// overlay (same visual), signs the frozen bytes, and decides through Central.
let dom, factory, instance, calls, diffReply, result, signed;
const PAYLOAD = 'tree abc\nparent def\nauthor A <a@x> 1 +0000\n\nFix the build\n\nLonger body.\n';
const b64 = s => Buffer.from(s, 'utf8').toString('base64');
test.beforeEach(async () => {
  dom = new JSDOM('<body></body>', { url: 'https://example.test/worktrees?attention=att-1' });
  global.window = dom.window; global.document = dom.window.document;
  global.sessionStorage = dom.window.sessionStorage;
  global.Alpine = { data: (_name, value) => { factory = value; } };
  calls = []; signed = null; result = { state: 'pending', machine_label: 'Home' };
  diffReply = { status: 200, body: { files: [{ path: 'a.py', additions: 1, deletions: 0 }], patch: 'diff --git a/a.py b/a.py\n', payload_b64: b64(PAYLOAD) } };
  global.fetch = async (url, options) => {
    url = String(url); calls.push({ url, options });
    const reply = (status, body, text) => ({ ok: status < 400, status, json: async () => body, text: async () => text ?? JSON.stringify(body) });
    if (url === '/api/attention/items/att-1') return reply(200, { review: { safe_review: {
      title: 'Sign commit', requester_label: 'auto-1', repo: 'autonomy', author: 'A <a@x>', subject: 'Fix the build',
      message_lines: ['Fix the build', '', 'Longer body.'], complete: true, machine_label: 'SJC' }, application_result: result } });
    if (url === '/api/attention/items/att-1/commit-sign-diff') return reply(diffReply.status, diffReply.body);
    if (url.startsWith('/api/sign-key?')) return reply(200, null, '-----BEGIN PGP PRIVATE KEY BLOCK-----\nx\n-----END PGP PRIVATE KEY BLOCK-----');
    if (url.endsWith('/approval-decision')) { const b = JSON.parse(options.body); return reply(200, { resolution: { outcome: b.outcome } }); }
    return reply(404, { error: 'not_found' });
  };
  await import('../static/js/pages/worktrees.js?test=' + Math.random());
  document.dispatchEvent(new window.Event('alpine:init'));
  instance = factory({});
  instance.$nextTick = fn => fn && fn();
  instance.$refs = {};
  instance._rememberedPassphrase = async () => null;
  instance._ensureOpenpgp = async () => ({
    readPrivateKey: async () => ({}),
    decryptKey: async ({ passphrase }) => { if (passphrase !== 'pw') throw new Error('wrong passphrase'); return {}; },
    createMessage: async ({ binary }) => ({ binary }),
    sign: async ({ message }) => { signed = Buffer.from(message.binary).toString('utf8'); return '-----BEGIN PGP SIGNATURE-----\nsig\n-----END PGP SIGNATURE-----'; },
  });
});
test.afterEach(() => { dom.window.close(); });
const posts = () => calls.filter(c => c.options?.method === 'POST').map(c => ({ url: c.url, body: JSON.parse(c.options.body) }));

test('the item opens the same sign overlay with the frozen commit and diff', async () => {
  await instance.openCentralCommitSign('att-1');
  const sc = instance.selectedCommit;
  assert.equal(sc.signMode, true);
  assert.equal(sc.signBlocked, '');
  assert.equal(sc.commit.subject, 'Fix the build');
  assert.equal(sc.commit.body, 'Longer body.');
  assert.equal(sc.row.repo_name, 'autonomy');
  assert.equal(sc.commit.files.length, 1);
  assert.equal(instance.showDiff, true);
});

test('Sign signs exactly the frozen bytes, asks for the key by attention id, and grants through Central', async () => {
  await instance.openCentralCommitSign('att-1');
  instance.signPassphrase = 'pw';
  assert.equal(await instance._doSign('pw'), true);
  assert.equal(signed, PAYLOAD);
  assert.ok(calls.some(c => c.url === '/api/sign-key?attention=att-1'));
  assert.deepEqual(posts(), [{ url: '/api/attention/items/att-1/approval-decision',
    body: { outcome: 'granted', decision: { signature: '-----BEGIN PGP SIGNATURE-----\nsig\n-----END PGP SIGNATURE-----' } } }]);
  assert.ok(!calls.some(c => c.url.startsWith('/api/approvals/')), 'no legacy decision');
});

test('a wrong passphrase posts nothing', async () => {
  await instance.openCentralCommitSign('att-1');
  assert.equal(await instance._doSign('nope'), false);
  assert.match(instance.signError, /wrong passphrase/);
  assert.deepEqual(posts(), []);
});

test('Decline records a Central decline and signs nothing', async () => {
  await instance.openCentralCommitSign('att-1');
  await instance.declineApproval();
  assert.deepEqual(posts(), [{ url: '/api/attention/items/att-1/approval-decision', body: { outcome: 'declined', decision: {} } }]);
  assert.equal(signed, null);
});

// Parity (operator, 2026-08-26 and 2026-10-08): wherever the session runs,
// the operator signs from here. The dashboard answers the diff from the
// session's machine; nothing in the review says "sign it there".
test('a commit from a session on another machine signs here, like a local one', async () => {
  result = { state: 'pending', machine_label: 'SJC' };
  await instance.openCentralCommitSign('att-1');
  assert.equal(instance.selectedCommit.signBlocked, '');
  assert.equal(await instance._doSign('pw'), true);
  assert.equal(signed, PAYLOAD);
  assert.deepEqual(posts().map(p => p.body.outcome), ['granted']);
});

for (const [name, reply, text] of [
  ['the session\'s machine is unreachable right now', { status: 503, body: { error: 'unreachable' } },
    /^SJC can't be reached right now/],
  ['the frozen tree is gone', { status: 410, body: { error: 'unavailable' } }, /no longer available/],
]) {
  test('Sign is blocked only when the commit cannot be shown: ' + name + '; Decline still works', async () => {
    diffReply = reply;
    result = { state: 'pending', machine_label: 'SJC' };
    await instance.openCentralCommitSign('att-1');
    assert.match(instance.selectedCommit.signBlocked, text);
    assert.doesNotMatch(instance.selectedCommit.signBlocked, /Sign this on/);
    assert.equal(await instance._doSign('pw'), false);
    assert.equal(signed, null);
    await instance.declineApproval();
    assert.deepEqual(posts().map(p => p.body.outcome), ['declined']);
  });
}

test('the page opens the item from ?attention= on load', async () => {
  instance.rows = [];
  await instance._handleDeeplink();
  assert.equal(instance.selectedCommit?.attentionId, 'att-1');
});
