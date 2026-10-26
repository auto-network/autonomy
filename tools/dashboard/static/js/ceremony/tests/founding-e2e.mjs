/*
 * The whole browser founding ceremony, start to finish, over HTTP.
 *
 * Through createOrganization, the one creation path, and no passphrase: ask
 * for the organization's store, mint and seal the organization root locally
 * and submit only the sealed material, then fold the four events this client
 * signed. Every secret involved -- the personal root seed, the organization
 * root -- stays in this process.
 *
 * usage: node founding-e2e.mjs FIXTURE.json
 */
import { readFile } from 'node:fs/promises';

import {
  createOrganization,
} from '../founding.js';
import { hexToBytes } from '../primitives.js';

const fixture = JSON.parse(await readFile(process.argv[2], 'utf8'));
const base = fixture.server_url;
const wire = [];

async function trackedFetch(route, options) {
  const response = await fetch(new URL(route, base), options);
  // Every byte this client sends, recorded for the wire-absence assertion.
  wire.push({ route, sent: options.body || '', status: response.status });
  return response;
}

const personalRootSeed = hexToBytes(fixture.personal_root_seed_hex);

// The one creation path, as onboarding and the org_create approval call it:
// the store (which mints the stable id genesis binds), then unlock, seal,
// store, found, hand over the vault.
const created = await createOrganization({
  slug: fixture.org,
  type: 'shared',
  identity: { name: fixture.org, color: '#2D7DD2', type: 'shared' },
  openRoot: async () => ({ seed: personalRootSeed }),
  transport: { fetch: trackedFetch },
  now: fixture.now,
});
const founded = created.founded;

process.stdout.write(JSON.stringify({
  org_id: created.org.id,
  // createOrganization founds only a store that starts un-founded.
  founded_flag: founded === null,
  root_pub: founded.rootPub,
  sealed_org_key: founded.sealedOrgKey,
  genesis_id: founded.genesisId,
  founder_persona_pub: founded.founderPersonaPub,
  event_ids: founded.server.event_ids,
  wire,
}));
