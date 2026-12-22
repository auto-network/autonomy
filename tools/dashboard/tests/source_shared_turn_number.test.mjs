// A short message ("Ok") shares the turn number of the message before it
// (auto-3bw0t). The session page must show both, and a link to the turn must
// land on the full message. Runs the page's own template and script with the
// dashboard's own Alpine, because Alpine drops entries whose keys repeat.
import test from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { createRequire } from 'node:module';
const { JSDOM } = createRequire(import.meta.url)('jsdom');

const read = p => readFileSync(new URL(p, import.meta.url), 'utf8');
const HTML = read('../templates/pages/source.html');
const CHAT = HTML.slice(HTML.indexOf('<template x-if="isChat">'));
const TEMPLATE = CHAT.slice(0, CHAT.indexOf('</div>\n      </template>') + '</div>\n      </template>'.length);

const ALL = [
  { turn_number: 1, role: 'user', content: 'Update the second machine' },
  { turn_number: 2, role: 'assistant', content: 'Shall I go ahead?' },
  { turn_number: 2, role: 'user', content: 'Ok' },
  { turn_number: 3, role: 'assistant', content: 'Done.' },
  { turn_number: 4, role: 'user', content: 'Is it on the new version?' },
  { turn_number: 4, role: 'assistant', content: 'Yes.' },
];
const settle = () => new Promise(resolve => setTimeout(resolve, 30));

async function page(entries) {
  const dom = new JSDOM(`<body><div x-data="sourcePage()" id="root">${TEMPLATE}</div></body>`,
    { runScripts: 'outside-only', url: 'https://dashboard.test/graph/abc?turn=2' });
  const { window } = dom;
  window.fetch = async () => ({ ok: true, json: async () => ({ entries: ALL }) });
  window.document.addEventListener('alpine:init', () => {
    window.Alpine.directive('markdown', (el, { expression }, { evaluateLater, effect }) => {
      const get = evaluateLater(expression);
      effect(() => get(value => { el.textContent = value; }));
    });
  });
  // The page's own init loads and routes; this test drives the parts after it.
  window.eval(read('../static/js/pages/source.js'));
  window.eval(read('../static/vendor/alpine-3.15.12.min.js'));
  await settle();
  const data = window.Alpine.$data(window.document.getElementById('root'));
  Object.assign(data, { id: 'abc', src: { id: 'abc' }, isChat: true, isContext: true, targetTurn: 2, contextWindow: 1 });
  data.allEntries = data._keyed(entries);
  data._updateVisibleEntries();
  await settle();
  const shown = () => [...window.document.querySelectorAll('[data-source-id]')]
    .map(el => el.querySelector('.text-sm').textContent);
  return { window, data, shown };
}

test('both messages with one number are shown, and a link lands on the full one', async () => {
  const { window, shown } = await page(ALL.slice(0, 4));
  assert.deepEqual(shown(), ['Update the second machine', 'Shall I go ahead?', 'Ok', 'Done.']);
  assert.match(window.document.getElementById('turn-2').textContent, /Shall I go ahead\?/);
  const ids = [...window.document.querySelectorAll('[data-source-id]')].map(el => el.id);
  assert.equal(new Set(ids).size, ids.length);
});

test('showing more context keeps them', async () => {
  const { data, shown } = await page(ALL.slice(0, 4));
  await data.showMoreContext();
  await settle();
  assert.deepEqual(shown(), ALL.map(e => e.content));
});
