const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const template = fs.readFileSync(path.join(__dirname,
  '../templates/partials/session-entries.html'), 'utf8');
const tile = template.split('<!-- ── Semantic Bash:')[0]
  .split('<template x-if="resolveEntry(dEntry).type === \'crosstalk\'">')[1];
const links = [...tile.matchAll(/:href="([^"]+)"/g)].map(match => match[1]);
// The template calls the session renderer's own method; use the shipped one.
const renderer = fs.readFileSync(path.join(__dirname,
  '../static/js/lib/session-renderer.js'), 'utf8');
const senderHrefBody = renderer.match(/\n    crosstalkSenderHref\(entry\) \{([\s\S]*?)\n    \},/)[1];
const crosstalkSenderHref = new Function('entry', senderHrefBody);

function destinations(entry, sessionKey = 'host-viewer') {
  const component = { sessionKey };
  return links.map(expression => vm.runInNewContext(expression, {
    dEntry: entry, resolveEntry: value => value, encodeURIComponent,
    crosstalkSenderHref: e => crosstalkSenderHref.call(component, e),
  }));
}

test('CrossTalk sender and provenance open session viewer without a live href', () => {
  assert.deepEqual(destinations({sender: 'host-old', source_id: 'source-uuid', turn: '7'}),
    ['/session/host-old', '/session/host-old']);
});

test('CrossTalk retains resolved session links and escapes fallback names', () => {
  assert.deepEqual(destinations({sender: 'host/a b', href: '/session/core/host-live'}),
    ['/session/core/host-live', '/session/host%2Fa%20b']);
});

test('A bare CrossTalk sender viewed from another machine links to that machine', () => {
  assert.deepEqual(destinations({sender: 'host-old'}, 'auto-1@sjc-2'),
    ['/session/host-old%40sjc-2', '/session/host-old%40sjc-2']);
  assert.deepEqual(destinations({sender: 'host-old@home'}, 'auto-1@sjc-2'),
    ['/session/host-old%40home', '/session/host-old%40home']);
});
