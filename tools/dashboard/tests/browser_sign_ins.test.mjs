// One unlock signs every record; the seed is gone afterwards, however it ends
// (static/js/ceremony/browser-sign-ins.js).
import test from 'node:test';
import assert from 'node:assert/strict';
import { updateSignIns } from '../static/js/ceremony/browser-sign-ins.js';
import { derivePersonalPersona, personalGenesisId } from '../static/js/ceremony/ledger-event.js';
import { rootPubOf } from '../static/js/ceremony/persona-write.js';

const ROUTE = '/api/vault/browser-sign-ins';
const reply = (status, body) => ({ ok: status < 400, status, json: async () => body });
async function world(answers = {}) {
  const seed = new Uint8Array(32).fill(7);
  const org = await personalGenesisId(await rootPubOf(seed));
  const { publicHex } = await derivePersonalPersona(seed);
  const record = (key) => ({ org, set_id: answers.set || 'autonomy.vault.audited', schema_revision: 1, key, payload: 'sealed', publication_state: 'raw',
    deprecated: false, successor_id: null, signed_at: 1_798_000_000_000, signing_key: publicHex, witness: null });
  const calls = [];
  let known = answers.known !== false;
  const opened = { seed, signingKey: {} };
  const run = () => updateSignIns({ title: 'T', detail: 'D', agreed: answers.agreed ?? 3,
    openRoot: async (asked) => { calls.push(['unlock', asked]); return answers.cancel ? null : opened; },
    fetchImpl: async (url, { body }) => {
      body = JSON.parse(body); calls.push([url, body]);
      if (url !== ROUTE) { known = true; return reply(200, {}); }
      if (!known) return reply(409, { reason: 'signer_unknown' });
      if (body.signatures) return answers.broken ? reply(502, null) : reply(200, { done: body.signatures.length, left: 0 });
      return reply(200, { id: 'c1', sign: [record('ka'), record('kb'), record('kc')] });
    } });
  return { run, calls, opened };
}

test('one unlock, every record signed, only signatures sent', async () => {
  const w = await world();
  assert.deepEqual(await w.run(), { done: 3, left: 0 });
  assert.equal(w.calls.filter(([what]) => what === 'unlock').length, 1);
  assert.deepEqual(w.calls[0][1], { title: 'T', detail: 'D' });
  const sent = w.calls.at(-1)[1];
  assert.deepEqual(Object.keys(sent).sort(), ['id', 'signatures']);
  assert.equal(new Set(sent.signatures).size, 3);
  assert.ok(sent.signatures.every((s) => /^[0-9a-f]{128}$/.test(s)));
  assert.ok(w.opened.seed.every((b) => b === 0) && w.opened.signingKey === null);
});

test('a dashboard that does not know the person\u2019s key yet learns it once, in the same unlock', async () => {
  const w = await world({ known: false });
  assert.deepEqual(await w.run(), { done: 3, left: 0 });
  assert.deepEqual(w.calls.map(([what]) => what), ['unlock', ROUTE, '/api/identity/personal-persona', ROUTE, ROUTE]);
});

test('closed is no error, and a failure leaves no seed behind', async () => {
  const closed = await world({ cancel: true });
  assert.equal(await closed.run(), null);
  assert.equal(closed.calls.length, 1);
  const broken = await world({ broken: true });
  await assert.rejects(broken.run());
  assert.ok(broken.opened.seed.every((b) => b === 0));
});

test('no more than was agreed to is signed, and nothing of another kind', async () => {
  for (const wrong of [{ agreed: 2 }, { set: 'autonomy.identity.personal' }]) {
    const w = await world(wrong);
    await assert.rejects(w.run(), /not what was agreed to/);
    assert.ok(!w.calls.some(([, body]) => body && body.signatures) && w.opened.seed.every((b) => b === 0));
  }
});
