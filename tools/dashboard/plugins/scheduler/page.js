// Scheduler plugin — frontend Alpine factory.
//
// One page for everything that recurs: the scheduler's own tasks
// (scheduled tasks and pipelines) with their state, history and runs, and
// the recurring work that runs elsewhere today, read-only.
//
// Reads:  GET /api/scheduler/overview, GET /api/scheduler/tasks/<id>
// Writes: POST /api/scheduler/tasks/<id>/enable  (the operator's browser)
//         POST /api/scheduler/tasks/<id>/disable
// Re-reads when a scheduler Setting changes; no polling.

function schedulerAge(iso) {
  if (!iso) return '';
  const t = Date.parse(iso);
  if (Number.isNaN(t)) return iso;
  const s = Math.round((Date.now() - t) / 1000);
  const fut = s < 0;
  const a = Math.abs(s);
  let txt;
  if (a < 90) txt = `${a}s`;
  else if (a < 5400) txt = `${Math.round(a / 60)} min`;
  else if (a < 172800) txt = `${Math.round(a / 3600)} h`;
  else txt = `${Math.round(a / 86400)} days`;
  return fut ? `in ${txt}` : `${txt} ago`;
}

function schedulerWhen(iso) {
  if (!iso) return '';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { weekday: 'short', month: 'short', day: 'numeric',
                                       hour: '2-digit', minute: '2-digit' });
}

function schedulerWho(by) {
  if (!by) return 'unknown';
  if (by.startsWith('persona:')) return 'operator';
  if (/^[0-9a-f]{64}$/.test(by)) return `member ${by.slice(0, 8)}`;
  return by;
}

function schedulerPage() {
  return {
    loading: true,
    error: '',
    data: { tasks: [], builtins: [], orgs: [], machines: [], can_enable: false, crontab: '' },
    view: 'all',            // all | scheduled | pipeline | elsewhere
    category: '',
    openId: '',
    openOrg: '',
    detail: null,
    hostChoice: '',
    message: '',
    busy: false,
    _unsubscribe: [],

    async init() {
      document.title = 'Scheduler — Autonomy';
      const header = document.querySelector('header');
      if (header) header.classList.add('app-topbar-active');
      const m = /task=([a-z0-9-]+)(?:&org=([a-z0-9_.-]+))?/.exec(window.location.hash || '');
      await this.refresh();
      if (m) {
        const hit = this.data.tasks.find((t) => t.id === m[1] && (!m[2] || t.org === m[2]));
        if (hit) await this.open(hit.id, false, hit.org);
      }
      const events = window.dashboardEvents;
      if (events && events.onSettingChanged) {
        this._unsubscribe = ['scheduler.task', 'scheduler.enable', 'scheduler.run']
          .map((setId) => events.onSettingChanged(setId, () => this.refresh(true)));
      }
    },
    destroy() {
      this._unsubscribe.forEach((stop) => stop());
      this._unsubscribe = [];
    },

    async refresh(keepOpen) {
      try {
        const res = await fetch('/api/scheduler/overview');
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        this.data = await res.json();
        this.error = '';
        if (keepOpen && this.openId) await this.open(this.openId, true, this.openOrg);
      } catch (err) {
        this.error = `Could not load the scheduler: ${err.message || err}`;
      } finally {
        this.loading = false;
      }
    },

    // ── lists ──
    get categories() {
      const all = new Set();
      this.data.tasks.forEach((t) => all.add(t.category));
      this.data.builtins.forEach((b) => all.add(b.category));
      return [...all].sort();
    },
    get tasks() {
      return this.data.tasks.filter((t) =>
        (this.view === 'all' || this.view === (t.kind === 'pipeline' ? 'pipeline' : 'scheduled'))
        && (!this.category || t.category === this.category));
    },
    get builtins() {
      return this.data.builtins.filter((b) =>
        (this.view === 'all' || this.view === 'elsewhere'
          || this.view === (b.kind === 'pipeline' ? 'pipeline' : 'scheduled'))
        && (!this.category || b.category === this.category));
    },
    get showTasks() { return this.view !== 'elsewhere'; },
    count(kind) {
      if (kind === 'elsewhere') return this.data.builtins.length;
      if (kind === 'enabled') return this.data.tasks.filter((t) => t.enabled).length;
      return this.data.tasks.filter((t) => (t.kind === 'pipeline') === (kind === 'pipeline')).length;
    },
    setView(v) { this.view = v; },

    // ── a task's state, in words ──
    state(t) {
      if (t.problems && t.problems.length && !t.enabled) return { text: 'Cannot run', cls: 'sch-bad' };
      if (!t.enabled) return { text: 'Disabled', cls: 'sch-off' };
      if (t.pending_change || t.action_changed) return { text: 'Change waiting for review', cls: 'sch-warn' };
      return { text: 'Enabled', cls: 'sch-ok' };
    },
    lastRun(t) {
      const r = t.last_run;
      if (!r) return { text: 'never run', cls: 'sch-muted' };
      const cls = { succeeded: 'sch-ok', running: 'sch-run', missed: 'sch-warn' }[r.status] || 'sch-bad';
      return { text: `${r.status} ${schedulerAge(r.log && r.log[0] && r.log[0].at)}`, cls };
    },
    next(t) {
      if (!t.enabled) return '';
      if (t.kind === 'pipeline') return 'waits for its event';
      return t.next_run ? `next ${schedulerWhen(t.next_run)} (${schedulerAge(t.next_run)})` : '';
    },
    age: schedulerAge,
    when: schedulerWhen,
    who: schedulerWho,
    json(v) { return JSON.stringify(v, null, 2); },
    hostLabel(pub) {
      const m = (this.data.machines || []).find((x) => x.pub === pub);
      return m ? m.label : (pub || '').slice(0, 12);
    },
    // A pending change, field by field: what runs now → what waits.
    changes(d) {
      if (!d || !d.pinned || !d.definition) return [];
      const stamps = ['created_by', 'created_at', 'updated_by', 'updated_at'];
      const keys = new Set([...Object.keys(d.pinned), ...Object.keys(d.definition)]);
      const show = (v) => (v === undefined ? '(none)'
        : typeof v === 'string' ? v : JSON.stringify(v));
      return [...keys].filter((k) => !stamps.includes(k))
        .filter((k) => JSON.stringify(d.pinned[k]) !== JSON.stringify(d.definition[k]))
        .sort()
        .map((k) => ({ field: k, from: show(d.pinned[k]), to: show(d.definition[k]) }));
    },
    shortSha(s) { return (s || '').slice(0, 12); },

    // ── detail ──
    // A task is named by its org and id: the same id may exist in two orgs.
    async open(id, quiet, org) {
      if (!quiet && this.openId === id && this.openOrg === org) { this.close(); return; }
      this.openId = id;
      this.openOrg = org || '';
      if (!quiet) { this.message = ''; this.detail = null; }
      history.replaceState(null, '', `${window.location.pathname}#task=${id}&org=${this.openOrg}`);
      try {
        const res = await fetch(`/api/scheduler/tasks/${id}?org=${encodeURIComponent(this.openOrg)}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        this.detail = await res.json();
        if (!this.hostChoice) {
          const local = (this.data.machines || []).find((m) => m.local);
          this.hostChoice = this.detail.host || (local ? local.pub : '');
        }
      } catch (err) {
        this.message = `Could not open ${id}: ${err.message || err}`;
      }
    },
    close() {
      this.openId = '';
      this.openOrg = '';
      this.detail = null;
      this.hostChoice = '';
      history.replaceState(null, '', window.location.pathname);
    },
    // Enabling and disabling write a persona-signed row: the dashboard
    // prepares it, your root unlock signs it here (the key never leaves the
    // browser), and the signature is sent back. The same flow the vault uses.
    async signedPost(url, body, title) {
      if (window.schedulerSignedPost) return window.schedulerSignedPost(url, body);
      const { depositWithSignature } = await import('/static/js/components/vault-seal-approval.js');
      const openRoot = async () => {
        const { openRoot: open } = await import('/static/js/ceremony/open-root.js');
        return open({ title, detail: 'Your signature records that you approved this.' });
      };
      return depositWithSignature(url, body, openRoot);
    },
    async act(verb) {
      if (!this.detail || this.busy) return;
      this.busy = true;
      this.message = '';
      const body = verb === 'enable'
        ? { task_sha256: this.detail.task_sha256, host: this.hostChoice,
            action_sha256: this.detail.action_sha256 || undefined }
        : {};
      const url = `/api/scheduler/tasks/${this.detail.id}/${verb}?org=${encodeURIComponent(this.detail.org)}`;
      try {
        const out = await this.signedPost(url, body,
          `${verb === 'enable' ? 'Enable' : 'Disable'} ${this.detail.title}`);
        if (out && out.already) { this.message = 'It was already disabled.'; }
        else this.message = verb === 'enable' ? 'Enabled. It runs on its schedule from now on.'
                                         : 'Disabled. Nothing more will start.';
        await this.refresh();
        await this.open(this.detail.id, true, this.detail.org);
      } catch (err) {
        this.message = err.message || String(err);
      } finally {
        this.busy = false;
      }
    },
  };
}

if (typeof window !== 'undefined') window.schedulerPage = schedulerPage;
