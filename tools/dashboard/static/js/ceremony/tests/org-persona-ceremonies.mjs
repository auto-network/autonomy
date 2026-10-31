/* Drive the first-credential ceremonies against a recording fake dashboard.
 *
 * Input (stdin JSON) {action, ...}; output (stdout JSON) the ceremony result
 * plus every request the ceremony sent, so the Python test can fold the
 * events into a real ledger and check matrix row S10 over the requests.
 *
 *   found: founding.js foundExistingOrganizationShell, end to end.
 *   join:  join/ceremony.js makeRootCeremony -> claim.js mintMemberClaim.
 */
import process from 'node:process';

import { foundExistingOrganizationShell } from '../founding.js';
import { eventId } from '../ledger-event.js';
import { hexToBytes, importEd25519RootSigningKey } from '../primitives.js';
import { sealToEncapsulationKey } from '../sealing.js';
import { deriveAuditedRecipient } from '../vault-unlock.js';
import {
  defaultEnsureOrgPersonaAnchor,
  makeRootCeremony,
} from '../../join/ceremony.js';

const input = JSON.parse(await new Promise((resolve) => {
  let data = '';
  process.stdin.setEncoding('utf8');
  process.stdin.on('data', (chunk) => { data += chunk; });
  process.stdin.on('end', () => resolve(data));
}));

function reply(status, value) {
  const text = JSON.stringify(value);
  return {
    status,
    ok: status >= 200 && status < 300,
    async json() { return JSON.parse(text); },
    async text() { return text; },
  };
}

async function openedRoot(rootSeedHex, rootPub) {
  const seed = hexToBytes(rootSeedHex);
  return { seed, signingKey: await importEd25519RootSigningKey(seed), rootPub };
}

const requests = [];
function record(url, options = {}) {
  requests.push({ method: options.method || 'GET', url: String(url), body: options.body || null });
}

if (input.action === 'found') {
  const audited = await deriveAuditedRecipient(hexToBytes(input.root_seed_hex));
  const preparation = {
    vault: {
      root_pub: input.root_pub,
      inventory: { anchors: [], classes: [], org_persona_anchors: [] },
    },
    organizations: [],
  };
  const sealed = await sealToEncapsulationKey(
    new TextEncoder().encode(JSON.stringify(preparation)),
    audited.publicKeyHex, 'autonomy/identity/sign-in-preparation/v1',
  );
  const transport = {
    async fetch(url, options = {}) {
      record(url, options);
      const method = options.method || 'GET';
      if (url === '/api/identity/unlock/preparation') {
        return reply(200, { sealed: Buffer.from(sealed).toString('hex') });
      }
      if (method === 'POST' && url === '/api/network/org-key/sealed') return reply(200, { ok: true });
      if (method === 'POST' && url === '/api/identity/vault-anchors') {
        return reply(201, { anchor: JSON.parse(options.body).anchor });
      }
      if (method === 'POST' && url === '/api/network/ledger/found') {
        const events = JSON.parse(options.body).events.map((wire) => JSON.parse(wire));
        const ids = [];
        for (const event of events) ids.push(await eventId(event));
        return reply(200, { ok: true, genesis_id: ids[0], event_ids: ids });
      }
      if (method === 'POST' && url.endsWith('/classes')) return reply(201, { policy_class: {} });
      if (method === 'POST' && url === '/api/identity/unlock/vault-keys') {
        return reply(200, {
          organization_recovery: { [input.org]: { ok: true } },
          organization_delegates: { [input.org]: { ok: true } },
        });
      }
      // Registration and later set-up are reported, not thrown.
      return reply(503, { error: 'not served by this fake' });
    },
  };
  const result = await foundExistingOrganizationShell({
    org: input.org,
    orgId: input.org_id,
    storageDelegatePolicy: { ttl_ms: 3_600_000, remint_below_ms: 0 },
    openRoot: async () => openedRoot(input.root_seed_hex, input.root_pub),
    transport,
    now: input.now,
  });
  process.stdout.write(JSON.stringify({
    wires: result.wires,
    kem_credential: result.kemCredential,
    org_persona_anchor: result.orgPersonaAnchor,
    requests,
  }));
} else if (input.action === 'join') {
  const fetchImpl = async (url, options = {}) => {
    record(url, options);
    if ((options.method || 'GET') === 'GET') {
      return reply(200, {
        anchors: [], classes: [], org_persona_anchors: input.stored_anchors || [],
      });
    }
    return reply(201, { anchor: JSON.parse(options.body).anchor });
  };
  const runCeremony = makeRootCeremony({
    openRoot: async () => openedRoot(input.root_seed_hex, input.root_pub),
    ensureOrgPersonaAnchor: (args) => defaultEnsureOrgPersonaAnchor({ ...args, fetchImpl }),
  });
  const minted = await runCeremony({
    context: {
      transport: { fetch: async () => { throw new Error('no transport in this test'); } },
      orgSlug: input.org,
      genesisId: input.genesis_id,
      heads: input.heads,
      maxHlc: input.max_hlc,
    },
    inputs: { inviteRef: input.invite_ref },
  });
  process.stdout.write(JSON.stringify({
    event: minted.event,
    kem_credential: minted.kemCredential,
    kem_private_key: minted.kemPrivateKey,
    requests,
  }));
} else {
  throw new Error(`unknown action ${input.action}`);
}
