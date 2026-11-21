// member.mjs join reads the link the Membership screen hands out (auto-4qkpo):
// whatever invitation-url.js builds, parseJoinLink must read back exactly,
// and an incomplete link must be refused before anything is sent.
import assert from 'node:assert/strict';
import { test } from 'node:test';

globalThis.window = { fetch: () => Promise.reject(new Error('no network in this test')) };
await import('../../invitation-url.js');
const { parseJoinLink } = await import('../node/member.mjs');

const TOKEN = '0123456789abcdef0123456789abcdef';
const CHANNEL_PUB = 'ab'.repeat(16) + 'cd'.repeat(16);
const BEARER = 'ef'.repeat(32);

test('a link the shared serializer builds parses back to its parts', () => {
  const built = window.AutonomyInvitationUrl.build(
    `https://relay.auto.network/l/${TOKEN}`, CHANNEL_PUB, BEARER);
  assert.equal(built.complete, true);
  assert.deepEqual(parseJoinLink(built.url), {
    relayHost: 'https://relay.auto.network',
    channelToken: TOKEN,
    channelPub: CHANNEL_PUB,
    bearer: BEARER,
  });
});

test('a link without its secret fragment is refused', () => {
  assert.throws(() => parseJoinLink(`https://relay.auto.network/l/${TOKEN}`), /not a complete join link/);
  assert.throws(() => parseJoinLink(`https://relay.auto.network/l/${TOKEN}#t=${BEARER}`), /not a complete join link/);
});

test('a link that is not a /l/ share path is refused', () => {
  assert.throws(() => parseJoinLink(`https://relay.auto.network/network/join#k=x&t=${BEARER}`),
    /not a complete join link/);
});
