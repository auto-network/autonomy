#!/usr/bin/env node

/*
 * One organization member, driven from the command line (epic auto-y92qf).
 *
 * A live dashboard refuses anonymous /api calls, and the other Node drivers
 * here send no credentials. This CLI first signs in as the node's operator
 * the way tools/vault/warm_client.py unlock() does -- open the personal root
 * armor with the password, sign the unlock challenge, keep the session cookie
 * -- and then sends that cookie, with a same-origin Origin header, on every
 * request. Each subcommand drives the shared ceremony module the browser
 * imports; nothing here signs a ledger event by itself.
 *
 *   member.mjs found --server URL --slug S
 *   member.mjs define-role --server URL --org S --name R [--threshold N]
 *   member.mjs invite --server URL --org S --role R --max-uses N --ttl-seconds T
 *   member.mjs admit --server URL --org S --invite-ref ID --persona PUB
 *   member.mjs invite ... --publish-link --org-uuid UUID   (also publish its join link)
 *   member.mjs join --server URL --link URL [--wait-seconds N]
 *   member.mjs setup --server URL --org S                    (re-run the set-up phases for S)
 *
 * invite --publish-link and join go through the relay, as the browser does:
 * the link is published over the organization's own tunnel, and the joiner
 * claims, is admitted and fetches the organization's install material over
 * the link's org:join channel, then installs and sets the organization up on
 * its own node. While it waits for admission, join writes
 * {"event":"pending","persona_pub":...} to stderr so a harness can admit it.
 *
 * Common options: --passphrase-fd N (else AUTONOMY_PERSONAL_PASSPHRASE) and
 * --insecure (accept the node's self-signed certificate). Each subcommand
 * prints one JSON object on stdout and exits non-zero on failure.
 */

import fs from 'node:fs';
import { webcrypto } from 'node:crypto';
import { pathToFileURL } from 'node:url';

if (!globalThis.crypto) globalThis.crypto = webcrypto;

const { openArmorWithPassword } = await import('../root-factor-policy.js');
const { canonicalJson, bytesToHex } = await import('../primitives.js');

// tools/dashboard/unlock_routes.py UNLOCK_SIGNING_DOMAIN.
const UNLOCK_DOMAIN = 'autonomy.identity.unlock.v1\n';

const COMMANDS = new Set(['found', 'define-role', 'invite', 'admit', 'join', 'setup']);

function parseArguments(argv) {
  const [command, ...rest] = argv;
  if (!COMMANDS.has(command)) {
    throw new Error(`expected one of: ${[...COMMANDS].join(', ')}`);
  }
  const options = { command, insecure: false };
  for (let index = 0; index < rest.length; index += 1) {
    const option = rest[index];
    if (!option.startsWith('--')) throw new Error(`unexpected argument: ${option}`);
    const name = option.slice(2);
    if (name === 'insecure' || name === 'publish-link') {
      options[name] = true;
      continue;
    }
    const value = rest[index + 1];
    if (value === undefined || value.startsWith('--')) {
      throw new Error(`${option} requires a value`);
    }
    options[name] = value;
    index += 1;
  }
  if (!options.server) throw new Error('--server is required');
  const server = new URL(options.server);
  if (server.protocol !== 'https:' && server.protocol !== 'http:') {
    throw new Error('--server must be an http or https URL');
  }
  options.server = server.origin;
  return options;
}

function required(options, name) {
  if (!options[name]) throw new Error(`--${name} is required for ${options.command}`);
  return options[name];
}

function integer(options, name, fallback = null) {
  const value = options[name];
  if (value === undefined) {
    if (fallback === null) throw new Error(`--${name} is required for ${options.command}`);
    return fallback;
  }
  if (!/^[0-9]+$/.test(value)) throw new Error(`--${name} must be a non-negative integer`);
  return Number(value);
}

function readPassphrase(options) {
  if (options['passphrase-fd'] !== undefined) {
    return fs.readFileSync(integer(options, 'passphrase-fd'), 'utf8').replace(/\r?\n$/, '');
  }
  if (Object.hasOwn(process.env, 'AUTONOMY_PERSONAL_PASSPHRASE')) {
    return process.env.AUTONOMY_PERSONAL_PASSPHRASE;
  }
  throw new Error('missing passphrase source: use --passphrase-fd or AUTONOMY_PERSONAL_PASSPHRASE');
}

async function responseBody(response) {
  const text = await response.text();
  if (!text) return null;
  try { return JSON.parse(text); } catch { return text; }
}

async function expectJson(response, action) {
  const body = await responseBody(response);
  if (!response.ok) {
    const error = new Error(`${action} failed with ${response.status}: `
      + (typeof body === 'string' ? body : JSON.stringify(body)));
    error.status = response.status;
    throw error;
  }
  return body;
}

/*
 * The operator's session, held as a cookie jar of name=value pairs. The
 * returned fetch resolves same-origin paths against the server (the shared
 * modules issue paths, as a browser page would) and sends the cookie and an
 * Origin equal to the server's own on every request: the operator mutation
 * guard (attention_routes.operator_mutation_guard) requires both.
 */
function cookieFetch(server) {
  // Bound now: join installs this fetch as globalThis.fetch for modules that
  // call a bare same-origin fetch, so it must not call itself.
  const baseFetch = globalThis.fetch;
  const jar = new Map();
  const remember = (response) => {
    for (const line of response.headers.getSetCookie?.() || []) {
      const pair = line.split(';', 1)[0];
      const at = pair.indexOf('=');
      if (at > 0) jar.set(pair.slice(0, at).trim(), pair.slice(at + 1).trim());
    }
  };
  const fetchImpl = async (url, options = {}) => {
    const target = new URL(String(url), `${server}/`);
    const headers = new Headers(options.headers || {});
    if (target.origin === server) {
      if (jar.size) {
        headers.set('Cookie', [...jar].map(([name, value]) => `${name}=${value}`).join('; '));
      }
      headers.set('Origin', server);
    }
    const response = await baseFetch(target, { ...options, headers });
    if (target.origin === server) remember(response);
    return response;
  };
  return { fetchImpl, jar };
}

/*
 * warm_client.unlock, in Node: the armor is read from the node itself, opened
 * here, and only a signature over the server's challenge travels.
 */
async function signIn(server, passphrase) {
  const { fetchImpl, jar } = cookieFetch(server);
  const personal = await expectJson(await fetchImpl('/api/identity/personal'), 'reading the personal identity');
  if (!personal || typeof personal.armored_private_key !== 'string') {
    throw new Error('this node has no personal identity to sign in with');
  }
  const opened = await openArmorWithPassword(personal.armored_private_key, passphrase);
  const post = (path, body) => fetchImpl(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(body),
  });
  const minted = await expectJson(await post('/api/identity/unlock/password/options', {}),
    'requesting an unlock challenge');
  const message = new TextEncoder().encode(UNLOCK_DOMAIN + canonicalJson({
    v: 1, challenge: minted.challenge, origin: minted.origin,
  }));
  const signature = bytesToHex(new Uint8Array(
    await crypto.subtle.sign('Ed25519', opened.signingKey, message)));
  await expectJson(await post('/api/identity/unlock/password', {
    challenge: minted.challenge, signature,
  }), 'password unlock');
  if (!jar.size) throw new Error('the unlock succeeded but set no session cookie');
  return { fetchImpl, opened };
}

async function ledgerHeads(fetchImpl, org) {
  const heads = await expectJson(await fetchImpl(
    `/api/network/ledger/heads?org=${encodeURIComponent(org)}`,
    { headers: { 'X-Graph-Org': org } },
  ), 'loading authority-ledger heads');
  if (!heads || !/^[0-9a-f]{64}$/.test(heads.genesis_id || '')) {
    throw new Error('authority-ledger heads response is malformed');
  }
  return heads;
}

// ── subcommands ─────────────────────────────────────────────────────

async function found({ server, fetchImpl, opened, options }) {
  const slug = required(options, 'slug');
  const { createOrganization } = await import('../founding.js');
  // The set-up phases read prepareRootMaintenance from the session object
  // (signon-phases.prepareSignon); in Node it comes from the module export.
  const { prepareRootMaintenance } = await import('../../network-signon.mjs');
  globalThis.AutonomyNetworkSession = { _internals: { prepareRootMaintenance } };
  const created = await createOrganization({
    slug,
    type: 'shared',
    identity: { name: options.name || slug, color: options.color || '#2D7DD2', type: 'shared' },
    openRoot: async () => ({ seed: new Uint8Array(opened.seed) }),
    transport: { fetch: fetchImpl },
  });
  const founded = created.founded;
  const setup = founded ? founded.setup : null;
  return {
    ok: Boolean(founded && setup && setup.ready),
    server,
    org: slug,
    org_id: created.org.id,
    genesis_id: founded ? founded.genesisId : null,
    founder_persona_pub: founded ? founded.founderPersonaPub : null,
    binding: founded ? founded.binding : null,
    setup: setup ? { ready: setup.ready, failed: setup.failed } : null,
  };
}

async function defineRoleCommand({ fetchImpl, opened, options }) {
  const org = required(options, 'org');
  const { defineRole } = await import('../org-role.js');
  const result = await defineRole({
    fetchImpl,
    org,
    personalRootSeed: opened.seed,
    name: required(options, 'name'),
    scopeSet: [],
    claimRequires: options['claim-requires'] || 'admin-ack',
    approverThreshold: integer(options, 'threshold', 1),
  });
  return { ok: true, org, role: options.name, result };
}

/*
 * The browser session the link-signing and sign-on modules expect, in Node:
 * network-signon.mjs publishes AutonomyNetworkSession / AutonomyNetworkSigner
 * on `window` when one exists, so a bare window (carrying the cookie fetch)
 * is installed before the module first loads, and the module is then
 * reconfigured with the Node storage half and that fetch. The signon IIFE's
 * expiry watchdog keeps a timer; main() exits explicitly.
 */
async function browserSession(fetchImpl) {
  globalThis.window = globalThis.window || { fetch: fetchImpl };
  const { createNodeStorage } = await import('../storage.js');
  const signon = await import('../../network-signon.mjs');
  await signon.configure({ storage: createNodeStorage(), transport: { fetch: fetchImpl } });
  return { signon, session: globalThis.window.AutonomyNetworkSession };
}

async function invite({ fetchImpl, opened, options }) {
  const org = required(options, 'org');
  const { mintOrgInvite } = await import('../org-invite.js');
  const heads = await ledgerHeads(fetchImpl, org);
  const role = required(options, 'role');
  const expiry = Date.now() + integer(options, 'ttl-seconds') * 1000;
  const maxUses = integer(options, 'max-uses', 1);
  if (!options['publish-link']) {
    const minted = await mintOrgInvite({
      fetchImpl, org, genesisId: heads.genesis_id, personalRootSeed: opened.seed,
      role, expiry, maxUses,
    });
    return {
      ok: true, org, genesis_id: heads.genesis_id,
      invite_ref: minted.inviteId, bearer: minted.bearer, expiry: minted.expiry,
    };
  }
  // The Membership screen's one invite-plus-link path (org-invite-link.js):
  // mint, prepare and sign the org:join publish with the same opened root,
  // then carry it out over this node's operator link-operation route, which
  // needs no approval because the requester is the operator.
  await browserSession(fetchImpl);
  const linkSigning = await import('../../components/link-signing.js');
  const { prepareInviteLink, publishInviteLink } = await import('../org-invite-link.js');
  await import('../../invitation-url.js');
  const prepared = await prepareInviteLink({
    fetchImpl, mintOrgInvite, linkSigning,
    opened: { seed: new Uint8Array(opened.seed), rootPub: opened.rootPub },
    org, orgUuid: required(options, 'org-uuid'), genesisId: heads.genesis_id,
    role, expiry, maxUses,
  });
  const execution = await publishInviteLink({ fetchImpl, prepared });
  const built = globalThis.window.AutonomyInvitationUrl.build(
    execution.url, execution.channel_pub, prepared.minted.bearer);
  if (!built.complete) throw new Error(`the join link could not be assembled: ${built.reason}`);
  return {
    ok: true, org, genesis_id: heads.genesis_id,
    invite_ref: prepared.minted.inviteId, expiry: prepared.minted.expiry,
    bearer: prepared.minted.bearer, link: built.url,
  };
}

// accept-invitation.js parseInvitationLink, bridge form: /l/<token>#k=…&t=…
function parseJoinLink(text) {
  const url = new URL(text);
  const fragment = new URLSearchParams(url.hash.replace(/^#/, ''));
  const k = fragment.get('k') || '';
  const bearer = fragment.get('t') || '';
  if (!/^\/l\/[0-9a-f]{32}$/.test(url.pathname) || !/^[A-Za-z0-9_-]{43}$/.test(k)
      || !/^[0-9a-f]{64}$/.test(bearer)) {
    throw new Error('not a complete join link (https://<relay>/l/<token>#k=…&t=…)');
  }
  const raw = Buffer.from(k.replace(/-/g, '+').replace(/_/g, '/') + '=', 'base64');
  if (raw.length !== 32) throw new Error('the link key is not 32 bytes');
  return {
    relayHost: url.origin,
    channelToken: url.pathname.slice(3),
    channelPub: raw.toString('hex'),
    bearer,
  };
}

/*
 * The sign-on phases for one organization, as network-join.js finishSetup and
 * founding.js finishFoundedOrganization run them: what this machine still
 * needs for it (checkpoint, serve certificate, storage delegate, fleet
 * runtime, secured layer).
 */
async function setupPhases({ fetchImpl, opened, signon, org }) {
  const phases = await import('../signon-phases.js');
  const seed = new Uint8Array(opened.seed);
  try {
    const encrypted = await phases.fetchPreparation(fetchImpl, { org });
    const prepared = await phases.prepareSignon(seed, encrypted,
      { _internals: { prepareRootMaintenance: signon.prepareRootMaintenance } });
    return await phases.submitSignon(prepared, fetchImpl);
  } finally {
    seed.fill(0);
  }
}

// setup --org S: run the set-up phases again for an organization already on this node.
async function setup({ fetchImpl, opened, options }) {
  const org = required(options, 'org');
  const { signon } = await browserSession(fetchImpl);
  const report = await setupPhases({ fetchImpl, opened, signon, org });
  const failed = (report.failed || []).filter((entry) => entry.org === org);
  return { ok: failed.length === 0, org, setup: { ready: report.ready || [], repaired: report.repaired || [], failed } };
}

/*
 * network-join.js, without the page: resolve the link on this node, claim
 * over the org:join channel, wait for the organization to admit, fetch its
 * install material, install it here (/api/network/join/outcome), and set the
 * organization up on this machine with the sign-on phases.
 */
async function join({ fetchImpl, opened, options }) {
  const inputs = parseJoinLink(required(options, 'link'));
  const resolved = await expectJson(await fetchImpl('/api/network/invite/resolve', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ relay_host: inputs.relayHost, channel_token: inputs.channelToken }),
  }), 'resolving the join link');
  if (!resolved || !resolved.ok) throw new Error('the organization behind this link is unreachable');
  inputs.org = resolved.org;
  inputs.inviteRef = resolved.invite_ref;

  const { signon } = await browserSession(fetchImpl);
  const core = await import('../../lib/relaykit-core.js');
  const { openChannel } = await import('../../join/channel-factory.js');
  const { JoinSession } = await import('../../join/accept-controller.js');
  const { makeRootCeremony, makeRootIdentityCeremony } = await import('../../join/ceremony.js');

  const openRoot = async () => ({ seed: new Uint8Array(opened.seed), rootPub: opened.rootPub });
  const session = new JoinSession({
    inputs,
    openChannel: (channelInputs) => openChannel(channelInputs, { core }),
    runCeremony: makeRootCeremony({ openRoot }),
    runIdentityCeremony: makeRootIdentityCeremony({ openRoot }),
  });
  const connected = await session.connect();
  let result;
  if (connected.state === 'org') {
    result = await session.accept();
  } else if (connected.state === 'closed' && connected.resumable) {
    // The invitation is used up, but this persona's claim may already be in
    // the ledger (a join whose channel dropped while it waited): re-derive the
    // persona and read where it stands, as the join page's resume does.
    result = await session.resume();
  } else {
    throw new Error(`join link refused: ${JSON.stringify(connected)}`);
  }
  if (result && result.state === 'pending') {
    process.stderr.write(`${JSON.stringify({
      event: 'pending', persona_pub: session.personaPub, invite_ref: inputs.inviteRef,
    })}\n`);
    const waitMs = integer(options, 'wait-seconds', 900) * 1000;
    result = await session.pollUntilTerminal({
      delay: () => new Promise((resolve) => setTimeout(resolve, 3000)),
      maxPolls: Math.ceil(waitMs / 3000),
    });
  }
  if (!result || result.state !== 'admitted') {
    throw new Error(`not admitted: ${JSON.stringify(result)}`);
  }

  const material = await session.bootstrap();
  const installed = await expectJson(await fetchImpl('/api/network/join/outcome', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      org_uuid: inputs.org,
      genesis_id: session.context.genesisId,
      invite_ref: inputs.inviteRef,
      persona_pub: session.personaPub,
      org_name: material.org_name || '',
      org_slug: material.org_slug || '',
      org_byline: material.org_description || '',
      org_color: material.org_color || '',
      events: material.events,
      binding: material.binding,
      member_profiles: material.member_profiles || [],
      reachability_rows: material.reachability_rows || [],
      checkpoint: material.checkpoint || null,
    }),
  }), 'installing the organization');
  if (!installed || !installed.org) throw new Error(`install refused: ${JSON.stringify(installed)}`);
  if (installed.checkpoint && installed.checkpoint.ok === false) {
    await fetchImpl('/api/network/membership-checkpoint/adopt', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ org: installed.org }),
    });
  }

  const report = await setupPhases({ fetchImpl, opened, signon, org: installed.org });
  const failed = (report.failed || []).filter((entry) => entry.org === installed.org);
  return {
    ok: failed.length === 0,
    org: installed.org,
    org_uuid: inputs.org,
    genesis_id: session.context.genesisId,
    invite_ref: inputs.inviteRef,
    persona_pub: session.personaPub,
    setup: { ready: report.ready || [], repaired: report.repaired || [], failed },
  };
}

/*
 * The admission names the organization node's heads as its parents, and the
 * node refuses it ("stale-heads") if any ledger event lands between the
 * approval's answer and the submit: sync applies co-members' events at any
 * moment (P0 run 13). Resubmitting the same approval returns admission
 * material over the current heads, so re-sign and submit again (3 attempts).
 */
export async function admitWithFreshHeads({ approve, sign, submit, attempts = 3 }) {
  let lastError = null;
  for (let attempt = 1; attempt <= attempts; attempt += 1) {
    const ready = await approve();
    if (!ready || ready.status !== 'ready' || !ready.admission) {
      throw new Error(`the approval did not complete the threshold: ${JSON.stringify(ready)}`);
    }
    const signed = await sign(ready);
    try {
      return { admitted: await submit(ready, signed), attempts: attempt };
    } catch (err) {
      if (!String(err && err.message).includes('stale-heads')) throw err;
      lastError = err;
    }
  }
  throw lastError;
}

/*
 * The countersign-and-admit sequence of lesser-role-join-vector.mjs: the
 * approval that completes the threshold yields the admission, which the
 * approver signs over the invitee's claim unchanged.
 */
async function admit({ server, fetchImpl, opened, options }) {
  const org = required(options, 'org');
  const inviteRef = required(options, 'invite-ref');
  const personaPub = required(options, 'persona');
  const {
    getClaimContext, signClaimApproval, submitClaimApproval, claimKey,
    signAdmission, submitAdmission,
  } = await import('../claim.js');
  const heads = await ledgerHeads(fetchImpl, org);
  const transport = { fetch: fetchImpl, serverUrl: server };
  const context = (parents, maxHlc) => ({
    transport,
    orgSlug: org,
    genesisId: heads.genesis_id,
    heads: parents,
    maxHlc: maxHlc || [Date.now(), 0],
  });
  const claim = await getClaimContext({ transport, orgSlug: org, inviteRef });
  const approval = await signClaimApproval({
    context: context(claim.heads, claim.max_hlc),
    personalRootSeed: opened.seed,
    inviteRef,
    personaPub,
  });
  const key = await claimKey(inviteRef, personaPub);
  const { admitted, attempts } = await admitWithFreshHeads({
    approve: () => submitClaimApproval({
      context: context(claim.heads, claim.max_hlc),
      claimKey: key,
      inviteRef,
      personaPub,
      approval,
    }),
    sign: (ready) => signAdmission({
      context: context(ready.admission.parents), personalRootSeed: opened.seed,
      admission: ready.admission,
    }),
    submit: (ready, signed) => submitAdmission({
      context: context(ready.admission.parents), wire: signed.wire,
    }),
  });
  return { ok: true, org, invite_ref: inviteRef, persona_pub: personaPub, admission: admitted,
           attempts };
}

const HANDLERS = {
  found,
  'define-role': defineRoleCommand,
  invite,
  admit,
  join,
  setup,
};

async function main(argv) {
  const options = parseArguments(argv);
  // Resolve the secret before the first request: a missing source has zero
  // network effects, and the passphrase never appears in argv.
  const passphrase = readPassphrase(options);
  if (options.insecure) process.env.NODE_TLS_REJECT_UNAUTHORIZED = '0';
  const { fetchImpl, opened } = await signIn(options.server, passphrase);
  // Shared modules reach this node with a bare same-origin fetch where the
  // browser would (join/ceremony.js; secured-layer.js reconcileAudiences,
  // which signon-phases.prepareSignon calls with no fetchImpl). Node cannot
  // resolve a relative URL, so the cookie fetch stands in for the global.
  globalThis.fetch = fetchImpl;
  try {
    return await HANDLERS[options.command]({ server: options.server, fetchImpl, opened, options });
  } finally {
    opened.seed.fill(0);
    opened.signingKey = null;
  }
}

const invokedPath = process.argv[1] ? pathToFileURL(process.argv[1]).href : null;
if (invokedPath === import.meta.url) {
  main(process.argv.slice(2)).then((result) => {
    process.stdout.write(`${JSON.stringify(result)}\n`);
    // A module this CLI imports may leave a timer behind; the work is done.
    process.exit(result && result.ok === false ? 1 : 0);
  }, (error) => {
    process.stdout.write(`${JSON.stringify({
      ok: false, error: error.message || String(error), status: error.status || null,
    })}\n`);
    process.exit(1);
  });
}

export { cookieFetch, main, parseArguments, parseJoinLink, signIn };
