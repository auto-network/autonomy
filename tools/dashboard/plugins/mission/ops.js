/* Ops is a projection of records, not a second tracker or an execution queue. */
(function (global) {
  'use strict';
  const enc = encodeURIComponent;
  const phases = {designing: ['Designing', 20], implementing: ['Implementing', 45],
    debugging: ['Debugging', 55], testing: ['Testing', 70], verifying: ['Verifying', 85],
    waiting: ['Waiting', 0], unknown: ['Phase unknown', 0]};
  function sessionId(value) {
    const id = String(value || '').replace(/^(session:|terminal:)/, '');
    return /^(auto|host)-[a-zA-Z0-9-]+(@[a-zA-Z0-9._-]+)?$/.test(id) ? id : '';
  }
  function safeHref(value) {
    if (typeof value !== 'string' || !value || value.length > 2048 || /[\x00-\x20\x7f\\]/.test(value) || value.startsWith('//')) return '';
    if (/^graph:\/\/[a-zA-Z0-9-]+$/.test(value)) return value;
    if (/^\/(design\/|bead\/|session\/|mission\/|api\/session\/[^/]+\/output\/)/.test(value)) return value;
    try { const u = new URL(value); return ['https:', 'http:'].includes(u.protocol) && !u.username && !u.password ? value : ''; }
    catch (_) { return ''; }
  }
  function refHref(ref) {
    if (typeof ref !== 'string') return '';
    if (ref.startsWith('bead:')) return safeHref('/bead/' + enc(ref.slice(5)));
    if (ref.startsWith('design:')) return safeHref('/design/' + enc(ref.slice(7)));
    if (ref.startsWith('graph:') && !ref.startsWith('graph://')) return safeHref('graph://' + ref.slice(6));
    return safeHref(ref);
  }
  function stamp(value) {
    if (typeof value === 'number') return new Date(value < 1e12 ? value * 1000 : value).toISOString();
    if (typeof value !== 'string' || !value) return null;
    // Dolt DATETIME is UTC but has no zone in its textual projection.
    return /^\d{4}-\d\d-\d\d \d\d:\d\d:\d\d$/.test(value) ? value.replace(' ', 'T') + 'Z' : value;
  }
  global.missionOps = function (config) {
    // Browser objects and unsubscribe handles must not be Alpine-proxied.
    let capture = null, unsubscribeItems = null, itemRefreshTimer = null, itemRead = 0;
    function voiceContext() {
      try {
        let win = global;
        const frames = [];
        for (let depth = 0; depth < 6; depth++) {
          if (win.Autonomy?._activePluginId === 'mission' && win.Autonomy.voice) {
            return {root:win, api:win.Autonomy.voice, voice:win.Alpine?.store('voice'), frames};
          }
          if (win.parent === win || !win.frameElement) return null;
          frames.push(win.frameElement); win = win.parent;
        }
      } catch (_) { /* Cross-origin/public/standalone frames receive no voice access. */ }
      return null;
    }
    function owns(c) { return c.voice.boundSessionId === c.session && c.voice.surfaceClaim?.claimId === c.claimId && c.voice.surfaceClaim?.pluginId === 'mission'; }
    function visible(c) { return c.root.Autonomy?._activePluginId === 'mission' && c.frames.every(f => f.isConnected && f.getClientRects().length && (!f.closest('.mc-view') || f.closest('.mc-view').classList.contains('on'))); }
    return {
      config, view: 'overview', filter: 'focus', scope: 'mission', sortKey: 'default', sortDirection: 'asc', search: '', limit: 100, selectedId: '',
      issues: [], sessions: [], seats: [], raw: null, errors: [], loading: true,
      drafts: {}, answers: {}, sending: false, sendError: '', notice: '', now: Date.now(), clock: null,
      talking: false, voiceError: '', reportTitle: '', reportBody: '',
      filters: [['focus', 'In focus'], ['all', 'All open'], ['ready', 'Ready to pick up'],
        ['spec', 'Needs shaping'], ['check', 'Ready to check'], ['completed', 'Recently completed']],
      init() {
        this.refresh(); this.clock = setInterval(() => { this.now = Date.now(); }, 60000);
        const events = voiceContext()?.root.dashboardEvents;
        if (events?.onSettingChanged) unsubscribeItems = events.onSettingChanged('mission.item', event => {
          if (event?.org && event.org !== config.org) return;
          clearTimeout(itemRefreshTimer);
          itemRefreshTimer = setTimeout(() => this.refreshConversation(), 250);
        });
      },
      destroy() { itemRead++; this.stopDictation(); clearInterval(this.clock); clearTimeout(itemRefreshTimer); if (unsubscribeItems) unsubscribeItems(); },
      async refreshConversation() {
        const issue = this.current;
        if (this.view !== 'detail' || !issue?.item || !this.raw) return;
        const read = ++itemRead;
        try {
          const response = await fetch('/api/mission/items/' + enc(issue.missionId), {credentials:'same-origin'});
          if (!response.ok) throw new Error('Conversation update unavailable.');
          const data = await response.json();
          if (!Array.isArray(data.items)) throw new Error('Conversation update unavailable.');
          if (read !== itemRead || this.view !== 'detail' || this.selectedId !== issue.id) return;
          this.raw.items = this.raw.items.filter(i => i.mission_id !== issue.missionId).concat(data.items.map(i => ({...i,mission_id:issue.missionId})));
          this.now = Date.now(); this.project();
          if (!this.current) { this.stopDictation(); this.view = 'overview'; this.notice = 'The question has been resolved or removed.'; }
        } catch (_) { /* Keep the current question and draft; explicit refresh retries. */ }
      },
      async refresh() {
        if (this._fetching) return;
        this._fetching = true; this.loading = true;
        try {
          const r = await fetch('/api/mission/ops/' + enc(config.mission_id), {credentials: 'same-origin'});
          if (!r.ok) throw new Error('Cannot load Ops (' + r.status + ').');
          const data = await r.json();
          if (!Array.isArray(data.tasks) || !Array.isArray(data.items) || !Array.isArray(data.sessions)) throw new Error('Invalid Ops response.');
          this.now = Date.now();
          itemRead++; // A full refresh supersedes any older conversation read.
          this.raw = data; this.errors = data.errors || []; this.sessions = data.sessions;
          this.project();
          if (this.view === 'detail' && (!this.current || !this.current.canSend)) this.stopDictation();
          if (this.view === 'detail' && !this.current) this.view = 'overview';
        } catch (e) { this.errors = [{source: 'ops', message: e.message + (this.raw ? ' Previous records remain visible.' : '')}]; }
        finally { this.loading = false; this._fetching = false; }
      },
      sessionHref(id) { return '/session/' + enc(config.org) + '/' + enc(id); },
      refHref,
      people(ids) {
        return [...new Set(ids.filter(Boolean))].map(id => {
          const live = this.sessions.find(s => s.id === id);
          return [id.slice(0, 2).toUpperCase(), id, live ? 'Assigned session · live' : 'Assigned session · not in live roster', id];
        });
      },
      project() {
        const data = this.raw, tasks = new Map(data.tasks.map(t => [t.id, t]));
        const missions = new Map((data.missions || []).map(m => [m.mission_id, m]));
        const pillars = data.pillars || [];
        const live = new Set(this.sessions.map(s => s.id));
        this.seats = pillars.map(p => ({key: p.mission_id + ':' + p.pillar_id, missionId: p.mission_id,
          label: (missions.get(p.mission_id)?.name || p.mission_id) + ' · ' + p.name,
          session: p.coordinator_session || '',
          status: !p.coordinator_session ? 'Vacant' : this.errors.some(e => e.source === 'sessions') ? 'Liveness unknown' : live.has(p.coordinator_session) ? 'Live coordinator' : 'Coordinator not in live roster'}));
        const base = (id, headline) => ({id, headline, subtitle: '', phase: 'Phase unknown', stageWidth: 0,
          tone: 'neutral', people: [], refs: [], artifacts: [], changes: [], options: [], background: '',
          impact: '', recommendation: '', question: '', updatedAt: null, completedAt: null,
          group: 'spec', focus: false, canSend: false, canResolve: false, recipientLabel: '', priority: 2});
        const work = data.tasks.map(t => {
          const meta = t.mission_ops || {}, issue = base('task:' + t.id, meta.headline || t.title || t.id);
          issue.task = t; issue.priority = Number.isFinite(t.priority) ? t.priority : 2;
          issue.people = this.people([sessionId(t.assignee)]);
          issue.focus = t.status !== 'closed' && issue.people.some(p => live.has(p[3]));
          const mid = t.mission_ids.includes(config.mission_id) ? config.mission_id : t.mission_ids.find(m => missions.has(m));
          const pillar = pillars.find(p => p.mission_id === mid && (p.bead_labels || []).some(lb => t.pillar_labels.includes(lb)));
          issue.missionId = mid || ''; issue.pillarId = pillar?.pillar_id || '';
          issue.canSend = !!pillar?.coordinator_session;
          issue.recipientLabel = pillar ? 'Feedback to ' + pillar.name + ' coordinator: ' + (pillar.coordinator_session || 'vacant') : 'No mission pillar owns this work.';
          const allocation = t.mission_ids.length ? t.mission_ids.map(m => missions.get(m)?.name || 'Unresolved mission: ' + m).join(' · ') : 'Unallocated';
          issue.subtitle = meta.subtitle || allocation;
          issue.updatedAt = stamp(t.updated_at); issue.completedAt = stamp(t.closed_at);
          issue.refs = ['bead:' + t.id]; issue.artifacts = [{label: 'Open task', href: '/bead/' + enc(t.id)}];
          issue.background = 'Open the task for its full specification.';
          issue.changes = ['Tracker status: ' + t.status, 'Readiness: ' + t.readiness,
            'Assignee: ' + (t.assignee || 'unassigned'), 'Allocation: ' + allocation,
            'Prerequisites: ' + (t.dependencies_known ? (t.blocks_on.join(', ') || 'none recorded') : 'unknown')];
          issue.group = t.status === 'closed' ? 'completed' : t.readiness === 'ready' ? 'ready' : 'spec';
          if (t.status === 'closed') { issue.phase = 'Closed'; issue.stageWidth = 100; issue.tone = 'done'; }
          else if (meta.phase && meta.phase_at && meta.reported_by) {
            const age = this.now - Date.parse(meta.phase_at);
            if (age >= 0 && age <= 86400000 && phases[meta.phase]) {
              [issue.phase, issue.stageWidth] = phases[meta.phase];
              issue.tone = meta.phase === 'waiting' ? 'wait' : '';
              if (meta.phase === 'verifying') issue.group = 'check';
            } else { issue.phase = 'Phase report stale'; issue.stageWidth = 0; }
          }
          return issue;
        });
        const questions = data.items.filter(i => i.kind === 'question' && i.state === 'open' && !i.retired).map(i => {
          const b = i.briefing || {}, issue = base('question:' + i.mission_id + ':' + i.key, i.title);
          const pillar = pillars.find(p => p.mission_id === i.mission_id && p.pillar_id === i.surface_id);
          const linked = (i.refs || []).filter(r => r.startsWith('bead:')).map(r => tasks.get(r.slice(5))).filter(Boolean);
          issue.item = i; issue.missionId = i.mission_id; issue.pillarId = i.surface_id;
          issue.conversation = (i.discussion || []).map(d => ({text:d.text || '', at:d.at || '', kind:d.type || 'reply',
            author: /^[0-9a-f]{64}$/i.test(d.by || '') ? 'Member' : d.by || 'Unknown author'}));
          issue.hasMemberReply = (i.discussion || []).some(d => /^[0-9a-f]{64}$/i.test(d.by || ''));
          issue.question = i.ask || ''; issue.background = i.body || 'Background has not been supplied. Ask for clarification.';
          issue.subtitle = b.subtitle || (missions.get(i.mission_id)?.name || '') + (pillar ? ' · ' + pillar.name : '');
          issue.impact = b.impact || ''; issue.recommendation = b.recommendation || '';
          issue.options = Array.isArray(b.options) ? b.options : [];
          issue.artifacts = (b.artifacts || []).filter(a => safeHref(a.href));
          issue.refs = [...(i.refs || []), ...(b.source_refs || [])];
          for (const ref of issue.refs) {
            const href = refHref(ref);
            if (href && (/^graph:|^\/design\//.test(href)) && !issue.artifacts.some(a => a.href === href)) issue.artifacts.push({label: ref, href});
          }
          issue.people = this.people([sessionId(i.asked_by), sessionId(i.owner), ...linked.map(t => sessionId(t.assignee))]);
          issue.recipientLabel = 'Replies go to ' + (pillar?.name || i.surface_id) + ': ' + (pillar?.coordinator_session || 'no coordinator; stored only');
          issue.canSend = true; issue.canResolve = !!issue.question;
          issue.phase = i.blocking ? 'Decision needed' : 'Open question'; issue.tone = 'wait'; issue.group = 'attention';
          issue.focus = missions.get(i.mission_id)?.status !== 'complete';
          issue.updatedAt = stamp(i.updated_at || i.asked_at);
          issue.priority = linked.length ? Math.min(...linked.map(t => Number.isFinite(t.priority) ? t.priority : 2)) : 2;
          issue.changes = (i.discussion || []).map(d => (d.by || '') + ' · ' + (d.at || '') + '\n' + d.text);
          return issue;
        });
        this.issues = [...questions, ...work].sort((a, b) =>
          Number(!!b.item?.blocking) - Number(!!a.item?.blocking) || a.priority - b.priority ||
          (Date.parse(b.updatedAt) || 0) - (Date.parse(a.updatedAt) || 0) || a.id.localeCompare(b.id));
      },
      get current() { return this.issues.find(i => i.id === this.selectedId) || null; },
      get conversation() { return [...(this.current?.conversation || [])].reverse(); },
      get scopedIssues() { return this.scope === 'org' ? this.issues : this.issues.filter(i => i.task ? i.task.mission_ids.includes(config.mission_id) : i.missionId === config.mission_id); },
      get scopedSeats() { return this.scope === 'org' ? this.seats : this.seats.filter(s => s.missionId === config.mission_id); },
      get featured() { return this.scopedIssues.find(i => i.question && i.focus); },
      get scopeLabel() { return this.raw ? (this.scope === 'org' ? this.raw.org + ' · all organization work' : (this.raw.missions || []).find(m => m.mission_id === config.mission_id)?.name || 'This mission') + ' · ' + this.scopedIssues.filter(i => i.task).length + ' tasks · refreshed ' + this.ago(this.raw.generated_at) : 'Reading organization records'; },
      matches(issue, group) { return group === 'focus' ? issue.focus : group === 'all' ? issue.group !== 'completed' : issue.group === group; },
      count(group) { return this.scopedIssues.filter(i => this.matches(i, group)).length; },
      sortBy(key) { this.sortDirection = this.sortKey === key ? (this.sortDirection === 'asc' ? 'desc' : 'asc') : key === 'updated' ? 'desc' : 'asc'; this.sortKey = key; this.limit = 100; },
      sortMark(key) { return this.sortKey === key ? (this.sortDirection === 'asc' ? ' ↑' : ' ↓') : ''; },
      sortAria(key) { return this.sortKey === key ? (this.sortDirection === 'asc' ? 'ascending' : 'descending') : 'none'; },
      get sortLabel() { return this.sortKey === 'default' ? (this.filter === 'completed' ? 'Sorted by completion time · newest first' : 'Sorted by blocking questions, priority, then newest update') : 'Sorted by ' + ({headline:'issue', phase:'phase', sessions:'session ID', updated:this.filter === 'completed' ? 'completion time' : 'updated time'}[this.sortKey]) + ' · ' + (this.sortDirection === 'asc' ? 'ascending' : 'descending'); },
      get filteredRows() {
        let rows = this.scopedIssues.filter(i => this.matches(i, this.filter));
        const q = this.search.trim().toLowerCase();
        if (q) rows = rows.filter(i => [i.headline, i.subtitle, ...i.people.map(p => p[3]), ...i.refs].join(' ').toLowerCase().includes(q));
        if (this.sortKey === 'default') return this.filter === 'completed' ? rows.sort((a, b) => (Date.parse(b.completedAt) || 0) - (Date.parse(a.completedAt) || 0)) : rows;
        const value = i => this.sortKey === 'updated' ? (Date.parse(this.filter === 'completed' ? i.completedAt : i.updatedAt) || null) : this.sortKey === 'sessions' ? i.people.map(p => p[3]).sort().join(', ') || null : this.sortKey === 'phase' ? (i.phase === 'Phase unknown' || i.phase === 'Phase report stale' ? null : i.phase) : i.headline;
        return rows.sort((a, b) => {
          const av = value(a), bv = value(b);
          if (av == null || bv == null) return av == null && bv == null ? a.id.localeCompare(b.id) : av == null ? 1 : -1;
          const diff = typeof av === 'number' ? av - bv : av.localeCompare(bv, undefined, {numeric:true, sensitivity:'base'});
          return diff * (this.sortDirection === 'asc' ? 1 : -1) || a.id.localeCompare(b.id);
        });
      },
      get rows() { return this.filteredRows.slice(0, this.limit); },
      get unlinkedSessions() { const ids = new Set(this.issues.filter(i => i.task && i.group !== 'completed').flatMap(i => i.people.map(p => p[3]))); return this.sessions.filter(s => !ids.has(s.id)); },
      get reportPillar() { return (this.raw?.pillars || []).find(p => p.mission_id === config.mission_id && p.pillar_id === 'mc-infra' && p.coordinator_session) || null; },
      get reportRecipient() { return this.reportPillar ? 'Send to Mission Control Infrastructure · ' + this.reportPillar.coordinator_session : 'No Mission Control Infrastructure coordinator is connected for this mission.'; },
      get draft() { return this.drafts[this.selectedId] || ''; },
      set draft(value) { this.drafts[this.selectedId] = value; },
      ago(at) { const ms = this.now - Date.parse(stamp(at)); if (!at || !Number.isFinite(ms)) return 'Unknown'; if (ms < 0) return 'Clock mismatch'; const m = Math.floor(ms / 60000); return m < 1 ? 'Just now' : m < 60 ? m + ' min ago' : m < 1440 ? Math.floor(m / 60) + ' hr ago' : Math.floor(m / 1440) + ' days ago'; },
      timeTitle(i) { const at = i.completedAt || i.updatedAt; return at ? new Date(at).toUTCString() : 'Source timestamp unavailable'; },
      async open(id) {
        this.stopDictation();
        this.selectedId = id; this.view = 'detail'; this.sendError = ''; this.voiceError = '';
        const issue = this.current;
        if (!issue?.task || !issue.missionId || issue.detailLoaded) return;
        try {
          const r = await fetch('/api/mission/tasks/' + enc(issue.missionId) + '/detail?ids=' + enc(issue.task.id));
          if (!r.ok) throw new Error();
          const detail = (await r.json()).tasks?.[issue.task.id];
          if (!detail) throw new Error();
          issue.background = detail.desc || 'No task description supplied.';
          issue.changes.push(...(detail.comments || []).map(c => c.by + ' · ' + c.at + '\n' + c.text));
          if (detail.evidence) issue.changes.push(detail.evidence);
          issue.detailLoaded = true;
        } catch (_) { issue.background = 'Task details could not be loaded. Open the task directly or retry.'; }
      },
      back() { this.stopDictation(); this.view = 'overview'; this.sendError = ''; },
      report() { this.stopDictation(); this.view = 'report'; this.sendError = ''; },
      dictate() {
        if (this.talking) { this.stopDictation(); return; }
        this.voiceError = '';
        if (this.view !== 'detail' || !this.current?.canSend || this.sending) return;
        const context = voiceContext();
        if (!context?.voice?.enabled) { this.voiceError = 'Capsule dictation is unavailable. Open Ops inside Mission Control with voice enabled.'; return; }
        if (!context.voice.boundSessionId) { this.voiceError = 'Start the capsule on a live session first, then return here and tap Dictate.'; return; }
        if (context.voice.surfaceClaim) { this.voiceError = 'Another field owns dictation. Pause it before dictating here.'; return; }
        if (!visible(context) || typeof context.api.snapshot !== 'function' || typeof context.api.subscribe !== 'function') { this.voiceError = 'The live capsule connection is unavailable. Reload Mission Control.'; return; }
        const lease = context.api.claimSurface({caption:'plugin', controls:'plugin'});
        if (!lease) { this.voiceError = 'Mission Control has not loaded its dictation permission. Reload the dashboard.'; return; }
        const editor = this.$refs.answer, body = this.draft;
        const anchor = Math.max(0, Math.min(Number.isFinite(editor?.selectionStart) ? editor.selectionStart : body.length, body.length));
        let prefix = body.slice(0, anchor), suffix = body.slice(anchor);
        if (prefix && !/\s$/.test(prefix)) prefix += ' ';
        if (suffix && !/^\s/.test(suffix)) suffix = ' ' + suffix;
        const c = {...context, lease, claimId:context.voice.surfaceClaim.claimId, session:context.voice.boundSessionId,
          target:this.selectedId, prefix, suffix, text:'', expected:body, revision:-1, seen:false, applied:false, cleanups:[]};
        capture = c; this.talking = true;
        const stop = () => this.stopDictation();
        for (const win of new Set([global, context.root])) {
          win.addEventListener('pagehide', stop); win.addEventListener('mission:stop-dictation', stop);
          c.cleanups.push(() => { win.removeEventListener('pagehide', stop); win.removeEventListener('mission:stop-dictation', stop); });
        }
        context.root.addEventListener('app:navigating', stop);
        c.cleanups.push(() => context.root.removeEventListener('app:navigating', stop));
        for (const doc of new Set(c.frames.map(f => f.ownerDocument))) {
          const observer = new context.root.MutationObserver(() => { if (capture === c && !visible(c)) this.stopDictation(); });
          observer.observe(doc.documentElement, {subtree:true, childList:true, attributes:true, attributeFilter:['class','style','hidden']});
          c.cleanups.push(() => observer.disconnect());
        }
        // subscribe immediately delivers the current buffer. The target and range
        // must already exist; do not clear words spoken before pressing Dictate.
        const unsubscribe = context.api.subscribe(snapshot => this.voiceSnapshot(snapshot));
        if (capture !== c) { unsubscribe(); return; }
        c.cleanups.push(unsubscribe);
        if (context.voice.setMicMode('listening') === false) { this.stopDictation(); this.voiceError = 'The capsule could not start listening.'; return; }
        this.$nextTick(() => this.$refs.answer?.focus());
      },
      voiceSnapshot(snapshot) {
        const c = capture;
        if (!c || !snapshot) return;
        if (!owns(c) || !visible(c) || this.selectedId !== c.target || this.view !== 'detail') { this.stopDictation(false); return; }
        if (!c.seen && !snapshot.text) { c.seen = true; c.revision = Number.isFinite(snapshot.revision) ? snapshot.revision : -1; return; }
        c.seen = true;
        if (snapshot.sessionId !== c.session || ['clear','end','send','rebind'].includes(snapshot.update)) { this.stopDictation(false); return; }
        if (!Number.isFinite(snapshot.revision) || snapshot.revision <= c.revision) return;
        if (this.drafts[c.target] !== undefined && this.drafts[c.target] !== c.expected) { this.stopDictation(false); return; }
        c.revision = snapshot.revision;
        c.text = String(snapshot.text || '');
        // An empty initial snapshot must not insert whitespace into typed text.
        if (!c.text && !c.applied) return;
        c.applied = true;
        c.expected = c.prefix + c.text + c.suffix;
        this.drafts[c.target] = c.expected;
        this.$nextTick(() => { if (capture === c && this.$refs.answer) { const caret=c.prefix.length+c.text.length; this.$refs.answer.setSelectionRange(caret,caret); } });
      },
      stopDictation(finalSnapshot = true) {
        const c = capture;
        if (!c) return;
        if (finalSnapshot && owns(c)) this.voiceSnapshot(c.api.snapshot());
        if (capture !== c) return;
        capture = null; this.talking = false;
        c.cleanups.forEach(fn => fn());
        if (owns(c)) { c.voice.setMicMode('muted'); c.api.clearBuffer('clear'); }
        c.lease.release();
      },
      answerInput(event) { this.stopDictation(false); this.draft = event.target.value; },
      edit() { delete this.answers[this.selectedId]; },
      async copy() { try { await navigator.clipboard.writeText(this.answers[this.selectedId]?.text || this.draft); this.notice = 'Copied'; } catch (_) { this.sendError = 'Copy unavailable; select the text to copy.'; } },
      endpoint(issue, action) {
        const root = '/api/mission/';
        return issue.item ? root + 'item/' + enc(issue.missionId) + '/' + enc(issue.pillarId) + '/' + enc(issue.item.item_id) + '/' + action
          : root + 'chat/' + enc(issue.missionId) + '/' + enc(issue.pillarId);
      },
      async post(url, text) {
        const r = await fetch(url, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({text})});
        if (!r.ok) throw new Error('Not saved (' + r.status + '). Your draft is still here.');
        const out = await r.json();
        if (!out.ok) throw new Error('Save was not confirmed. Your draft is still here.');
        return out.relayed ? 'Saved; relay confirmed' : 'Saved; relay not confirmed';
      },
      async submit(action = 'reply', override = null) {
        this.stopDictation();
        const issue = this.current, text = override === null ? this.draft.trim() : override;
        if (!issue?.canSend || !text || this.sending || (action === 'answer' && !issue.canResolve)) return;
        const id = issue.id, submittedDraft = this.draft;
        this.sending = true; this.sendError = '';
        try {
          const payload = issue.item ? text : '[' + issue.task.id + '] ' + text;
          const receipt = await this.post(this.endpoint(issue, action), payload);
          this.answers[id] = {text, receipt};
          // A successful send is one conversation turn, not a terminal UI state.
          // Do not erase a follow-up typed while the request was in flight.
          if (this.drafts[id] === submittedDraft) this.drafts[id] = '';
          if (action === 'answer') { issue.canResolve = false; issue.canSend = false; }
          await this.refresh();
          if (this.selectedId === id && this.view === 'detail') this.$nextTick(() => this.$refs.answer?.focus());
        } catch (e) { this.sendError = e.message; }
        finally { this.sending = false; }
      },
      clarify() { const text = this.draft.trim() || 'Please refine this item: explain the concrete background, link the design or plan, and state one answerable question with options and consequences.'; this.draft = text; return this.submit('reply', '[Needs clarification] ' + text); },
      resolve() { if (this.current?.canResolve && this.draft.trim() && global.confirm('Record this text as the resolution and mark this question answered?')) return this.submit('answer'); },
      async addReport() {
        if (!this.reportPillar || !this.reportTitle.trim() || !this.reportBody.trim() || this.sending) return;
        this.sending = true; this.sendError = '';
        try {
          this.notice = await this.post('/api/mission/chat/' + enc(config.mission_id) + '/mc-infra', this.reportTitle.trim() + '\n\n' + this.reportBody.trim());
          await this.$nextTick();
          this.reportTitle = ''; this.reportBody = ''; this.view = 'overview';
          await this.refresh();
        } catch (e) { this.sendError = e.message; }
        finally { this.sending = false; }
      }
    };
  };
})(window);
