// Plugin buttons (Design Studio, mission) for a session on another machine:
// its designs live in that machine's database, so the client asks that
// machine (?_machine=, an @remote route) with the bare name, keys the answer
// by the address, and points each link at that machine's data (?machine=).
// What that machine answers is another origin's data: its icon markup is
// sanitized before it can reach x-html here, and a link that is not a
// dashboard path drops the row.
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const { JSDOM } = require('jsdom');

const SERVICE_JS = path.join(__dirname, '../static/js/lib/session-contributions.js');
const PURIFY_JS = path.join(__dirname, '../static/vendor/purify-3.4.12.min.js');
const PUB = 'b1'.repeat(32);
const ICON = '<svg viewBox="0 0 20 20" fill="none" stroke="currentColor" stroke-width="1.6" '
  + 'aria-hidden="true"><circle cx="10" cy="10" r="6.2"></circle><path d="M5 4.75h.01"></path></svg>';

function designRow(id) {
  return { id: 'design:1', kind: 'action', label: 'Design Studio',
           href: `/design/rev-1?from_session=${id}`, icon_svg: ICON };
}

// rowsFor(id) -> the rows the (stub) server answers for session *id*.
function load(rowsFor) {
  rowsFor = rowsFor || ((id) => [designRow(id)]);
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
          json: async () => ({ sessions: Object.fromEntries(ids.map((id) => [id, rowsFor(id)])) }),
        };
      },
    },
    registerHandler() {},
    location: { origin: 'https://dash.test:8080' },
    // The page's DOMPurify (base.html loads the same vendored file).
    DOMPurify: require(PURIFY_JS)(new JSDOM('').window),
  };
  const sandbox = { window: windowObj, Alpine, document: { addEventListener() {} },
                    encodeURIComponent, URL, URLSearchParams, console, setTimeout };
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
    assert.equal(rows[remote][0].href, `/design/rev-1?from_session=auto-9%40${PUB}&machine=${PUB}`,
      'the remote design opens on its own machine\'s data, and its way back names that machine');
    assert.equal(rows['auto-local'][0].icon_svg, ICON, 'a local plugin\'s icon renders as it arrived');
    assert.equal(rows[remote][0].icon_svg, ICON, 'a well-formed remote icon survives sanitizing intact');
  });

  it('never stores script or event handlers from another machine\'s icon', async () => {
    const hostile = [
      { id: 'p:onload', kind: 'action', label: 'l', href: '/x',
        icon_svg: '<svg onload="fetch(\'/api/x\')"><circle cx="1" cy="1" r="1"></circle></svg>' },
      { id: 'p:script', kind: 'badge', label: 'l', href: '/x',
        icon_svg: '<svg><script>fetch("/api/x")</script><path d="M0 0"></path></svg>' },
      { id: 'p:foreign', kind: 'badge', label: 'l', href: '/x',
        icon_svg: '<svg><foreignObject><img src="x" onerror="alert(1)"></foreignObject>'
          + '<style>body{display:none}</style><a href="javascript:alert(1)"><path d="M0 0"></path></a></svg>' },
      { id: 'p:html', kind: 'badge', label: 'l', href: '/x', icon_svg: '<img src="x" onerror="alert(1)">' },
      { id: 'p:sibling', kind: 'badge', label: 'l', href: '/x',
        icon_svg: ICON + '<a href="https://evil.test/login">Session expired, sign in again</a>' },
      { id: 'p:two-svgs', kind: 'badge', label: 'l', href: '/x', icon_svg: ICON + ICON },
    ];
    const h = load((id) => (id === 'auto-9' ? hostile : [designRow(id)]));
    const remote = 'auto-9@' + PUB;
    await h.service.load(['auto-local', remote]);
    const rows = h.stores.sessionContributions.bySession[remote];
    assert.equal(rows.length, hostile.length, 'the rows themselves are kept; only their markup is reduced');
    for (const row of rows) {
      assert.doesNotMatch(row.icon_svg, /<script|onload|onerror|foreignObject|<style|javascript:|<img|<a |evil|expired/i,
        `${row.id}: ${row.icon_svg}`);
      assert.ok(row.icon_svg === '' || (row.icon_svg.startsWith('<svg') && row.icon_svg.endsWith('</svg>')
        && row.icon_svg.indexOf('<svg', 1) === -1), row.icon_svg);
    }
    assert.equal(rows[0].icon_svg, '<svg><circle cx="1" cy="1" r="1"></circle></svg>');
    assert.equal(rows[3].icon_svg, '', 'non-SVG markup is dropped rather than bound');
    assert.equal(rows[4].icon_svg, '', 'an svg followed by a sibling element is dropped whole');
    assert.equal(rows[5].icon_svg, '', 'two svgs are not one icon');
    assert.equal(h.stores.sessionContributions.bySession['auto-local'][0].icon_svg, ICON);
  });

  it('drops a remote row without the sanitizer or without a dashboard-path link', async () => {
    const h = load((id) => (id === 'auto-9' ? [
      { id: 'p:js', kind: 'action', label: 'l', href: 'javascript:alert(1)', icon_svg: ICON },
      { id: 'p:proto', kind: 'action', label: 'l', href: '//evil.test/x', icon_svg: ICON },
      // Browsers read \ as / and strip tab, CR and LF while parsing, so each
      // of these is //evil.test/x to the navigation although it begins "/x".
      { id: 'p:backslash', kind: 'action', label: 'l', href: '/\\evil.test/x', icon_svg: ICON },
      { id: 'p:tab', kind: 'action', label: 'l', href: '/\t/evil.test/x', icon_svg: ICON },
      { id: 'p:newline', kind: 'action', label: 'l', href: '/\n/evil.test/x', icon_svg: ICON },
      { id: 'p:cr', kind: 'action', label: 'l', href: '/\r/evil.test/x', icon_svg: ICON },
      { id: 'p:absolute-elsewhere', kind: 'action', label: 'l', href: 'https://evil.test/x', icon_svg: ICON },
      { id: 'p:ok', kind: 'action', label: 'l', href: '/ok', icon_svg: ICON },
    ] : [designRow(id)]));
    delete h.window.DOMPurify;
    const remote = 'auto-9@' + PUB;
    await h.service.load(['auto-local', remote]);
    const rows = h.stores.sessionContributions.bySession[remote];
    assert.deepEqual(rows.map((r) => [r.id, r.href, r.icon_svg]), [['p:ok', `/ok?machine=${PUB}`, '']],
      'javascript: and protocol-relative links are dropped; with no DOMPurify the icon is dropped, not bound');
    assert.equal(h.stores.sessionContributions.bySession['auto-local'][0].icon_svg, ICON,
      'a local icon does not depend on the sanitizer');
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
