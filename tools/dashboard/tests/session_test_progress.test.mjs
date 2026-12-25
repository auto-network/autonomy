/* The share of a running test beside a session's title: nothing is read of a
 * test while there is none (each session's page threw two errors then), and
 * it comes and goes with the test. */
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';
import { createRequire } from 'node:module';

const { JSDOM } = createRequire(import.meta.url)('jsdom');
const read = path => fs.readFileSync(new URL(path, import.meta.url), 'utf8');

test('the share of a running test comes and goes, and no test is no error', async () => {
  const page = read('../templates/pages/session-view.html');
  const at = page.lastIndexOf('<template x-if="agentTestProgress', page.indexOf('class="agent-test-progress"'));
  const piece = page.slice(at, page.indexOf('</template>', at) + '</template>'.length);
  assert.match(piece, /agent-test-progress/);
  const dom = new JSDOM(`<body x-data="{ agentTestProgress: null }">${piece}</body>`,
    { url: 'https://example.test/', runScripts: 'outside-only', pretendToBeVisual: true });
  const { window } = dom;
  const errors = [];
  window.addEventListener('error', e => { errors.push(e.message); e.preventDefault(); });
  window.console.warn = (...args) => errors.push(args.join(' '));
  const settled = () => new Promise(resolve => setTimeout(resolve, 60));
  window.eval(read('../static/vendor/alpine-3.15.12.min.js'));
  await settled();
  const shown = () => window.document.querySelector('.agent-test-progress');
  const put = async value => { window.Alpine.$data(window.document.body).agentTestProgress = value; await settled(); };
  assert.equal(shown(), null);
  await put({ status: 'running', completed: 4, total: 10, percent: 40 });
  assert.equal(shown().textContent, '40%');
  assert.equal(shown().title, '4 of 10 tests completed');
  await put({ status: 'collecting', completed: 0, total: 0, percent: 0 });
  assert.equal(shown().textContent, '—%');
  await put(null);
  assert.equal(shown(), null);
  assert.deepEqual(errors, []);
  window.close();
});
