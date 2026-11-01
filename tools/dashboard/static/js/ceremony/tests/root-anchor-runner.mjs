import process from 'node:process';

import { importEd25519RootSigningKey } from '../primitives.js';
import {
  createRootAnchorEnvelope,
  mintRootGeneration,
  mintRootReachableClass,
  openRootAnchorEnvelope,
  rootGenerationSigned,
} from '../root-anchor.js';

const input = JSON.parse(await new Promise((resolve) => {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => { data += chunk; });
  process.stdin.on('end', () => resolve(data));
}));

const rootSeed = Uint8Array.from(Buffer.from(input.root_seed, 'hex'));
try {
  if (input.action === 'open') {
    const seed = await openRootAnchorEnvelope(input.anchor, rootSeed);
    try { process.stdout.write(JSON.stringify({ anchor_seed: Buffer.from(seed).toString('hex') })); }
    finally { seed.fill(0); }
  } else if (input.action === 'create') {
    const signingKey = await importEd25519RootSigningKey(rootSeed);
    const envelope = await createRootAnchorEnvelope(
      { seed: rootSeed, signingKey, rootPub: input.root_pub },
      {
        anchorId: input.anchor_id,
        displayName: input.display_name,
        createdAt: input.created_at,
        anchorSeed: Uint8Array.from(Buffer.from(input.anchor_seed, 'hex')),
      },
    );
    process.stdout.write(JSON.stringify({ anchor: envelope }));
  } else if (input.action === 'mint_class') {
    const signingKey = await importEd25519RootSigningKey(rootSeed);
    const record = await mintRootReachableClass({ signingKey }, input.anchor,
      { displayName: input.display_name, createdAt: input.created_at });
    process.stdout.write(JSON.stringify({ policy_class: record }));
  } else if (input.action === 'mint_generation') {
    const signingKey = await importEd25519RootSigningKey(rootSeed);
    const generation = await mintRootGeneration({ signingKey }, input.record, input.anchor);
    process.stdout.write(JSON.stringify({ generation }));
  } else if (input.action === 'verify') {
    const signed = await rootGenerationSigned(input.record, input.root_pub);
    process.stdout.write(JSON.stringify({ signed }));
  } else {
    throw new Error(`unknown action ${input.action}`);
  }
} finally {
  rootSeed.fill(0);
}
