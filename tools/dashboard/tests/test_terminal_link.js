// The terminal's browser link (openTerminalLink): output arrives on an event
// stream, keystrokes go out as posts in order. When a post lands on a
// dashboard process that does not know the attachment (a worker hand-off:
// 404), the keystrokes are kept, the stream attaches again, and they are sent
// on the new attachment -- nothing typed is lost (witness on Home, 2026-10-04).
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const MOUNT_JS = path.join(__dirname, '../static/js/lib/terminal-mount.js');
const settle = async () => { for (let i = 0; i < 6; i++) await new Promise((r) => setTimeout(r, 5)); };

function load(replies) {
  const sources = [];
  const posts = [];
  class FakeEventSource {
    constructor(url) { this.url = url; this.listeners = {}; this.readyState = 1; sources.push(this); }
    addEventListener(name, cb) { this.listeners[name] = cb; }
    emit(name, data) { this.listeners[name]({ data }); }
    close() { this.readyState = 2; }
  }
  FakeEventSource.CLOSED = 2;
  const fetch = async (url, init) => {
    const body = JSON.parse(init.body);
    posts.push({ url, body });
    const status = body.data ? (replies.shift() || 200) : 200;
    return { ok: status < 400, status };
  };
  const window = {};
  const sandbox = { window, EventSource: FakeEventSource, fetch, atob: (s) => Buffer.from(s, 'base64').toString('binary'),
                    setTimeout, clearTimeout, console, JSON, Object, Uint8Array, encodeURIComponent,
                    document: { createElement() { return {}; } }, location: { protocol: 'https:', host: 'h' } };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(MOUNT_JS, 'utf8'), sandbox, { filename: MOUNT_JS });
  return { window, sources, posts };
}

describe('the terminal link', () => {
  it('sends keystrokes in order on the attachment the stream named', async () => {
    const h = load([]);
    const got = [];
    const link = h.window.openTerminalLink('auto-9@' + 'b1'.repeat(32), { onData: (b) => got.push(b) },
                                           { rows: 24, cols: 80 });
    assert.match(h.sources[0].url, /^\/api\/terminal\/auto-9%40(b1)+\/stream\?rows=24&cols=80$/);
    h.sources[0].emit('attached', JSON.stringify({ id: 'a1' }));
    link.send('l'); link.send('s');
    await settle();
    const typed = h.posts.filter((p) => p.body.data);
    assert.deepEqual(typed.map((p) => [p.body.id, p.body.data]), [['a1', 'ls']], 'batched, in order');
    h.sources[0].emit('data', Buffer.from('ok').toString('base64'));
    assert.equal(Buffer.from(got[0]).toString(), 'ok');
  });

  it('a 404 keeps the keystrokes, attaches again and sends them there', async () => {
    const h = load([404]);
    const link = h.window.openTerminalLink('auto-9', {}, { rows: 24, cols: 80 });
    h.sources[0].emit('attached', JSON.stringify({ id: 'old' }));
    link.send('echo hi\r');
    await settle();
    assert.equal(h.sources.length, 2, 'a fresh attach after the 404');
    assert.equal(h.sources[0].readyState, 2, 'the old stream is closed');
    h.sources[1].emit('attached', JSON.stringify({ id: 'new' }));
    await settle();
    const typed = h.posts.filter((p) => p.body.data).map((p) => [p.body.id, p.body.data]);
    assert.deepEqual(typed, [['old', 'echo hi\r'], ['new', 'echo hi\r']], 'resent on the new attachment');
  });
});
