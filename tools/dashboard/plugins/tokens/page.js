// The Spend screen (auto-km73a): Design Studio design 4ef54226, drawn from one
// answer, GET /api/tokens/screen (week.py, running.py, history.py). It works
// out no figure of its own beyond adding rows of a list; null means nobody
// knows, and is drawn as such.

/* Every fixed word on the screen; everything else is the view state. */
window.TOKENS_WORDS = {
  sessions: 'Your sessions', background: 'Background', unknown: 'Not recorded which', yours: 'Sessions', unit: 'of your weekly limits', estimated: 'Estimated from what each plan reports', uncounted: function (n, of) { return n.toLocaleString() + ' of ' + of.toLocaleString() + ' calls are missing here: their plan or their model can\u2019t be measured yet.'; },
  aboutTitle: 'How this is counted',
  about: ['Each plan says how much of its week is used. That is divided among everything that ran, by how heavy its calls were. So it is an estimate.',
    'Calls you pay for one by one, and work on your own computer, are not in it.'],
  used: function (v) { return v + ' used'; }, left: function (v) { return v + ' left'; }, resets: function (v) { return 'resets in ' + v; }, most: function (v) { return 'at most ' + v + ' a day'; },
  runs: function (n) { return n + (n === 1 ? ' run' : ' runs'); }, runsOf: function (n, most) { return most ? n + ' of ' + most + ' runs' : n + (n === 1 ? ' run' : ' runs'); },
  minutes: function (n) { return Math.round(n) + ' min'; }, more: function (n) { return n + ' more'; }, others: 'Others', none: 'Nothing',
  today: 'Today', yesterday: 'Yesterday', thisMonth: 'This month', working: 'Working now', history: 'History', here: 'on your computer',
  perHour: 'At most an hour', perDay: 'At most a day', lower: 'Lower', raise: 'Raise', stop: 'Stop', resume: 'Start again',
  without: { 'bead.build': 'Tasks wait in line while this is stopped.', 'summary.question-review': 'Questions reach you unchecked while this is stopped.',
    'summary.page': 'Summaries keep their last text while this is stopped.', other: 'Nothing new starts while this is stopped.' },
  plan: 'Plan', paid: 'Paid by the call', openSession: 'Open the session', usedOn: 'Used on', noPlan: 'No plan recorded', now: 'now', guess: 'Expected',
  stopped: 'Stopped', stoppedIn: function (names) { return 'Stopped in ' + names.join(', '); }, notKnown: 'No reading', hit: 'Limit reached', unexplained: 'Not explained by a recorded call', andMore: 'and more',
  range: { month: '30 days', year: '12 months' }, by: { org: 'Organization', model: 'Model', plan: 'Plan' },
  per: { daily: 'a day', weekly: 'a week', monthly: 'a month' },
  noAnswer: function (names) { return 'No answer from ' + names.join(' and ') + ', so this is not everything.'; },
  notLoaded: 'This can\u2019t be loaded right now.', notSaved: 'That wasn\u2019t saved. Try again.',
};

window.tokensPage = function () {
  var W = window.TOKENS_WORDS, KINDS = [{ f: 'sessions', c: '--s' }, { f: 'background', c: '--b' }];
  var sum = function (rows, of) { return rows.reduce(function (s, x) { return s + (of(x) || 0); }, 0); };
  return {
    W: W, kinds: KINDS, stack: [{ f: 'unknown', c: '--u' }, KINDS[1], KINDS[0]],
    open: null, all: false, range: 'month', split: 'org', day: 6, failed: '', unsaved: '', busy: false, waiting: {},
    at: 0, week_known: false, machines: [], left: [], days: null, background: { agents: [] }, sessions: [], others: { n: 0, used: null }, local: [], working: null, history: null,

    // ---- loading ----
    init: function () {
      var self = this;
      this.timer = setInterval(function () { self.load(); }, 60000);
      this.leaving = function () { self.save(); };
      window.addEventListener('pagehide', this.leaving);
      return this.load();
    },
    destroy: function () { this.save(); clearInterval(this.timer); window.removeEventListener('pagehide', this.leaving); },
    /* the operator's own midnights, the last seven days and the one that ends today */
    midnights: function (now) {
      return [-6, -5, -4, -3, -2, -1, 0, 1].map(function (d) { return new Date(now.getFullYear(), now.getMonth(), now.getDate() + d).getTime() / 1000; });
    },
    load: function () {
      var self = this;
      if (Object.keys(this.waiting).length) return Promise.resolve();
      return fetch('/api/tokens/screen?days=' + this.midnights(new Date()).join(','), { credentials: 'same-origin' })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (state) {
          self.failed = '';
          Object.assign(self, state);
          if (self.open && self.open.id && !self.it()) self.open = null;
        })
        .catch(function () { self.failed = W.notLoaded; });
    },
    said: function () {
      var gone = this.machines.filter(function (m) { return m.missing.length; }).map(function (m) { return m.label; });
      return this.unsaved || this.failed || (gone.length ? W.noAnswer(gone) : '');
    },

    // ---- what is drawn ----
    pct: function (v) { return v === null || v === undefined ? '\u2013' : v > 0 && v < .1 ? '<0.1%' : (v >= 10 || v === 0 ? Math.round(v) : v.toFixed(1)) + '%'; },
    usd: function (v) { return v === null || v === undefined ? '\u2013' : v > 0 && v < .01 ? '<$0.01' : '$' + v.toFixed(2); },
    hour: function (t) { return new Date(t * 1000).toLocaleTimeString([], { hour: 'numeric' }); },
    clock: function (h) { return new Date(2026, 0, 1, h).toLocaleTimeString([], { hour: 'numeric' }); },
    date: function (t) { return new Date(t * 1000).toLocaleDateString([], { month: 'short', timeZone: 'UTC', day: this.range === 'month' ? 'numeric' : undefined }); },
    weekday: function (t) { return new Date(t * 1000).toLocaleDateString([], { weekday: 'short' }); },
    until: function (at) {
      var h = ((typeof at === 'string' ? Date.parse(at) / 1000 : at) - this.at) / 3600, n = h >= 36 ? Math.round(h / 24) : Math.max(1, Math.round(h));
      return n + (h >= 36 ? ' day' : ' hour') + (n === 1 ? '' : 's');
    },
    dayName: function (i) { return i === 6 ? W.today : i === 5 ? W.yesterday : new Date(this.days[i].at * 1000).toLocaleDateString([], { weekday: 'long' }); },
    bar: function (d, k, list) {
      var top = Math.max.apply(null, list.map(function (x) { return (x.sessions || 0) + (x.background || 0) + (x.unknown || 0); }));
      return d[k.f] > 0 ? 'height:' + 100 * d[k.f] / top + '%;background:var(' + k.c + ')' : 'display:none';
    },
    shown: function () {
      var bars = this.history[this.range].bars;
      return this.stack.slice().reverse().filter(function (k) { return k.f !== 'unknown' || bars.some(function (b) { return b.unknown > 0; }); });
    },
    orgName: function (slug) { return slug ? slug[0].toUpperCase() + slug.slice(1) : ''; },
    partName: function (x) {
      if (!x.label) return W.noPlan;
      if (this.split === 'org') return this.orgName(x.label);
      var m = this.split === 'model' && /^claude-([a-z]+)-(\d+(?:-\d+)*)$/.exec(x.label);
      return m ? m[1][0].toUpperCase() + m[1].slice(1) + ' ' + m[2].replace(/-/g, '.') : x.label;
    },
    planName: function (l) { return l.name || (l.harness ? l.harness[0].toUpperCase() + l.harness.slice(1) : ''); },
    // OpenRouter's balance can end before its limit: then what is left says more, and there is nothing to draw it against.
    usedWords: function (l) { return l.left === null ? W.notKnown : l.kind !== 'money' ? W.used(this.pct(100 - l.left)) : l.used === null ? W.left(this.usd(l.left)) : W.used(this.usd(l.used)); },
    moneyWords: function (l) { return this.usedWords(l) + (l.of && l.used !== null ? ' of ' + this.usd(l.of) + (l.per ? ' ' + (W.per[l.per] || l.per) : '') : ''); },
    part: function (l) { return l.left === null ? null : l.kind !== 'money' ? 100 - l.left : l.of && l.used !== null ? Math.min(100, 100 * l.used / l.of) : null; },
    value: function (a) {
      var d = this.day;
      return [a.used && this.pct(a.used[d]), a.cost && this.usd(a.cost[d])].filter(Boolean).join(' + ') || '\u2013';
    },
    amount: function (s) { return this.pct(s.used && s.used[this.day]); },
    /* a limit holds for an organization on each machine by itself */
    perDay: function (a) { return sum(a.controls, function (c) { return c.per_day; }) * Math.max(1, Object.keys(a.where).length); },
    note: function (a) {
      var off = a.controls.filter(function (c) { return c.state === 'stopped'; });
      if (off.length) return off.length === a.controls.length ? W.stopped : W.stoppedIn(off.map(function (c) { return this.orgName(c.org); }, this));
      return a.hit.indexOf(this.day) >= 0 ? W.hit : '';
    },
    agents: function () {
      var d = this.day, used = function (a) { return a.used ? a.used[d] : -1; };
      return this.background.agents.filter(function (a) { return sum(a.runs, Number) > 0 || a.controls.some(function (c) { return c.state === 'stopped'; }); })
        .sort(function (a, b) { return used(b) - used(a) || (b.cost ? b.cost[d] : 0) - (a.cost ? a.cost[d] : 0) || b.runs[d] - a.runs[d]; });
    },
    some: function () {
      var d = this.day, others = this.others.used && this.others.used[d];
      var l = this.sessions.filter(function (s) { return s.used && s.used[d] > 0; }).sort(function (a, b) { return b.used[d] - a.used[d]; });
      var one = function (id, label, v) { var used = []; used[d] = v; return { id: id, label: label, used: used }; };
      if (this.all || l.length <= 6 && !(others > 0)) return others > 0 ? l.concat([one('others', W.others, others)]) : l;
      var rest = l.slice(5), more = sum(rest, function (s) { return s.used[d]; }) + (others || 0);
      return l.slice(0, 5).concat(more > 0 ? [one('rest', others > 0 ? W.others : W.more(rest.length), more)] : []);
    },
    paid: function () {
      var d = this.day;
      return this.background.agents.concat(this.sessions).filter(function (x) { return x.cost && (x.cost[d] > 0 || x.unknown && x.unknown[d]); })
        .sort(function (a, b) { return b.cost[d] - a.cost[d]; });
    },
    ofPlan: function (l) {
      var d = this.day;
      return this.sessions.filter(function (s) { return l.name && s.plan === l.name && s.used && s.used[d] > 0; }).sort(function (a, b) { return b.used[d] - a.used[d]; });
    },

    // ---- one thing, over the page ----
    show: function (what, id) {
      this.open = { what: what, id: id };
      this.unsaved = '';
      var root = this.$root;
      this.$nextTick(function () { var s = root.querySelector('.sheet'); if (s) s.scrollTop = 0; });
    },
    it: function () {
      var o = this.open, from = { agent: this.background.agents, session: this.sessions, plan: this.left, money: this.left }[o && o.what] || [];
      return from.find(function (x) { return x.id === o.id; }) || null;
    },
    title: function () {
      var o = this.open, it = this.it();
      return { working: W.working, history: W.history, about: W.aboutTitle }[o.what] || (it ? it.label || this.planName(it) : '');
    },

    // ---- stop, start and limits: /api/use, as use_control.py has them ----
    send: function (method, c, what, body) {
      var self = this;
      return fetch('/api/use/' + encodeURIComponent(c.use) + '/' + what + '?org=' + encodeURIComponent(c.org), {
        method: method, credentials: 'same-origin', keepalive: true, headers: { 'Content-Type': 'application/json' }, body: body && JSON.stringify(body),
      }).then(function (r) { if (!r.ok) throw new Error(r.status); return self.load(); })
        .catch(function () { self.unsaved = W.notSaved; return self.load(); });       /* it stays until the next tap */
    },
    set: function (c) {
      var self = this;
      if (this.busy) return;
      this.busy = true;
      this.unsaved = '';
      return this.send('POST', c, c.state === 'stopped' ? 'resume' : 'stop').then(function () { self.busy = false; });
    },
    limit: function (c, name, by) {
      this.unsaved = '';
      c[name] = Math.min(10000, Math.max(Math.abs(by), c[name] + by));
      /* one save for each control, a moment after its last tap; leaving the page sends what still waits */
      var self = this, key = c.org + ' ' + c.use;
      if (this.waiting[key]) clearTimeout(this.waiting[key].timer);
      this.waiting[key] = { c: c, timer: setTimeout(function () { self.save(key); }, 600) };
    },
    save: function (key) {
      var self = this;
      (key ? [key] : Object.keys(this.waiting)).forEach(function (k) {
        var w = self.waiting[k];
        if (!w) return;
        clearTimeout(w.timer);
        delete self.waiting[k];
        self.send('PUT', w.c, 'limit', { per_hour: w.c.per_hour, per_day: w.c.per_day });
      });
    },
  };
};
