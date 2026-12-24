// The front page starts whenever its first state comes, however long a busy
// computer takes for it. It used to give up after six seconds and stay blank
// until somebody loaded it again.
import test from 'node:test';
import assert from 'node:assert/strict';
import fs from 'node:fs';

const page = fs.readFileSync(new URL('../plugins/summary/page/summary-view.html', import.meta.url), 'utf8');

/** When the page's script starts, in ms, if its first state is there after *ms*; null if it never does. */
function startsAt(ms) {
  const script = page.match(/<script>\s*(\(function boot\(n,since\)\{[\s\S]*?)<\/script>/)[1];
  const marked = script.replace('if(root.dataset.init)return;', 'started();return;');
  assert.notEqual(marked, script, 'the line after the wait is another one');
  const window = { FIXTURE: null };
  let clock = 0, at = null, waiting = [];
  new Function('window', 'document', 'setTimeout', 'started', marked)(
    window, { getElementById: () => ({ dataset: {}, querySelector: () => null }) },
    (f, delay, ...args) => { waiting.push([clock + delay, () => f(...args)]); },
    () => { at = clock; });
  while (at === null && waiting.length && clock < 120000) {
    const [when, go] = waiting.shift();
    clock = when;
    if (clock >= ms) window.FIXTURE = { orgs: [] };
    go();
  }
  return at;
}

test('it starts when its first state comes, at once or late', () => {
  for (const ms of [100, 5500, 6500, 60000]) {
    const at = startsAt(ms);
    assert.ok(at !== null && at - ms <= 500, `state after ${ms} ms: started at ${at}`);
  }
});
