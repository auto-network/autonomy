/* A passkey attempt the page abandoned (Back, Skip, its time limit) never
 * reaches the server's register call, even if the device made the passkey
 * after all (round 4, B: never half registered).
 *
 *   node --test tools/dashboard/tests/passkey_abandon.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import { enrollPasskey } from '../static/js/ceremony/enrollment.js';

function fakeServer(posts) {
  return async (path, opts) => {
    posts.push(path);
    if (path.endsWith('/register-options')) {
      return { json: async () => ({ ok: true, rp_id: 'localhost', origin: 'http://localhost', nonce: 'n',
        options: { challenge: 'AAAA', user: { id: 'AAAA', name: 'm', displayName: 'm' }, excludeCredentials: [] } }) };
    }
    return { json: async () => ({ ok: true }) };
  };
}

test('a passkey made after the attempt was abandoned is never registered', async () => {
  const posts = [];
  const controller = new AbortController();
  let answer;
  const credentials = {
    create: () => new Promise((resolve) => { answer = resolve; }),   // the device is slow
  };
  const run = enrollPasskey({ root: { publicHex: 'ab'.repeat(32), signingKey: null }, credentials,
    fetchImpl: fakeServer(posts), signal: controller.signal });
  await new Promise((r) => setTimeout(r, 10));
  controller.abort();                                                // Back, Skip or the limit
  answer({ rawId: new Uint8Array(4), id: 'x', type: 'public-key', getClientExtensionResults: () => ({}) });
  await assert.rejects(run, (e) => e.name === 'AbortError');
  assert.deepEqual(posts, ['/api/identity/passkey/register-options'], 'no register call');
});
