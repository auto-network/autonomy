// Backup plugin — frontend Alpine factory.
//
// Reworked 2026-09-06 from the operator's live design review: plain
// language everywhere, a real status table with headers, a "where do
// backups go" panel with credential state and provider size, one
// contents table (hourly/daily capture the same stores — a toggle
// implied a difference that doesn't exist), and an editable
// configuration form with the schema's own descriptions.
//
// Reads: GET /api/backup/summary (now incl. destinations),
//        /api/backup/runs, /api/backup/drills, /api/backup/config
// Writes (operator authority): POST /api/backup/drill,
//        PUT /api/backup/config

function backupRelativeAge(seconds) {
  if (seconds === null || seconds === undefined) return 'never';
  const s = Math.max(0, Math.floor(seconds));
  if (s < 90) return 'just now';
  if (s < 3600) return `${Math.floor(s / 60)} min ago`;
  if (s < 172800) return `${(s / 3600).toFixed(1)} hours ago`;
  return `${(s / 86400).toFixed(1)} days ago`;
}

function backupBytes(n) {
  let v = Number(n || 0);
  if (!v) return '—';
  for (const unit of ['B', 'KB', 'MB', 'GB', 'TB']) {
    if (v < 1024 || unit === 'TB') {
      return unit === 'B' ? `${v.toFixed(0)} B` : `${v.toFixed(1)} ${unit}`;
    }
    v /= 1024;
  }
  return `${v.toFixed(1)} TB`;
}

function backupPage() {
  return {
    loading: true,
    error: '',
    summary: null,
    runs: [],
    drills: [],
    configMeta: { config: {}, fields: {}, editable: false },
    configDraft: {},
    configMessage: '',
    drillMessage: '',
    _unsubscribe: [],

    async init() {
      document.title = 'Backup — Autonomy';
      const header = document.querySelector('header');
      if (header) header.classList.add('app-topbar-active');
      await this.refresh();
      // Re-read when a backup Setting changes; no polling.
      const events = window.dashboardEvents;
      if (events && events.onSettingChanged) {
        this._unsubscribe = ['backup.run', 'backup.drill', 'backup.config']
          .map((setId) => events.onSettingChanged(setId, () => this.refresh()));
      }
    },
    destroy() {
      this._unsubscribe.forEach((stop) => stop());
      this._unsubscribe = [];
    },

    async refresh() {
      try {
        const [summary, runs, drills, configMeta] = await Promise.all([
          fetch('/api/backup/summary').then((r) => r.json()),
          fetch('/api/backup/runs?limit=30').then((r) => r.json()),
          fetch('/api/backup/drills?limit=10').then((r) => r.json()),
          fetch('/api/backup/config').then((r) => r.json()),
        ]);
        this.summary = summary;
        this.runs = runs.runs || [];
        this.drills = drills.drills || [];
        this.configMeta = configMeta;
        if (!Object.keys(this.configDraft).length) {
          this.configDraft = { ...(configMeta.config || {}) };
        }
        this.error = '';
      } catch (e) {
        this.error = 'Could not load backup state.';
      } finally {
        this.loading = false;
      }
    },

    async runDrill() {
      this.drillMessage = '';
      try {
        const res = await fetch('/api/backup/drill', { method: 'POST' });
        if (res.status === 409) {
          this.drillMessage = 'A drill is already running.';
        } else if (res.status === 403) {
          this.drillMessage = 'Drills need operator authority.';
        } else if (!res.ok) {
          this.drillMessage = 'Could not start the drill.';
        } else {
          this.drillMessage = 'Drill started — restoring the latest snapshot…';
        }
      } catch (e) {
        this.drillMessage = 'Could not start the drill.';
      }
      await this.refresh();
    },

    async saveConfig() {
      this.configMessage = '';
      const changed = {};
      for (const [key, value] of Object.entries(this.configDraft)) {
        if (value !== (this.configMeta.config || {})[key]) {
          const meta = (this.configMeta.fields || {})[key] || {};
          changed[key] = (meta.type === 'integer') ? parseInt(value, 10)
            : (meta.type === 'number') ? parseFloat(value)
            : (meta.type === 'boolean') ? (value === true || value === 'true')
            : value;
        }
      }
      if (!Object.keys(changed).length) {
        this.configMessage = 'Nothing changed.';
        return;
      }
      try {
        const res = await fetch('/api/backup/config', {
          method: 'PUT',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(changed),
        });
        const body = await res.json();
        this.configMessage = res.ok ? 'Saved.'
          : (body.error || 'Save failed.');
      } catch (e) {
        this.configMessage = 'Save failed.';
      }
      await this.refresh();
    },

    age: backupRelativeAge,
    fmtBytes: backupBytes,

    tierRows() {
      return ((this.summary || {}).tiers || []).map((tier) => {
        const last = tier.last_run || {};
        return {
          tier: tier.tier,
          status: tier.status,
          mark: { ok: '✓', stale: '⚠', failing: '✗' }[tier.status] || '?',
          lastGood: this.age(tier.age_seconds),
          size: this.fmtBytes(tier.total_bytes),
          offsite: this.offsiteLabel(tier.offsite, tier.age_seconds),
          reason: this.tierReason(tier, last),
        };
      });
    },

    offsiteLabel(verdict, ageSeconds) {
      if (verdict === 'complete') return '✓ pushed';
      if (verdict === 'incomplete') return '⚠ incomplete';
      if (verdict === 'failed') return '✗ failed';
      if (verdict === 'skipped') return 'off';
      if (ageSeconds !== null && ageSeconds !== undefined
          && ageSeconds < 900) return 'pushing…';
      return 'unverified';
    },

    tierReason(tier, lastRun) {
      if (tier.status === 'failing') {
        return ((lastRun.failures || [])[0]) || 'last backup failed';
      }
      if (tier.status === 'stale') {
        return tier.age_seconds === null || tier.age_seconds === undefined
          ? 'no backup has completed yet'
          : `nothing since ${this.age(tier.age_seconds)} (limit `
            + `${(tier.stale_after_seconds / 3600).toFixed(0)}h)`;
      }
      return '';
    },

    overallLabel() {
      const overall = (this.summary || {}).overall || 'unknown';
      return { ok: 'PROTECTED', stale: 'ATTENTION', failing: 'FAILING',
               'not-a-source': 'NOT A BACKUP MACHINE' }[overall]
        || overall.toUpperCase();
    },

    isSource() {
      const s = this.summary || {};
      return s.is_source === undefined ? true : !!s.is_source;
    },

    overallExplanation() {
      if (!this.isSource()) {
        return 'No backups run on this machine and none are configured '
          + 'here. Your fleet data is captured by whichever machine runs '
          + 'the backups; this page does not yet show that machine\'s '
          + 'state.';
      }
      const problems = this.tierRows()
        .filter((row) => row.reason)
        .map((row) => `${row.tier}: ${row.reason}`);
      const lastDrill = (this.summary || {}).last_drill;
      if (lastDrill && lastDrill.verdict !== 'pass') {
        problems.push('the last restore drill did not pass');
      }
      const hourly = this.tierRows().find((r) => r.tier === 'hourly');
      if (hourly && hourly.offsite === '✗ failed') {
        problems.push('the last offsite push failed');
      }
      const missing = this.offsiteMissing();
      if (missing) problems.push(missing);
      if (!problems.length) {
        return 'Both tiers are backing up on schedule.';
      }
      return problems.join(' · ');
    },

    // What the newest offsite copy went without: by number and folder only.
    offsiteMissing() {
      const tier = ((this.summary || {}).tiers || []).find((t) => t.offsite === 'incomplete');
      if (!tier) return '';
      const unread = (tier.last_run || {}).offsite_unread || {};
      const files = unread.files === 1 ? 'one file' : `${unread.files || 'some'} files`;
      const folders = (unread.folders || []).map((f) => f.folder);
      return `the offsite copy is missing ${files} it could not read`
        + (folders.length ? ` (in ${folders.slice(0, 3).join(', ')}${folders.length > 3 ? ' and others' : ''})` : '')
        + '; the files themselves are untouched on this computer';
    },

    credentialsLabel() {
      const status = ((this.summary || {}).destinations || {}).credentials;
      return {
        ok: 'sealed in the vault · released to this host',
        'vault-cold': 'sealed in the vault · will release when the vault is unlocked',
        'not-released': 'not released yet · will release at the next vault unlock',
        'no-rows': 'NO release rows (autonomy.host.release) — offsite cannot authenticate',
        'release-failed': 'release FAILED — see the dashboard log',
        unsealed: 'NOT sealed yet — offsite cannot authenticate',
        disabled: 'offsite pushes are switched off',
        unconfigured: 'no offsite provider configured',
      }[status] || 'unknown';
    },

    get runStream() {
      const key = (r) => (r.key || '').split(':').pop();
      const failed = this.runs.filter((r) => r.verdict === 'failed');
      const ok = this.runs.filter((r) => r.verdict !== 'failed');
      failed.sort((a, b) => key(b).localeCompare(key(a)));
      ok.sort((a, b) => key(b).localeCompare(key(a)));
      return [...failed, ...ok];
    },

    // Hourly and daily capture the SAME stores; one table, labeled
    // with the run it came from.
    latestContents() {
      const complete = this.runs
        .filter((r) => r.verdict === 'complete' && (r.stores || []).length)
        .sort((a, b) => (b.key || '').split(':').pop()
          .localeCompare((a.key || '').split(':').pop()));
      return complete[0] || null;
    },

    statusClass(status) {
      return {
        ok: 'bk-ok', complete: 'bk-ok', pass: 'bk-ok',
        '✓ pushed': 'bk-ok',
        '⚠ incomplete': 'bk-warn', incomplete: 'bk-warn',
        stale: 'bk-warn', skipped: 'bk-warn', unknown: 'bk-warn',
        running: 'bk-warn', 'pushing…': 'bk-warn', unverified: 'bk-warn',
        off: 'bk-muted',
        failing: 'bk-bad', failed: 'bk-bad', fail: 'bk-bad',
        timeout: 'bk-bad', missing: 'bk-bad', error: 'bk-bad',
        '✗ failed': 'bk-bad',
      }[status] || 'bk-warn';
    },
  };
}

/* This computer's own backups: nothing set up, choosing a place, and how they
   are doing. The server's state (GET /api/backup/node) is all it shows. */
(function () {
  'use strict';
  const WHY = {
    'no-place': 'That disk isn\u2019t connected any more. Choose another place.',
    inside: 'This is where Autonomy\u2019s own data is. Choose another folder.',
    full: 'There isn\u2019t enough room there. Choose another place.',
  };
  const lower = (words) => words.replace(/^(Today|Yesterday)/, (x) => x.toLowerCase());

  window.backupNode = () => ({
    view: '', places: [], dest: null, made: [], problem: '', restore: '', releases: '', tracker: false,
    pick: '', own: '', error: '', checking: false, looking: false, running: false, at: 0,
    steps: ['Copying', 'Checking the copy', 'Saving it'], _timer: null,

    async init() {
      this._seen = () => { if (!document.hidden && this.view !== 'choose') this.load(); };
      document.addEventListener('visibilitychange', this._seen);
      await this.load();
    },
    destroy() { clearTimeout(this._timer); document.removeEventListener('visibilitychange', this._seen); this._gone = true; },
    // One a day begins by itself: a page left open says so too. Nothing is asked
    // while nobody sees it, or while somebody is choosing.
    again(ms) {
      clearTimeout(this._timer);
      if (this._gone) return;
      this._timer = setTimeout(() => (document.hidden || this.view === 'choose' ? this.again(ms) : this.load()), ms);
    },

    async ask(path, body) {
      const r = await fetch('/api/backup/node' + path, {
        credentials: 'same-origin', method: body ? 'POST' : 'GET',
        ...(body ? { headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) } : {}),
      });
      const said = await r.json().catch(() => ({}));
      if (!r.ok) throw Object.assign(new Error('HTTP ' + r.status), { why: said.error || '' });
      return said;
    },
    take(s) {
      this.dest = s.destination; this.made = s.backups; this.problem = s.problem; this.restore = s.restore; this.releases = s.releases || ''; this.tracker = !!s.tracker;
      this.running = s.running; this.at = Math.max(0, ['copy', 'check', 'save'].indexOf(s.step));
      this.again(this.running ? 2000 : window.BACKUP_LOOK_MS || 60000);
    },
    async load() {
      let s;
      try { s = await this.ask(''); } catch (_e) {
        if (this.view) this.again(5000);        // the app may be updating itself
        else document.querySelector('[data-backup-arranged]').hidden = false;
        return;
      }
      if (s.old) { document.querySelector('[data-backup-arranged]').hidden = false; return; }
      this.take(s);
      if (!this.view || this.view === 'home') this.view = this.dest ? 'home' : 'none';
    },

    // As many as there is room for, 7 at most; for a folder somebody types that isn't known yet.
    kept: (n) => (n === 1 ? 'There is only room to keep the newest here.' : n && n < 7 ? 'There is room to keep the last ' + n + ' here.'
      : n ? 'The last 7 are kept.' : 'Up to 7 are kept.'),
    get last() { return this.made.find((m) => m.ok); },
    gb: (b) => (b >= 1e12 ? (b / 1e12).toFixed(1) + ' TB' : Math.round(b / 1e9) + ' GB'),
    mb: (b) => (b >= 1e9 ? (b / 1e9).toFixed(1) + ' GB' : Math.max(1, Math.round(b / 1e6)) + ' MB'),
    when(t) {
      const d = new Date(t), day = (x) => new Date(x.getFullYear(), x.getMonth(), x.getDate());
      const k = Math.round((day(new Date()) - day(d)) / 864e5);
      return (k === 0 ? 'Today' : k === 1 ? 'Yesterday' : d.toLocaleDateString('en-US', { weekday: 'long', month: 'long', day: 'numeric' }))
        + ', ' + d.toLocaleTimeString('en-US', { hour: 'numeric', minute: '2-digit' });
    },
    title() {
      if (this.running) return this.last ? 'Backing up' : 'Making your first backup';
      if (this.problem) return this.last ? 'Your last backup failed' : 'The backup failed';
      return this.last ? 'Your work is backed up' : 'Your first backup starts soon';
    },
    line() {
      if (this.running) return 'You can leave this page.';
      const last = this.last ? lower(this.when(this.last.at)) : '';
      if (this.problem) return this.problem.replace(/^./, (x) => x.toUpperCase()) + '.' + (last ? ' Your last good backup is from ' + last + '.' : '');
      return last ? 'Last backup: ' + last + '.' : '';
    },

    async choose() {
      this.error = ''; this.pick = ''; this.view = 'choose'; this.looking = true;
      try { this.places = (await this.ask('/places')).places; } catch (_e) { this.places = []; }
      this.looking = false;
      const first = this.places.find((p) => this.dest && p.keeps !== 0 && p.path === this.dest.path) || this.places.find((p) => p.keeps !== 0 && !p.same_disk) || this.places.find((p) => p.keeps !== 0);
      if (!this.pick) this.pick = first ? first.id : 'own';
    },
    async start() {
      this.error = ''; this.checking = true;
      try {
        this.take(await this.ask('/place', { id: this.pick, folder: this.pick === 'own' ? this.own.trim() : '' }));
        this.view = 'home';
      } catch (e) { this.error = WHY[e.why] && (this.pick !== 'own' || e.why !== 'no-place') ? WHY[e.why] : 'Autonomy can\u2019t write to this folder. Choose another one.'; }
      this.checking = false;
    },
    async run() {
      this.running = true; this.at = 0; this.problem = '';
      try { this.take(await this.ask('/run', {})); } catch (_e) { await this.load(); }
    },
  });
})();
