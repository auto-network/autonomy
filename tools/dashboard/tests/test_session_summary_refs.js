// The summary frame is model output in a sandbox; the only navigation it can
// cause is a k-ref the parent validates. These pin that grammar.
const test = require('node:test');
const assert = require('node:assert');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const src = fs.readFileSync(path.join(__dirname, '..', 'static', 'js', 'components', 'session-summary.js'), 'utf8');
const ctx = { window: {}, document: {}, history: {}, setTimeout, clearInterval, setInterval };
vm.createContext(ctx);
vm.runInContext(src, ctx);
const S = ctx.window.SessionSummary;

test('valid references map to same-origin dashboard paths', () => {
  assert.strictEqual(S.refHref('bead', 'auto-k7cc8'), '/bead/auto-k7cc8');
  assert.strictEqual(S.refHref('bead', 'auto-2uxol.4'), '/bead/auto-2uxol.4');
  assert.strictEqual(S.refHref('note', 'graph://aca3dd88-50d'), '/graph/aca3dd88-50d');
  assert.strictEqual(S.refHref('session', 'auto-1222-155510@SJC'), '/session/auto-1222-155510%40SJC');
  assert.strictEqual(S.refHref('design', '3c7e290b-509e-488c-b04f-ed16569efbdf'), '/design/3c7e290b-509e-488c-b04f-ed16569efbdf');
});

test('anything else is refused', () => {
  for (const [k, r] of [
    ['url', 'https://evil.example'], ['bead', 'javascript:alert(1)'], ['note', '../../api/vault'],
    ['session', '//evil.example'], ['session', 'a b'], ['design', 'not-a-uuid'], ['commit', 'abc1234'],
    ['__proto__', 'x'], ['bead', 'auto-' + 'x'.repeat(200)],
  ]) {
    assert.strictEqual(S.refHref(k, r), null, k + ' ' + r);
  }
});

test('mixin starts closed and lays out by width', () => {
  const m = S.mixin();
  assert.strictEqual(m.summaryOpen, false);
  m._mode = 'page'; m.summaryOpen = true;
  m.viewportWidth = 390; assert.strictEqual(m.summaryLayout(), 'flip');
  m.viewportWidth = 1440; assert.strictEqual(m.summaryLayout(), 'split');
  m._mode = 'overlay'; assert.strictEqual(m.summaryLayout(), 'off');
});
