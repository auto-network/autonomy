/* The org:join controller, driven end to end against a scripted stub channel
 * and a stub ceremony seam. No relaykit/core, no relay, no real ceremony — the
 * whole ladder's SHAPE is exercised, so the seams drop in later with no
 * surprises. Run: node accept-controller.test.mjs
 */
import assert from 'node:assert/strict';

import { JoinSession } from '../accept-controller.js';
import { canonicalJson } from '../../lib/relaykit-core.js';

const te = new TextEncoder();
const td = new TextDecoder();

const ORG = '11111111-1111-4111-8111-111111111111';
const GENESIS = 'b'.repeat(64);
const HEADS = ['1'.repeat(64), '2'.repeat(64)];
const MAXHLC = [12345, 0];
const INVITE = 'e'.repeat(64);
const PERSONA = 'f'.repeat(64);
const CLAIMKEY = 'c'.repeat(64);

const INPUTS = {
  org: ORG, channelPub: 'a'.repeat(64), inviteRef: INVITE,
  channelToken: 'd'.repeat(32), bearer: 'b'.repeat(64),
};

// An approved-but-not-yet-admitted claim keeps waiting: the approver's
// admission event carries the signed claim, and the invitee never re-mints.
{
  const session = new JoinSession({ inputs: INPUTS });
  const approved = { status: 'pending', have: 1, need: 1,
    approvals: [{ signer: 'owner' }], admitting: ['owner'] };
  const state = session._fromLedger(approved);
  assert.equal(state.state, 'pending');
  assert.deepEqual([state.have, state.need], [1, 1]);
  assert.equal(typeof session.finalize, 'undefined');
  assert.equal(session._fromLedger({ status: 'admitted' }).state, 'admitted');
}

// A SecureChannel-shaped stub whose replies are scripted per op and per Nth
// call to that op. A handler may return an object (encoded reply), a raw
// string (a non-{v:1} link refusal), or throw (an offline channel).
class ScriptedChannel {
  constructor(handler) {
    this.handler = handler;
    this.sent = [];
    this.calls = { context: 0, submit: 0, status: 0 };
  }

  async sendMessage(bytes) {
    this._last = JSON.parse(td.decode(bytes).replace(/\n$/, ''));
    this.sent.push(this._last);
  }

  async recvMessage() {
    const req = this._last;
    this.calls[req.op] += 1;
    const reply = this.handler(req, this.calls[req.op]); // may throw
    if (typeof reply === 'string') return te.encode(reply);
    return te.encode(`${canonicalJson(reply)}\n`);
  }
}

const okContext = (over = {}) => ({
  v: 1, status: 'ok', genesis_id: GENESIS, heads: HEADS, max_hlc: MAXHLC,
  org_name: 'Anchore', org_description: 'container security',
  org_icon: 'data:image/png;base64,AAAA', granted_role: 'member',
  invite_expiry: [99999, 0], ...over,
});

const stubCeremony = async ({ context, inputs, passphrase }) => {
  // The seam gets the context and inputs; the passphrase passes THROUGH the
  // controller untouched (it must never inspect or retain it).
  assert.equal(passphrase, 'correct horse');
  assert.equal(context.orgSlug, ORG);
  return {
    event: { parents: HEADS, kind: 'member.claim', payload: { invite_ref: inputs.inviteRef } },
    personaPub: PERSONA,
    claimKey: CLAIMKEY,
    kemPrivateKey: { secret: 'per-org-kem-private' },
    kemCredential: { pub: 'per-org-kem-public' },
  };
};

// 1. connect -> 'org', brand lit, context stashed, one op:context sent.
{
  const ch = new ScriptedChannel((req) => (req.op === 'context' ? okContext() : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  const r = await s.connect();
  assert.equal(r.state, 'org');
  assert.equal(r.brand.orgName, 'Anchore');
  assert.equal(r.brand.orgIcon.startsWith('data:image/'), true);
  assert.equal(r.grantedRole, 'member');
  assert.equal(s.ready(), true);
  assert.deepEqual(ch.sent[0], { v: 1, op: 'context' });
  assert.equal(ch.sent.length, 1);
  assert.deepEqual(s.context, {
    transport: s.transport, orgSlug: ORG, genesisId: GENESIS,
    heads: HEADS, maxHlc: MAXHLC, grantedRole: 'member',
    inviteExpiry: [99999, 0], binding: null, approvalPolicy: null,
    presentation: {
      orgName: 'Anchore', orgDescription: 'container security',
      orgColor: null, orgIcon: 'data:image/png;base64,AAAA',
      sponsorName: null, sponsorByline: null, sponsorAvatar: null,
      sponsorPub: null,
    },
  });
}

// 1b. Sponsor presentation maps through connect(): byline retained, avatar
// accepted only on the bounded image allowlist, sponsorPub kept as secondary
// provenance. (r7kk4)
{
  const ch = new ScriptedChannel((req) => (req.op === 'context'
    ? okContext({
        sponsor_pub: 'a'.repeat(64), sponsor_name: 'Ada',
        sponsor_byline: 'founder',
        sponsor_avatar: 'data:image/webp;base64,QQ==',
      })
    : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  await s.connect();
  assert.deepEqual(s.context.presentation, {
    orgName: 'Anchore', orgDescription: 'container security',
    orgColor: null, orgIcon: 'data:image/png;base64,AAAA',
    sponsorName: 'Ada', sponsorByline: 'founder',
    sponsorAvatar: 'data:image/webp;base64,QQ==',
    sponsorPub: 'a'.repeat(64),
  });
}

// 1c. A sponsor_avatar that is not a bounded jpeg/png/webp data: URI is
// DROPPED (never rendered): remote URLs, non-image data: URIs, non-strings.
for (const bad of [
  'https://cdn.example/a.png',
  '/uploads/a.png',
  'data:image/gif;base64,QQ==',
  'data:text/html;base64,QQ==',
  12345,
]) {
  const ch = new ScriptedChannel((req) => (req.op === 'context'
    ? okContext({ sponsor_pub: 'a'.repeat(64), sponsor_avatar: bad })
    : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  await s.connect();
  assert.equal(s.context.presentation.sponsorAvatar, null);
  // sponsorPub survives as secondary provenance even when the avatar is dropped.
  assert.equal(s.context.presentation.sponsorPub, 'a'.repeat(64));
}

// 1d. Each allowed avatar MIME is accepted verbatim.
for (const good of [
  'data:image/jpeg;base64,QQ==',
  'data:image/png;base64,QQ==',
  'data:image/webp;base64,QQ==',
]) {
  const ch = new ScriptedChannel((req) => (req.op === 'context'
    ? okContext({ sponsor_avatar: good })
    : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  await s.connect();
  assert.equal(s.context.presentation.sponsorAvatar, good);
}

// Authentication failure is security truth and sends no encrypted operation.
{
  let channelUsed = false;
  const error = new Error('bad transcript signature');
  error.autonetKind = 'security';
  const s = new JoinSession({
    inputs: INPUTS,
    openChannel: async () => { channelUsed = true; throw error; },
    runCeremony: async () => { throw new Error('must not run'); },
  });
  const r = await s.connect();
  assert.equal(channelUsed, true);
  assert.deepEqual(r, { state: 'security', reason: 'link-authentication-failed' });
  assert.equal(s.ready(), false);
  await assert.rejects(s.accept(), /before a successful connect/);
}

// 2. connect -> 'closed' (LEDGER truth) on a gone invite.
{
  const ch = new ScriptedChannel(() => ({ v: 1, status: 'gone', reason: 'invite-already-claimed' }));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  const r = await s.connect();
  assert.equal(r.state, 'closed');
  assert.equal(r.reason, 'invite-already-claimed');
  assert.equal(s.ready(), false);
}

// 3. connect -> 'link-lost' (LINK truth) when the org is unreachable.
{
  const s = new JoinSession({
    inputs: INPUTS,
    openChannel: async () => { throw new Error('no route to org'); },
  });
  const r = await s.connect();
  assert.equal(r.state, 'link-lost');
  assert.equal(r.reason, 'org-unreachable');
}

// 4. connect -> 'link-lost' when the channel returns a non-{v:1} refusal.
{
  const ch = new ScriptedChannel(() => 'REFUSED');
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  const r = await s.connect();
  assert.equal(r.state, 'link-lost');
  assert.equal(r.reason, 'link-failed');
}

// 5. A remote-URL org_icon is dropped, never rendered (r7kk4 defence).
{
  const ch = new ScriptedChannel(() => okContext({ org_icon: 'https://evil.example/pixel.png' }));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  const r = await s.connect();
  assert.equal(r.state, 'org');
  assert.equal(r.brand.orgIcon, null);
}

// 6. accept() with no ceremony seam refuses (HELD) rather than pretending.
{
  const ch = new ScriptedChannel(() => okContext());
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch });
  await s.connect();
  await assert.rejects(s.accept('correct horse'), /not enabled/);
}

// 7. Full ladder: connect -> accept (submit pending) -> poll -> admitted.
{
  const ch = new ScriptedChannel((req, nth) => {
    if (req.op === 'context') return okContext();
    if (req.op === 'submit') return { v: 1, status: 'pending', approvals: { have: 0, need: 2 } };
    return nth < 2
      ? { v: 1, status: 'pending', approvals: { have: 1, need: 2 } }
      : { v: 1, status: 'admitted' };
  });
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runCeremony: stubCeremony });
  assert.equal((await s.connect()).state, 'org');
  const accepted = await s.accept('correct horse');
  assert.equal(accepted.state, 'pending');
  assert.equal(ch.sent.some((m) => m.op === 'submit' && typeof m.event === 'string'), true);
  const progress = [];
  const terminal = await s.pollUntilTerminal({
    delay: () => Promise.resolve(),
    onProgress: (p) => progress.push(p),
  });
  assert.equal(terminal.state, 'admitted');
  assert.equal(progress.length >= 1, true); // saw at least one pending tick
  // finding b: the invitee's own KEM private key is captured for the page to
  // persist locally on admission, but is NEVER put on the wire.
  assert.deepEqual(s.kemPrivateKey, { secret: 'per-org-kem-private' });
  assert.equal(
    JSON.stringify(ch.sent).includes('per-org-kem-private'),
    false,
    'kemPrivateKey must never be transmitted over the channel',
  );
  // the submitted event's parents matched the context heads (claim.js enforces)
  const submit = ch.sent.find((m) => m.op === 'submit');
  assert.deepEqual(JSON.parse(submit.event).parents, HEADS);
  // status op carried persona_pub, never invite_ref
  const status = ch.sent.find((m) => m.op === 'status');
  assert.equal(status.persona_pub, PERSONA);
  assert.equal(status.invite_ref, undefined);
}

// 8. accept() -> 'closed' (LEDGER truth) when submit is rejected.
{
  const ch = new ScriptedChannel((req) => {
    if (req.op === 'context') return okContext();
    return { v: 1, status: 'rejected', reason: 'invite-not-in-ancestry' };
  });
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runCeremony: stubCeremony });
  await s.connect();
  const r = await s.accept('correct horse');
  assert.equal(r.state, 'closed');
  assert.equal(r.ledgerStatus, 'rejected');
  assert.equal(r.reason, 'invite-not-in-ancestry');
}

// 9. accept() -> 'link-lost' (LINK truth) when submit throws mid-flight.
{
  const ch = new ScriptedChannel((req) => {
    if (req.op === 'context') return okContext();
    throw new Error('channel dropped');
  });
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runCeremony: stubCeremony });
  await s.connect();
  const r = await s.accept('correct horse');
  assert.equal(r.state, 'link-lost');
  assert.equal(r.reason, 'submit-failed');
}

console.log('accept-controller: all assertions passed');

// bootstrap() pages the ledger: it asks again with `after` while the reply
// says there is more, and returns the concatenated event list.
{
  const session = new JoinSession({ inputs: INPUTS });
  session.context = {};
  session.personaPub = PERSONA;
  session.bootstrapProof = 'ab'.repeat(32);
  const channel = new ScriptedChannel((req) => {
    assert.equal(req.op, 'bootstrap');
    if (req.after === 0) return { v: 1, status: 'ok', events: ['e0', 'e1'], more: true, binding: { org_uuid: ORG } };
    if (req.after === 2) return { v: 1, status: 'ok', events: ['e2'], more: false, binding: { org_uuid: ORG } };
    throw new Error(`unexpected page after=${req.after}`);
  });
  channel.calls.bootstrap = 0;
  session.channel = channel;
  const material = await session.bootstrap();
  assert.deepEqual(material.events, ['e0', 'e1', 'e2']);
  assert.equal(material.binding.org_uuid, ORG);
  assert.deepEqual(channel.sent.map((m) => m.after), [0, 2]);
  // Every page carries the persona's bootstrap proof (N6).
  assert.deepEqual(channel.sent.map((m) => m.proof), ['ab'.repeat(32), 'ab'.repeat(32)]);
}

// bootstrap() keeps the FIRST page's checkpoint: the sponsor reads its
// adopted record before serving events, so every later page's events
// contain that record's head; a record adopted mid-paging could name a
// head that was not served.
{
  const session = new JoinSession({ inputs: INPUTS });
  session.context = {};
  session.personaPub = PERSONA;
  const first = { seq: 1, ledger_head: 'h1' };
  const later = { seq: 2, ledger_head: 'h2' };
  const channel = new ScriptedChannel((req) => {
    if (req.after === 0) return { v: 1, status: 'ok', events: ['e0'], more: true, binding: { org_uuid: ORG }, checkpoint: first };
    if (req.after === 1) return { v: 1, status: 'ok', events: ['e1'], more: false, binding: { org_uuid: ORG }, checkpoint: later };
    throw new Error(`unexpected page after=${req.after}`);
  });
  channel.calls.bootstrap = 0;
  session.channel = channel;
  const material = await session.bootstrap();
  assert.deepEqual(material.events, ['e0', 'e1']);
  assert.deepEqual(material.checkpoint, first);
}

// A sponsor that adopted nothing serves checkpoint null; bootstrap() reports
// null, never undefined, so the install body carries an explicit absence.
{
  const session = new JoinSession({ inputs: INPUTS });
  session.context = {};
  session.personaPub = PERSONA;
  const channel = new ScriptedChannel(() => ({ v: 1, status: 'ok', events: ['e0'], more: false, binding: { org_uuid: ORG } }));
  channel.calls.bootstrap = 0;
  session.channel = channel;
  assert.equal((await session.bootstrap()).checkpoint, null);
}

// R1. A consumed invitation that still names its ledger is a resumable close:
// the channel stays open, resume() re-derives the persona through the identity
// seam (no claim minted, no submit), asks the ledger for THIS persona's
// standing, and 'admitted' comes back exactly as after a live poll.
{
  const gone = { v: 1, status: 'gone', reason: 'invite-already-claimed', genesis_id: GENESIS };
  const ch = new ScriptedChannel((req) => {
    if (req.op === 'context') return gone;
    if (req.op === 'status') {
      assert.equal(req.persona_pub, PERSONA);
      return { v: 1, status: 'admitted' };
    }
    throw new Error(`unexpected op ${req.op}`);
  });
  let identityCalls = 0;
  const identity = async ({ genesisId, inviteRef }) => {
    identityCalls += 1;
    assert.equal(genesisId, GENESIS);
    assert.equal(inviteRef, INVITE);
    return { personaPub: PERSONA, claimKey: CLAIMKEY,
      kemPrivateKey: { secret: 'per-org-kem-private' }, kemCredential: { pub: 'per-org-kem-public' } };
  };
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runIdentityCeremony: identity });
  const closed = await s.connect();
  assert.equal(closed.state, 'closed');
  assert.equal(closed.reason, 'invite-already-claimed');
  assert.equal(closed.resumable, true);
  assert.equal(s.ready(), false);
  assert.deepEqual(s.resumable, { genesisId: GENESIS });
  const result = await s.resume();
  assert.equal(identityCalls, 1);
  assert.equal(result.state, 'admitted');
  assert.equal(s.personaPub, PERSONA);
  assert.equal(s.claimKey, CLAIMKEY);
  assert.equal(s.context.genesisId, GENESIS);
  assert.equal(ch.calls.submit, 0, 'resume never submits a claim');
  assert.deepEqual(ch.sent.map((m) => m.op), ['context', 'status']);
  // bootstrap() is reachable from the resumed session, as after a live poll.
  assert.equal(typeof s.bootstrap, 'function');
}

// R2. Without a genesis id (an org whose code does not name it) the close is
// NOT resumable and resume() refuses rather than guessing a persona.
{
  const ch = new ScriptedChannel((req) => (req.op === 'context'
    ? { v: 1, status: 'gone', reason: 'invite-already-claimed' } : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runIdentityCeremony: async () => ({}) });
  const closed = await s.connect();
  assert.equal(closed.state, 'closed');
  assert.equal(closed.resumable, undefined);
  assert.equal(s.resumable, null);
  await assert.rejects(() => s.resume(), /consumed invitation/);
}

// R3. Only a used-up invitation resumes: expired or unknown ones stay closed.
for (const reason of ['invite-expired', 'invite-not-found']) {
  const ch = new ScriptedChannel((req) => (req.op === 'context'
    ? { v: 1, status: 'gone', reason, genesis_id: GENESIS } : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runIdentityCeremony: async () => ({}) });
  const closed = await s.connect();
  assert.equal(closed.reason, reason);
  assert.equal(closed.resumable, undefined);
}

// R4. The invitation was someone else's: the ledger answers 'absent' for this
// persona and the resume is an authoritative close, carried verbatim.
{
  const ch = new ScriptedChannel((req) => {
    if (req.op === 'context') return { v: 1, status: 'gone', reason: 'invite-exhausted', genesis_id: GENESIS };
    if (req.op === 'status') return { v: 1, status: 'absent' };
    throw new Error(`unexpected op ${req.op}`);
  });
  const identity = async () => ({ personaPub: PERSONA, claimKey: CLAIMKEY });
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runIdentityCeremony: identity });
  assert.equal((await s.connect()).resumable, true);
  const result = await s.resume();
  assert.equal(result.state, 'closed');
  assert.equal(result.reason, 'absent');
}

// R5. Cancelling the unlock is not an error: resume() reports null and the
// session is untouched, so the control can be offered again.
{
  const ch = new ScriptedChannel((req) => (req.op === 'context'
    ? { v: 1, status: 'gone', reason: 'invite-already-claimed', genesis_id: GENESIS } : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runIdentityCeremony: async () => null });
  await s.connect();
  assert.equal(await s.resume(), null);
  assert.equal(s.personaPub, null);
  assert.equal(ch.calls.status, 0);
}

// R6. No identity seam wired: resume() refuses up front.
{
  const s = new JoinSession({ inputs: INPUTS });
  s.resumable = { genesisId: GENESIS };
  s.transport = {};
  await assert.rejects(() => s.resume(), /identity ceremony is not enabled/);
}

// A stale-heads refusal of the claim is retried: the context is re-read over
// the same channel and the claim minted again over the fresh heads (P0 run 14:
// a co-member's events landed between the context read and the submit).
{
  const FRESH = ['3'.repeat(64)];
  const ch = new ScriptedChannel((req, n) => {
    if (req.op === 'context') return okContext(n === 1 ? {} : { heads: FRESH });
    if (req.op === 'submit') {
      return n === 1 ? { v: 1, status: 'rejected', reason: 'stale-heads' } : { v: 1, status: 'admitted' };
    }
    return {};
  });
  const mintedOver = [];
  const ceremony = async ({ context, inputs }) => {
    mintedOver.push(context.heads);
    return { event: { parents: context.heads, kind: 'member.claim', payload: { invite_ref: inputs.inviteRef } },
             personaPub: PERSONA, claimKey: CLAIMKEY };
  };
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch, runCeremony: ceremony });
  assert.equal((await s.connect()).state, 'org');
  const r = await s.accept('pw');
  assert.equal(r.state, 'admitted');
  assert.deepEqual(mintedOver, [HEADS, FRESH]);
  assert.equal(ch.calls.submit, 2);
  assert.equal(ch.calls.context, 2);
}

// Any other refusal is returned as it is, with no second claim.
{
  const ch = new ScriptedChannel((req) => (req.op === 'context' ? okContext()
    : req.op === 'submit' ? { v: 1, status: 'rejected', reason: 'invite-exhausted' } : {}));
  const s = new JoinSession({ inputs: INPUTS, openChannel: async () => ch,
    runCeremony: async ({ context }) => ({ event: { parents: context.heads }, personaPub: PERSONA, claimKey: CLAIMKEY }) });
  await s.connect();
  const r = await s.accept('pw');
  assert.notEqual(r.state, 'admitted');
  assert.equal(ch.calls.submit, 1);
}

// ── waiting to be let in ─────────────────────────────────────────────
const waiting = async (channels, expiry = Date.now() + 3600_000) => {
  let opened = 0;
  const s = new JoinSession({ inputs: INPUTS,
    openChannel: async () => {
      const next = channels[Math.min(opened, channels.length - 1)];
      opened += 1;
      if (next instanceof Error) throw next;
      return next;
    },
    runCeremony: async ({ context }) => ({ event: { parents: context.heads }, personaPub: PERSONA, claimKey: CLAIMKEY }) });
  await s.connect();
  s.context = { ...s.context, inviteExpiry: expiry };
  assert.equal((await s.accept('pw')).state, 'pending');
  return { s, opened: () => opened };
};
const taker = (status) => new ScriptedChannel((req, n) => (req.op === 'context' ? okContext()
  : req.op === 'submit' ? { v: 1, status: 'pending', have: 0, need: 1 } : status(n)));

// W1. The line drops: a new one is opened, and the waiting goes on to the end.
{
  const first = taker(() => { throw new Error('dropped'); });
  const second = taker((n) => (n === 1 ? { v: 1, status: 'pending', have: 0, need: 1 } : { v: 1, status: 'admitted' }));
  const { s, opened } = await waiting([first, new Error('offline'), second]);
  const seen = [];
  const r = await s.pollUntilTerminal({ delay: async () => {}, onProgress: (p) => seen.push(!!p.unreachable) });
  assert.equal(r.state, 'admitted');
  assert.deepEqual(seen, [true, true, false]);
  assert.equal(opened(), 3);
  assert.equal(s.context.transport, s.transport);
}

// W2. Another computer of the organization answers and holds no request: that
// ends nothing while the invitation counts, nor when it hasn't heard of it yet.
for (const context of [okContext(), { v: 1, status: 'gone', reason: 'invite-not-found' }]) {
  const first = taker(() => { throw new Error('dropped'); });
  const other = new ScriptedChannel((req) => (req.op === 'context' ? context : { v: 1, status: 'absent' }));
  const { s } = await waiting([first, other]);
  await s.pollOnce();
  const r = await s.pollOnce();
  assert.equal(r.state, 'pending');
  assert.equal(r.elsewhere, true);
}

// W3. The waiting has an end, and says which.
for (const [reason, said] of [['invite-expired', 'invite-expired'],
  ['invite-exhausted', 'invite-exhausted'], ['invite-not-found', 'invite-withdrawn']]) {
  const first = taker(() => { throw new Error('dropped'); });
  const other = new ScriptedChannel((req) => (req.op === 'context'
    ? { v: 1, status: 'gone', reason, genesis_id: GENESIS } : { v: 1, status: 'absent' }));
  const { s } = await waiting([first, other]);
  await s.pollOnce();
  const r = await s.pollOnce();
  assert.deepEqual([r.state, r.reason, r.waited], ['closed', said, true]);
}

// W4. Let in between the two questions: the ledger's answer counts.
{
  const first = taker(() => { throw new Error('dropped'); });
  const other = new ScriptedChannel((req, n) => (req.op === 'context'
    ? { v: 1, status: 'gone', reason: 'invite-exhausted', genesis_id: GENESIS }
    : { v: 1, status: n === 1 ? 'absent' : 'admitted' }));
  const { s } = await waiting([first, other]);
  await s.pollOnce();
  assert.equal((await s.pollOnce()).state, 'admitted');
}

// W5. Nobody answers any more and the invitation has run out.
{
  const { s } = await waiting([taker(() => { throw new Error('dropped'); }), new Error('offline')], Date.now() - 1);
  const r = await s.pollOnce();
  assert.deepEqual([r.state, r.reason], ['closed', 'invite-expired']);
}

// W6. The computer that holds the request says it ended.
{
  const { s } = await waiting([taker(() => ({ v: 1, status: 'rejected', reason: 'claim-expired' }))]);
  const r = await s.pollOnce();
  assert.deepEqual([r.state, r.reason, r.waited], ['closed', 'claim-expired', true]);
}
