// Plugin buttons (Design Studio, mission) for a session on another machine:
// its designs live in that machine's database, so the client asks that
// machine (?_machine=, an @remote route) with the bare name, keys the answer
// by the address, and points each link at that machine's data (?machine=).
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SERVICE_JS = path.join(__dirname, '../static/js/lib/session-contributions.js');
const PUB = 'b1'.repeat(32);

function load() {
  const stores = {};
  const requests = [];
  const Alpine = {
    store(name, value) {
      if (arguments.length === 2) stores[name] = value;
      return stores[name];
    },
  };
  const windowObj = {
    Alpine,
    CSS: { supports() { return true; } },
    Autonomy: {
      fetch: async (url, options) => {
        requests.push({ url, ids: JSON.parse(options.body).session_ids });
        const ids = JSON.parse(options.body).session_ids;
        return {
          ok: true,
          json: async () => ({ sessions: Object.fromEntries(ids.map((id) => [id, [{
            id: 'design:1', kind: 'action', label: 'Design Studio',
            href: `/design/rev-1?from_session=${id}`,
          }]])) }),
        };
      },
    },
    registerHandler() {},
  };
  const sandbox = { window: windowObj, Alpine, document: { addEventListener() {} },
                    encodeURIComponent, URLSearchParams, console, setTimeout };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(SERVICE_JS, 'utf8'), sandbox, { filename: SERVICE_JS });
  Alpine.store('sessionContributions', { bySession: {} });
  return { service: windowObj.Autonomy.sessionContributions, stores, requests, window: windowObj };
}

describe('plugin buttons for sessions on several machines', () => {
  it('asks each machine for its own sessions and opens remote links there', async () => {
    const h = load();
    const remote = 'auto-9@' + PUB;
    await h.service.load(['auto-local', remote]);
    const byUrl = Object.fromEntries(h.requests.map((r) => [r.url, r.ids]));
    assert.deepEqual(byUrl['/api/session-contributions'], ['auto-local']);
    assert.deepEqual(byUrl['/api/session-contributions?_machine=' + PUB], ['auto-9'],
      'the far machine is asked by bare name');
    const rows = h.stores.sessionContributions.bySession;
    assert.equal(rows['auto-local'][0].href, '/design/rev-1?from_session=auto-local');
    assert.equal(rows[remote][0].href, `/design/rev-1?machine=${PUB}`,
      'the remote design opens on its own machine\'s data, never linked to a local session');
  });

  it('opens a new_tab item in its own tab, leaving the dashboard where it was', () => {
    const h = load();
    const opened = [];
    const assigned = [];
    h.window.open = (href, target, features) => { opened.push([href, target, features]); };
    h.window.location = { assign: (href) => assigned.push(href) };
    h.service.open({ href: '/api/plugins/fleet/serve/r/open?org=acme', hard_reload: true, new_tab: true });
    assert.deepEqual(opened, [['/api/plugins/fleet/serve/r/open?org=acme', '_blank', 'noopener']]);
    assert.deepEqual(assigned, []);
    let prevented = false;
    h.service.click({ preventDefault() { prevented = true; } }, { href: '/x', new_tab: true });
    assert.equal(prevented, false, 'a card anchor with target=_blank navigates natively');
  });
});
