import test from 'node:test';
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');
import { openApprovalDialog, localHref } from '../static/js/components/approval-dialog.js';
import { failureWords, setCachedConfirmDelayForTest } from '../static/js/components/approval-experiment.js';
// A short window keeps the cancel test's real wait small; it still has to
// outlast the window for the no-authorize assertion to mean anything.
setCachedConfirmDelayForTest(100);

let dom, handle;
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
function deferred() { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; }
const q = selector => selector === '#origin' ? document.querySelector(selector) : document.querySelector('[data-testid=approval-dialog]')?.shadowRoot.querySelector(selector);
function open(extra = {}) {
  handle = openApprovalDialog({
    review: { title: 'Allow dashboard access', intro: 'Browser access', requester: { name: 'Release session', href: '/session/workspace/release' } },
    result: { working: 'Allowing access', success: 'Access allowed', fact: { name: 'Release session', href: '/session/workspace/release' } },
    authorize: async () => ({}), execute: async () => ({execution:{ok:true}}), ...extra,
  });
  return handle;
}
test.beforeEach(() => {
  dom = new JSDOM('<button id="origin">Open request</button>', { url: 'https://example.test' });
  global.window = dom.window; global.document = dom.window.document;
  window.matchMedia = query => ({ matches: query.includes('max-width') });
  window.Element.prototype.getAnimations=()=>[]; window.Element.prototype.animate=()=>({cancel(){}}); q('#origin').focus();
});
test.afterEach(() => { handle?.dispose(); dom.window.close(); });

test('review, close, Escape and session navigation never authorize or decline', () => {
  let calls = 0;
  const options = { authorize: async () => { calls++; }, decline: async () => { calls++; } };
  for (const action of ['close', 'escape', 'session']) {
    open(options);
    assert.equal(q('#auth').hidden, true);
    if (action === 'close') q('#close').click();
    if (action === 'escape') handle.root.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape' }));
    if (action === 'session') {
      const link = q('#requester-link');
      assert.equal(link.getAttribute('href'), '/session/workspace/release');
      link.addEventListener('click', event => event.preventDefault()); link.click();
    }
    assert.equal(document.querySelector('[data-testid=approval-dialog]'), null);
    assert.equal(calls, 0);
  }
});

test('a request that no longer stands asks for nothing to be typed', () => {
  const review = { title: 'Store a sign-in', requester: { name: 'Session' }, secretEntry: { label: 'Username' }, secretEntry2: { label: 'Password' } };
  for (const unavailable of ['', 'This request is no longer available.']) {
    open({ review: { ...review, unavailable } });
    assert.equal(q('#secret-entry').hidden, !!unavailable);
    assert.equal(q('#secret-2').hidden, !!unavailable);
    assert.equal(q('#review-unavailable').textContent, unavailable);
    assert.equal(q('#primary').disabled, true);
    handle.dispose();
  }
});

test('mobile Back aborts factors, keeps review and permits another attempt', async () => {
  let writes = 0, firstSignal;
  open({ authorize: ({ view, signal }) => {
    firstSignal = signal; view({policy:{op:'factor',factor_id:'password'},done:[],busy:false,password(){},passkey(){}});
    return new Promise(resolve => signal.addEventListener('abort', () => resolve({}), { once: true }));
  }, execute: async () => { writes++; } });
  q('#primary').click();
  assert.ok(q('.auth-panel input'));
  assert.notEqual(document.activeElement.type, 'password');
  q('.auth-panel-close').click(); await tick();
  assert.equal(firstSignal.aborted, true);
  assert.equal(q('.auth-panel'), null);
  assert.equal(q('#review').hidden, false);
  assert.equal(writes, 0);
  assert.equal(q('#primary').disabled, false);
});

test('authentication moves immediately to working result; execution updates in place', async () => {
  const operation = deferred(); let authenticated, writes = 0;
  const authority = deferred();
  open({ authorize: options => { authenticated = options.onAuthenticated; return authority.promise; },
    execute: async () => { writes++; await operation.promise; return {execution:{ok:true}}; } });
  q('#primary').click(); authenticated();
  const result = q('#result');
  assert.equal(result.hidden, false); assert.match(result.textContent, /Allowing access/);
  assert.equal(handle.close(), false);
  authority.resolve({}); await tick(); assert.equal(writes, 1);
  operation.resolve(); await tick();
  assert.equal(q('#result'), result);
  assert.match(result.textContent, /Access allowed/);
  assert.match(result.textContent, /Release session/);
});

test('green authorization can be cancelled by second tap or Cancel before any authority work', async () => {
  let calls = 0;
  for (const cancel of ['#primary', '#secondary']) {
    open({ retained: true, authorize: async () => { calls++; return {}; } });
    q('#primary').click();
    assert.ok(q('#primary').classList.contains('pending'));
    q(cancel).click();
    assert.equal(q('#primary').classList.contains('pending'), false);
    assert.equal(q('#review').hidden, false);
    handle.close();
  }
  await new Promise(resolve => setTimeout(resolve, 300));
  assert.equal(calls, 0);
});

test('only explicit confirmed Decline decides; receipt is not a success check', async () => {
  let declines = 0;
  open({ decline: async () => { declines++; } });
  q('#secondary').click(); assert.equal(declines, 0);
  q('#primary').click(); await tick();
  assert.equal(declines, 1);
  assert.match(q('#result').textContent, /Request declined/);
  assert.ok(q('.result-mark').classList.contains('declined'));
});

test('operation error never shows success or automatically resubmits', async () => {
  let calls = 0;
  open({ execute: async () => { calls++; throw new Error('Link could not be published'); } });
  q('#primary').click(); await tick();
  assert.equal(calls, 1);
  assert.match(q('#result').textContent, /Link could not be published/);
  assert.equal(q('#primary').textContent, 'Done');
});

test('navigation accepts only local product paths', () => {
  assert.equal(localHref('/graph/abc'), '/graph/abc');
  for (const value of ['//external.test', '/\\external.test', 'javascript:alert(1)', '/\n/external.test']) assert.equal(localHref(value), null);
});

// The approved layout (design 3118c0fe rev d909289c): fields under the title,
// one effect sentence, and the receipt repeating the fields with what was chosen.
const rows = root => [...root.querySelectorAll('.field')].map(f => [f.querySelector('.label').textContent, f.querySelector('.value').textContent.trim()]);
test('fields render in order directly under the title, then the effect, then the requester', () => {
  open({ review: { title: 'T', requester: { name: 'Release session' }, effect: 'It happens.',
    fields: [{ label: 'Secret', value: 'Cosign release signing key' }, { label: 'Command', value: 'gh release create v1', mono: true }] } });
  assert.deepEqual(rows(q('#fields')), [['Secret', 'Cosign release signing key'], ['Command', 'gh release create v1']]);
  assert.equal(q('#title').nextElementSibling, q('#fields'));
  assert.equal(q('#effect').textContent, 'It happens.');
  assert.equal(q('#effect').nextElementSibling, q('#requester-link'));
  assert.equal(q('.field .value.mono').querySelectorAll('.tok').length, 4);
  assert.equal(q('.resource').hidden, true);
  assert.equal(q('#facts').hidden, true);
});

test('a duration field holds the select, and the receipt shows the option chosen', async () => {
  const select = document.createElement('select');
  for (const [v, t] of [['86400', 'In 1 day'], ['604800', 'In 7 days']]) { const o = document.createElement('option'); o.value = v; o.textContent = t; select.append(o); }
  const controls = document.createElement('div'); controls.append(select);
  open({ review: { title: 'T', kind: 'service', requester: { name: 'Phone' }, controls,
    fields: [{ label: 'Device', value: 'iPhone' }, { label: 'Expires', control: 'duration' }] } });
  assert.ok(q('#fields #duration'));
  q('#duration').value = '604800';
  q('#primary').click();
  for (let i = 0; i < 100 && q('#result').hidden; i++) await tick();
  for (let i = 0; i < 100 && q('.result-mark').classList.contains('working'); i++) await tick();
  assert.deepEqual(rows(q('#receipt')), [['Device', 'iPhone'], ['Expires', 'In 7 days']]);
  assert.equal(select.value, '604800');
});

test('a machine field holds the editable name, which gates approval and reaches the receipt', async () => {
  open({ review: { title: 'T', kind: 'fleet', code: '482 917', requester: { name: 'New machine' },
    fields: [{ label: 'Machine', control: 'machine' }, { label: 'Code to compare', value: '482 917', mono: true }] } });
  assert.equal(q('#machine-name').closest('.field').querySelector('.label').textContent, 'Machine');
  q('#code-matches').checked = true; q('#code-matches').dispatchEvent(new window.Event('change'));
  assert.equal(q('#primary').disabled, true);
  q('#machine-name').value = 'Studio'; q('#machine-name').dispatchEvent(new window.Event('input'));
  assert.equal(q('#primary').disabled, false);
  q('#primary').click();
  for (let i = 0; i < 100 && (q('#result').hidden || q('.result-mark').classList.contains('working')); i++) await tick();
  assert.equal(rows(q('#receipt'))[0][1], 'Studio');
});

const failed = (message, extra = {}) => Object.assign(new Error(message), extra);
test('a decision the server says it did not store says so, for both answers, and the raw word goes to the console', async () => {
  const logged = [], was = console.error; console.error = (...a) => logged.push(a);
  try {
    for (const button of ['#primary', '#secondary']) {
      open({ execute: async () => { throw failed('not_stored', { status: 503 }); }, decline: async () => { throw failed('not_stored', { status: 503 }); } });
      q(button).click(); if (button === '#secondary') q('#primary').click();
      await new Promise(r => setTimeout(r, 160));
      assert.equal(q('#result-title').textContent, 'That wasn\u2019t saved');
      assert.equal(q('#result-copy').textContent, 'Nothing was approved or declined. Open the request again and try once more.');
      handle.dispose();
    }
  } finally { console.error = was; }
  assert.equal(logged.length, 2);
  assert.equal(logged[0][1].message, 'not_stored');
});
test('when nobody knows whether it was stored, that is what it says', () => {
  const title = 'We can\u2019t tell whether that was saved';
  for (const e of [new TypeError('Failed to fetch'), failed('unavailable', { status: 503 }), failed('HTTP 502', { status: 502 }),
    failed('This request is no longer available.', { status: 502 }), failed('Its own words', { code: 'unavailable' })])
    assert.deepEqual(failureWords(e), [title, 'Open the request again to see.']);
});
test('a refusal with words of its own keeps them', () => {
  for (const [m, x] of [['the registry refused the link', {}], ['This request is no longer available.', { status: 404 }], ['This request was not completed.', {}]])
    assert.deepEqual(failureWords(failed(m, x)), ['Could not complete the request', m]);
  assert.deepEqual(failureWords('unavailable'), ['Could not complete the request', 'unavailable']);   // the outcome's own text, after it was stored
});
