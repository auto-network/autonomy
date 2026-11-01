#!/usr/bin/env node
// Cross-implementation vector for the browser secured-layer crypto
// (secured-layer.js): run the EXACT module the dashboard imports so Python's
// policy_class `organization` policy opens what it mints and extends, and it
// opens what Python mints. Driven by test_secured_layer_routes.py.
//
// env: AUTONOMY_VECTOR_MODE — mint | extend | open
//      AUTONOMY_VECTOR_INPUT — JSON:
//        mint:   {classId, frontier, recipients: [{persona, recipient}]}
//        extend: {row, me: {persona, recipientPrivateHex}, newcomers, frontier}
//        open:   {row, me: {persona, recipientPrivateHex}}
// stdout: one JSON line — the row (mint/extend) or {"class_key": hex} (open).
import { webcrypto } from 'node:crypto';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const { mintGeneration, extendGeneration, openGenerationKey } = await import('../secured-layer.js');

const mode = process.env.AUTONOMY_VECTOR_MODE;
const input = JSON.parse(process.env.AUTONOMY_VECTOR_INPUT);
let out;
if (mode === 'mint') {
  out = await mintGeneration(input);
} else if (mode === 'extend') {
  out = await extendGeneration(input.row, input.me, input.newcomers, input.frontier);
} else if (mode === 'open') {
  const key = await openGenerationKey(input.row, input.me);
  out = { class_key: Buffer.from(key).toString('hex') };
} else {
  throw new Error('unknown mode ' + mode);
}
process.stdout.write(JSON.stringify(out) + '\n');
