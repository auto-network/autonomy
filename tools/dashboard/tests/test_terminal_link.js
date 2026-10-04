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

function load(replies, { hold = false } = {}) {
  const sources = [];
  const posts = [];
  class FakeEventSource {
    constructor(url) { this.url = url; this.listeners = {}; this.readyState = 1; sources.push(this); }
    addEventListener(name, cb) { this.listeners[name] = cb; }
    emit(name, data) { this.listeners[name]({ data }); }
    close() { this.readyState = 2; }
  }
  FakeEventSource.CLOSED = 2;
  const waiting = [];
  const fetch = (url, init) => {
    const body = JSON.parse(init.body);
    posts.push({ url, body });
    // A reply is a status, or {status, next_seq}; by default the batch was
    // typed (next_seq = seq + 1).
    const reply = body.data ? (replies.shift() || 200) : 200;
    const status = typeof reply === 'number' ? reply : reply.status;
    const nextSeq = typeof reply === 'object' && 'next_seq' in reply ? reply.next_seq : (body.seq || 0) + 1;
    const answer = { ok: status < 400, status, json: async () => ({ ok: status < 400, next_seq: nextSeq }) };
    if (hold && body.data) return new Promise((resolve) => waiting.push(() => resolve(answer)));
    return Promise.resolve(answer);
  };
  const window = {};
  const sandbox = { window, EventSource: FakeEventSource, fetch, atob: (s) => Buffer.from(s, 'base64').toString('binary'),
                    setTimeout, clearTimeout, console, JSON, Object, Uint8Array, encodeURIComponent,
                    document: { createElement() { return {}; } }, location: { protocol: 'https:', host: 'h' } };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(MOUNT_JS, 'utf8'), sandbox, { filename: MOUNT_JS });
  return { window, sources, posts, waiting };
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

  it('keeps several numbered posts in flight without waiting for answers', async () => {
    const h = load([], { hold: true });
    const link = h.window.openTerminalLink('auto-9', {}, { rows: 24, cols: 80 });
    h.sources[0].emit('attached', JSON.stringify({ id: 'a1' }));
    for (const key of ['a', 'b', 'c']) { link.send(key); await settle(); }
    const typed = h.posts.filter((p) => p.body.data).map((p) => [p.body.seq, p.body.data]);
    assert.deepEqual(typed, [[0, 'a'], [1, 'b'], [2, 'c']], 'three in flight, numbered in order');
    h.waiting.forEach((answer) => answer());
  });

  it('retries a failed post with the same number', async () => {
    const h = load([502]);
    const link = h.window.openTerminalLink('auto-9', {}, { rows: 24, cols: 80 });
    h.sources[0].emit('attached', JSON.stringify({ id: 'a1' }));
    link.send('x');
    await settle();
    await new Promise((r) => setTimeout(r, 200));
    const typed = h.posts.filter((p) => p.body.data).map((p) => [p.body.id, p.body.seq, p.body.data]);
    assert.deepEqual(typed, [['a1', 0, 'x'], ['a1', 0, 'x']], 'the server types it once');
  });

  it('a held batch is not confirmed: after a reattach it is sent again', async () => {
    // Batch 0 fails (502) and waits for its retry; batch 1 comes back
    // "held" (next_seq still 0). Then the attachment goes away.
    const h = load([502, { status: 200, next_seq: 0 }]);
    const link = h.window.openTerminalLink('auto-9', {}, { rows: 24, cols: 80 });
    h.sources[0].emit('attached', JSON.stringify({ id: 'a1' }));
    link.send('one'); await settle();
    link.send('two'); await settle();
    h.sources[0].emit('attached', JSON.stringify({ id: 'a2' }));   // a fresh attachment
    await settle();
    const resent = h.posts.filter((p) => p.body.data && p.body.id === 'a2').map((p) => p.body.data);
    assert.ok(resent.join('').includes('two'), 'the held batch follows to the new attachment: ' + JSON.stringify(resent));
  });

  it('a read-only refusal (403) is dropped, not retried', async () => {
    const h = load([403]);
    const link = h.window.openTerminalLink('auto-9', {}, { rows: 24, cols: 80 });
    h.sources[0].emit('attached', JSON.stringify({ id: 'a1' }));
    link.send('x');
    await settle();
    await new Promise((r) => setTimeout(r, 250));
    assert.equal(h.posts.filter((p) => p.body.data).length, 1, 'one post, no retry loop');
    assert.equal(h.sources.length, 1, 'no reattach');
  });

  it('another 4xx drops the batch and reattaches so numbering restarts', async () => {
    const h = load([400]);
    const link = h.window.openTerminalLink('auto-9', {}, { rows: 24, cols: 80 });
    h.sources[0].emit('attached', JSON.stringify({ id: 'a1' }));
    link.send('x');
    await settle();
    assert.equal(h.sources.length, 2);
    h.sources[1].emit('attached', JSON.stringify({ id: 'a2' }));
    link.send('y');
    await settle();
    const onNew = h.posts.filter((p) => p.body.data && p.body.id === 'a2').map((p) => [p.body.seq, p.body.data]);
    assert.deepEqual(onNew, [[0, 'y']], 'the refused batch is gone; numbering restarted');
  });
});

