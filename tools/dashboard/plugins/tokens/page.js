// The Spend screen (auto-km73a): Design Studio design 4ef54226, drawn from one
// answer, GET /api/tokens/screen (week.py, running.py, history.py). It works
// out no figure of its own beyond adding rows of a list; null means nobody
// knows, and is drawn as such.

/* Every fixed word on the screen; everything else is the view state. */
window.TOKENS_WORDS = {
  sessions: 'Your sessions', background: 'Background', unknown: 'Not recorded which', yours: 'Sessions', unit: 'of your weekly limits', estimated: 'Estimated', notMeasured: 'Not measured', calls: function (n, of) { return n.toLocaleString() + ' of ' + of.toLocaleString() + ' calls'; },
  aboutTitle: 'How this is counted',
  about: ['Each plan says how much of its week is used. That is divided among everything that ran, by how heavy its calls were. So it is an estimate.',
    'Calls you pay for one by one, and work on your own computer, are not in it.'],
  used: function (v) { return v + ' used'; }, left: function (v) { return v + ' left'; }, resets: function (v) { return 'resets in ' + v; }, most: function (v) { return 'at most ' + v + ' a day'; },
  runs: function (n) { return n + (n === 1 ? ' run' : ' runs'); }, runsOf: function (n, most) { return most ? n + ' of ' + most + ' runs' : n + (n === 1 ? ' run' : ' runs'); },
  minutes: function (n) { return Math.round(n) + ' min'; }, results: function (r) { return !r || !r.found && !r.right && !r.wrong ? '' : [r.found + ' found', r.right + r.wrong ? r.right + ' confirmed' : '', r.wrong ? r.wrong + ' wrong' : ''].filter(Boolean).join(' \u00b7 '); }, more: function (n) { return n + ' more'; }, others: 'Others', none: 'Nothing',
  today: 'Today', yesterday: 'Yesterday', thisMonth: 'This month', working: 'Working now', history: 'History', here: 'on your computer',
  perHour: 'At most an hour', perDay: 'At most a day', lower: 'Lower', raise: 'Raise', stop: 'Stop', resume: 'Start again',
  workedOn: { 'document.review': 'Documents read', other: 'Worked on' }, times: function (n) { return n === 1 ? 'once' : n + ' times'; }, lastAt: function (t) { return 'last at ' + t; }, found: function (n) { return n === 0 ? 'no suggestions' : n + (n === 1 ? ' suggestion' : ' suggestions'); },
  since_: function (by, t) { return (by === 'limit' ? 'Stopped at its limit, ' : 'Stopped, ') + t; },
  unsaid: function (n) { return 'Not recorded for ' + n + (n === 1 ? ' run' : ' runs'); }, nameless: 'Without a title', loading: 'Loading\u2026',
  without: { 'bead.build': 'Tasks wait in line while this is stopped.', 'summary.question-review': 'Questions reach you unchecked while this is stopped.',
    'summary.page': 'Summaries keep their last text while this is stopped.', 'document.review': 'What sessions write isn\u2019t checked while this is stopped.', other: 'Nothing new starts while this is stopped.' },
  plan: 'Plan', paid: 'Paid by the call', openSession: 'Open the session', usedOn: 'Used on', noPlan: 'No plan recorded', now: 'now', guess: 'Expected',
  stopped: 'Stopped', stoppedIn: function (names) { return 'Stopped in ' + names.join(', '); }, notKnown: 'No reading', hit: 'Limit reached', unexplained: 'Not explained by a recorded call', andMore: 'and more',
  range: { month: '30 days', year: '12 months' }, zoom: { day: '1 day', week: '7 days', month: '30 days' },
  since: { reset: 'Since reset', week: 'This week', day: '1 day', days: '7 days' }, reset: 'Reset', inEach: function (what) { return 'Used in each ' + what; }, hourWord: 'hour',
  pace: function (v, reset) { return v + ' an hour since ' + (reset ? 'the reset' : 'the week began'); }, usedUp: function (day, hour) { return 'At this pace it\u2019s used up ' + day + ' around ' + hour; }, lasts: 'At this pace it lasts until the new week',
  mostIn: function (from, to) { return 'Most used: ' + from + ' to ' + to; }, about: 'About ', ofWeek: ' of the week in that time', thenAt: function (v) { return 'Then at ' + v + ' of the week'; }, to: ' to ', sinceAt: function (t) { return 'Since ' + t; }, newWeek: function (d) { return 'new week ' + d; }, by: { org: 'Organization', model: 'Model', plan: 'Plan' },
  roughly: 'about ', inMonth: function (v) { return v + ' this month'; }, inDay: function (v) { return v + ' today'; }, usedOf: function (v, of) { return v + ' used of ' + of; },
  limit: 'Limit', credit: 'Credit', balance: 'Balance', resetsIn: 'Resets in', asOf: 'As of', figuresFrom: function (t) { return 'Figures from ' + t; },
  trouble: { refused: 'The key isn\u2019t accepted any more.', failed: 'No answer.', 'no-key': 'The key is missing.' },
  per: { daily: 'a day', weekly: 'a week', monthly: 'a month' },
  noAnswer: function (names) { return 'No answer from ' + names.join(' and '); },
  notLoaded: 'This can\u2019t be loaded right now.', notSaved: 'That wasn\u2019t saved. Try again.',
};

window.tokensPage = function () {
  var W = window.TOKENS_WORDS, KINDS = [{ f: 'sessions', c: '--s' }, { f: 'background', c: '--b' }];
  var sum = function (rows, of) { return rows.reduce(function (s, x) { return s + (of(x) || 0); }, 0); };
  return {
    W: W, kinds: KINDS, stack: [{ f: 'unknown', c: '--u' }, KINDS[1], KINDS[0]],
    open: null, all: false, zoom: 'week', pick: null, range: 'month', split: 'org', day: 6, failed: '', unsaved: '', busy: false, arrived: false, waiting: {},
    at: 0, week_known: false, machines: [], left: [], accounts: [], days: null, background: { agents: [] }, sessions: [], others: { n: 0, used: null }, local: [], working: null, history: null,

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
          self.arrive();
          if (self.open && self.open.id && !self.it()) self.open = null;
        })
        .catch(function () { self.failed = W.notLoaded; });
    },
    /* a card about stopped work links here: ?work=its use, &at=when it stopped */
    arrive: function () {
      if (this.arrived) return;
      this.arrived = true;
      var q = new URLSearchParams(window.location.search), at = +q.get('at'), i = -1;
      if (!q.get('work')) return;
      if (at) this.days.forEach(function (d, k) { if (d.at <= at) i = k; });
      if (i >= 0) this.day = i;
      this.show('agent', q.get('work'));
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
    // ---- the card at the top: a day by its hours, seven days, thirty days ----
    zooms: function () { return ['day', 'week', 'month'].filter(function (z) { return z !== 'month' || this.history; }, this); },
    zoomTo: function (z) { this.zoom = z; this.pick = z === 'month' ? this.history.month.bars.length - 1 : null; },
    bars: function () { return this.zoom === 'week' ? this.days : this.zoom === 'day' ? this.days[this.day].hours || [] : this.history.month.bars; },
    chosen: function () { return this.zoom === 'week' || this.pick === null ? this.days[this.day] : this.bars()[this.pick] || this.days[this.day]; },
    isOn: function (i) { return this.zoom === 'week' ? i === this.day : this.pick === null || i === this.pick; },
    tapBar: function (i) { if (this.zoom === 'week') this.day = i; else this.pick = this.zoom === 'day' && this.pick === i ? null : i; },
    barName: function (i) {
      if (this.zoom === 'week') return this.dayName(i);
      if (this.zoom === 'month') return i === this.bars().length - 1 ? W.yesterday : new Date(this.bars()[i].at * 1000).toLocaleDateString([], { weekday: 'short', month: 'short', day: 'numeric', timeZone: 'UTC' });
      var t = this.days[this.day].at + i * 3600;
      return this.hour(t) + W.to + this.hour(t + 3600);
    },
    cardTitle: function () { return this.zoom === 'week' || this.pick === null ? this.dayName(this.day) : this.barName(this.pick); },
    ends: function () {
      var b = this.bars(), at = this.days[this.day].at;
      return this.zoom === 'day' ? [this.hour(at), this.hour(at + b.length * 1800), this.hour(at + b.length * 3600)]
        : [new Date(b[0].at * 1000).toLocaleDateString([], { month: 'short', day: 'numeric', timeZone: 'UTC' }), W.yesterday];
    },
    dayName: function (i) { return i === 6 ? W.today : i === 5 ? W.yesterday : new Date(this.days[i].at * 1000).toLocaleDateString([], { weekday: 'long' }); },
    whole: function (d) { return d.sessions === null || d.sessions === undefined ? null : d.sessions + d.background + d.unknown; },
    /* the round number the bars are drawn against; an hour can be a small part of a percent */
    scale: function () {
      var self = this, top = Math.max.apply(null, this.bars().map(function (d) { return self.whole(d) || 0; }).concat(this.zoom === 'day' ? .1 : 1)), ten = Math.pow(10, Math.floor(Math.log10(top)));
      return +[1, 2, 3, 4, 5, 6, 8, 10].map(function (n) { return n * ten; }).filter(function (n) { return n >= top - 1e-9; })[0].toFixed(3);
    },
    mostlyMissing: function (d) { return d.uncounted > d.calls / 2; },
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
    usedWords: function (l) { return l.left === null ? W.notKnown : W.used(this.pct(100 - l.left)); },
    part: function (l) { return l.left === null ? null : 100 - l.left; },
    /* one account that is paid in dollars. It goes by its figures alone, each {usd, from}, or null when the company doesn't tell it */
    dollars: function (v) { return v <= -.005 ? '-' + this.dollars(-v) : '$' + (v >= 100 || v === Math.round(v) ? Math.round(v) : v.toFixed(2)); },
    say: function (x) { return (x.from === 'estimated' ? W.roughly : '') + this.dollars(x.usd); },
    /* what refuses the next call first */
    rest: function (a) { return [a.left_of_limit, a.balance].filter(Boolean).sort(function (x, y) { return x.usd - y.usd; })[0] || null; },
    head: function (a) {
      var r = this.rest(a);
      if (r) return W.left(r.from === 'estimated' ? W.roughly + this.dollars(Math.max(0, Math.round(r.usd))) : this.dollars(Math.max(0, r.usd)));
      return a.month ? W.inMonth(this.say(a.month)) : a.today ? W.inDay(this.say(a.today)) : W.notKnown;
    },
    /* what the bar is of: the limit, where that ends first, or the credit */
    whole_: function (a) { var r = this.rest(a); return r && r === a.left_of_limit && a.limit ? a.limit.usd : r && !a.limit && a.credit ? a.credit : null; },
    spent: function (a) { var of = this.whole_(a); return of ? Math.max(0, of - this.rest(a).usd) : null; },
    under: function (a) {
      var of = this.whole_(a), cost = this.rest(a) && a.month ? W.inMonth(this.say(a.month)) : a.today && (a.month || this.rest(a)) ? W.inDay(this.say(a.today)) : '';
      return of ? [W.usedOf(this.dollars(this.spent(a)), this.dollars(of)), a.resets_at ? W.resets(this.until(a.resets_at)) : ''] : [cost, ''];
    },
    moment: function (t) { return new Date(t * 1000).toLocaleString([], Object.assign(this.at - t > 72000 ? { weekday: 'long' } : {}, { hour: 'numeric', minute: '2-digit' })); },
    trouble: function (a) { return a.trouble ? W.trouble[a.trouble.why] + (a.as_of ? ' ' + W.figuresFrom(this.moment(a.as_of)) : '') : ''; },
    figures: function (a) {
      var self = this, out = [], add = function (name, words) { out.push({ name: name, words: words }); };
      [[W.today, a.today], [W.thisMonth, a.month]].forEach(function (x) { if (x[1]) add(x[0], self.say(x[1])); });
      if (a.limit) add(W.limit, this.dollars(a.limit.usd) + (a.every ? ' ' + (W.per[a.every] || a.every) : ''));
      if (a.credit) add(W.credit, this.dollars(a.credit) + ' ' + W.per.monthly);
      if (a.balance) add(W.balance, this.say(a.balance));
      if (a.resets_at) add(W.resetsIn, this.until(a.resets_at));
      if (a.as_of && !a.trouble) add(W.asOf, this.moment(a.as_of));
      return out;
    },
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

    // ---- one thing, over the page ----
    show: function (what, id) {
      this.open = { what: what, id: id };
      this.unsaved = '';
      var root = this.$root;
      this.$nextTick(function () { var s = root.querySelector('.sheet'); if (s) s.scrollTop = 0; });
    },
    it: function () {
      var o = this.open, from = { agent: this.background.agents, session: this.sessions, plan: this.left, money: this.accounts }[o && o.what] || [];
      return from.find(function (x) { return x.id === o.id; }) || null;
    },
    title: function () {
      var o = this.open, it = this.it();
      return { working: W.working, history: W.history, about: W.aboutTitle }[o.what] || (it ? (o.what === 'money' ? it.name : it.label) || this.planName(it) : '');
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

/* What one kind of background work was busy with on the day that starts at
   *since*: GET /api/tokens/work (work.py). */
window.tokensWork = function (use, since) {
  var W = window.TOKENS_WORDS, FIRST = 6;
  return {
    W: W, things: null, more: 0, unsaid: 0, missing: [], failed: false, all: false,
    init: function () {
      var self = this, until = new Date(since * 1000);
      until.setDate(until.getDate() + 1);
      return fetch('/api/tokens/work?use=' + encodeURIComponent(use) + '&since=' + since + '&until=' + until.getTime() / 1000, { credentials: 'same-origin' })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (a) { Object.assign(self, a); })
        .catch(function () { self.failed = true; });
    },
    said: function () { return this.failed ? W.notLoaded : this.missing.length ? W.noAnswer(this.missing) : ''; },
    title: function () { return W.workedOn[use] || W.workedOn.other; },
    shown: function () { return this.all ? this.things : (this.things || []).slice(0, FIRST); },
    rest: function () { return this.all || !this.things ? 0 : Math.max(0, this.things.length - FIRST); },
    under: function (t) {
      return [t.n ? W.times(t.n) : '', W.lastAt(new Date(t.last * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })), t.found === null || t.found === undefined ? '' : W.found(t.found)].filter(Boolean).join(' \u00b7 ');
    },
    href: function (t) { return t.kind === 'note' ? '/graph/' + encodeURIComponent(t.id) : window.SessionAddress.href(t.id); },
    /* what the list doesn't show; before runs said what they were for, only the documents are known */
    left: function () { return this.unsaid || this.more ? [this.more ? W.more(this.more) : '', this.unsaid ? W.unsaid(this.unsaid) : ''].filter(Boolean).join(' \u00b7 ') : ''; },
  };
};

/* One plan over its last seven days: GET /api/tokens/plan (plan.py). The line is the provider's percentage, the bars are the work in each stretch of time. */
window.tokensPlan = function (id) {
  var W = window.TOKENS_WORDS, HOUR = 3600, DAY = 86400, L = 42, R = 386;
  var at = function (t, how) { return new Date(t * 1000).toLocaleString([], how); };
  var time = function (t) { return at(t, { hour: 'numeric', minute: '2-digit' }); }, weekday = function (t) { return at(t, { weekday: 'long' }); };
  var pct = function (v) { return v === null || v === undefined ? '\u2013' : v > 0 && v < .5 ? 'under 1%' : Math.round(v) + '%'; };
  return {
    /* every name here, or Alpine would set it on the page around this one */
    p: null, failed: false, zoom: 'since', pick: null, timer: null, gone: false, pct: pct,
    init: function () { var self = this; this.timer = setInterval(function () { self.load(); }, 60000); return this.load(); },
    destroy: function () { clearInterval(this.timer); this.gone = true; },
    load: function () {
      var self = this;
      return fetch('/api/tokens/plan?account=' + encodeURIComponent(id), { credentials: 'same-origin' })
        .then(function (r) { if (!r.ok) throw new Error(r.status); return r.json(); })
        .then(function (p) { if (!self.gone) { self.p = p; self.failed = false; } })
        .catch(function () { self.failed = true; });
    },
    said: function () { return this.failed ? W.notLoaded : this.p && this.p.missing.length ? W.noAnswer(this.p.missing) : ''; },
    zooms: function () { return [{ id: 'since', label: this.p.reset ? W.since.reset : W.since.week }, { id: 'day', label: W.since.day }, { id: 'days', label: W.since.days }]; },
    zoomTo: function (z) { this.zoom = z; this.pick = null; },
    span: function () { var p = this.p; return this.zoom === 'day' ? [p.at - DAY, p.at] : this.zoom === 'days' ? [p.at - 7 * DAY, p.at] : [Math.max(p.begins - (p.reset ? 1800 : 0), p.at - 7 * DAY), p.at]; },
    step: function () { var s = this.span(), h = (s[1] - s[0]) / HOUR; return (h <= 36 ? 1 : h <= 96 ? 3 : 6) * HOUR; },
    /* the quarter hours added up; a stretch of hours begins with the day where they are */
    bars: function () {
      var s = this.span(), step = this.step(), sums = {}, from = this.zoom === 'since' ? this.p.begins - this.p.slot : s[0];
      if (!this.p.slots.some(function (x) { return x[1] !== null; })) return [];
      this.p.slots.forEach(function (x) {
        if (x[0] < from) return;
        var d = new Date(x[0] * 1000), k = step === HOUR ? Math.floor(x[0] / 900) * 900 - d.getMinutes() * 60 : new Date(d.getFullYear(), d.getMonth(), d.getDate(), Math.floor(d.getHours() / (step / HOUR)) * step / HOUR).getTime() / 1000;
        sums[k] = (sums[k] || 0) + x[1];
      });
      return Object.keys(sums).map(function (k) { return { at: +k, used: sums[k] }; }).sort(function (a, b) { return a.at - b.at; });
    },
    usedAt: function (t) { var v = null; this.p.line.forEach(function (l) { l.forEach(function (x) { if (x[0] <= t) v = x[1]; }); }); return v; },
    /* two lines above the picture: what was chosen in it, or what it shows */
    says: function () {
      var p = this.p, bars = this.bars(), one = this.pick === null ? null : bars[this.pick], step = this.step(), far = step > HOUR || this.zoom === 'days';
      var when = function (t) { return (far ? at(t, { weekday: 'short' }) + ' ' : '') + at(t, { hour: 'numeric' }); }, end = function (b) { return at(Math.min(b.at + step, p.at), b.at + step > p.at ? { hour: 'numeric', minute: '2-digit' } : { hour: 'numeric' }); };
      if (one) return [when(one.at) + W.to + end(one) + ': ' + pct(one.used), W.thenAt(pct(this.usedAt(Math.min(one.at + step, p.at))))];
      if (this.zoom === 'since' && p.used !== null) {
        var hours = (p.at - p.begins) / HOUR, rate = hours > 0 ? (p.used - p.began_with) / hours : 0, full = p.at + (100 - p.used) / rate * HOUR;
        if (!(rate > 0) || hours < 1) return ['', ''];
        return [W.pace(rate < .1 ? '<0.1%' : rate.toFixed(1) + '%', p.reset), full >= p.ends ? W.lasts : W.usedUp(weekday(full), at(full, { hour: 'numeric' }))];
      }
      var most = bars.reduce(function (a, b) { return !a || b.used > a.used ? b : a; }, null);
      return most && most.used > 0 ? [W.mostIn(when(most.at), end(most)), W.about + pct(most.used) + W.ofWeek] : ['', ''];
    },
    x: function (t) { var s = this.span(); return Math.max(L, Math.min(R, L + (t - s[0]) / (s[1] - s[0]) * (R - L))); },
    point: function (e) {
      var svg = e.currentTarget.querySelector('svg'), box = svg.getBoundingClientRect(), x = (e.clientX - box.left) / box.width * R, self = this, step = this.step(), near = null, far = Infinity;
      this.bars().forEach(function (b, i) { var d = Math.abs(self.x(b.at + step / 2) - x); if (d < far) { far = d; near = i; } });
      this.pick = near;
    },
    picture: function () {
      var self = this, p = this.p, s = this.span(), X = function (t) { return self.x(t).toFixed(1); }, Y = function (v) { return (160 - v * 1.5).toFixed(1); }, out = '', bars = this.bars(), step = this.step();
      [0, 50, 100].forEach(function (v) { out += '<line class="g" x1="' + L + '" x2="' + R + '" y1="' + Y(v) + '" y2="' + Y(v) + '"/><text x="36" y="' + (+Y(v) + 5) + '" text-anchor="end">' + v + '%</text>'; });
      p.line.forEach(function (l) {
        var old = l.filter(function (x) { return x[0] < s[0]; }), in_ = l.slice(old.length);
        if (!in_.length) return;
        if (old.length) in_ = [[s[0], old[old.length - 1][1]]].concat(in_);
        var d = in_.map(function (x, i) { return (i ? 'L' : 'M') + X(x[0]) + ' ' + Y(x[1]); }).join('');
        out += '<path class="a" d="' + d + 'L' + X(in_[in_.length - 1][0]) + ' ' + Y(0) + 'L' + X(in_[0][0]) + ' ' + Y(0) + 'Z"/><path class="l" d="' + d + '"/>';
      });
      if (p.reset && p.begins >= s[0]) {
        var x = +X(p.begins), right = x < 280;
        out += '<line class="z" x1="' + x + '" x2="' + x + '" y1="2" y2="160"/><text class="z" x="' + (x + (right ? 7 : -7)) + '" y="1" text-anchor="' + (right ? 'start' : 'end') + '">' + W.reset + ' ' + time(p.begins) + '</text>';
      }
      if (bars.length) {
        var top = Math.max.apply(null, bars.map(function (b) { return b.used; })) || 1;
        out += '<text x="' + L + '" y="196">' + W.inEach(step === HOUR ? W.hourWord : step / HOUR + ' ' + W.hourWord + 's') + '</text>';
        bars.forEach(function (b, i) {
          var x1 = +X(b.at), h = Math.max(1, b.used / top * 62);
          out += '<rect class="' + (self.pick === null || self.pick === i ? '' : 'off') + '" x="' + x1 + '" y="' + (272 - h).toFixed(1) + '" width="' + Math.max(1.5, X(b.at + step) - x1 - 1.5).toFixed(1) + '" height="' + h.toFixed(1) + '" rx="2"/>';
        });
        if (this.pick !== null && bars[this.pick]) { var px = X(bars[this.pick].at + step / 2); out += '<line class="p" x1="' + px + '" x2="' + px + '" y1="8" y2="272"/>'; }
      }
      var low = bars.length ? 292 : 182, days = (s[1] - s[0]) / DAY > 1.6, n = days ? 3 : 4;
      for (var i = 0; i <= n; i++) { var t = s[0] + (s[1] - s[0]) * i / n; out += '<text x="' + X(t) + '" y="' + low + '" text-anchor="' + (i ? i === n ? 'end' : 'middle' : 'start') + '">' + at(t, days ? { weekday: 'short' } : { hour: 'numeric' }) + '</text>'; }
      return '<svg viewBox="0 -14 ' + R + ' ' + (low + 18) + '" role="img" aria-label="' + pct(p.used) + '">' + out + '</svg>';
    },
    since: function () { var p = this.p; return W.sinceAt(p.at - p.begins < DAY * .9 ? time(p.begins) : at(p.begins, { weekday: 'long', hour: 'numeric' })); },
    who: function () { var p = this.p; return p.who.slice(0, 12).concat(function (rest) { return rest > 0 ? [{ id: 'rest', session: null, label: W.others, used: rest }] : []; }((p.others || 0) + p.who.slice(12).reduce(function (s, w) { return s + (w.used || 0); }, 0))); },
  };
};
