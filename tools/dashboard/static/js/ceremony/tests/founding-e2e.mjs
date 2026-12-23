/*
 * The whole browser founding ceremony, start to finish, over HTTP.
 *
 * Through createOrganization, the one creation path, and no passphrase: ask
 * for the organization's store, mint and seal the organization root locally
 * and submit only the sealed material, then fold the four events this client
 * signed. Then the finished organization is registered with a real registry
 * program, as a person does later by choice. Every secret involved -- the personal root seed, the organization
 * root -- stays in this process.
 *
 * usage: node founding-e2e.mjs FIXTURE.json
 */
import { readFile } from 'node:fs/promises';

import {
  createOrganization,
  registerFoundedOrganizationLater,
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
// createOrganization zeroes the seed it was given; each opening gets its own.
const openRoot = async () => ({ seed: new Uint8Array(personalRootSeed) });

// The one creation path, as onboarding and the org_create approval call it:
// the store (which mints the stable id genesis binds), then unlock, seal,
// store, found, hand over the vault.
const created = await createOrganization({
  slug: fixture.org,
  type: 'shared',
  identity: { name: fixture.org, color: '#2D7DD2', type: 'shared' },
  openRoot,
  transport: { fetch: trackedFetch },
  now: fixture.now,
});
const founded = created.founded;
const wireWhileFounding = wire.length;

// Later, by choice: the organization that exists is registered. The sign-on
// phases that publish its first member record read the session's module.
const { prepareRootMaintenance } = await import('../../network-signon.mjs');
globalThis.AutonomyNetworkSession = { _internals: { prepareRootMaintenance } };
const later = await registerFoundedOrganizationLater({
  org: fixture.org, openRoot, transport: { fetch: trackedFetch },
});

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
  wire_while_founding: wireWhileFounding,
  later_binding: later.binding,
  later_failed: later.setup.failed,
}));
