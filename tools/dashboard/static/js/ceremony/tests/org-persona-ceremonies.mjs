/* Drive the first-credential ceremonies against a recording fake dashboard.
 *
 * Input (stdin JSON) {action, ...}; output (stdout JSON) the ceremony result
 * plus every request the ceremony sent, so the Python test can fold the
 * events into a real ledger and check matrix row S10 over the requests.
 *
 *   found: founding.js createOrganization, end to end.
 *   join:  join/ceremony.js makeRootCeremony -> claim.js mintMemberClaim.
 */
import process from 'node:process';

import { createOrganization } from '../founding.js';
import { addRecoverySlot, mintPasswordArmor, recoveryRecipientPublicKey } from '../root-factor-policy.js';
import { deriveRecoveryFactors, generateRecoveryCode } from '../recovery.js';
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
  // The founder's armor with a recovery slot: founding seals the org's
  // recovery key to that code (auto-60mc9).
  const code = generateRecoveryCode();
  const armor = await addRecoverySlot(await mintPasswordArmor({
    rootSeed: hexToBytes(input.root_seed_hex), rootPub: input.root_pub,
    password: 'founder-password', iterations: 10000 }), {
    rootSeed: hexToBytes(input.root_seed_hex),
    recoveryRecipientPub: await recoveryRecipientPublicKey(new Uint8Array(code)),
    recoveryPub: (await deriveRecoveryFactors(new Uint8Array(code))).recoveryPub });
  const founded = { sealed: null, ids: [] };
  const transport = {
    async fetch(url, options = {}) {
      record(url, options);
      const method = options.method || 'GET';
      if (method === 'GET' && url === '/api/identity/personal') {
        return reply(200, { armored_private_key: armor, root_pub: input.root_pub });
      }
      if (method === 'POST' && url === '/api/network/org-recovery-key') return reply(200, { ok: true });
      if (url === '/api/identity/unlock/preparation' || url.startsWith('/api/identity/unlock/preparation?')) {
        return reply(200, { sealed: Buffer.from(sealed).toString('hex') });
      }
      // Registry first (auto-awyxd), then the store, as the dashboard answers.
      if (method === 'GET' && url === '/api/orgs') return reply(200, { orgs: [] });
      if (method === 'POST' && url === '/api/network/founding/seed-record') {
        return reply(200, { ok: true, record: { v: 1, org: input.org_id, seq: 0 } });
      }
      if (method === 'POST' && url === '/api/network/founding/registry') {
        return reply(200, { ok: true, binding: { org_uuid: input.org_id }, checkpoint: { seq: 0 } });
      }
      if (method === 'POST' && url === '/api/orgs') {
        return reply(201, { org: { id: input.org_id, slug: input.org }, founded: false,
          storage_delegate_policy: { ttl_ms: 3_600_000, remint_below_ms: 0 } });
      }
      if (method === 'POST' && url === '/api/network/register') {
        return reply(200, { ok: true, binding: { org_uuid: input.org_id } });
      }
      if (method === 'POST' && url === '/api/network/membership-checkpoint/adopt') {
        return reply(200, { ok: true });
      }
      if (method === 'POST' && url === '/api/network/org-key/sealed') {
        founded.sealed = JSON.parse(options.body);
        return reply(200, { ok: true });
      }
      // The founding's last step defines the member role (auto-te5go): the
      // role ceremony reads the sealed key and the heads, then posts.
      if (method === 'GET' && url.startsWith('/api/network/org-key?')) return reply(200, founded.sealed);
      if (method === 'GET' && url.startsWith('/api/network/ledger/heads?')) {
        return reply(200, { genesis_id: founded.ids[0], heads: [founded.ids.at(-1)] });
      }
      if (method === 'POST' && url === '/api/network/ledger/role-define') {
        return reply(200, { ok: true, event_id: await eventId(JSON.parse(JSON.parse(options.body).event)) });
      }
      if (method === 'POST' && url === '/api/identity/vault-anchors') {
        return reply(201, { anchor: JSON.parse(options.body).anchor });
      }
      if (method === 'POST' && url === '/api/network/ledger/found') {
        const events = JSON.parse(options.body).events.map((wire) => JSON.parse(wire));
        const ids = [];
        for (const event of events) ids.push(await eventId(event));
        founded.ids = ids;
        return reply(200, { ok: true, genesis_id: ids[0], event_ids: ids });
      }
      if (method === 'POST' && url.endsWith('/classes')) return reply(201, { policy_class: {} });
      if (method === 'POST' && url === '/api/identity/unlock/vault-keys') {
        return reply(200, {
          organization_recovery: { [input.org]: { ok: true } },
          organization_delegates: { [input.org]: { ok: true } },
        });
      }
      // The later serving set-up is reported, not thrown.
      return reply(503, { error: 'not served by this fake' });
    },
  };
  const result = (await createOrganization({
    slug: input.org,
    orgId: input.org_id,
    openRoot: async () => openedRoot(input.root_seed_hex, input.root_pub),
    transport,
    now: input.now,
  })).founded;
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
