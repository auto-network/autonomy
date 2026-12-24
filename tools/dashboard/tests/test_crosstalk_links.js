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
    ['/session/core/host-live', '/session/core/host-live']);
  assert.deepEqual(destinations({sender: 'host/a b'}),
    ['/session/host%2Fa%20b', '/session/host%2Fa%20b']);
});

test('A link the reading machine built is rebuilt with the machine when viewed elsewhere', () => {
  // SJC parsed the transcript and linked its own live session by bare name;
  // Home opened it as "session not found" (2026-11-27).
  const entry = {sender: 'auto-peer', href: '/session/autonomy/auto-peer?tmux=auto-peer', turn: '3'};
  assert.deepEqual(destinations(entry, 'auto-1@sjc-2'),
    ['/session/auto-peer%40sjc-2', '/session/auto-peer%40sjc-2']);
});

test("An envelope's own deep link is kept wherever it is viewed", () => {
  const entry = {sender: 'auto-peer', href: '/mission/m-1#item=p:q'};
  assert.deepEqual(destinations(entry, 'auto-1@sjc-2'),
    ['/mission/m-1#item=p:q', '/mission/m-1#item=p:q']);
});

test('A sender that is not a session gets no link', () => {
  // A co-member's session (from="name@<member>") or a dashboard component.
  assert.deepEqual(destinations({sender: 'auto-x@Alice', sender_linkable: false}, 'auto-1@sjc-2'),
    [null, null]);
  assert.match(tile, /x-if="[^"]*!crosstalkSenderHref\(resolveEntry\(dEntry\)\)"/,
    'an unlinked sender still shows its name');
});

test('The CrossTalk body renders as markdown, so its links open', () => {
  assert.match(tile, /class="sc-ct-content" x-markdown=/);
});

test('A bare CrossTalk sender viewed from another machine links to that machine', () => {
  assert.deepEqual(destinations({sender: 'host-old'}, 'auto-1@sjc-2'),
    ['/session/host-old%40sjc-2', '/session/host-old%40sjc-2']);
  assert.deepEqual(destinations({sender: 'host-old@home'}, 'auto-1@sjc-2'),
    ['/session/host-old%40home', '/session/host-old%40home']);
});

test("Another member's message names them before the title, as plain text", () => {
  const body = renderer.match(/\n    crosstalkMember\(entry\) \{([\s\S]*?)\n    \},/)[1];
  const who = new Function('entry', body);
  assert.equal(who({member: 'Carol'}), 'Carol');
  assert.equal(who({member: '0123456789ab'}), 'another member');   // no name known: the start of a key
  assert.equal(who({}), '');
  assert.equal(who({member: 'Carol', direction: 'sent'}), '');
  const at = tile.indexOf('class="sc-ct-member" x-text=');
  assert.ok(at > 0 && at < tile.indexOf('x-text="resolveEntry(dEntry).sender_label'));
});
