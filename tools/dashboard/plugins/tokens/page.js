// Tokens plugin — frontend Alpine factory.
//
// The markup (page.html) and the rendering below are the operator-approved
// Design Studio design cda16fcf (2026-11-05), shipped verbatim; only the
// data source differs: one GET /api/tokens/summary per view, adapted by
// tokensAdapt() into the view models the design rendered from its fixture.
window.tokensPage = function () {
  var COLORS = ['#3987e5', '#d95926', '#199e70', '#c98500'];
  var NEUTRAL = '#64748b';
  var MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  var p2 = function (n) { return String(n).padStart(2, '0'); };
  return Object.assign({
    hover: null,
    tableView: false,
    ranges: [{ id: 'today', label: 'Today' }, { id: '48h', label: '48h' }, { id: '7d', label: '7d' }, { id: '30d', label: '30d' }, { id: '90d', label: '90d' }],
    components: [{ id: 'output_tokens', label: 'Output' }, { id: 'input_tokens', label: 'Input' },
                 { id: 'cache_write_tokens', label: 'Cache write' }, { id: 'cache_read_tokens', label: 'Cache read' }],

    // ── data access (production: one fetch per key) ──
    summary: function () { return this.api['summary?range=' + this.range]; },
    history: function () { return this.api['history?range=' + this.range]; },
    acct: function () { return this.route.view === 'account' ? this.api['account/' + this.route.id] : null; },
    sess: function () { return this.route.view === 'session' ? this.api['session/' + this.route.id] : null; },
    noLedger: function () { return this.api.health.machines.every(function (m) { return !m.last_write_at; }); },
    hasData: function () { return this.route.view !== 'overview' || !this.noLedger(); },

    // ── navigation ──
    open: function (view, id) {
      this.trail = this.trail.concat([this.route]);
      this.route = { view: view, id: id };
      this.hover = null;
      window.scrollTo(0, 0);
      this.load();
    },
    back: function () {
      var t = this.trail.slice();
      this.route = t.pop() || { view: 'overview' };
      this.trail = t;
      this.hover = null;
      this.load();
    },
    backLabel: function () {
      var prev = this.trail[this.trail.length - 1];
      if (!prev || prev.view === 'overview') return 'Tokens';
      if (prev.view === 'account') { var a = this.api['account/' + prev.id]; return a ? a.account.alias : 'Account'; }
      return prev.id;
    },
    show: function (view) {
      this.route = { view: view };
      this.trail = [];
      history.replaceState(history.state, '', view === 'spend' ? '/tokens?view=spend' : '/tokens');
      if (view !== 'spend') this.load();
    },
    setRange: function (r) { this.range = r; this.hover = null; this.load(); },

    // ── formatting ──
    fmt: function (n) {
      if (n === null || n === undefined) return '—';
      var a = Math.abs(n);
      var f = function (v, s) { return (v >= 100 ? v.toFixed(0) : v >= 10 ? v.toFixed(1) : v.toFixed(2)).replace(/\.0+$|(\.\d*[1-9])0+$/, '$1') + s; };
      if (a >= 1e9) return f(n / 1e9, 'B');
      if (a >= 1e6) return f(n / 1e6, 'M');
      if (a >= 1e4) return f(n / 1e3, 'K');
      return Math.round(n).toLocaleString('en-US');
    },
    fmtLong: function (n) { return Math.round(n).toLocaleString('en-US'); },
    pct: function (v) { return (v >= 10 || v === 0 ? Math.round(v) : v.toFixed(1)) + '%'; },
    compLabel: function () { var c = this.component; return this.components.find(function (x) { return x.id === c; }).label; },
    otherComponents: function (t) {
      var self = this;
      return this.components.filter(function (c) { return c.id !== self.component; })
        .map(function (c) { return c.label.toLowerCase() + ' ' + self.fmt(t[c.id]); }).join(' · ') +
        ' · ' + this.fmt(t.messages) + ' msgs' + (t.sessions !== undefined ? ' · ' + t.sessions + ' sessions' : '');
    },
    fmtTime: function (iso) {
      var d = new Date(iso), now = new Date(this.now);
      var hm = p2(d.getUTCHours()) + ':' + p2(d.getUTCMinutes());
      return d.getUTCDate() === now.getUTCDate() && d.getUTCMonth() === now.getUTCMonth() ? hm : MON[d.getUTCMonth()] + ' ' + d.getUTCDate() + ' ' + hm;
    },
    fmtWhen: function (iso) {
      var d = new Date(iso);
      return ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][d.getUTCDay()] + ' ' + MON[d.getUTCMonth()] + ' ' + d.getUTCDate() + ', ' + p2(d.getUTCHours()) + ':' + p2(d.getUTCMinutes()) + ' UTC';
    },
    span: function (ms) {
      var s = Math.round(ms / 1000);
      if (s < 60) return s + 's';
      var m = Math.floor(s / 60); if (m < 60) return m + 'm';
      var h = Math.floor(m / 60); if (h < 48) return h + 'h' + (m % 60 ? ' ' + (m % 60) + 'm' : '');
      return Math.floor(h / 24) + 'd ' + (h % 24) + 'h';
    },
    ago: function (iso) { var ms = Date.parse(this.now) - Date.parse(iso); return ms < 60e3 ? 'just now' : this.span(ms) + ' ago'; },
    until: function (iso) { return this.span(Date.parse(iso) - Date.parse(this.now)); },
    duration: function (a, b) { return this.span(Date.parse(b) - Date.parse(a)); },

    // ── collection health ──
    healthOf: function (m) {
      if (!m.last_write_at) return { icon: '○', color: '#64748b', text: '#94a3b8', label: 'no ledger rows yet', write: '', count: '' };
      var age = Date.parse(this.now) - Date.parse(m.last_write_at);
      var w = '· last write ' + this.ago(m.last_write_at), cnt = '· ' + m.messages_today.toLocaleString('en-US') + ' messages today';
      if (age <= 15 * 60e3) return { icon: '●', color: '#0ca30c', text: '#4ade80', label: 'live', write: w, count: cnt };
      return { icon: '▲', color: '#fab219', text: '#fcd34d', label: 'quiet', write: w, count: cnt };
    },
    weekly: function () {
      var u = this.acct().usage.weekly.used_percent;
      if (u === null || u === undefined) return { status: 'No reading', icon: '○', fill: '#64748b', track: 'rgb(100 116 139 / 0.22)', statusText: '#94a3b8' };
      if (u >= 90) return { status: 'Near limit', icon: '!', fill: '#d03b3b', track: 'rgb(208 59 59 / 0.22)', statusText: '#fca5a5' };
      if (u >= 70) return { status: 'Elevated', icon: '▲', fill: '#fab219', track: 'rgb(250 178 25 / 0.2)', statusText: '#fcd34d' };
      return { status: 'OK', icon: '●', fill: '#3987e5', track: 'rgb(57 135 229 / 0.22)', statusText: '#93c5fd' };
    },

    // ── entity colors: fixed by the account roster order, never by rank ──
    colorOf: function (accountId) {
      var key = accountId || 'unattributed';
      if (key === 'unattributed') return NEUTRAL;
      var roster = this.roster;
      var i = roster.findIndex(function (a) { return a.key === key; });
      return i >= 0 && i < COLORS.length ? COLORS[i] : NEUTRAL;
    },

    tiles: function () {
      var t = this.route.view === 'overview' ? this.summary().totals
            : this.route.view === 'account' ? this.acct().totals : this.sess().session;
      var tiles = this.components.map(function (c) { return { id: c.id, label: c.label, value: t[c.id], component: true }; });
      tiles.push({ id: 'messages', label: 'Messages', value: t.messages });
      tiles.push(this.route.view === 'session'
        ? { id: 'accounts', label: 'Accounts', value: this.sess().accounts.length }
        : { id: 'sessions', label: 'Sessions', value: t.sessions });
      return tiles;
    },

    breakdowns: function () {
      var s = this.summary(), c = this.component, self = this;
      var sum = s.totals[c] || 1;
      var mk = function (list, fn) {
        return list.slice().sort(function (a, b) { return b[c] - a[c]; }).map(function (r) {
          var o = fn(r); o.t = r; o.share = 100 * r[c] / sum; return o;
        });
      };
      return [
        { id: 'account', title: 'By account', col: 'Account', sub: 'Which credential the tokens were billed to. Open an account for its weekly limit and hourly burn.',
          rows: mk(s.by_account, function (r) { return { key: r.account_id || 'unattributed', name: r.alias, tag: r.harness, color: self.colorOf(r.account_id), go: !!r.account_id }; }) },
        { id: 'org', title: 'By organization', col: 'Organization', sub: 'The organization each session was working for.',
          rows: mk(s.by_org, function (r) { return { key: r.org, name: r.org }; }) },
        { id: 'model', title: 'By model', col: 'Model', sub: 'The model that produced each message.',
          rows: mk(s.by_model, function (r) { return { key: r.model, name: r.model, mono: true }; }) },
      ];
    },

    sessionRows: function () {
      if (this.route.view === 'overview') return this.summary().top_sessions[this.component];
      return this.acct().sessions;
    },

    chartTitle: function () {
      var c = this.compLabel() + ' tokens';
      if (this.route.view === 'account') return c + ' per hour';
      if (this.route.view === 'session') return c + ' per ' + (this.sessionBucket[this.route.id] === 86400 ? 'day' : 'hour') + ', by account';
      return c + ' per ' + this.history().bucket + ', by account';
    },
    chartSub: function () {
      if (this.route.view === 'account') return 'Last 48 hours · UTC';
      if (this.route.view === 'session') return 'Over the session’s life · UTC';
      return ({ today: 'Today since 00:00 UTC', '48h': 'Last 48 hours · UTC', '7d': 'Last 7 days · UTC days', '30d': 'Last 30 days · UTC days', '90d': 'Last 90 days · UTC days' })[this.range];
    },

    // ── one chart model for every view ──
    chart: function () {
      var c = this.component, self = this, series, points, bucket, events;
      if (this.route.view === 'account') {
        var a = this.acct();
        var key = a.account.account_id;
        series = [{ key: key, label: a.account.alias, color: this.colorOf(key) }];
        points = a.points.map(function (p) { var v = {}; v[key] = p[c]; return { t: p.t, vals: v }; });
        bucket = 'hour'; events = a.limit_events;
      } else {
        var h = this.route.view === 'session' ? this.sess() : this.history();
        bucket = this.route.view === 'session' ? (this.sessionBucket[this.route.id] === 86400 ? 'day' : 'hour') : h.bucket;
        series = h.accounts.map(function (a) { return { key: a.key, label: a.alias + (a.harness ? ' · ' + a.harness : ''), color: self.colorOf(a.account_id) }; });
        points = h.points.map(function (p) {
          var v = {}; Object.keys(p.by_account).forEach(function (k) { v[k] = p.by_account[k][c]; });
          return { t: p.t, vals: v };
        });
        events = h.limit_events || [];
        // legend lists only accounts that spent in this slice
        series = series.filter(function (s) { return points.some(function (p) { return (p.vals[s.key] || 0) > 0; }); });
      }
      var step = bucket === 'hour' ? 3600e3 : 86400e3;
      var n = points.length;
      var max = 0;
      points.forEach(function (p) { var t = 0; series.forEach(function (s) { t += p.vals[s.key] || 0; }); p.total = t; if (t > max) max = t; });
      var ticks = this.niceTicks(max);
      var top = ticks.length ? ticks[ticks.length - 1].v : 1;
      var from = n ? Date.parse(points[0].t) : 0;
      var bars = points.map(function (p) {
        var d = new Date(p.t);
        var hm = p2(d.getUTCHours()) + ':00';
        var day = MON[d.getUTCMonth()] + ' ' + d.getUTCDate();
        var t0 = Date.parse(p.t);
        return {
          t: p.t, vals: p.vals, total: p.total, pct: 100 * p.total / top,
          segs: series.filter(function (s) { return (p.vals[s.key] || 0) > 0; }).map(function (s) { return { key: s.key, v: p.vals[s.key], color: s.color }; }),
          label: bucket === 'hour' ? day + ', ' + hm + '–' + p2((d.getUTCHours() + 1) % 24) + ':00 UTC' : day + ' (UTC day)',
          short: bucket === 'hour' ? day + ' ' + hm : day,
          events: events.filter(function (e) { var m = Date.parse(e.at); return m >= t0 && m < t0 + step; }),
        };
      });
      var markers;
      if (bucket === 'hour') {
        markers = events.map(function (e) {
          var d = new Date(e.at);
          return { at: e.at, pct: 100 * (Date.parse(e.at) - from) / (n * step), short: '! ' + p2(d.getUTCHours()) + ':' + p2(d.getUTCMinutes()) };
        });
      } else { // a day bar carries one flag for all of its refusals
        markers = [];
        bars.forEach(function (b, i) {
          if (b.events.length) markers.push({ at: b.t, pct: 100 * (i + 0.5) / n, short: '!' + (b.events.length > 1 ? ' ×' + b.events.length : '') });
        });
      }
      markers = markers.filter(function (m) { return m.pct >= 0 && m.pct <= 100; }).sort(function (a, b) { return a.pct - b.pct; });
      var lastInRow = [-100, -100];
      markers.forEach(function (m) { m.row = m.pct - lastInRow[0] > 16 ? 0 : 1; lastInRow[m.row] = m.pct; m.flagTop = -18 - m.row * 18; });
      var flagRows = markers.reduce(function (a, m) { return Math.max(a, m.row + 1); }, 0);
      // x labels: hours on round boundaries, dates at midnight; days every k
      var xl = [], every;
      if (bucket === 'hour') {
        every = n <= 18 ? 3 : n <= 30 ? 6 : 12;
        points.forEach(function (p, i) {
          var hr = new Date(p.t).getUTCHours();
          if (hr % every === 0) xl.push({ i: i, pct: 100 * (i + 0.5) / n, text: hr === 0 ? MON[new Date(p.t).getUTCMonth()] + ' ' + new Date(p.t).getUTCDate() : p2(hr) + ':00' });
        });
      } else {
        every = n <= 7 ? 1 : n <= 31 ? 7 : 15;
        for (var i = n - 1; i >= 0; i -= every) { var d = new Date(points[i].t); xl.push({ i: i, pct: 100 * (i + 0.5) / n, text: MON[d.getUTCMonth()] + ' ' + d.getUTCDate() }); }
      }
      return { series: series, bars: bars, ticks: ticks, xlabels: xl, markers: markers, bucket: bucket, empty: max === 0, gap: n > 60 ? 1 : 2, padTop: 8 + flagRows * 18 };
    },
    niceTicks: function (max) {
      if (!max) return [];
      var raw = max / 3, mag = Math.pow(10, Math.floor(Math.log10(raw))), f = raw / mag;
      var step = (f <= 1 ? 1 : f <= 2 ? 2 : f <= 2.5 ? 2.5 : f <= 5 ? 5 : 10) * mag;
      var top = Math.ceil(max / step) * step, out = [];
      for (var v = 0; v <= top + step / 2; v += step) out.push({ v: v, pct: 100 * v / top });
      return out;
    },
    tipStyle: function () {
      var n = this.chart().bars.length, x = (this.hover + 0.5) / n;
      if (x < 0.3) return 'left:' + Math.max(0, x * 100 - 4) + '%';
      if (x > 0.7) return 'right:' + Math.max(0, (1 - x) * 100 - 4) + '%';
      return 'left:' + x * 100 + '%;transform:translateX(-50%)';
    },
    // ── live data: one fetch per view, adapted to the shapes above ──
    ready: function () {
      if (!this.api.health) return false;
      var v = this.route.view;
      if (v === 'overview') return !!this.api['summary?range=' + this.range];
      return (v + '/' + this.route.id) in this.api;
    },
    init: function () {
      var self = this;
      if (new URLSearchParams(location.search).get('view') === 'spend') this.route = { view: 'spend' };
      this.load();
      setInterval(function () { self.load(); }, 60000);
    },
    load: function () {
      var self = this, v = this.route.view, q;
      if (v === 'spend') return Promise.resolve();   // tokensSpend reads its own state
      if (v === 'account') q = 'range=48h&account=' + encodeURIComponent(this.route.id);
      else if (v === 'session') q = 'range=90d&bucket=3600&session=' + encodeURIComponent(this.route.id);
      else q = 'range=' + this.range;
      var route = this.route, range = this.range;
      if (v === 'session' && this.sessionBucket[this.route.id]) {
        q = q.replace('bucket=3600', 'bucket=' + this.sessionBucket[this.route.id]);
      }
      return fetch('/api/tokens/summary?' + q, { credentials: 'same-origin' })
        .then(function (r) { return r.json().then(function (b) { if (!r.ok) throw new Error(b.error || r.status); return b; }); })
        .then(function (b) {
          self.error = '';
          self.now = new Date().toISOString();
          // A session longer than three days draws one bar per day: hourly
          // bars over a month are unreadable.
          var s0 = route.view === 'session' && (b.sessions || [])[0];
          if (s0 && b.bucket === 3600 && s0.last_at - s0.first_at > 3 * 86400) {
            self.sessionBucket[route.id] = 86400;
            return self.load();
          }
          var api = Object.assign({}, self.api, tokensAdapt(b, route, range));
          self.roster = tokensRoster(b.accounts || {}, self.roster);
          self.api = api;
        })
        .catch(function (e) { self.error = 'Could not load token usage: ' + e.message; });
    },
  }, { api: {}, roster: [], error: '', sessionBucket: {}, now: new Date().toISOString(),
       route: { view: 'overview' }, range: '30d', component: 'output_tokens', trail: [] });
};

// ── adapter: /api/tokens/summary → the view models the screen renders ──
var TOKENS_TOP = 10;

function tokensIso(epoch) {
  return epoch === null || epoch === undefined ? null : new Date(epoch * 1000).toISOString().replace('.000Z', 'Z');
}

function tokensComps(r) {
  return { input_tokens: r.input_tokens || 0, cache_write_tokens: r.cache_creation_tokens || 0,
           cache_read_tokens: r.cache_read_tokens || 0, output_tokens: r.output_tokens || 0,
           messages: r.calls || 0, sessions: r.sessions || 0 };
}

// Colours follow a fixed roster order (harness, then alias), never rank.
function tokensRoster(accounts, previous) {
  var known = {};
  (previous || []).forEach(function (a) { known[a.key] = a; });
  Object.keys(accounts).forEach(function (id) { known[id] = { key: id, account_id: id }; });
  return Object.keys(known).map(function (k) { return Object.assign(known[k], accounts[k] || {}); })
    .sort(function (a, b) {
      return ((a.harness || '') + (a.alias || a.key)).localeCompare((b.harness || '') + (b.alias || b.key));
    });
}

function tokensAdapt(b, route, range) {
  var accounts = b.accounts || {};
  var alias = function (id) { return id ? ((accounts[id] || {}).alias || id.slice(0, 8)) : 'unattributed'; };
  var harness = function (id) { return id ? (accounts[id] || {}).harness || null : null; };
  var acctRow = function (id) { return { key: id || 'unattributed', account_id: id || null, alias: alias(id), harness: harness(id) }; };
  var sessionRow = function (s) {
    return Object.assign(tokensComps(s), {
      tmux_name: s.tmux_name, machine: s.machine, label: s.label || '', org: s.org || '',
      account_alias: (s.accounts || []).map(alias).join(', ') || 'unattributed',
      model: s.model || '', first_at: tokensIso(s.first_at), last_at: tokensIso(s.last_at) });
  };
  var limits = (b.limits || []).map(function (l) {
    return { at: tokensIso(l.at), account_id: l.account, tmux_name: l.tmux_name, model: l.model,
             status: 429, message: l.detail, account_alias: alias(l.account) };
  });
  // Every bucket of the window, so a quiet hour draws as an empty bar.
  var slots = function (since, until, step) {
    var out = [];
    for (var t = since; t < until; t += step) out.push(t);
    return out;
  };
  var keyed = function (since, until) {
    var by = {};
    (b.buckets || []).forEach(function (x) {
      var key = x.account || 'unattributed';
      (by[x.t] = by[x.t] || {})[key] = tokensComps(x);
    });
    return slots(since, until, b.bucket).map(function (t) { return { t: tokensIso(t), by_account: by[t] || {} }; });
  };
  var seen = function () {
    var ids = {};
    (b.buckets || []).forEach(function (x) { ids[x.account || ''] = true; });
    return Object.keys(ids).map(function (id) { return acctRow(id || null); });
  };
  var out = {
    health: { machines: (b.machines || []).map(function (m) {
      var h = m.health || {};
      return { machine: m.reachable ? m.label : m.label + ' (unreachable)',
               last_write_at: tokensIso(h.last_call_at), messages_today: h.calls_today || 0 };
    }) },
  };
  var totals = tokensComps(b.totals || {});
  totals.sessions = (b.totals || {}).sessions || 0;
  var sessions = (b.sessions || []).map(sessionRow);

  if (route.view === 'overview') {
    var top = {};
    ['input_tokens', 'cache_write_tokens', 'cache_read_tokens', 'output_tokens'].forEach(function (c) {
      top[c] = sessions.slice().sort(function (x, y) { return y[c] - x[c]; }).slice(0, TOKENS_TOP);
    });
    out['summary?range=' + range] = {
      range: range, from: tokensIso(b.since), to: tokensIso(b.until), totals: totals,
      by_account: (b.by_account || []).map(function (r) { return Object.assign(tokensComps(r), acctRow(r.key)); }),
      by_org: (b.by_org || []).map(function (r) { return Object.assign(tokensComps(r), { org: r.key || 'unknown' }); }),
      by_model: (b.by_model || []).map(function (r) { return Object.assign(tokensComps(r), { model: r.key || 'unknown' }); }),
      top_sessions: top };
    out['history?range=' + range] = {
      range: range, bucket: b.bucket === 3600 ? 'hour' : 'day', accounts: seen(),
      points: keyed(b.since, b.until), limit_events: limits };
  } else if (route.view === 'account') {
    var id = route.id === 'unattributed' ? null : route.id;
    var reading = (accounts[id] || {}).reading || {};
    var flat = {};
    (b.buckets || []).forEach(function (x) { flat[x.t] = tokensComps(x); });
    out['account/' + route.id] = {
      account: acctRow(id),
      usage: { weekly: { used_percent: reading.weekly_used_percent === undefined ? null : reading.weekly_used_percent,
                         resets_at: tokensIso(reading.weekly_resets_at) } },
      window: { from: tokensIso(b.since), to: tokensIso(b.until), bucket: 'hour' },
      totals: totals,
      points: slots(b.since, b.until, b.bucket).map(function (t) { return Object.assign({ t: tokensIso(t) }, flat[t] || tokensComps({})); }),
      limit_events: limits, sessions: sessions };
  } else {
    var s = (b.sessions || [])[0];
    if (!s) {
      out['session/' + route.id] = null;
      return out;
    }
    var first = Math.floor(s.first_at / b.bucket) * b.bucket, last = s.last_at;
    // Account spans from the session's launches; a stretch before the
    // earliest launch on record is unattributed.
    var hist = (b.account_history || []).slice();
    var spans = [];
    if (!hist.length || hist[0].since > s.first_at) {
      spans.push({ account: hist.length ? null : (s.accounts || [])[0] || null, from: s.first_at,
                   to: hist.length ? hist[0].since : last });
    }
    hist.forEach(function (h, i) {
      var to = i + 1 < hist.length ? hist[i + 1].since : last;
      if (to > s.first_at && h.since < last) spans.push({ account: h.account, from: Math.max(h.since, s.first_at), to: to });
    });
    out['session/' + route.id] = {
      session: sessionRow(s), points: keyed(first, last + 1), accounts: seen(),
      account_spans: spans.map(function (sp) {
        return { account_id: sp.account, alias: alias(sp.account), harness: harness(sp.account),
                 from: tokensIso(sp.from), to: tokensIso(sp.to) };
      }),
      limit_events: limits };
  }
  return out;
}

// ── Spend ──
// The markup is Design Studio design 4ef54226 (2026-12-22), shipped verbatim.
// Its state is /api/tokens/spend; see spend_state.py for every field.
/* Labels: every fixed word on the screen. */
window.SPEND_LABELS={payer:{plan:'Plans',api:'Per call',local:'Local'},amount:{plan:'Share, est.',api:'Cost',local:'Time'},
 lined:{queued:'Queued',stopped:'Stopped',approved:'Approved'},by:{limit:'Limit reached',operator:'Stopped by you',session:'Stopped by a session'}};
window.tokensSpend=function(){var L=window.SPEND_LABELS;return{
 sel:null,open:null,failed:'',waiting:{},at:0,since:0,running:0,complete:true,machines:[],hours:[],lined:[],stopped:[],accounts:[],uses:[],openrouter:null,
 init:function(){var self=this;this.timer=setInterval(function(){self.load()},60000);
  this.leaving=function(){self.save()};window.addEventListener('pagehide',this.leaving);return this.load()},
 destroy:function(){this.save();clearInterval(this.timer);if(this.leaving)window.removeEventListener('pagehide',this.leaving)},
 load:function(){var self=this;if(Object.keys(this.waiting).length)return Promise.resolve();return fetch('/api/tokens/spend',{credentials:'same-origin'}).then(function(r){return r.json().then(function(b){if(!r.ok)throw new Error(b.error||r.status);return b})})
  .then(function(b){var was=self.open;self.failed='';Object.assign(self,b);if(was)self.open=self.uses.find(function(u){return u.use===was.use&&u.paid_by===was.paid_by})||null})
  .catch(function(e){self.failed='Could not load: '+e.message})},
 send:function(method,c,what,body){var self=this;return fetch('/api/use/'+encodeURIComponent(c.use)+'/'+what+'?org='+encodeURIComponent(c.org),{method:method,credentials:'same-origin',keepalive:true,headers:{'Content-Type':'application/json'},body:body&&JSON.stringify(body)})
  .then(function(r){if(!r.ok)return r.json().then(function(b){throw new Error(b.error||r.status)})}).then(function(){return self.load()}).catch(function(e){self.failed='Could not save: '+e.message})},
 hour:function(t){return new Date(t*1000).toLocaleTimeString([],{hour:'numeric',minute:'2-digit'})},
 span:function(s){s=Math.max(0,Math.round(s));var m=Math.floor(s/60),h=Math.floor(m/60),d=Math.floor(h/24);return s<60?s+'s':m<60?m+'m':h<48?h+'h':d+'d'},
 ago:function(at){return this.at-at<60?'now':this.span(this.at-at)+' ago'},
 left:function(at){return this.span((typeof at==='string'?Date.parse(at)/1000:at)-this.at)+' left'},
 usd:function(v){return v==null?'—':v>0&&v<.01?'<$0.01':'$'+v.toFixed(2)},
 lacks:function(part){return this.machines.filter(function(m){return m.missing.includes(part)})},
 nowIx:function(){return this.hours.findIndex(function(h){return h.estimated})-1},
 pick:function(){return this.hours[this.sel==null?this.nowIx():this.sel]},
 top:function(){return Math.max.apply(null,this.hours.map(function(h){return h.n||0}).concat([1]))},
 when:function(q){return q.state==='delayed'?'in '+this.span(q.at-this.at):L.lined[q.state]},
 payers:function(){var u=this.uses;return['plan','api','local'].filter(function(p){return u.some(function(x){return x.paid_by===p})})},
 of:function(p){return this.uses.filter(function(u){return u.paid_by===p})},
 amount:function(u){return u.paid_by==='plan'?(u.share==null?'—':u.share<.01?'<1%':Math.round(u.share*100)+'%'):u.paid_by==='api'?this.usd(u.cost_usd):Math.round(u.minutes)+'m'},
 name:function(a){return[a.harness,a.alias].filter(Boolean).join(' ')},
 set:function(c,state){return this.send('POST',c,state==='stopped'?'stop':'resume')},
 limit:function(c,k,by){c[k]=Math.max(Math.abs(by),c[k]+by);
  /* one save per control, a moment after its last tap; leaving the page sends what still waits */
  var self=this,key=c.org+' '+c.use,was=this.waiting[key];if(was)clearTimeout(was.timer);
  this.waiting[key]={c:c,timer:setTimeout(function(){self.save(key)},600)}},
 save:function(key){var self=this;(key?[key]:Object.keys(this.waiting)).forEach(function(k){var w=self.waiting[k];if(!w)return;clearTimeout(w.timer);delete self.waiting[k];
  self.send('PUT',w.c,'limit',{per_hour:w.c.per_hour,per_day:w.c.per_day})})}
}};
