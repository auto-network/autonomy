/**
 * Portable plugin contributions used by the session viewer and cards.
 *
 * Run: node --test tools/dashboard/tests/test_session_viewer_design_link.js
 */
const { describe, it } = require('node:test');
const assert = require('node:assert/strict');
const fs = require('fs');
const path = require('path');
const vm = require('vm');

const SERVICE_JS = path.resolve(
  __dirname,
  '../static/js/lib/session-contributions.js',
);
const VIEWER_JS = path.resolve(
  __dirname,
  '../static/js/pages/session-viewer.js',
);
const DESIGN_PAGE_JS = path.resolve(
  __dirname,
  '../plugins/design_studio/page.js',
);
const DESIGN_PAGE_HTML = path.resolve(
  __dirname,
  '../plugins/design_studio/page.html',
);
const DESIGN_PAGE_CSS = path.resolve(
  __dirname,
  '../plugins/design_studio/page.css',
);
const SESSION_ADDRESS = require('../static/js/lib/session-address.js');
const TOOLBAR_STATE = require('../static/js/lib/toolbar-state.js');

function makeHarness() {
  const listeners = {};
  const handlers = {};
  const stores = {};
  const components = {};
  const requests = [];
  let navigatedTo = '';
  let revision = 1;
  const document = {
    addEventListener(name, callback) { (listeners[name] ||= []).push(callback); },
  };
  const Alpine = {
    data(name, factory) { components[name] = factory; },
    store(name, value) {
      if (arguments.length === 2) stores[name] = value;
      return stores[name];
    },
  };
  const windowObj = {
    Alpine,
    CSS: { supports() { return true; } },
    SessionRenderer: {},
    Autonomy: {
      fetch: async (url, options) => {
        requests.push({url, options});
        const ids = JSON.parse(options.body).session_ids;
        return {
          ok: true,
          json: async () => ({
            sessions: Object.fromEntries(ids.map((id) => [id, [{
              id: `design_studio:design:${revision}`,
              plugin_id: 'design_studio',
              session_id: id,
              kind: 'action',
              label: 'Design Studio',
              title: 'Open linked design',
              href: `/design/revision-${revision}?from_session=${encodeURIComponent(id)}`,
              icon_svg: '<svg></svg>',
              accent: '#818cf8',
            }]])),
          }),
        };
      },
    },
    registerHandler(topic, callback) { handlers[topic] = callback; },
    location: { assign(pathname) { navigatedTo = pathname; } },
    navigateTo(pathname) { navigatedTo = pathname; },
  };
  const sandbox = {
    window: windowObj,
    document,
    Alpine,
    CSS: windowObj.CSS,
    URLSearchParams,
    encodeURIComponent,
    console,
    setTimeout,
    fetch: windowObj.Autonomy.fetch,
  };
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(SERVICE_JS, 'utf8'), sandbox, {filename: SERVICE_JS});
  vm.runInContext(fs.readFileSync(VIEWER_JS, 'utf8'), sandbox, {filename: VIEWER_JS});
  (listeners['alpine:init'] || []).forEach((callback) => callback());

  return {
    service: windowObj.Autonomy.sessionContributions,
    viewer: components.sessionViewerPage({mode: 'page'}),
    handlers,
    requests,
    setRevision(value) { revision = value; },
    get navigatedTo() { return navigatedTo; },
  };
}

function makeLinkedDesignHarness(search = '?from_session=auto-linked', viewport = {}) {
  const components = {};
  const bodyClasses = new Set();
  const storage = new Map();
  const rootStyles = new Map();
  const viewportListeners = {};
  const sessions = {
    'auto-linked': {isLive: true, label: 'Linked session'},
    'auto-other': {isLive: true, label: 'Other session'},
  };
  let navigatedTo = '';
  let historyPath = '';
  let captureInits = 0;
  let opened = '';
  const fetches = [];
  const series = viewport.series || {
    design_id: 'design-1',
    revisions: [
      {id: 'revision-1', creator_session_id: 'auto-other', creator_session_label: 'Other', created_at: '2026-09-01 10:00:00'},
      {id: 'revision-2', creator_session_id: 'auto-linked', creator_session_label: 'Linked', created_at: '2026-09-06 10:00:00'},
      {id: 'revision-3', creator_session_id: 'auto-linked', creator_session_label: 'Linked', created_at: '2026-09-07 01:00:00'},
    ],
    share: viewport.share || {shared: false, grants: []},
  };
  const visualViewport = {
    width: viewport.width || 390,
    height: viewport.height || 844,
    offsetLeft: viewport.offsetLeft || 0,
    offsetTop: viewport.offsetTop || 0,
    ...(viewport.pageLeft === undefined ? {} : {pageLeft: viewport.pageLeft}),
    ...(viewport.pageTop === undefined ? {} : {pageTop: viewport.pageTop}),
    addEventListener(name, callback) { (viewportListeners[name] ||= new Set()).add(callback); },
    removeEventListener(name, callback) { viewportListeners[name]?.delete(callback); },
  };
  const document = {
    body: {
      classList: {
        add(name) { bodyClasses.add(name); },
        remove(name) { bodyClasses.delete(name); },
        toggle(name, enabled) {
          if (enabled) bodyClasses.add(name);
          else bodyClasses.delete(name);
        },
      },
    },
    addEventListener() {},
    getElementById() { return null; },
    querySelector() { return null; },
  };
  const Alpine = {
    data(name, factory) { components[name] = factory; },
    store(name) { return name === 'sessions' ? sessions : {}; },
  };
  const fullDesign = {
    id: 'revision-2',
    design_id: 'design-1',
    org: 'autonomy',
    title: 'Linked design',
    revisions: ['revision-1', 'revision-2'],
    variants: [],
  };
  const sandbox = {
    window: null,
    document,
    Alpine,
    URLSearchParams,
    encodeURIComponent,
    console,
    setTimeout,
    clearTimeout,
    deriveToolbarState: TOOLBAR_STATE.deriveToolbarState,
    toolbarElements: TOOLBAR_STATE.toolbarElements,
    registerHandler() {},
    unregisterHandler() {},
    captureTabScreenshot() {},
    async manualCaptureScreenshot() {},
    async initDisplayCapture() { captureInits += 1; },
    navigateTo(pathname) { navigatedTo = pathname; },
    SessionAddress: SESSION_ADDRESS,
    Autonomy: {},
    history: {
      state: {from: '/session/autonomy/auto-linked'},
      replaceState(state, _title, pathname) { this.state = state; historyPath = pathname; },
    },
    localStorage: {
      getItem(key) { return storage.has(key) ? storage.get(key) : null; },
      setItem(key, value) { storage.set(key, value); },
      removeItem(key) { storage.delete(key); },
    },
    location: {pathname: '/design/revision-1', search},
    visualViewport,
    innerWidth: 390,
    innerHeight: 844,
    scrollX: viewport.scrollX || 0,
    scrollY: viewport.scrollY || 0,
    requestAnimationFrame(callback) { callback(); return 0; },
    cancelAnimationFrame() {},
    addEventListener() {},
    removeEventListener() {},
    fetch: async (url, init) => {
      fetches.push({url, init});
      if (String(url).startsWith('/api/design-studio/designs/')) {
        return {ok: true, json: async () => series};
      }
      if (String(url) === '/api/approvals') {
        return {ok: true, json: async () => ({id: 'central-approval-1'})};
      }
      return {ok: true, json: async () => fullDesign};
    },
    navigator: {},
    open(url) { opened = url; },
  };
  sandbox.window = sandbox;
  vm.createContext(sandbox);
  vm.runInContext(fs.readFileSync(DESIGN_PAGE_JS, 'utf8'), sandbox, {filename: DESIGN_PAGE_JS});
  const page = components.designPage();
  page.$watch = () => {};
  page.$nextTick = (callback) => callback();
  page.$root = {
    style: {setProperty(name, value) { rootStyles.set(name, value); }},
  };
  return {
    page,
    bodyClasses,
    storage,
    rootStyles,
    visualViewport,
    viewportListeners,
    get navigatedTo() { return navigatedTo; },
    get historyPath() { return historyPath; },
    get captureInits() { return captureInits; },
    get opened() { return opened; },
    fetches,
    sandbox,
  };
}

describe('design viewer presence and sharing', () => {
  it('leaves the way back to the app and opens the session picker from the library entry', () => {
    const h = makeLinkedDesignHarness('');
    h.page.init();
    assert.equal(h.page.wayHome, null);
    let loaded = 0;
    h.page._loadChatSessions = () => { loaded += 1; };
    h.page.openSessionPicker();
    assert.equal(h.page.chatOpen, true);
    assert.equal(loaded, 1);
    h.page.destroy();
  });

  it('lists every session that pushed a revision, live first, newest first', async () => {
    const h = makeLinkedDesignHarness('');
    h.page.designId = 'design-1';
    h.page.design = {org: 'autonomy', title: 'Linked design'};
    await h.page._loadSeries();
    const sessions = h.page.presenceSessions;
    assert.equal(sessions.map((s) => s.id).join(','), 'auto-linked,auto-other');
    assert.equal(sessions[0].count, 2);
    assert.equal(sessions[0].last_push, '2026-09-07 01:00:00');
    assert.equal(sessions[0].live, true);
    assert.equal(sessions[0].label, 'Linked session');
    assert.equal(sessions[0].href, '/session/autonomy/auto-linked');
    assert.equal(sessions[1].live, true);   // the harness registry lists both as live
    assert.equal(sessions[1].label, 'Other session');
    assert.equal(h.page.presenceLive, true);
    assert.match(h.page.presenceSummaryTitle, /2 sessions, 2 live · not shared/);
    h.page.openPresenceSession(sessions[1]);
    assert.equal(h.navigatedTo, '/session/autonomy/auto-other');
    h.page.destroy();
  });

  it('toggles the chat panel and closes it from the toolbar', () => {
    const h = makeLinkedDesignHarness('');
    h.page.init();
    h.page._loadChatSessions = () => {};
    assert.equal(h.page.chatOpen, false);
    h.page.toggleChat();
    assert.equal(h.page.chatOpen, true);
    h.page.toggleChat();
    assert.equal(h.page.chatOpen, false);
    assert.match(h.page.formatPushedAt('2026-09-07 01:00:00'), /Sep 7/);
    h.page.destroy();
  });

  it('feeds the shared presence control the design, its revisions, and chat state', async () => {
    const h = makeLinkedDesignHarness('');
    h.page.designId = 'design-1';
    h.page.design = {org: 'autonomy', title: 'Linked design'};
    await h.page._loadSeries();
    const opts = h.page._presenceOptions();
    assert.equal(opts.targetType, 'design');
    assert.equal(opts.targetUuid, 'design-1');
    assert.equal(opts.extraIds.join(','), 'revision-1,revision-2,revision-3');
    assert.equal(opts.sessions.length, 2);
    assert.equal(typeof opts.chat.onToggle, 'function');
    assert.equal(h.page.share.shared, false);
    h.page.destroy();
  });

  it('gives the linked (session) entry no chat in the presence control', () => {
    const h = makeLinkedDesignHarness();
    h.page.init();
    h.page.designId = 'design-1';
    assert.equal(h.page._presenceOptions().chat, null);
    h.page.destroy();
  });
});

describe('portable session contributions', () => {
  it('loads a linked Design Studio action, refreshes it live, and opens it', async () => {
    const h = makeHarness();
    h.viewer.sessionKey = 'auto-linked';

    await h.service.load(['auto-linked']);
    assert.equal(h.requests[0].url, '/api/session-contributions');
    assert.deepEqual(
      JSON.parse(h.requests[0].options.body),
      {session_ids: ['auto-linked']},
    );
    assert.equal(h.viewer.sessionContributionActions[0].href, '/design/revision-1?from_session=auto-linked');

    h.setRevision(2);
    h.handlers['session-contributions']({session_id: 'auto-linked'});
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(h.viewer.sessionContributionActions[0].href, '/design/revision-2?from_session=auto-linked');

    h.viewer.openSessionContribution(h.viewer.sessionContributionActions[0]);
    assert.equal(h.navigatedTo, '/design/revision-2?from_session=auto-linked');
  });
});

describe('linked Design Studio viewer mode', () => {
  it('enters a focused shell and returns to the originating session', () => {
    const h = makeLinkedDesignHarness();
    h.page.init();
    assert.equal(h.page.linkedSessionMode, true);
    assert.equal(h.page.linkedSessionLive, true);
    assert.equal(h.page.linkedSessionLabel, 'Linked session');
    assert.equal(h.bodyClasses.has('route-design-linked'), true);

    h.page.design = {org: 'autonomy'};
    assert.equal(JSON.stringify(h.page.wayHome), JSON.stringify({ kind: 'Session', name: 'Linked session', path: '/session/autonomy/auto-linked' }));

    h.page.destroy();
    assert.equal(h.bodyClasses.has('route-design-linked'), false);
  });

  it('gives capture a deadline so a hung picker cannot disable the button forever', async () => {
    const h = makeLinkedDesignHarness('');
    h.page.init();
    // A capture that never settles: the real getDisplayMedia does this when
    // the browser shows no picker.
    h.sandbox.manualCaptureScreenshot = () => new Promise(() => {});
    const timers = [];
    h.sandbox.setTimeout = (fn, ms) => { timers.push({fn, ms}); return timers.length; };
    h.page.captureScreenshot();
    await new Promise((resolve) => setTimeout(resolve, 0));
    assert.equal(h.page.captureState, 'working');
    const deadline = timers.find((t) => t.ms === 45000);
    assert.ok(deadline, 'capture arms a deadline');
    deadline.fn();
    assert.equal(h.page.captureState, 'error');   // no longer stuck disabled
    timers.filter((t) => t.ms === 3000).forEach((t) => t.fn());
    assert.equal(h.page.captureState, 'idle');
    h.page.destroy();
  });

  it('never requests a screen-share stream when a chat session connects', () => {
    const h = makeLinkedDesignHarness('');
    h.page.init();
    h.page.designId = 'design-1';
    h.page.revisionId = 'revision-2';
    h.page.chatSessions = [{id: 'auto-other', label: 'Other session', project: 'default'}];
    h.page._connectSession('auto-other');
    assert.equal(h.page.chatConnected, true);
    assert.equal(h.storage.get('design-chat-design-1'), 'auto-other');
    assert.equal(h.captureInits, 0);
    h.page.destroy();
  });

  it('does not enter focused mode for ordinary library/direct navigation', () => {
    const h = makeLinkedDesignHarness('');
    h.page.init();
    assert.equal(h.page.linkedSessionMode, false);
    assert.equal(h.bodyClasses.has('route-design-linked'), false);
    h.page.destroy();
  });

  it('preserves linked context when a live revision replaces the iframe', async () => {
    const h = makeLinkedDesignHarness();
    h.page.linkedSessionId = 'auto-linked';
    h.page.designId = 'design-1';
    h.page.revisionId = 'revision-1';
    h.page._destroyed = false;
    h.page._loadGen = 0;

    await h.page._swapRevision('revision-2');
    // It replaces the version shown and keeps where the design was opened from.
    assert.equal(h.historyPath, '/design/revision-2?from_session=auto-linked');
    assert.equal(h.sandbox.history.state.from, '/session/autonomy/auto-linked');
  });

  it('tracks an iOS visual viewport shift without leaving a gutter', () => {
    const h = makeLinkedDesignHarness('?from_session=auto-linked', {
      width: 390,
      height: 804,
      pageLeft: 0,
      pageTop: 40,
    });
    h.page.init();

    assert.equal(h.rootStyles.get('--design-viewport-top'), '40px');
    assert.equal(h.rootStyles.get('--design-viewport-height'), '804px');
    assert.equal(h.rootStyles.get('--design-viewport-width'), '390px');
    assert.equal(40 + Number.parseInt(h.rootStyles.get('--design-viewport-height'), 10), 844);

    h.visualViewport.pageTop = 0;
    h.visualViewport.height = 844;
    for (const callback of h.viewportListeners.resize) callback();
    assert.equal(h.rootStyles.get('--design-viewport-top'), '0px');
    assert.equal(h.rootStyles.get('--design-viewport-height'), '844px');

    h.page.destroy();
    assert.equal(h.viewportListeners.resize.size, 0);
    assert.equal(h.viewportListeners.scroll.size, 0);
  });

  it('renders only the linked rail and iframe while focused', () => {
    const html = fs.readFileSync(DESIGN_PAGE_HTML, 'utf8');
    const css = fs.readFileSync(DESIGN_PAGE_CSS, 'utf8');
    assert.match(html, /data-testid="design-toolbar"/);
    assert.match(html, /data-testid="design-presence"/);
    assert.match(html, /data-way-back="toolbar"/);
    assert.match(html, /data-testid="design-linked-capture"/);
    // the chat overlay
    assert.equal((html.match(/x-if="!linkedSessionMode"/g) || []).length, 1);
    assert.match(css, /body\.route-design-linked #sidebar/);
    // 50a05f29 deliberately stopped hiding the voice capsule on linked pages.
    assert.doesNotMatch(css, /body\.route-design-linked \.voice-capsule/);
    assert.match(css, /body\.route-design-linked \.design-surface/);
    assert.match(css, /--design-viewport-top/);
    assert.match(css, /env\(safe-area-inset-top/);
    assert.match(css, /flex: 1 1 0%/);
  });
});
describe('the notch inset on a phone (auto-wlez9)', () => {
  // No CI browser has a safe-area inset (env() is 0 there), so this is the
  // static control: exactly the topmost part pads the inset, the way back,
  // not what is around it or under it as well.
  it('pads env(safe-area-inset-top) once: on the way back', () => {
    const css = fs.readFileSync(DESIGN_PAGE_CSS, 'utf8');
    const block = (selector) => {
      const m = css.match(new RegExp('(^|\\n)' + selector.replace('.', '\\.') + ' \\{([^}]*)\\}'));
      assert.ok(m, `${selector} rule`);
      return m[2];
    };
    assert.match(block('.design-way-back'), /padding: env\(safe-area-inset-top/);
    assert.doesNotMatch(block('.design-toolbar'), /safe-area-inset-top/);
    assert.doesNotMatch(block('.design-viewer-root'), /safe-area-inset-top/);
    const base = fs.readFileSync(path.resolve(__dirname, '../templates/base.html'), 'utf8');      // a session, the same way
    assert.match(base, /\.session-viewer > \.way-back \{[^}]*var\(--sat/);
    assert.match(base, /\.way-back:not\(\[hidden\]\) ~ \.sv-ready \.sv-header-inner \{ padding-top: 0; \}/);
  });
});

describe('opening a design by its id (auto-kp5tq, auto-jg1ud)', () => {
  // A design's id is its first revision's id (agents/design_db.py). The
  // server answers /full for the design id with the NEWEST revision
  // (design_db.get_design_for_id); the page must show the revision it was
  // answered with, counter included.
  const REVISIONS = ['design-1', 'revision-2', 'revision-3'];

  function harness() {
    const h = makeLinkedDesignHarness('');
    h.sandbox.fetch = async (url) => {
      const m = String(url).match(/^\/api\/design\/([^/]+)\/full$/);
      if (m) {
        const id = m[1] === 'design-1' ? 'revision-3' : m[1];
        return {ok: true, json: async () => ({
          id, design_id: 'design-1', org: 'autonomy', title: 'A design',
          revisions: REVISIONS, latest_revision_id: 'revision-3',
          is_latest: id === 'revision-3', variants: [],
        })};
      }
      if (String(url).startsWith('/api/design-studio/designs/')) {
        return {ok: true, json: async () => ({
          design_id: 'design-1', share: {shared: false, grants: []},
          revisions: REVISIONS.map((id) => ({id, creator_session_id: 'auto-x', created_at: '2026-11-20 10:00:00'})),
        })};
      }
      return {ok: true, json: async () => ({})};
    };
    // The chat picker is not this test's: library entry lists chat sessions.
    h.page._loadChatSessions = () => {};
    return h;
  }

  // Wait on the condition, bounded: the page ready, showing *id* at *index*.
  async function showing(h, id, index, ms = 2000) {
    const deadline = Date.now() + ms;
    while (!(h.page.state === 'ready' && h.page.design && h.page.design.id === id
             && h.page.iterIndex === index)) {
      if (Date.now() > deadline) {
        assert.fail(`not showing ${id} as v${index + 1} within ${ms}ms: state ${h.page.state}, ` +
                    `showing ${h.page.design && h.page.design.id} as v${h.page.iterIndex + 1}`);
      }
      await new Promise((r) => setImmediate(r));
    }
  }

  async function open(id) {
    const h = harness();
    h.page.revisionId = id;
    h.page._destroyed = false;
    h.page._loadGen = 0;
    await h.page._load();
    return h;
  }

  it('counts the newest revision from the design id, and a revision from its own id', async () => {
    await showing(await open('design-1'), 'revision-3', 2);
    await showing(await open('revision-2'), 'revision-2', 1);
  });

  it('back/forward onto the design id shows the newest revision, onto a revision that one', async () => {
    const h = harness();
    const listeners = {};
    h.sandbox.addEventListener = (name, callback) => { listeners[name] = callback; };
    h.sandbox.location.pathname = '/design/revision-2';
    h.page.init();
    await showing(h, 'revision-2', 1);
    h.sandbox.location.pathname = '/design/design-1';
    listeners.popstate();
    await showing(h, 'revision-3', 2);
    h.sandbox.location.pathname = '/design/revision-2';
    listeners.popstate();
    await showing(h, 'revision-2', 1);
  });
});
