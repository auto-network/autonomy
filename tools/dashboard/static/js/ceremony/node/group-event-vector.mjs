#!/usr/bin/env node
// Cross-implementation vector for the browser secret-group ceremony
// (group-event.js): run the EXACT module the Central dialog imports, so the
// record and ledger-event signatures are proven against Python's groups.py
// and ledger verification. Driven by test_private_group_ceremonies.py.
//
// env: AUTONOMY_PERSONAL_SEED_HEX — 32-byte personal root seed, hex.
//      AUTONOMY_GROUP_FROZEN — the deposit's sign_group answer, JSON.
// stdout: one JSON line, {"event": <canonical wire string>}.
import { webcrypto } from 'node:crypto';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const { signedGroupDeposit } = await import('../group-event.js');

const seed = Uint8Array.from(process.env.AUTONOMY_PERSONAL_SEED_HEX.match(/../g)
  .map((b) => parseInt(b, 16)));
const frozen = JSON.parse(process.env.AUTONOMY_GROUP_FROZEN);

const posted = await signedGroupDeposit(frozen, seed, { post: async (body) => body });
process.stdout.write(JSON.stringify(posted) + '\n');
