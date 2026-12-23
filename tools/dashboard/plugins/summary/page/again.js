/* What the person does is sent until the server has it, and never arrives twice (auto-5459p).
 *
 * Every message, answer, "take back" and dismissal gets a number before the first try and keeps it for every other one; the server
 * answers a repeat with the first result. Tried again: no connection, no reply in TRY_MS, a server that is away (502, 503, 504, 429, 408),
 * and three times when it fails for another reason. A refusal is an answer: it is told at once, as before.
 *
 * What concerns one card goes in the order it was done. No connection, 502, 503 and 504 say that the server is away: then only the
 * oldest one knocks, and once it answers, all go in their order. No reply, 408 and 429 say something about this one thing only: it
 * waits, with what belongs to its card, and holds up nobody else. So does a 503 that says why it can't (a status word, e.g. "locked"):
 * why(its number) is that word, for the page to say. After keep ms it is given up, with that word, and the page gives the words back.
 *
 * A "take back" is a hinge: what comes after it on its card is only right once it is through. So it is tried as long as anything that
 * waits on the same card, before it or behind it; and when it is given up or refused, what stands behind it is given up with it. */
(function (root) {
  'use strict';
  var TRY_MS = 20000, PAUSES = [1000, 2000, 4000, 8000, 15000], AWAY = { 0: 1, 502: 1, 503: 1, 504: 1 }, SILENT = -1, LATER = { 408: 1, 429: 1 }, OTHER_TRIES = 3;
  LATER[SILENT] = 1;

  function number(now) {
    var a = new Uint8Array(6); (root.crypto || {}).getRandomValues ? root.crypto.getRandomValues(a) : a.forEach(function (_x, i) { a[i] = Math.random() * 256; });
    number.count = (number.count || 0) + 1;
    return now + '.' + number.count + '.' + [].map.call(a, function (x) { return ('0' + x.toString(16)).slice(-2); }).join('');
  }

  /* o: {fetch, now, later(fn, ms) -> cancel()} */
  function make(o) {
    var items = [], away = false, failures = 0, wake = null;

    function end(x, how, value) { if (x.over) return; x.over = true; x.end(); if (x.rest) x.rest(); items.splice(items.indexOf(x), 1); x[how](value); }
    function finish(x, how, value) {
      if (x.over) return; var behind = how === 'no' && x.hinge ? items.filter(function (y) { return y.key === x.key && y.id > x.id; }) : [];
      end(x, how, value); behind.forEach(function (y) { var e = because(new Error('behind'), x); e.behind = true; end(y, 'no', e); }); next();
    }
    function because(e, x) { if (x.why) e.why = x.why; return e; }
    function same(x) { return items.filter(function (y) { return y !== x && y.key === x.key; }); }
    /* until when it is tried; asked again when the time has come, since more may have joined it */
    function expire(x) {
      var until = x.hinge ? same(x).reduce(function (m, y) { return y.hinge ? m : Math.max(m, y.until); }, x.until) : x.until; x.until = until;
      x.end = o.later(function () { if (x.over) return; x.hinge && same(x).some(function (y) { return !y.hinge && y.until > x.until; }) ? expire(x) : finish(x, 'no', because(new Error('late'), x)); }, Math.max(0, until - o.now()));
    }
    function first(x) { return !items.some(function (y) { return y !== x && y.id < x.id && y.key === x.key; }); }
    function next() {
      if (wake) return;
      (away ? items.slice(0, 1) : items.slice()).forEach(function (x) { if (!x.busy && !x.rest && first(x)) go(x); });
    }
    function pause(n) { return PAUSES[Math.min(n, PAUSES.length) - 1]; }
    function rest() {
      if (wake) return;
      wake = o.later(function () { wake = null; next(); }, pause(failures));
    }
    /* only this one waits, and what comes after it on the same card */
    function alone(x) { x.rest = o.later(function () { x.rest = null; next(); }, pause(++x.alone)); away = false; next(); }
    function failed(x, status, why) {
      if (x.over) return;
      x.busy = false; x.why = why || '';
      if (LATER[status] || why) { alone(x); return; }
      if (!AWAY[status]) { if (++x.odd >= OTHER_TRIES) finish(x, 'no', new Error('HTTP ' + status)); else alone(x); return; }
      away = true; failures++; rest();
    }
    function go(x) {
      var cut = typeof AbortController === 'function' ? new AbortController() : null, done = false;
      x.busy = true;
      var stop = o.later(function () { if (done) return; done = true; if (cut) cut.abort(); failed(x, SILENT); }, TRY_MS);
      o.fetch(x.path, { method: 'POST', credentials: 'same-origin', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(x.body), signal: cut ? cut.signal : undefined })
        .then(function (r) { return r.ok ? r.json().then(function (d) { return { d: d }; }) : r.json().catch(function () { return {}; }).then(function (d) { return { status: r.status, d: d }; }); })
        .then(function (r) {
          if (done) return; done = true; stop();
          if (r.status >= 500 || LATER[r.status]) { failed(x, r.status, r.status === 503 && r.d && typeof r.d.status === 'string' ? r.d.status : ''); return; }
          x.busy = false; away = false; failures = 0;
          if (!r.status) { finish(x, 'yes', r.d); return; }
          var e = new Error('HTTP ' + r.status); e.status = r.status; e.data = r.d; finish(x, 'no', e);
        }, function () { if (done) return; done = true; stop(); failed(x, 0); });
    }
    var ids = 0;
    return {
      /* key: what must stay in order; keep: how long it is tried; hinge: what follows depends on it */
      send: function (path, body, key, keep, hinge) {
        return new Promise(function (yes, no) {
          var now = o.now(), sent = {}; Object.keys(body).forEach(function (k) { sent[k] = body[k]; }); sent.n = body.n || number(now);
          var x = { id: ++ids, path: path, body: sent, key: key, odd: 0, alone: 0, rest: null, hinge: !!hinge, until: now + keep, yes: yes, no: no };
          items.push(x); expire(x); next();        // also one that waits behind others is given up in its time
        });
      },
      /* the connection is back, or the app came to the front: no need to wait any longer */
      now: function () { if (wake) { wake(); wake = null; failures = Math.min(failures, 1); } items.forEach(function (x) { if (x.rest) { x.rest(); x.rest = null; x.alone = 0; } }); next(); },
      waiting: function () { return items.length; },
      /* for the thing with this number, its own reason or that of an earlier one on its card, which it waits for; without a number, anybody's */
      why: function (n) {
        var me = n && items.find(function (x) { return x.body.n === n; }); if (n && !me) return '';
        return items.reduce(function (w, x) { return w || (!n || x.key === me.key && x.id <= me.id) && x.why || ''; }, '');
      },
    };
  }
  /* What the page shows of a question while an answer or a taking back is still on its way: what they did last, never an older state. A new
   * state doesn't know of it yet, so over() puts theirs into it; everything else on the card is the server's. Once all of it is settled, the
   * first state that was ASKED FOR after that counts whole again, with whatever another device did meanwhile. No clock decides that, a phone
   * sets its own back just when the network returns: settling counts up, and who asks for a state remembers the count (asking()). */
  function hold() {
    var on = {}, count = 0;
    function each(s, f) { s.orgs.forEach(function (o) { o.topics.forEach(function (t) { t.asks.forEach(function (a, i) { f(a, t, o, i); }); }); }); }
    function put(p, a) { if (p.answer) a.answer = p.answer; else delete a.answer; if (p.earlier) a.earlier = p.earlier; }
    return {
      /* they did something: answer is what stands on the card now, null after a taking back; ask, topic, org: where. -> its mark, for last() */
      tap: function (id, answer, ask, topic, org) {
        var p = on[id] = on[id] || { n: 0 }; p.n++; p.answer = answer; p.settled = null;
        if (ask) { p.earlier = ask.earlier; p.ask = ask; p.topic = topic; p.org = org; }
        return p.mark = {};
      },
      /* only the reply to the last thing they did may change what the card shows */
      last: function (id, mark) { return !on[id] || on[id].mark === mark; },
      /* one of them is settled. failed: given up or refused, nothing more comes of it, so the card is free at once */
      settle: function (id, answer, failed) {
        var p = on[id]; if (!p) return; p.n--; p.answer = answer; if (p.n > 0) return;
        count++; if (failed) delete on[id]; else p.settled = count;
      },
      asking: function () { return count; },
      /* theirs into the state *s*, asked for when asking() was *asked*. -> [{id, answer}]: settled, and the question is no longer there */
      over: function (s, asked) {
        var gone = [], here = {}; each(s, function (a, t, o) { here[a.id] = { a: a, t: t, o: o }; });
        Object.keys(on).forEach(function (id) {
          var p = on[id], x = here[id];
          if (!p.n && asked >= p.settled) { delete on[id]; if (!x && p.gone) gone.push({ id: id, answer: p.answer }); return; }
          if (x && x.a === p.ask) { put(p, x.a); return; }              // the same state once more; it may be we who put it back
          p.gone = !x; if (x) { put(p, x.a); p.ask = x.a; p.topic = x.t; p.org = x.o; return; }
          if (!p.ask) return; put(p, p.ask);
          var o = s.orgs.find(function (o) { return o.id === p.org.id; }) || s.orgs[0], t = o.topics.find(function (t) { return t.id === p.topic.id; });
          if (!t) { t = Object.assign({}, p.topic, { asks: [], status: undefined, asked: undefined }); o.topics.push(t); }
          t.asks.push(p.ask);
        });
        return gone;
      },
      held: function (id) { return id ? !!on[id] : Object.keys(on).length > 0; },
      gone: function (id) { return on[id] && on[id].gone ? { org: on[id].org.id, topic: on[id].topic.id } : null; },
    };
  }
  root.SummaryAgain = { make: make, number: number, hold: hold };
  if (typeof module !== 'undefined') module.exports = root.SummaryAgain;
})(typeof window !== 'undefined' ? window : globalThis);
