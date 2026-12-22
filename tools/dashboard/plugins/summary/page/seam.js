/* The summary page's production seam: the only code outside the accepted design.
 *
 * - window.FIXTURE: the first state, from GET /api/summary/state.
 * - window.SUMMARY_TRANSPORT: answer / message / revert / dismiss, each one
 *   POST to the summary plugin; a non-2xx reply rejects, so the page says
 *   "That didn't send" and puts the question back.
 * - Live updates: the dashboard's event stream (setting.changed for asks and
 *   overviews), with polling as the fallback. Progress on an answered card
 *   goes through SUMMARY_VIEW.work() (in place, never disturbs); any other
 *   change goes through SUMMARY_VIEW.replace(), which the page holds while
 *   the person is busy.
 */
(function () {
  'use strict';
  var POLL_MS = 20000, SETS = { 'session.ask': 1, 'session.overview': 1 };

  function post(path, body) {
    return fetch(path, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    }).then(function (r) { if (!r.ok) throw new Error('HTTP ' + r.status); return r.json(); })
      .then(function (d) { schedule(300); return d; });
  }
  window.SUMMARY_TRANSPORT = {
    answer: function (m) { return post('/api/summary/answer', m); },
    message: function (m) { return post('/api/summary/message', m); },
    revert: function (m) { return post('/api/summary/revert', m); },
    dismiss: function (m) { return post('/api/summary/dismiss', m); },
  };

  // Everything about the cards except the work on answered ones.
  function shape(s) {
    return JSON.stringify(s.orgs.map(function (o) {
      return [o.id, o.name, o.topics.map(function (t) {
        return [t.id, t.label, t.title, t.now, t.progress || null, (t.asks || []).map(function (a) {
          return [a.id, a.ask, a.why, a.options, a.detail, a.answer ? a.answer.option : null, !!a.dismissed];
        })];
      })];
    }));
  }
  function works(s) {
    var out = {};
    s.orgs.forEach(function (o) { o.topics.forEach(function (t) { (t.asks || []).forEach(function (a) {
      if (a.answer && a.answer.work) out[a.id] = a.answer.work;
    }); }); });
    return out;
  }

  var lastShape = null, lastWork = {}, timer = null, inflight = false;
  function load() {
    if (inflight) return; inflight = true;
    fetch('/api/summary/state', { credentials: 'same-origin' }).then(function (r) {
      if (r.status === 401) { location.href = '/unlock?next=' + encodeURIComponent('/summary'); throw new Error('auth'); }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (s) {
      window.SUMMARY_OK_AT = Date.now();       // the app header shows a lost connection from this
      var V = window.SUMMARY_VIEW;
      if (!window.FIXTURE) { window.FIXTURE = s; lastShape = shape(s); lastWork = works(s); return; }
      if (!V) return;
      // Updates for one answer apply strictly in order (loads never overlap).
      // A change to a card the page does not show yet (a held redraw, or a new
      // section) is not dropped: it rides in the full state handed to replace(),
      // which the page applies once the person is not busy.
      var w = works(s), onPage = works(V.state()), needReplace = false;
      Object.keys(w).forEach(function (id) {
        if (JSON.stringify(w[id]) === JSON.stringify(lastWork[id])) return;
        if (onPage[id]) V.work(id, w[id]); else needReplace = true;
      });
      lastWork = w;
      var sh = shape(s);
      if (sh !== lastShape || needReplace) { lastShape = sh; V.replace(s); }
    }).catch(function () { /* keep showing what we have */ })
      .then(function () { inflight = false; });
  }
  function schedule(ms) { clearTimeout(timer); timer = setTimeout(load, ms); }

  load();
  setInterval(function () { if (!document.hidden) load(); }, POLL_MS);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) schedule(100); });
  try {
    var es = new EventSource('/api/events');
    es.addEventListener('setting.changed', function (ev) {
      try { var d = JSON.parse(ev.data); if (d && SETS[d.set_id]) schedule(250); } catch (e) { /* ignore */ }
    });
  } catch (e) { /* polling covers it */ }
})();
