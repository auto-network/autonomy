#!/usr/bin/env node
// Drive the browser's secured-layer ceremonies (secured-layer.js, the EXACT
// module the dashboard imports) against a running dashboard: ensureGeneration
// (a first secured deposit's mint), reconcileAudiences (the unlock after a
// membership change), cycleAudience (a removal's cycle) or adoptSecuredRows
// (a private group's secured adoption, auto-99oc2). Driven by the organization lifecycle test
// (tools/vault/tests/org_vault_harness.py, auto-r2lpw.13).
//
// env: AUTONOMY_VECTOR_INPUT -- JSON {mode: ensure | reconcile | cycle | adopt, base,
//        seed (hex), org, anchors: [root-anchor records], audienceId (ensure, cycle)}
// stdout: one JSON line {result, random}: the ceremony's result, and every
//   32-byte random value it drew (its class keys), for the custody check.
import { webcrypto } from 'node:crypto';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const layer = await import('../secured-layer.js');
const { hexToBytes, bytesToHex } = await import('../primitives.js');

const input = JSON.parse(process.env.AUTONOMY_VECTOR_INPUT);
const random = [];
const real = globalThis.crypto.getRandomValues.bind(globalThis.crypto);
globalThis.crypto.getRandomValues = (array) => {
  const out = real(array);
  if (out.byteLength === 32) random.push(bytesToHex(new Uint8Array(out.buffer, out.byteOffset, 32)));
  return out;
};
const fetchImpl = (url, options = {}) => fetch(input.base + url, options);
const args = { seed: hexToBytes(input.seed), org: input.org, fetchImpl };
const run = {
  ensure: () => layer.ensureGeneration({ ...args, audienceId: input.audienceId }),
  reconcile: () => layer.reconcileAudiences({ ...args, anchors: input.anchors }),
  cycle: () => layer.cycleAudience({ ...args, audienceId: input.audienceId }),
  adopt: () => layer.adoptSecuredRows({ ...args, anchors: input.anchors }),
}[input.mode];
const result = await run();
process.stdout.write(JSON.stringify({ result: result ?? null, random }) + '\n');
