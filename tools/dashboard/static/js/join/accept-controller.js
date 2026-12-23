/* The org:join flow, as a DOM-free orchestrator.
 *
 * It owns the sequence (connect -> read org context -> accept -> submit ->
 * poll to a terminal) and, above all, the ledger-truth / link-truth
 * discipline: a reply that arrives is the ORG speaking (admitted / pending /
 * gone / rejected / absent) and is the caller's to act on; a call that throws
 * is the LINK failing (org offline, channel revoked, malformed) and is never
 * dressed up as a ledger verdict. The page renders from the {state, ...}
 * objects each step returns.
 *
 * Two seams cross a boundary and are injected, never hard-wired here:
 *   openChannel(inputs) -> Promise<SecureChannel>
 *       relaykit/core's openSocket + performHandshake, once served own-origin.
 *   runCeremony({context, inputs, passphrase}) -> Promise<{event, personaPub, claimKey}>
 *       the HELD acceptance ceremony — decrypt armor, derive persona, sign the
 *       member.claim, ALL in the browser. This controller never receives the
 *       passphrase or the seed, only the signed public claim the seam returns.
 *       Supplied only once the operator has approved the acceptance contract;
 *       absent, accept() refuses rather than pretends.
 */
import { sendOp } from '../lib/relaykit-core.js';
import { makeChannelTransport } from './channel-transport.js';
import { submitClaim, getClaimStatus } from '../ceremony/claim.js';

const STALE_HEADS_ATTEMPTS = 3;

// A claim refused because the node's heads moved between the context read and
// the submit; whatever shape the reply takes, the reason names it.
export function isStaleHeads(reply) {
  if (!reply) return false;
  return reply.reason === 'stale-heads'
    || (reply.status === 'rejected' && String(reply.reason || '').includes('stale-heads'));
}

const DEFAULT_POLL_MS = 2000;
// The ledger closures a returning member may continue past: the invitation
// is used up, which is exactly what their own admitted claim did to it.
const RESUMABLE_REASONS = new Set(['invite-already-claimed', 'invite-exhausted']);
const HEX_64 = /^[0-9a-f]{64}$/;
// Letting somebody in can take days: the page asks on until there is an
// answer or the invitation's end, less often as time goes by.
const SLOW_POLL_MS = 15000;
const QUICK_POLLS = 300; // ~10 min at the quick cadence

function defaultDelay(result, polls) {
  const slow = polls >= QUICK_POLLS || (result && result.unreachable);
  return new Promise((resolve) => {
    setTimeout(resolve, slow ? SLOW_POLL_MS : DEFAULT_POLL_MS);
  });
}

// A line can die without saying so; a question left open this long is one
// that wasn't answered.
const ANSWER_MS = 30000;
function answered(promise) {
  let timer;
  return Promise.race([promise, new Promise((_, reject) => {
    timer = setTimeout(() => reject(new Error('no answer')), ANSWER_MS);
  })]).finally(() => clearTimeout(timer));
}

// r7kk4: the sponsor avatar is org-delivered and must be a bounded inline
// image data: URI — one of the three raster types the server adapts owned
// attachment bytes into. Anything else (a remote URL, a path, a non-image
// data: URI, a non-string) is dropped rather than mapped: rendering a remote
// URL here would be a registry-blind IP/UA leak on the exact page that
// promises otherwise. Mirrors the org_icon allowlist, narrowed to the avatar's
// accepted MIMEs.
const SPONSOR_AVATAR_PREFIXES = [
  'data:image/jpeg;base64,',
  'data:image/png;base64,',
  'data:image/webp;base64,',
];

function boundedSponsorAvatar(value) {
  if (typeof value !== 'string') return null;
  return SPONSOR_AVATAR_PREFIXES.some((prefix) => value.startsWith(prefix))
    ? value
    : null;
}

// The profile a claim signs (design §7): the reviewed name, biography and
// initials. Never the photo — the ledger is a permanent hash chain, not a
// blob store; the photo rides the member directory row instead.
function claimProfile(profile) {
  const source = profile && typeof profile === 'object' ? profile : {};
  const out = {};
  for (const key of ['display_name', 'biography', 'initials']) {
    if (typeof source[key] === 'string' && source[key].trim()) out[key] = source[key].trim();
  }
  return out;
}

export class JoinSession {
  constructor({ inputs, openChannel, runCeremony = null, runIdentityCeremony = null }) {
    this.inputs = inputs;
    this.openChannel = openChannel;
    this.runCeremony = runCeremony;
    // The identity-only seam (persona + KEM re-derivation, no claim) that a
    // returning member uses to finish a join whose page was closed after the
    // claim went in: see resume().
    this.runIdentityCeremony = runIdentityCeremony;
    // Set by connect() when the invitation is consumed but the org still
    // named its ledger: {genesisId}. Null means resume() has nothing to work
    // with (an org running code that does not carry it, or an invitation
    // that was never in this ledger).
    this.resumable = null;
    // Set once this session's own request went in: from then on neither a
    // lost line nor another computer's "absent" ends the waiting.
    this.submitted = false;
    this.channel = null;
    this.transport = null;
    this.context = null;
    this.brand = null;
    this.claimKey = null;
    this.personaPub = null;
    this.bootstrapProof = null;
    // The invitee's own per-org KEM key material, captured from the ceremony
    // seam. NEVER transmitted -- the page persists it locally only once the
    // claim is admitted, so the new member can read org-sealed data (finding b).
    this.kemPrivateKey = null;
    this.kemCredential = null;
  }

  ready() {
    return this.context !== null;
  }

  // Rung 1 — open the per-link-authenticated channel and read join context. Returns
  // {state:'org', brand, grantedRole, inviteExpiry} on success, or a terminal
  // ('closed' = ledger truth, 'link-lost' = link truth).
  async connect() {
    try {
      this.channel = await this.openChannel(this.inputs);
    } catch (error) {
      if (error && error.autonetKind === 'security') {
        return { state: 'security', reason: 'link-authentication-failed' };
      }
      return { state: 'link-lost', reason: 'org-unreachable' };
    }
    let reply;
    try {
      reply = await sendOp(this.channel, { v: 1, op: 'context' });
    } catch (_) {
      return { state: 'link-lost', reason: 'link-failed' };
    }
    if (!reply || reply.status !== 'ok') {
      const closed = {
        state: 'closed',
        ledgerStatus: (reply && reply.status) || 'gone',
        reason: (reply && reply.reason) || 'invite-not-found',
      };
      // A consumed invitation is a closed door for a NEW claim, but not for
      // the member it already admitted: if the org named its ledger, keep
      // the channel and let resume() re-derive the persona and ask the
      // ledger where that member stands (status -> bootstrap -> install).
      if (
        reply && reply.status === 'gone'
        && RESUMABLE_REASONS.has(reply.reason)
        && typeof reply.genesis_id === 'string'
        && HEX_64.test(reply.genesis_id)
      ) {
        this.transport = makeChannelTransport(this.channel);
        this.resumable = { genesisId: reply.genesis_id };
        closed.resumable = true;
      }
      return closed;
    }
    this.transport = makeChannelTransport(this.channel);
    this.context = {
      transport: this.transport,
      orgSlug: this.inputs.org,
      genesisId: reply.genesis_id,
      heads: reply.heads,
      maxHlc: reply.max_hlc,
      grantedRole: reply.granted_role || null,
      inviteExpiry: reply.invite_expiry || null,
      binding: reply.binding || null,
      approvalPolicy: reply.approval_policy || null,
    };
    this.brand = {
      orgName: reply.org_name || null,
      orgDescription: reply.org_description || null,
      orgColor: reply.org_color || null,
      // Defence in depth: the icon is org-delivered and must be a bounded
      // data: URI (r7kk4). A remote URL here would be a registry-blind
      // IP/UA leak, so anything else is dropped rather than rendered.
      orgIcon:
        typeof reply.org_icon === 'string'
        && reply.org_icon.startsWith('data:image/')
          ? reply.org_icon
          : null,
    };
    this.context.presentation = {
      ...this.brand,
      sponsorName: reply.sponsor_name || null,
      sponsorByline: reply.sponsor_byline || null,
      // Bounded allowlist: only an inline JPEG/PNG/WebP data: URI is mapped
      // (r7kk4). Anything else is dropped, never rendered.
      sponsorAvatar: boundedSponsorAvatar(reply.sponsor_avatar),
      // Secondary provenance: the raw persona key stays available behind the
      // resolved human presentation, never as the headline identity.
      sponsorPub: reply.sponsor_pub || null,
    };
    return {
      state: 'org',
      brand: this.brand,
      grantedRole: reply.granted_role || null,
      inviteExpiry: reply.invite_expiry || null,
      context: this.context,
    };
  }

  // After admission: the organization's install material (ledger events,
  // registry binding, presentation) over the same authenticated channel.
  // The org's fold gates it — a persona it does not admit gets pending.
  async bootstrap() {
    if (!this.ready() || !this.personaPub) {
      throw new Error('bootstrap() needs a connected session and a minted persona');
    }
    // The ledger comes in pages (BOOTSTRAP_EVENT_PAGE server-side); ask
    // again with `after` while the reply says there is more.
    let reply;
    let events = [];
    let checkpoint;
    do {
      reply = await sendOp(this.channel, {
        v: 1, op: 'bootstrap', persona_pub: this.personaPub, after: events.length,
        proof: this.bootstrapProof,
      });
      if (!reply || reply.status !== 'ok' || !Array.isArray(reply.events)) {
        throw new Error('the organization did not release its install material');
      }
      // The first page's checkpoint is the one whose ledger_head every
      // later page's events contain (the sponsor reads it before serving
      // events); a record adopted mid-paging could name a head not served.
      if (checkpoint === undefined) checkpoint = reply.checkpoint === undefined ? null : reply.checkpoint;
      events = events.concat(reply.events);
    } while (reply.more === true && reply.events.length > 0);
    return { ...reply, events, checkpoint };
  }

  // Rungs 2/3 — HELD. Mint the claim in the browser via the injected seam,
  // submit it, and report the first terminal or pending outcome.
  async accept(passphrase) {
    if (typeof this.runCeremony !== 'function') {
      throw new Error('acceptance ceremony is not enabled');
    }
    if (!this.ready()) {
      throw new Error('accept() called before a successful connect()');
    }
    // The invitee signs its claim ONCE. Under an approval role the server
    // stages it and an approver admits it with an admission event carrying
    // the signed claim unchanged; the server refuses to replace a staged row
    // that already holds approvals, so a repeat accept cannot erase them.
    // The claim names the organization node's heads as its parents, and the
    // node refuses it ("stale-heads") if any ledger event lands between the
    // context read and the submit -- sync applies co-members' events at any
    // moment (P0 run 14). A refused claim is not staged, so re-read the
    // context and mint again over the fresh heads (3 attempts).
    let reply;
    for (let attempt = 1; attempt <= STALE_HEADS_ATTEMPTS; attempt += 1) {
      const minted = await this.runCeremony({
        context: this.context,
        inputs: this.inputs,
        profile: claimProfile(this.joiningProfile),
        passphrase,
      });
      this.claimKey = minted.claimKey;
      this.personaPub = minted.personaPub;
      this.bootstrapProof = minted.bootstrapProof || null;
      this.kemPrivateKey = minted.kemPrivateKey || null;
      this.kemCredential = minted.kemCredential || null;
      try {
        reply = await submitClaim({ context: this.context, event: minted.event });
      } catch (_) {
        return { state: 'link-lost', reason: 'submit-failed' };
      }
      if (!isStaleHeads(reply) || attempt === STALE_HEADS_ATTEMPTS) break;
      const fresh = await this._refreshHeads();
      if (!fresh) break;
    }
    const result = this._fromLedger(reply);
    this.submitted = result.state === 'pending';
    return result;
  }

  // Re-read the join context's heads over the same channel (after a
  // stale-heads refusal). Returns false when the read fails.
  async _refreshHeads() {
    let reply;
    try {
      reply = await sendOp(this.channel, { v: 1, op: 'context' });
    } catch (_) {
      return false;
    }
    if (!reply || reply.status !== 'ok') return false;
    this.context = { ...this.context, heads: reply.heads, maxHlc: reply.max_hlc };
    return true;
  }

  // Rung 2', for a member whose claim already went in: re-derive the persona
  // (no claim is minted or sent -- the ledger refuses a second one), then
  // read this persona's standing on the ledger. 'admitted' means the page
  // can install exactly as after a live poll; 'pending' means the approver
  // has not admitted yet and the page keeps waiting; anything else is an
  // authoritative close (the invitation was used by someone else).
  async resume() {
    if (typeof this.runIdentityCeremony !== 'function') {
      throw new Error('identity ceremony is not enabled');
    }
    if (!this.resumable || !this.transport) {
      throw new Error('resume() needs a consumed invitation that named its ledger');
    }
    const derived = await this.runIdentityCeremony({
      genesisId: this.resumable.genesisId,
      inviteRef: this.inputs.inviteRef,
    });
    // null is the operator cancelling the unlock: nothing happened.
    if (!derived) return null;
    this.context = {
      transport: this.transport,
      orgSlug: this.inputs.org,
      genesisId: this.resumable.genesisId,
      // The status and bootstrap ops need no ledger position; the fields are
      // shaped to satisfy the shared context validator only.
      heads: [this.resumable.genesisId],
      maxHlc: [0, 0],
      grantedRole: null,
      inviteExpiry: null,
      binding: null,
      approvalPolicy: null,
      presentation: null,
    };
    this.claimKey = derived.claimKey;
    this.personaPub = derived.personaPub;
    this.bootstrapProof = derived.bootstrapProof || null;
    this.kemPrivateKey = derived.kemPrivateKey || null;
    this.kemCredential = derived.kemCredential || null;
    return this.pollOnce();
  }

  async pollOnce() {
    if (!this.claimKey || !this.personaPub) {
      throw new Error('pollOnce() called before accept()');
    }
    try {
      if (this.submitted && !this.channel) await this._reopen();
      const reply = this.submitted ? await answered(this._status()) : await this._status();
      if (this.submitted && reply && reply.status === 'absent') return await answered(this._absent());
      const result = this._fromLedger(reply);
      if (result.state === 'closed') result.waited = this.submitted;
      if (result.state === 'pending') this.submitted = true;
      return result;
    } catch (_) {
      if (!this.submitted) return { state: 'link-lost', reason: 'status-failed' };
      this.channel = null; // open a new line at the next question
      return this._stillWaiting({ unreachable: true });
    }
  }

  _status() {
    return getClaimStatus({
      context: this.context,
      claimKey: this.claimKey,
      inviteRef: this.inputs.inviteRef,
      personaPub: this.personaPub,
    });
  }

  async _reopen() {
    this.channel = await this.openChannel(this.inputs);
    this.transport = makeChannelTransport(this.channel);
    this.context = { ...this.context, transport: this.transport };
  }

  // The request is kept on the computer that took it, and another one of the
  // organization's answered now. It knows the invitation, though: only when
  // that has ended is there nothing left to wait for.
  async _absent() {
    const reply = await sendOp(this.channel, { v: 1, op: 'context' });
    const known = reply && reply.status === 'gone' && typeof reply.genesis_id === 'string';
    if (known) {
      // Let in between the two questions?
      const again = await this._status();
      if (again && again.status !== 'absent') return this._fromLedger(again);
      const reason = reply.reason === 'invite-not-found' ? 'invite-withdrawn' : reply.reason;
      return { state: 'closed', ledgerStatus: 'gone', reason, waited: true };
    }
    return this._stillWaiting({ elsewhere: true });
  }

  _stillWaiting(more) {
    const end = this.context && this.context.inviteExpiry;
    if (end && Date.now() > end) {
      return { state: 'closed', ledgerStatus: 'gone', reason: 'invite-expired', waited: true };
    }
    return { state: 'pending', approvals: null, have: 0, need: 0, ...more };
  }

  async pollUntilTerminal({ onProgress, delay, maxPolls } = {}) {
    const step = typeof delay === 'function' ? delay : defaultDelay;
    const limit = Number.isInteger(maxPolls) ? maxPolls : Infinity;
    for (let i = 0; i < limit; i += 1) {
      const result = await this.pollOnce();
      if (result.state !== 'pending') {
        return result;
      }
      if (typeof onProgress === 'function') {
        onProgress(result);
      }
      await step(result, i);
    }
    return { state: 'pending-timeout' };
  }

  // A single ledger reply -> a terminal or pending state. 'admitted' is
  // success; 'pending' keeps the link-with-this-page open; everything else the
  // org returns (gone / rejected / absent) is an authoritative close, carried
  // verbatim so the page can say WHY.
  _fromLedger(reply) {
    const status = reply && reply.status;
    if (status === 'admitted') {
      return { state: 'admitted' };
    }
    if (status === 'pending') {
      // Approved but not yet admitted: the approver's admission event is on
      // its way; keep waiting, nothing for the invitee to do.
      return {
        state: 'pending',
        approvals: reply.approvals || null,
        have: reply.have || 0,
        need: reply.need || 0,
      };
    }
    return {
      state: 'closed',
      ledgerStatus: status || 'unknown',
      reason: reply.reason || status || 'unknown',
    };
  }
}
