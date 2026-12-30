/* The summary page's production seam: the only code outside the accepted design.
 *
 * - window.FIXTURE: the first state, from GET /api/summary/state.
 * - window.SUMMARY_TRANSPORT: answer / message / revert / dismiss / putBack / seen, each one
 *   POST to the summary plugin. What the person does is tried until the server
 *   has it (again.js); a refusal rejects, so the page says "That didn't send"
 *   and puts the question back.
 * - Live updates: the dashboard's event stream (setting.changed for asks and
 *   overviews), with polling as the fallback. Progress on an answered card
 *   goes through SUMMARY_VIEW.work() (in place, never disturbs); any other
 *   change goes through SUMMARY_VIEW.replace(), which the page holds while
 *   the person is busy.
 */
(function () {
  'use strict';
  var POLL_MS = 20000, SETS = { 'session.ask': 1, 'session.overview': 1, 'summary.project': 1, 'summary.overview': 1, 'summary.look': 1, 'summary.auto': 1, 'session.message': 1, 'session.message.reply': 1, 'session.ask.answer': 1, 'session.ask.page': 1, 'session.ask.page.back': 1, 'session.say': 1, 'session.answering': 1, 'session.successor': 1 };

  // What THEY did and got no answer to. After WAIT_MS the app header says so
  // (SUMMARY_WAITING); it stands at least HOLD_MS, so a short restart doesn't make it flicker.
  // Time the app spent in the background doesn't count: nothing runs there.
  // The page's own question for the state may take long on a busy evening while all is well, so it
  // counts only after STATE_MS, or when it failed twice in a row.
  var WAIT_MS = 5000, STATE_MS = 20000, HOLD_MS = 2000, asked = [], since = Date.now(), said = 0, failed = 0;
  function answered(request, ms, n) {
    var at = { at: Date.now(), ms: ms || WAIT_MS, state: n }; asked.push(at);
    function over() { asked = asked.filter(function (x) { return x !== at; }); }
    request.then(over, over); return request;
  }
  document.addEventListener('visibilitychange', function () { if (!document.hidden) since = Date.now(); });
  window.SUMMARY_WAITING = function () {
    var now = Date.now(), late = window.SUMMARY_SIGNED_OUT || !document.hidden && (failed > 1 || !(window.SUMMARY_WHY && window.SUMMARY_WHY()) && asked.some(function (x) { return now - Math.max(x.at, since) > x.ms; }));     // it answered, and said why it can't: the page says that
    if (late) { said = said || now; return true; }
    if (said && now - said < HOLD_MS) return true;
    said = 0; return false;
  };

  function post(path, body, quiet) {
    return (quiet ? function (r) { return r; } : answered)(fetch(path, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(orgs.out(body)),
    })).then(function (r) { return r.ok ? r.json() : r.json().catch(function () { return {}; }).then(function (d) { var e = new Error('HTTP ' + r.status); e.status = r.status; e.data = d; if (r.status === 401) schedule(80); throw e; }); })
      .then(function (d) { if (!quiet) schedule(300); return d; });
  }
  var orgs = window.SummaryOrgs.make({ get: function () { return localStorage.getItem('sv.first'); }, set: function (x) { localStorage.setItem('sv.first', x); } });
  window.SUMMARY_OUT = orgs.out;            // what is sent, with the ids the server knows
  window.SUMMARY_ORG = orgs.org;            // the organization of a card, a section's own card or a message, by its id on this page
  // What they do goes again by itself until the server has it. Words and answers wait for an hour, then they are given back; a card
  // that was dismissed or an answer taken back shows at once, so a minute later the page says that it didn't work.
  var HOUR = 3600e3, SOON = 50e3, again = window.SummaryAgain.make({
    fetch: function (path, init) { return fetch(path, init); }, now: function () { return Date.now(); },
    later: function (f, ms) { var t = setTimeout(f, ms); return function () { clearTimeout(t); }; },
  });
  // written: when it was, for something a closed page left behind; its hour runs from then on
  function left(m) { return m.written ? Math.max(1000, HOUR - (Date.now() - m.written)) : HOUR; }
  function until(path, m, key, keep, hinge) { m = orgs.out(m); delete m.written; return answered(again.send(path, m, key, keep, hinge)).then(function (d) { schedule(300); return d; }, function (e) { if (e && e.status === 401) schedule(80); throw e; }); }
  window.SUMMARY_UNTIL = until;
  window.SUMMARY_WHY = again.why;           // why the server can't take it right now, in its own word; "" when it hasn't said
  addEventListener('online', again.now);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) again.now(); });
  // Files go to the session's own machine, over the session viewer's upload; once the words are sent they show in that session as well.
  function tiles(m, d) {
    var by = {}; (m.files || []).forEach(function (f) { (by[f.session] = by[f.session] || []).push({ filename: f.name, rel_path: f.rel_path, mime: f.mime, size: f.size }); });
    Object.keys(by).forEach(function (s) { post('/api/session/' + encodeURIComponent(s) + '/uploads', { uploads: by[s] }, true).catch(function () {}); });
    return d;
  }
  window.SUMMARY_TRANSPORT = {
    // One file to session *ref* -> {name, path, rel_path, mime, size, session}
    upload: function (ref, file) {
      var form = new FormData(); form.append('file', file, file.name || 'photo.png');
      return fetch('/api/session/' + encodeURIComponent(ref) + '/upload', { method: 'POST', credentials: 'same-origin', body: form }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status); return r.json();
      }).then(function (d) {
        var f = d.files[0]; if (!f.path || !f.rel_path) throw new Error('not stored');
        return { name: f.filename, path: f.path, rel_path: f.rel_path, mime: f.mime, size: f.size, session: ref };
      });
    },
    // The operator's screenshots of the last ten minutes -> {shots: [{id, at, mime}]}, and where one of them lies.
    shots: function () { return fetch('/api/summary/shots', { credentials: 'same-origin' }).then(function (r) { return r.ok ? r.json() : { shots: [] }; }); },
    shot: function (id) { return '/api/summary/shots/' + encodeURIComponent(id); },
    answer: function (m) { return until('/api/summary/answer', m, m.ask, left(m)).then(function (d) { return tiles(m, d); }); },
    // {to, text, ask?, about?, topic?}: ask = the card it is written on, about = the line, topic = the section.
    message: function (m) { return until('/api/summary/message', m, 'to ' + (m.org || '') + ' ' + ((m.to || {}).ref || ''), left(m)).then(function (d) { return tiles(m, d); }); },
    // {id, org}: a comment nobody has taken yet is taken back. Refused with the comment as it is, when somebody was quicker.
    cancel: function (m) { return until('/api/summary/message/cancel', m, m.id, SOON); },
    // {id} of one of org.messages
    dismissMessage: function (m) { return until('/api/summary/message/dismiss', m, m.id, SOON); },
    // {ask, page: {n, revision}} -> {page}: the last change on the card's page is put back.
    pageBack: function (m) { return until('/api/summary/page/back', m, m.ask, SOON); },
    revert: function (m) { return until('/api/summary/revert', m, m.ask, SOON, true); },
    dismiss: function (m) { return until('/api/summary/dismiss', m, m.ask, SOON); },
    // {ask, on, asked, said, org} -> {status: good | open, changed?}: an open question is hidden until it needs them, or is back.
    good: function (m) { return until('/api/summary/good', m, m.ask, SOON); },
    // Undo of a dismissal, right behind it: {ask, at | only, with?}. An open question comes back by revert.
    putBack: function (m) { return until('/api/summary/putback', m, m.ask, SOON, true); },
    // {ask, asked, wrote?} -> {status, better}: its session makes better choices for this question.
    better: function (m) { return until('/api/summary/better', m, m.ask, SOON); },
    // {line, topic, do: check | dismiss | undo}: one line of "You asked for". A message about one goes with the others, with its line.
    line: function (m) { return until('/api/summary/line', m, 'line ' + m.line, SOON); },
    // {topic, org} -> {started, reason}: write this project's status now.
    status: function (m) { return post('/api/summary/project/run', { project: String(orgs.out(m).topic || '').replace(/^p-/, ''), org: m.org }); },
    // {org, text} -> {key}: a session of it, started with their sentence.
    // {ref}: a session that stopped; and {org, stood: {ref: at}} of what they put away
    resume: function (m) { return post('/api/session/' + encodeURIComponent(m.ref) + '/resume', {}); },
    restart: function (m) { return post('/api/session/' + encodeURIComponent(m.ref) + '/restart', {}); },
    putStoppedAway: function (m) { return until('/api/summary/stopped/away', m, 'stopped:' + m.org, SOON); },
    start: function (m) { return until('/api/summary/start', m, 'start:' + m.org, SOON); },
    // Auto's first start, again after one that failed.
    begin: function () { return post('/api/summary/begin', {}); },
    // {org} -> {started, reason}: write the organization's overview now.
    overview: function (m) { return post('/api/summary/project/run', { project: '@overview', org: (m || {}).org }); },
    // {about, fine?, unread?}: the line about a failing backup is put away for a day, or with fine until more files are missing.
    backupAway: function (m) { return until('/api/backup/away', m, 'backup', SOON); },
    // {org, on} -> {ok, org, unattended}: whether statuses are written in this organization.
    unattended: function (m) { return post('/api/summary/unattended', m); },
    // {voice?, light?, warmth?, weight?}, or {undo: true} for the last change. Call it when a slider is let go.
    prefer: function (m) { return post('/api/summary/look', m); },
    // Nothing on the page depends on the reply, so it neither reloads nor complains.
    seen: function (m) { return post('/api/summary/seen', m, true).catch(function () {}); },
  };

  // Everything about the cards except the work on answered ones. How many are at work changes
  // all the time; it is said only in an empty section, so only there does it draw the page anew.
  function shape(s) {
    return JSON.stringify([s.look || null, s.writer_needs || '', s.setup || null, !!s.sign_in, s.disk || null, s.backup || null, s.signins || null, s.orgs.map(function (o) {
      return [o.id, o.name, o.trouble || null, o.joining || null, o.line || null, o.unattended, o.quiet || null, o.onboarding ? [o.onboarding, !!(o.box && o.box.busy)] : null, o.stopped || null, o.sessions || null, o.projects || null, o.overview || null, o.messages || null, o.talk ? [o.talk.to, o.talk.state, o.talk.seen_at || null, o.talk.lines.map(function (x) { return x.kind === 'comment' ? [x.id, x.state, x.started || null, x.who, (x.replies || []).length, x.seen_at || null, x.can_cancel, !(x.left_s > 0)] : x; })] : null, o.topics.map(function (t) {
        return [t.id, t.label, t.title, t.now, t.progress || null,
          t.status ? [t.status.at, t.status.where, t.status.note || '', t.status.decided] : null, t.run || null, t.status || t.asked || (t.asks || []).length || t.working == null ? null : t.working, t.last ? [t.last.at, t.last.where] : null, t.talk || null, t.asked || null, (t.asks || []).map(function (a) {
          return [a.id, a.ask, a.why, a.holds_up || null, a.options, a.detail, a.link || null, a.preview || null, a.page || null, a.answer ? a.answer.option : null,
            !!(a.answer && a.answer.undelivered), !!(a.answer && a.answer.stays), !!a.dismissed, a.good || null, !!a.good_reply, a.talk || null, a.earlier || null];
        })];
      })];
    })]);
  }
  function works(s) {
    var out = {};
    s.orgs.forEach(function (o) { o.topics.forEach(function (t) { (t.asks || []).forEach(function (a) {
      if (a.answer && a.answer.work) out[a.id] = a.answer.work;
    }); }); });
    return out;
  }

  // "Seen" only moves forward, on both sides: a mark this page just made is kept
  // when an older state arrives, and one made on another device is taken over.
  function seenBoth(s, page) {
    var here = {}, status = {}, topic = {};
    // when a card was last looked at, the later of the two: the order of the cards goes by it (summary-view.html)
    function looked(a, b) { if (a && b && (a.looked_at || b.looked_at)) a.looked_at = b.looked_at = [a.looked_at || '', b.looked_at || ''].sort()[1]; }
    page.orgs.forEach(function (o) { o.topics.forEach(function (t) { topic[o.id + ' ' + t.id] = t; if (t.status) status[t.id] = t.status; (t.asks || []).forEach(function (a) { here[a.id] = a; }); }); });
    s.orgs.forEach(function (o) { o.topics.forEach(function (t) {
      var was = status[t.id], same = topic[o.id + ' ' + t.id];
      looked(t, same); looked(t.status, same && same.status);
      if (t.status && was && t.status.seen_at !== undefined) t.status.seen_at = [t.status.seen_at || '', was.seen_at || ''].sort()[1] || null;
      (t.asks || []).forEach(function (a) {
      var h = here[a.id]; looked(a, h); if (!h || a.seen_at === undefined) return;
      var before = h.seen_at;
      a.seen_at = h.seen_at = [a.seen_at || '', h.seen_at || ''].sort()[1] || null;
      if (h.seen_at !== before && a.updated_at <= h.seen_at) {      // seen elsewhere: its dot stops glowing now
        document.querySelectorAll('.pips [data-id]').forEach(function (d) { if (d.dataset.id === a.id) d.classList.remove('new'); });
      }
    }); }); });
  }

  /* The whole app goes to sign in and comes back here, for the unlock page is never in a frame. Once in a minute: where they are signed in
     and this is refused all the same, going there again would only send them round and round. */
  function signIn(asked) {
    var app = window.parent, now = Date.now(), last = 0;
    try { last = +sessionStorage.getItem('autonomy.frontPage.signIn') || 0; sessionStorage.setItem('autonomy.frontPage.signIn', now - last < 6e4 ? last : now); } catch (e) { /* no storage: as if for the first time */ }
    if (asked || now - last >= 6e4) app.location.href = '/unlock?next=' + encodeURIComponent(app.location.pathname + app.location.search);
  }

  // One question for the state at a time. One without an answer is not waited for for ever: a connection can die without a word, above all
  // while the app was away. After AGAIN_MS the page asks once more beside it, then after twice as long. A slow answer is never cut off:
  // whichever comes first counts, and an older one that comes after a newer is left out.
  // "no-store": else the browser holds the second back while the first is open, for its cache.
  var AGAIN_MS = 30000, lastShape = null, lastWork = {}, timer = null, inflight = 0, began = 0, tries = 0, number = 0, taken = 0;
  function patience() { return AGAIN_MS * Math.pow(2, Math.max(0, Math.min(tries - 1, 3))); }
  function load() {
    if (inflight && Date.now() - began < patience()) return;
    var mine = inflight = ++number; began = Date.now(); tries++; window.SUMMARY_LOADING = true; setTimeout(function () { if (inflight === mine && !document.hidden) load(); }, patience() + 50);
    var asked_ = window.SUMMARY_VIEW && SUMMARY_VIEW.asking ? SUMMARY_VIEW.asking() : 0;
    answered(fetch('/api/summary/state?comments=1', { credentials: 'same-origin', cache: 'no-store' }), STATE_MS, mine).then(function (r) {
      if (r.status === 401) {              // with words in a box the page says so there, and they go when they want
        window.SUMMARY_SIGNED_OUT = true;    // the app header says that, not that the server is away
        if (!(window.SUMMARY_VIEW && SUMMARY_VIEW.signedOut && SUMMARY_VIEW.signedOut(function () { signIn(true); }))) signIn();
        throw new Error('auth');
      }
      if (!r.ok) throw new Error('HTTP ' + r.status);
      return r.json();
    }).then(function (s) {
      if (mine < taken) return; taken = mine; asked = asked.filter(function (x) { return !(x.state < mine); });      // what died before it is waited for no more
      s = orgs.take(s); failed = 0; if (window.SUMMARY_SIGNED_OUT) said = window.SUMMARY_SIGNED_OUT = 0; if (window.SUMMARY_VIEW && SUMMARY_VIEW.signedOut) SUMMARY_VIEW.signedOut(null); window.SUMMARY_OK_AT = Date.now();       // the app header shows a lost connection from this
      var V = window.SUMMARY_VIEW;
      if (!window.FIXTURE) { window.FIXTURE = s; lastShape = shape(s); lastWork = works(s); return; }
      if (!V) return;
      // Updates for one answer apply strictly in order (loads never overlap).
      // A change to a card the page does not show yet (a held redraw, or a new
      // section) is not dropped: it rides in the full state handed to replace(),
      // which the page applies once the person is not busy.
      if (window.AutoPage) AutoPage.heard(s.auto);       // beside the cards: nothing they are busy with holds it up
      seenBoth(s, V.state());
      var w = works(s), onPage = works(V.state()), needReplace = false;
      Object.keys(w).forEach(function (id) {
        if (JSON.stringify(w[id]) === JSON.stringify(lastWork[id])) return;
        if (onPage[id] && !(V.held && V.held(id))) V.work(id, w[id]); else needReplace = true;
      });
      lastWork = JSON.parse(JSON.stringify(w));
      var sh = shape(s);
      Object.keys(live).forEach(function (id) { if (w[id]) w[id].live = live[id]; });   // a full redraw keeps the ring
      // While something of theirs is under way the page is handed every state: the first one asked for after it is settled frees the card.
      if (sh !== lastShape || needReplace || V.held && V.held()) { lastShape = sh; V.replace(s, asked_); }
      else if (V.box) V.box(s);            // who is at work changes all the time: only the line over the box follows it
    }).catch(function () { failed++; /* keep showing what we have */ })
      .then(function () { if (inflight === mine) { inflight = tries = 0; window.SUMMARY_LOADING = false; } });      // an old one that ends takes no time from the newer
  }
  function schedule(ms) { clearTimeout(timer); timer = setTimeout(load, ms); }

  // The ring: what a card's session is running right now. Asked for only while
  // the page is visible and some card is working, more often while something
  // runs. Two failed asks in a row clear it: not knowing is not running.
  var live = {}, liveMisses = 0;
  function setLive(now) {
    var V = window.SUMMARY_VIEW; if (!V) return;
    var was = live, on = works(V.state()); live = now;
    Object.keys(on).forEach(function (id) {
      var v = on[id].state === 'working' && now[id] || null;
      if (JSON.stringify(v) !== JSON.stringify(on[id].live || null) && (v || was[id])) V.work(id, { live: v });
    });
  }
  function askLive() {
    var V = window.SUMMARY_VIEW, on = V ? works(V.state()) : {};
    var any = Object.keys(on).some(function (id) { return on[id].state === 'working'; });
    if (document.hidden || !any) { if (!document.hidden) setLive({}); setTimeout(askLive, 3000); return; }
    fetch('/api/summary/live', { credentials: 'same-origin' }).then(function (r) {
      if (!r.ok) throw new Error('HTTP ' + r.status); return r.json();
    }).then(function (d) { liveMisses = 0; var c = d.cards || {}, l = {}; Object.keys(works(V.state())).forEach(function (id) { var x = c[orgs.raw(id)]; if (x) l[id] = x; }); setLive(l); })
      .catch(function () { if (++liveMisses >= 2) setLive({}); })
      .then(function () { setTimeout(askLive, Object.keys(live).length ? 2000 : 5000); });
  }
  setTimeout(askLive, 1000);

  load();
  // The page shows how long it is until the next one, where something couldn't be loaded.
  function next() { window.SUMMARY_NEXT_AT = Date.now() + POLL_MS; }
  next(); setInterval(function () { next(); if (!document.hidden) load(); }, POLL_MS);
  // While a message of theirs waits for an answer: whether the session has it,
  // is busy or answers. Its own words arrive by event; its state does not.
  setInterval(function () {
    var V = window.SUMMARY_VIEW; if (document.hidden || !V) return;
    if (V.state().orgs.some(function (o) { var l = o.talk && o.talk.lines, z = l && l[l.length - 1]; return z && (z.who === 'you' || z.kind === 'comment' && !(z.replies || []).length) && Date.now() - Date.parse(z.at) < 600000; })) load();
  }, 3000);
  document.addEventListener('visibilitychange', function () { if (!document.hidden) schedule(100); });
  addEventListener('summary:images', function () { fetch('/api/session-images/try', { method: 'POST', credentials: 'same-origin', cache: 'no-store' }).catch(function () {}).then(function () { schedule(0); }); });
  addEventListener('summary:ask', function () { schedule(0); });       // the page expects something to have changed
  try {
    var es = window.SUMMARY_EVENTS = new EventSource('/api/events');      // auto-frame.js listens to it as well
    es.addEventListener('setting.changed', function (ev) {
      try { var d = JSON.parse(ev.data); if (d && SETS[d.set_id]) schedule(250); } catch (e) { /* ignore */ }
    });
  } catch (e) { /* polling covers it */ }
})();
