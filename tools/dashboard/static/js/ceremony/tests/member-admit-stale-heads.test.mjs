// The approver's admission is retried over fresh heads when the organization
// node refuses it as stale-heads (P0 run 13: a sync pull landed between the
// approval's answer and the submit, and the join stopped).
import assert from 'node:assert/strict';
import { test } from 'node:test';

globalThis.window = { fetch: () => Promise.reject(new Error('no network in this test')) };
await import('../../invitation-url.js');
const { admitWithFreshHeads } = await import('../node/member.mjs');

const ready = (parents) => ({ status: 'ready', admission: { parents } });

test('a stale-heads refusal is retried over the heads the next approval returns', async () => {
  const heads = [['h1'], ['h1', 'h2']];
  const submitted = [];
  const out = await admitWithFreshHeads({
    approve: async () => ready(heads.shift()),
    sign: async (r) => ({ wire: `signed over ${r.admission.parents.join(',')}` }),
    submit: async (r, signed) => {
      submitted.push(signed.wire);
      if (submitted.length === 1) throw new Error('admission submit failed with 409: {"status":"rejected","reason":"stale-heads"}');
      return { status: 'admitted' };
    },
  });
  assert.deepEqual(submitted, ['signed over h1', 'signed over h1,h2']);
  assert.equal(out.attempts, 2);
  assert.deepEqual(out.admitted, { status: 'admitted' });
});

test('any other refusal is not retried', async () => {
  let submits = 0;
  await assert.rejects(admitWithFreshHeads({
    approve: async () => ready(['h1']),
    sign: async () => ({ wire: 'w' }),
    submit: async () => { submits += 1; throw new Error('admission submit failed with 409: {"reason":"invite-exhausted"}'); },
  }), /invite-exhausted/);
  assert.equal(submits, 1);
});

test('three stale-heads refusals give up with the refusal', async () => {
  await assert.rejects(admitWithFreshHeads({
    approve: async () => ready(['h']),
    sign: async () => ({ wire: 'w' }),
    submit: async () => { throw new Error('409 stale-heads'); },
  }), /stale-heads/);
});
