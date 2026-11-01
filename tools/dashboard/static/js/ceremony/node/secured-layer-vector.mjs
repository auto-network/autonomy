#!/usr/bin/env node
// Cross-implementation vector for the browser secured-layer crypto
// (secured-layer.js): run the EXACT module the dashboard imports so Python's
// policy_class `organization` policy opens what it mints and extends.
// Driven by test_secured_layer_routes.py.
//
// env: AUTONOMY_VECTOR_MODE — mint | extend
//      AUTONOMY_VECTOR_INPUT — JSON:
//        mint:   {classId, frontier, recipients: [{persona, recipient}]}
//        extend: {row, me: {persona, anchorSeedHex}, recipients, frontier}
// stdout: one JSON line, the row.
import { webcrypto } from 'node:crypto';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const { mintGeneration, extendGeneration } = await import('../secured-layer.js');

const input = JSON.parse(process.env.AUTONOMY_VECTOR_INPUT);
const out = process.env.AUTONOMY_VECTOR_MODE === 'mint'
  ? await mintGeneration(input)
  : await extendGeneration(input.row, input.me, input.recipients, input.frontier);
process.stdout.write(JSON.stringify(out) + '\n');
