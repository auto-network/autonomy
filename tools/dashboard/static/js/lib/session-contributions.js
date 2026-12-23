// Plugin-owned badges and icon actions shared by session cards and viewers.
//
// One batched core request fans out to enabled plugin callbacks. Relationship
// knowledge never leaks into this client: it only caches normalized renderer
// descriptors and refreshes a session when a plugin publishes the common SSE
// topic.
(function () {
  window.Autonomy = window.Autonomy || {};

  var loaded = {};
  var inFlight = {};

  function store() {
    if (!window.Alpine || typeof Alpine.store !== 'function') return null;
    return Alpine.store('sessionContributions');
  }

  function cleanIds(values) {
    var seen = {};
    var out = [];
    (values || []).forEach(function (value) {
      var id = String(value || '').trim();
      if (!id || seen[id]) return;
      seen[id] = true;
      out.push(id);
    });
    return out;
  }

  // {id: rows} for *ids*, all on *machine* ('' = this one); null on failure.
  // Remote rows' links open on that machine's data (?machine=).
  async function fetchBatch(ids, machine) {
    var bare = ids.map(function (id) { return machine ? id.slice(0, id.lastIndexOf('@')) : id; });
    var fetcher = (window.Autonomy && window.Autonomy.fetch) || window.fetch;
    var response = await fetcher('/api/session-contributions'
                                 + (machine ? '?_machine=' + encodeURIComponent(machine) : ''), {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({session_ids: bare}),
    });
    if (!response.ok) return null;
    var body = await response.json();
    var sessions = body && body.sessions && typeof body.sessions === 'object' ? body.sessions : {};
    var out = {};
    ids.forEach(function (id, i) {
      var rows = Array.isArray(sessions[bare[i]]) ? sessions[bare[i]] : [];
      out[id] = machine
        ? rows.map(function (row) { return onMachine(row, machine); }).filter(Boolean)
        : rows;
    });
    return out;
  }

  // A row from another machine is another origin's data, and its icon is
  // bound with x-html here: the markup is reduced to inert SVG before it is
  // stored (no script, event handlers, foreignObject, or a <style> that
  // would apply to this whole document), and dropped when the sanitizer is
  // not present. Only a local plugin's own icon is rendered as it arrived.
  // The icon must be exactly one <svg> element: the profile would also keep
  // a sibling after it (an <a> dressed as a sign-in prompt, say).
  function safeRemoteIcon(markup) {
    if (typeof markup !== 'string' || !window.DOMPurify) return '';
    var fragment = window.DOMPurify.sanitize(markup, {
      USE_PROFILES: {svg: true, svgFilters: true},
      FORBID_TAGS: ['style'],
      RETURN_DOM_FRAGMENT: true,
    });
    var root = fragment.childNodes.length === 1 ? fragment.firstChild : null;
    if (!root || String(root.nodeName).toLowerCase() !== 'svg') return '';
    return root.outerHTML;
  }

  // from_session is a bare name on the machine that wrote it; here it is
  // given that machine, so the page's way back leads there. The
  // far machine's validator cannot be relied on, so the link is parsed the
  // way the browser will navigate it and must stay on this origin: that
  // covers javascript:, //host, and the /\host and /<tab>/host spellings a
  // prefix check misses. Anything else drops the row.
  function onMachine(row, machine) {
    if (!row || typeof row.href !== 'string') return null;
    var url;
    try {
      url = new URL(row.href, window.location.origin);
    } catch (_) {
      return null;
    }
    if (url.origin !== window.location.origin) return null;
    var params = url.searchParams;
    var from = params.get('from_session') || '';
    if (/^[A-Za-z0-9._-]{1,128}$/.test(from)) params.set('from_session', from + '@' + machine);
    else params.delete('from_session');
    params.set('machine', machine);
    return Object.assign({}, row, {
      href: url.pathname + '?' + params.toString() + url.hash,
      icon_svg: safeRemoteIcon(row.icon_svg),
    });
  }

  var api = {
    async load(sessionIds, options) {
      var force = !!(options && options.force);
      var ids = cleanIds(sessionIds).filter(function (id) {
        return !inFlight[id] && (force || !loaded[id]);
      });
      if (!ids.length) return;
      ids.forEach(function (id) { inFlight[id] = true; });
      try {
        // A session elsewhere (name@machine) is asked of its own machine:
        // its designs and links live there. One request per machine.
        var byMachine = {};
        ids.forEach(function (id) {
          var at = id.lastIndexOf('@');
          var machine = at > 0 ? id.slice(at + 1) : '';
          (byMachine[machine] = byMachine[machine] || []).push(id);
        });
        var results = await Promise.all(Object.keys(byMachine).map(function (machine) {
          return fetchBatch(byMachine[machine], machine);
        }));
        var target = store();
        if (!target) return;
        var next = Object.assign({}, target.bySession || {});
        results.forEach(function (got) {
          if (!got) return;
          Object.keys(got).forEach(function (id) {
            next[id] = got[id];
            loaded[id] = true;
          });
        });
        target.bySession = next;
      } catch (_) {
        // Contributions are optional chrome; session content remains usable.
      } finally {
        ids.forEach(function (id) { delete inFlight[id]; });
      }
    },

    forSession(sessionId, kind) {
      var target = store();
      var rows = target && target.bySession
        ? (target.bySession[String(sessionId || '')] || [])
        : [];
      if (!kind) return rows;
      return rows.filter(function (row) { return row && row.kind === kind; });
    },

    style(item) {
      var accent = item && String(item.accent || '').trim();
      if (!accent || !window.CSS || !window.CSS.supports('color', accent)) return '';
      return '--session-contribution-accent:' + accent;
    },

    open(item) {
      var href = item && item.href;
      if (!href) return;
      if (item.new_tab && typeof window.open === 'function') {
        window.open(href, '_blank', 'noopener');
        return;
      }
      // A hard_reload contribution targets a server-rendered page the SPA
      // router does not own (a mission screen); routing it through
      // navigateTo renders the SPA's not-found over a URL that serves fine.
      if (item.hard_reload || typeof window.navigateTo !== 'function') {
        window.location.assign(href);
        return;
      }
      window.navigateTo(href);
    },

    click(event, item) {
      if (!item || !item.href) { if (event) event.preventDefault(); return; }
      if (item.hard_reload || item.new_tab) return;   // native anchor navigation
      if (event) event.preventDefault();
      this.open(item);
    },
  };

  window.Autonomy.sessionContributions = api;

  var liveLoadScheduled = false;
  function loadLiveSessions() {
    liveLoadScheduled = false;
    if (!window.Alpine || typeof Alpine.store !== 'function') return;
    var sessions = Alpine.store('sessions') || {};
    api.load(Object.keys(sessions));
  }

  function scheduleLiveLoad() {
    if (liveLoadScheduled) return;
    liveLoadScheduled = true;
    setTimeout(loadLiveSessions, 0);
  }

  document.addEventListener('alpine:init', function () {
    Alpine.store('sessionContributions', {bySession: {}});
    scheduleLiveLoad();
  });

  // Shared session cards also appear outside the Sessions page. Following the
  // global session store makes plugin chrome portable to every such surface;
  // page code only needs explicit loads for non-live/history-only sessions.
  if (typeof window.addEventListener === 'function') {
    window.addEventListener('sessions:store-changed', scheduleLiveLoad);
  }

  if (typeof window.registerHandler === 'function') {
    window.registerHandler('session-contributions', function (payload) {
      var sessionId = payload && payload.session_id;
      if (sessionId) api.load([sessionId], {force: true});
    });
  }
})();
