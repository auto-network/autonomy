/* Several organizations on one page (auto-u5pjk). The server's ids are unique within an organization; the page finds a card, a section and a
 * draft by the id alone. So here, where a state arrives and where something leaves, and nowhere else, they are told apart:
 *
 * take(state): the organization in which this device saw an id first has it as it is; the same id in another one carries that one's name
 * ("p-desk~birch"). Which was first is kept on the device, so an id never changes, neither while the page is open nor when it is opened again,
 * whatever comes or goes elsewhere: words begun, a dictation, an open card all hang on it. An organization that can't be read right now keeps
 * what was last known of it, and `line` says so.
 * out(body): what the person did, as the server knows it: its own id, and `org`. */
(function (root) {
  'use strict';
  var DAY = 864e5, KEEP = 60 * DAY, MOST = 2000;       // longer than words wait in a box for a card that has gone

  /* store: {get() -> text or null, set(text)}, the device's memory; now() */
  function make(store, now) {
    now = now || Date.now;
    var first = {};
    /* what another open page has noted meanwhile; what this one has given out already stays as it is */
    function look() { var l = {}; try { l = JSON.parse(store && store.get() || '{}') || {}; } catch (e) { /* no memory: it holds while the page is open */ } Object.keys(l).forEach(function (k) { if (!first[k] && Array.isArray(l[k])) first[k] = l[k]; }); }
    var ids = {}, topics = {}, kept = {}, order = [];
    function copy(x) { return JSON.parse(JSON.stringify(x)); }
    function still(id, line) { var o = copy(kept[id]); o.trouble = 'unreadable'; o.line = line; return o; }

    function take(s) {
      var none = s.orgs.length === 1 && !s.orgs[0].id && s.orgs[0].trouble === 'unreadable', said = none ? s.orgs[0].topics[0].now : '';
      if (none && order.length) { s.orgs = order.map(function (id) { return still(id, said); }); s.selected = { org: s.orgs[0].id, topic: s.orgs[0].topics[0].id }; }
      else {
        s.orgs = s.orgs.map(function (o) { return o.trouble === 'unreadable' && kept[o.id] ? still(o.id, o.topics[0].now) : o; });
        order = [];
        s.orgs.forEach(function (o) { if (o.id && !o.trouble) kept[o.id] = copy(o); if (kept[o.id] && (!o.trouble || o.line)) order.push(o.id); });
      }
      var today = Math.floor(now() / DAY), changed = false; look();
      function own(kind, id, org) {
        var k = kind + id, f = first[k];
        if (!f) { f = first[k] = [org, today]; changed = true; } else if (f[1] !== today) { f[1] = today; changed = true; }
        return f[0] === org ? id : id + '~' + org;
      }
      s.orgs.forEach(function (o) {
        function there(kind, id) { var f = id && first[kind + id]; return f && f[0] !== o.id ? id + '~' + o.id : id; }
        function known(id, raw) { ids[id] = { id: raw, org: o.id }; }
        o.topics.forEach(function (x) {
          var raw = x.id; x.id = raw === 'quiet' ? raw : own('t', raw, o.id); topics[x.id] = raw;
          known('status:' + x.id, 'status:' + raw); known('asked:' + x.id, 'asked:' + raw);
          (x.asks || []).forEach(function (y) { var was = y.id; y.id = own('a', was, o.id); known(y.id, was); });
          ((x.progress || {}).items || []).forEach(function (i) { if (i.ask) i.ask = there('a', i.ask); });
        });
        (o.messages || []).forEach(function (m) {
          known(m.id, m.id); var p = m.place || {}; if (p.kind === 'card') p.ref = there('a', p.ref); else if (p.kind === 'section' || p.kind === 'line') p.ref = there('t', p.ref);
        });
        ['done', 'now', 'waiting', 'next'].forEach(function (k) { ((o.overview || {})[k] || []).forEach(function (x) { if (x.ask) x.ask = there('a', x.ask); if (x.card) x.card = there('a', x.card); if (x.topic) x.topic = there('t', x.topic); }); });
      });
      if (changed && store) keep(today);
      if (s.selected) { var so = s.orgs.find(function (o) { return o.id === s.selected.org; }) || s.orgs[0], id = s.selected.topic;
        s.selected = { org: so.id, topic: (so.topics.find(function (x) { return x.id === id || topics[x.id] === id; }) || so.topics[0]).id }; }
      return s;
    }
    function keep(today) {
      look();
      var l = Object.keys(first).filter(function (k) { return today - first[k][1] <= KEEP / DAY; }).sort(function (x, y) { return first[y][1] - first[x][1]; }).slice(0, MOST), out = {};
      l.forEach(function (k) { out[k] = first[k]; }); try { store.set(JSON.stringify(out)); } catch (e) { /* full: it still holds while the page is open */ }
    }
    function raw(id) { return ids[id] ? ids[id].id : id; }
    function out(m) {
      if (!m || typeof m !== 'object') return m;
      var b = {}; Object.keys(m).forEach(function (k) { b[k] = m[k]; });
      ['ask', 'id'].forEach(function (k) { var x = ids[b[k]]; if (x) { b[k] = x.id; if (!b.org) b.org = x.org; } });
      if (b.topic) b.topic = topics[b.topic] || b.topic;
      if (b.showing && b.showing.ask) { b.showing = copy(b.showing); b.showing.ask = raw(b.showing.ask); }
      return b;
    }
    return { take: take, out: out, raw: raw, org: function (id) { return ids[id] ? ids[id].org : ''; } };
  }
  root.SummaryOrgs = { make: make };
  if (typeof module !== 'undefined') module.exports = root.SummaryOrgs;
})(typeof window !== 'undefined' ? window : globalThis);
