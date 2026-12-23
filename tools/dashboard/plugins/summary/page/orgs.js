/* Several organizations on one page (auto-u5pjk). The server's ids are unique within an organization; the page finds a card, a section and a
 * draft by the id alone. So here, where a state arrives and where something leaves, and nowhere else, they are told apart:
 *
 * take(state): "Other work" is in every organization, so its id always carries its organization's ("other-work~acorn"); any other id only
 * when two organizations have it. An organization that can't be read right now keeps what was last known of it, and `line` says so.
 * out(body): what the person did, as the server knows it: its own id, and `org`. */
(function (root) {
  'use strict';
  var OTHER = 'other-work';

  function make() {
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
      var a = {}, t = {};                                 // id -> in how many organizations
      function count(n, l) { l.filter(function (id, i) { return l.indexOf(id) === i; }).forEach(function (id) { n[id] = (n[id] || 0) + 1; }); }
      s.orgs.forEach(function (o) {
        count(t, o.topics.map(function (x) { return x.id; }).filter(function (id) { return id !== 'quiet'; }));
        count(a, [].concat.apply([], o.topics.map(function (x) { return (x.asks || []).map(function (y) { return y.id; }); })));
      });
      s.orgs.forEach(function (o) {
        function mine(n, id) { return id && (id === OTHER || n[id] > 1) ? id + '~' + o.id : id; }
        function known(id, raw) { ids[id] = { id: raw, org: o.id }; }
        o.topics.forEach(function (x) {
          var raw = x.id; x.id = mine(t, raw); topics[x.id] = raw;
          known('status:' + x.id, 'status:' + raw); known('asked:' + x.id, 'asked:' + raw);
          (x.asks || []).forEach(function (y) { var was = y.id; y.id = mine(a, was); known(y.id, was); });
          ((x.progress || {}).items || []).forEach(function (i) { if (i.ask) i.ask = mine(a, i.ask); });
        });
        (o.messages || []).forEach(function (m) {
          known(m.id, m.id); var p = m.place || {}; if (p.kind === 'card') p.ref = mine(a, p.ref); else if (p.kind === 'section' || p.kind === 'line') p.ref = mine(t, p.ref);
        });
        ['done', 'now', 'waiting', 'next'].forEach(function (k) { ((o.overview || {})[k] || []).forEach(function (x) { if (x.ask) x.ask = mine(a, x.ask); if (x.card) x.card = mine(a, x.card); if (x.topic) x.topic = mine(t, x.topic); }); });
      });
      if (s.selected) { var so = s.orgs.find(function (o) { return o.id === s.selected.org; }) || s.orgs[0], id = s.selected.topic;
        s.selected = { org: so.id, topic: (so.topics.find(function (x) { return x.id === id || topics[x.id] === id; }) || so.topics[0]).id }; }
      return s;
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
  /* words begun under "Other work" before it carried its organization go to the one named beside them, else to the first that has it */
  function move(drafts, s) {
    var o = s.orgs.find(function (o) { return o.topics.some(function (t) { return t.id === OTHER + '~' + o.id; }); });
    Object.keys(drafts).forEach(function (k) {
      if (!/(^|[:\/])other-work$/.test(k)) return;
      var named = (/t:([^\/ ]+)\/other-work$/.exec(k) || [])[1] || (o && o.id); if (!named) return;
      var to = k + '~' + named; if (!String(drafts[to] || '').trim()) drafts[to] = drafts[k]; delete drafts[k];
    });
  }
  root.SummaryOrgs = { make: make, move: move };
  if (typeof module !== 'undefined') module.exports = root.SummaryOrgs;
})(typeof window !== 'undefined' ? window : globalThis);
