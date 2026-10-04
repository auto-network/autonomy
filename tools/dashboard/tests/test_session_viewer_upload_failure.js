// A refused upload never holds Send. Attaching a file to a session on another
// machine got a 400 from /api/upload (it refused name@machine), the attachment
// kept no path, `uploading` stayed true, and every later Send returned early:
// the composer was dead until reload (parity simulator, 2026-10-04). Now a
// refused or failed upload marks its chip and releases `uploading`.
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const REPO_ROOT = process.env.REPO_ROOT || path.resolve(__dirname, '../../..');
const STORE_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/lib/session-store.js');
const VIEWER_JS = path.join(REPO_ROOT, 'tools/dashboard/static/js/pages/session-viewer.js');

const settle = async () => {
  for (let i = 0; i < 5; i++) await new Promise((resolve) => setImmediate(resolve));
};

function harness(uploadReply) {
  const docListeners = {};
  const components = {};
  const stores = {};
  const document = {
    visibilityState: 'hidden',
    addEventListener(name, cb) { (docListeners[name] ||= []).push(cb); },
    removeEventListener() {},
  };
  const windowObj = {
    SessionRenderer: {},
    addEventListener() {}, removeEventListener() {},
    ensureSessionMessages() {}, reconnectEvents() {},
    registerHandler() {}, unregisterHandler() {},
    _es: { readyState: 2 },
  };
  const alpine = {
    data(name, factory) { components[name] = factory; },
    store(name, obj) { if (obj !== undefined) { stores[name] = obj; return obj; } return stores[name]; },
  };
  const fetchFn = (url) => {
    if (/\/upload$/.test(String(url))) return uploadReply();
    return Promise.resolve({ ok: true, status: 200, json: () => Promise.resolve([]) });
  };
  class FormData { append() {} }
  class FileReader { readAsDataURL() {} }
  const sandbox = {
    window: windowObj, document, Alpine: alpine, fetch: fetchFn, console: { ...console, warn() {} },
    FormData, FileReader,
    setTimeout, clearTimeout, setInterval, clearInterval,
    Promise, JSON, Object, Array, Map, Set, Date, Error, String, parseInt, parseFloat,
  };
  Object.assign(windowObj, { document, Alpine: alpine, fetch: fetchFn });
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(STORE_JS, 'utf8').replace(
    'setTimeout(ensureSessionMessages, 0);', 'setTimeout(window.ensureSessionMessages, 0);'),
    sandbox, { filename: 'session-store.js' });
  vm.runInContext(fs.readFileSync(VIEWER_JS, 'utf8'), sandbox, { filename: 'session-viewer.js' });
  for (const cb of (docListeners['alpine:init'] || [])) cb();
  const viewer = components.sessionViewerPage({});
  viewer.$watch = () => () => {};
  viewer.$nextTick = (fn) => { if (typeof fn === 'function') fn(); };
  viewer.$refs = {};
  viewer._tmuxSession = 'auto-9@' + 'b1'.repeat(32);
  return viewer;
}

const FILE = { name: 'note.txt', type: 'text/plain' };
const json = (status, body) => () => Promise.resolve({
  ok: status < 400, status, json: () => Promise.resolve(body),
});

describe('a refused upload', () => {
  it('marks its chip and releases Send', async () => {
    const viewer = harness(json(400, { error: 'invalid tmux_session' }));
    viewer.addFiles([FILE]);
    assert.equal(viewer.uploading, true);
    await settle();
    assert.equal(viewer.uploading, false, 'Send is not held by a refused upload');
    assert.equal(viewer.attachments[0].error, 'invalid tmux_session');
    assert.equal(viewer.buildComposerBody('hello'), 'hello', 'no path is sent for it');
  });

  it('a network failure does the same', async () => {
    const viewer = harness(() => Promise.reject(new Error('offline')));
    viewer.addFiles([FILE]);
    await settle();
    assert.equal(viewer.uploading, false);
    assert.equal(viewer.attachments[0].error, 'upload failed');
  });

  it('one failure does not release Send while another upload is pending', async () => {
    let release;
    const replies = [json(400, { error: 'no' }),
      () => new Promise((resolve) => { release = resolve; })];
    const viewer = harness(() => replies.shift()());
    viewer.addFiles([FILE, { name: 'b.txt', type: 'text/plain' }]);
    await settle();
    assert.equal(viewer.uploading, true, 'the second upload is still in flight');
    release({ ok: true, status: 200, json: () => Promise.resolve({ ok: true, path: '/w/b.txt' }) });
    await settle();
    assert.equal(viewer.uploading, false);
    assert.equal(viewer.buildComposerBody('hi'), '/w/b.txt\n\nhi');
  });
});

describe('an accepted upload', () => {
  it('carries its path and releases Send', async () => {
    const viewer = harness(json(200, { ok: true, path: '/workspace/output/.uploads/note.txt',
      rel_path: '.uploads/note.txt' }));
    viewer.addFiles([FILE]);
    await settle();
    assert.equal(viewer.uploading, false);
    assert.equal(viewer.attachments[0].error, undefined);
    assert.equal(viewer.buildComposerBody('x'), '/workspace/output/.uploads/note.txt\n\nx');
  });
});

describe("a session's attachment and share tiles", () => {
  it("come from the session's own machine, and so do their files", () => {
    const address = 'auto-9@' + 'b1'.repeat(32);
    const viewer = harness(json(200, {}));
    viewer.sessionKey = address;
    viewer._tmuxSession = address;
    // The rows are read by address: name@machine runs /uploads over there.
    const src = fs.readFileSync(VIEWER_JS, 'utf8');
    assert.match(src, /'\/api\/session\/' \+ encodeURIComponent\(this\._tmuxSession\) \+ '\/uploads'/);
    const tile = viewer._buildUploadEntry({ target_session: 'auto-9', rel_path: 'share.png',
      filename: 'share.png', mime: 'image/png', size: 3, timestamp: 't' });
    assert.equal(tile.session, address, 'the tile src goes to name@machine');
  });
});
