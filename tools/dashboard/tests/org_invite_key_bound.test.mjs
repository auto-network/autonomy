// auto-yhsbs.10: mintOrgInvite with invitePub mints an invitation bound to
// the invitee's key -- the event names the key, carries no token hash, and
// no bearer exists to hand anyone.
import test from 'node:test';
import assert from 'node:assert/strict';
import {mintOrgInvite} from '../static/js/ceremony/org-invite.js';

const HOST_PUB = 'ab'.repeat(32);

async function mint(extra) {
  const posted = [];
  const fetchImpl = async (url, init = {}) => {
    if (String(url).includes('/ledger/heads')) return {ok: true, json: async () => ({heads: ['00'.repeat(32)]})};
    posted.push(JSON.parse(init.body));
    return {ok: true, json: async () => ({ok: true, invite_id: 'f0'.repeat(32)})};
  };
  const result = await mintOrgInvite({fetchImpl, org: 'ember', genesisId: '11'.repeat(32),
    personalRootSeed: new Uint8Array(32).fill(3), role: 'host', expiry: 1_900_000_000_000, ...extra});
  return {result, event: JSON.parse(posted[0].event)};
}

test('an invitation bound to the host key carries the key, no token hash and no bearer; a bearer invitation is unchanged', async () => {
  const bound = await mint({invitePub: HOST_PUB});
  assert.equal(bound.event.payload.invite_pub, HOST_PUB);
  assert.equal('token_hash' in bound.event.payload, false);
  assert.equal(bound.result.bearer, null);
  assert.equal(bound.result.inviteId, 'f0'.repeat(32));
  const bearer = await mint({});
  assert.equal('invite_pub' in bearer.event.payload, false);
  assert.match(bearer.event.payload.token_hash, /^[0-9a-f]{64}$/);
  assert.match(bearer.result.bearer, /^[0-9a-f]{64}$/);
});
