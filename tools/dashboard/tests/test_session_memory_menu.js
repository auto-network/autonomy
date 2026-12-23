// A session's memory limit on its card, and the menu that changes it.
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const src = fs.readFileSync(path.join(__dirname, '../static/js/lib/session-store.js'), 'utf8');

function load(replies) {
  const calls = [];
  const window = {};
  const fetch = async (url, opts) => {
    calls.push({ url, opts });
    const { status = 200, body } = replies.shift();
    return { ok: status < 400, status, json: async () => body };
  };
  vm.runInContext(src.slice(src.indexOf('window.resourcesOutside = function')),
    vm.createContext({ window, fetch, encodeURIComponent, Promise, Object, Math, JSON }));
  return { window, calls };
}

const GB = 1024;
const status = (over) => Object.assign({
  tmux_name: 's1', limit_mib: 24 * GB, used_mib: 7 * GB, default_mib: 24 * GB,
  ceiling_mib: 38 * GB, machine_mib: 48 * GB }, over);

describe('session memory', () => {
  it('shows use against the limit, and use alone without one', () => {
    const { window } = load([]);
    const plain = (n) => 'plain ' + n;
    assert.equal(window.sessionRamText({ mem_bytes: 3.1 * 2 ** 30, mem_limit_bytes: 24 * 2 ** 30 }, plain), '3.1 / 24GB');
    assert.equal(window.sessionRamText({ mem_bytes: 5 }, plain), 'plain 5');
    assert.equal(window.sessionRamText(null, plain), '—');
  });

  it('offers only limits the session fits in, and sets the chosen one', async () => {
    const { window, calls } = load([{ body: status() }, { body: status({ limit_mib: 38 * GB }) }]);
    const menus = [];
    await window.sessionMemoryMenu('s1@abc', (m) => menus.push(m));
    assert.equal(menus[0].title, 'Memory limit: 24 GB, in use 7 GB');
    assert.deepEqual(Array.from(menus[0].actions, (a) => a.label),
      ['12 GB', '18 GB', '24 GB (now)', '38 GB']);          // 6 GB is below its use
    await menus[0].actions[3].handler();
    assert.equal(calls[1].url, '/api/session/s1%40abc/memory');
    assert.deepEqual(JSON.parse(calls[1].opts.body), { limit_mib: 38 * GB });
    assert.equal(menus.length, 1);
  });

  it('says why when the limit was not changed', async () => {
    const { window } = load([{ body: status() }, { status: 409, body: { error: 'the session uses 30 GB now' } }]);
    const menus = [];
    await window.sessionMemoryMenu('s1', (m) => menus.push(m));
    await menus[0].actions[0].handler();
    assert.match(menus[1].title, /not changed: the session uses 30 GB now/);
  });
});
