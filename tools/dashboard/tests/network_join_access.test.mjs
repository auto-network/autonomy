/* The workspace-access choice on the invitation (design 946b0cec): a late
 * answer never undoes a tap, and keeping reads the choice once.
 *
 *   node --test tools/dashboard/tests/network_join_access.test.mjs
 */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';

const { JSDOM } = createRequire(import.meta.url)('jsdom');
const SOURCE = fs.readFileSync(new URL('../static/js/network-join.js', import.meta.url), 'utf8');
const RADIOS = `<div class="njoin">
  <input type="radio" name="workspace-access" value="sandboxed" checked>
  <input type="radio" name="workspace-access" value="full"></div>`;

function page(answer) {
  const w = new JSDOM('<!doctype html><body>' + RADIOS + '</body>', { runScripts: 'outside-only', url: 'http://localhost/network/join' }).window;
  const sent = [];
  let release;
  const held = new Promise((r) => { release = r; });
  w.fetch = async (url, options = {}) => {
    if ((options.method || 'GET') === 'GET') { await held; return { ok: true, json: async () => answer }; }
    const body = JSON.parse(options.body);
    sent.push(body);
    return { ok: true, json: async () => body };
  };
  w.eval(SOURCE);
  const access = w.AutonomyNetworkJoin._access;
  access.setInvite('ab'.repeat(32));
  const radio = (v) => w.document.querySelector(`input[value="${v}"]`);
  const tap = (v) => radio(v).click();          // as a person taps: no change event on the one chosen already
  return { w, access, radio, tap, sent, release };
}

test('Sandboxed stands until somebody chooses; a kept Full trust comes back when nothing was tapped', async () => {
  const { access, radio, release } = page({ full: true });
  const reading = access.read();
  release(); await reading;
  assert.equal(radio('full').checked, true);
});

test('the answer that comes after a tap changes nothing', async () => {
  const { access, radio, tap, release, sent } = page({ full: true });
  const reading = access.read();
  tap('sandboxed');                         // tapped before the slow answer came
  release(); await reading;
  assert.equal(radio('sandboxed').checked, true, 'Full trust is not put back');
  await access.keep();
  assert.deepEqual(sent, [{ full: false }], 'what was tapped is kept');
});

test('what was read and shown untouched is kept by nobody; a choice not read is kept as shown', async () => {
  // Asked with Full, joined, later Sandboxed on the organization's page;
  // the link opened again and Finish joining: the page read Full, nobody
  // touched it, and nothing is stored as if said now.
  let p = page({ full: true });
  let reading = p.access.read(); p.release(); await reading;
  await p.access.keep();
  assert.deepEqual(p.sent, [], 'no PUT for what was only read');
  // Touched, even back to the same: kept.
  p.tap('sandboxed'); p.tap('full');
  await p.access.keep();
  assert.deepEqual(p.sent, [{ full: true }]);
  // Nothing kept before (null): Sandboxed shown is kept.
  p = page({ full: null });
  reading = p.access.read(); p.release(); await reading;
  await p.access.keep();
  assert.deepEqual(p.sent, [{ full: false }]);
  // The reading never came: what the person sees is what counts.
  p = page({ full: true });
  await p.access.keep();
  assert.deepEqual(p.sent, [{ full: false }]);
});

test('a tap on Sandboxed, chosen from the start, counts as touched', async () => {
  const p = page({ full: true });
  const reading = p.access.read();
  p.tap('sandboxed');                       // already checked: click only, no change
  p.release(); await reading;
  assert.equal(p.radio('sandboxed').checked, true);
  await p.access.keep();
  assert.deepEqual(p.sent, [{ full: false }]);
});
