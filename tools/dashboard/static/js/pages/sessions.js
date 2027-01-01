// Sessions page Alpine component.
// Registered via alpine:init so it's available when the fragment is injected and
// Alpine.initTree() is called by the SPA router.
//
// Reads active sessions from Alpine.store('sessions') (fed by session:registry
// and session:messages SSE topics). Fetches recent sessions from DAO endpoint.

(function () {

  // The machine filter's key for "this dashboard's own machine": local
  // sessions carry no s.machine, and a peer's label can never start with @.
  var LOCAL_MACHINE_KEY = '@local';

  // ── Shared card helper methods ──────────────────────────────────────────
  // Exposed as window globals so both sessionsPage and designPage can use them.
  // The session-card.html partial references these by name.

  function _borderCls(t) {
    if (t === 'host') return 'session-card-host';
    if (t === 'dispatch' || t === 'agentic') return 'session-card-dispatch';
    if (t === 'librarian') return 'session-card-librarian';
    if (t === 'chatwith') return 'session-card-chatwith';
    return 'session-card-container';
  }

  function _typeBadge(t) {
    // 'agentic' badges as its own kind but styles with dispatch — the
    // recent list's dispatch bucket covers both (host dump defect 3:
    // agentic rows rendered badge-less, reading as interactive).
    if (t === 'agentic') return 'Agentic';
    if (t === 'dispatch') return 'Dispatch';
    if (t === 'librarian') return 'Librarian';
    if (t === 'host') return 'Host';
    if (t === 'chatwith') return 'Chat-with';
    return '';
  }

  function _typeCls(t) {
    if (t === 'host') return 'sc-type-host';
    if (t === 'dispatch' || t === 'agentic') return 'sc-type-dispatch';
    if (t === 'librarian') return 'sc-type-librarian';
    if (t === 'chatwith') return 'sc-type-chatwith';
    return '';
  }

  // Stat formatters live in /static/js/lib/session-stats.js (window.SessionStats)
  // so the session-viewer can reuse them. Thin aliases keep Alpine-scoped callsites
  // identical.
  // Which sessions the list shows (the button beside the sort). All on every load of the
  // app; it stays while one goes to a session and back, so it is kept outside the page.
  var _shownKind = 'all';
  var WORKING_SECONDS = 15 * 60;

  function _turnsStr(s) { return window.SessionStats.turnsStr(s); }
  function _ctxStr(s) { return window.SessionStats.ctxStr(s); }
  function _idleStr(s) { return window.SessionStats.idleStr(s); }
  function _ctxWarn(s) { return window.SessionStats.ctxWarn(s); }
  function _recencyColor(s) { return window.SessionStats.recencyColor(s); }

  // Format ISO timestamp → "YYYY-MM-DD HH:MM" in operator-local timezone.
  function _fmtEndedAt(s) {
    var ts = s.ended_at || s.last_activity_at;
    if (!ts) return '—';
    var d = new Date(ts);
    if (isNaN(d.getTime())) return '—';
    var pad = function(n) { return n < 10 ? '0' + n : '' + n; };
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate())
      + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  // Footer column 3: 'idle' (relative duration) for live, 'ended' (absolute) for dead.
  function _endedOrIdleLabel(s) { return s.is_live ? 'idle' : 'ended'; }
  function _endedOrIdleValue(s) {
    return s.is_live ? (_idleStr(s) || '—') : _fmtEndedAt(s);
  }
  // Footer column 4: tmux is meaningful for interactive sessions but synthetic
  // for dispatch/librarian — hide entirely on dead dispatch/librarian rows.
  function _showTmuxColumn(s) {
    if (s.is_live) return true;
    return s.session_type !== 'dispatch' && s.session_type !== 'librarian';
  }

  // Expose helpers globally for session-card.html partial (used by sessionsPage and designPage)
  window.sessionCardHelpers = {
    borderCls: _borderCls,
    typeBadge: _typeBadge,
    typeCls: _typeCls,
    turnsStr: _turnsStr,
    ctxStr: _ctxStr,
    idleStr: _idleStr,
    ctxWarn: _ctxWarn,
    recencyColor: _recencyColor,
    endedOrIdleLabel: _endedOrIdleLabel,
    endedOrIdleValue: _endedOrIdleValue,
    showTmuxColumn: _showTmuxColumn,
  };

  // ── Private utilities ───────────────────────────────────────────────────

  function _setNag(tmux, interval, message) {
    fetch('/api/session/' + encodeURIComponent(tmux) + '/nag', {
      method: 'PUT',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({enabled: true, interval: interval, message: message || ''}),
    });
  }

  // Derive role from explicit field or label patterns (always capitalized)
  function _deriveRole(s) {
    var raw = s.role || '';
    if (!raw) {
      var label = (s.label || '').toLowerCase();
      if (label.indexOf('coordinator') !== -1) raw = 'Coordinator';
      else if (label.indexOf('reviewer') !== -1 || label.indexOf('review') !== -1) raw = 'Reviewer';
      else if (label.indexOf('builder') !== -1 || label.indexOf('build') !== -1) raw = 'Builder';
      else if (label.indexOf('designer') !== -1 || label.indexOf('design') !== -1) raw = 'Designer';
    }
    if (raw) return raw.charAt(0).toUpperCase() + raw.slice(1);
    return '';
  }

  // Build a human-readable title for a librarian recent-card row.
  // The DAO populates librarian_type + librarian_target_bead_id from
  // librarian_jobs.payload. We format as:
  //   "{type} · {bead_id}"         — when target resolves
  //   "{type}"                     — type known but no target
  //   null                         — neither: caller falls back to r.title
  // Separate from the bead title which renders in muted color next to the id.
  function _librarianTitle(r) {
    var type = r.librarian_type;
    var target = r.librarian_target_bead_id;
    if (!type && !target) return null;
    if (type && target) return type + ' · ' + target;
    return type || null;
  }

  // ── Recent history projection ──────────────────────────────────────────
  //
  // This belongs to the PWA shell, not an individual Sessions component.
  // Hydrate it once after a full reload; organization/type/sort/since are
  // local views, and registry SSE applies the only lifecycle deltas. Keeping
  // the projection here also means desktop SPA remounts do not fetch history
  // again merely because the operator left and returned to /sessions.
  // Mirrors the server's per-org history floor (dao/sessions.py
  // include_org_floor): a selected org always shows at least this many of
  // its newest sessions, however old they are.
  var RECENT_ORG_FLOOR = 10;

  var _recentHistory = {
    rows: [],
    loaded: false,
    loading: false,
    error: '',
    promise: null,
    again: null,
    pendingRegistry: [],
    pendingEnded: [],
  };

  // The server stamps session_group (dao/sessions.py) — the single source
  // of truth for chip/quota bucketing. The fallback below exists ONLY for
  // payloads that predate the stamp (e.g. session:ended SSE rows); it must
  // mirror the server's _SESSION_TYPE_GROUPS and is the one client-side
  // copy. Never bucket off session_type anywhere else — two hand-synced
  // mappings is how agentic rows rendered in no chip at all (2026-08-29).
  function _rowGroup(s) {
    if (s && s.session_group) return s.session_group;
    var t = (s && s.session_type) || '';
    if (t === 'dispatch' || t === 'agentic' || t === 'agent-run') return 'dispatch';
    if (t === 'librarian') return 'librarian';
    return 'interactive';
  }

  // Not every ended row says its type; a host terminal's name does.
  function _isHostTerminal(s) {
    return s.type === 'host' || s.session_type === 'host' || /^host-/.test(s.session_id || '');
  }

  function _mapRecentRow(r) {
    var sessionId = r.tmux_session;
    if (!sessionId) return null;
    var lastTs = r.last_activity_at || r.created_at || '';
    var label = r.title || '';
    if (r.session_type === 'librarian') {
      var libLabel = _librarianTitle(r);
      if (libLabel) label = libLabel;
    }
    return {
      id: r.id,
      session_id: sessionId,
      label: label,
      session_type: r.session_type || 'interactive',
      session_group: r.session_group || null,
      type: r.type || 'container',
      is_live: !!r.is_live,
      project: r.project || '',
      topics: [],
      latest: '',
      entry_count: r.entry_count || r.total_turns || 0,
      context_tokens: r.context_tokens || r.total_tokens || 0,
      last_activity: lastTs ? Math.round(new Date(lastTs).getTime() / 1000) : 0,
      created_at: r.created_at || '',
      last_activity_at: r.last_activity_at || '',
      ended_at: r.ended_at || r.last_activity_at || '',
      tmux_session: sessionId,
      nag_enabled: false,
      dispatch_nag_enabled: false,
      role: r.role || '',
      resumable: r.resumable || false,
      bead_id: r.bead_id || '',
      org: r.org || null,
      librarian_type: r.librarian_type || null,
      librarian_target_bead_id: r.librarian_target_bead_id || null,
      librarian_target_bead_title: r.librarian_target_bead_title || '',
      harness: r.harness || null,
      model: r.model || null,
      disk_bytes: r.disk_bytes != null ? r.disk_bytes : null,
      disk_detail: r.disk_detail || null,
      end_reason: r.end_reason || '',
      end_needs: r.end_needs || '',
      start_again: !!r.start_again,
      setup_phase: r.setup_phase || 'pending',
      harness_phase: r.harness_phase || 'pending',
      harness_state: r.harness_state || {},
      resolved: true,
    };
  }

  function _emitRecentHistoryChanged() {
    window.dispatchEvent(new CustomEvent('recent-sessions:changed', {
      detail: {
        rows: _recentHistory.rows,
        loaded: _recentHistory.loaded,
        loading: _recentHistory.loading,
        error: _recentHistory.error,
      },
    }));
  }

  function _applyRecentRegistry(detail) {
    detail = detail || {};
    var active = new Set(detail.activeSessionIds || []);
    var next = _recentHistory.rows.filter(function(row) {
      return !active.has(row.session_id);
    });
    _recentHistory.rows = next;
  }

  function _applyRecentEnded(payload) {
    var row = _mapRecentRow(payload || {});
    if (!row) return;
    _recentHistory.rows = _recentHistory.rows.filter(function(existing) {
      return existing.session_id !== row.session_id;
    });
    _recentHistory.rows.unshift(row);
  }

  function _applyOrBufferRecentRegistry(detail) {
    // The Active-first sequencing window exists before the snapshot starts;
    // retain lifecycle deltas there too so no session can disappear between
    // the last roster event and the history response.
    if (_recentHistory.loading || !_recentHistory.loaded) {
      _recentHistory.pendingRegistry.push(detail || {});
      return;
    }
    _applyRecentRegistry(detail);
    _emitRecentHistoryChanged();
  }

  function _applyOrBufferRecentEnded(payload) {
    // Do not let an in-flight bootstrap overwrite a terminal transition. Once
    // the request has settled, an explicit lifecycle event always renders,
    // even if the bootstrap itself failed.
    if (_recentHistory.loading) {
      _recentHistory.pendingEnded.push(payload || {});
      return;
    }
    _applyRecentEnded(payload);
    _emitRecentHistoryChanged();
  }

  // Recent is a shared projection. Actions such as Resume must update this
  // canonical array too, rather than only the mounted Alpine component, or a
  // later registry event would resurrect the card that was just moved Active.
  function _removeRecentHistoryRow(row) {
    var index = _recentHistory.rows.indexOf(row);
    if (index === -1) return -1;
    _recentHistory.rows.splice(index, 1);
    _emitRecentHistoryChanged();
    return index;
  }

  function _restoreRecentHistoryRow(row, index) {
    if (_recentHistory.rows.indexOf(row) !== -1) return;
    if (index >= 0) _recentHistory.rows.splice(index, 0, row);
    else _recentHistory.rows.unshift(row);
    _emitRecentHistoryChanged();
  }

  // The dashboard didn't answer (it restarts, say): the list keeps loading and
  // is asked for again, as long as this page is shown.
  var _RECENT_AGAIN_MS = 3000;
  function _loadRecentHistoryAgain() {
    _recentHistory.again = setTimeout(function() {
      _recentHistory.again = null;
      if (document.querySelector('[data-testid="recent-sessions-section"]')) { _loadRecentHistory(); return; }
      _recentHistory.loading = false;    // whoever comes back asks anew
    }, _RECENT_AGAIN_MS);
  }

  function _loadRecentHistory() {
    if (_recentHistory.loaded) return Promise.resolve(_recentHistory.rows);
    if (_recentHistory.promise) return _recentHistory.promise;
    clearTimeout(_recentHistory.again);
    _recentHistory.again = null;
    _recentHistory.loading = true;
    _recentHistory.error = '';
    _emitRecentHistoryChanged();
    var away = false;
    _recentHistory.promise = fetch('/api/dao/recent_sessions?snapshot=1')
      .catch(function(error) { away = true; throw error; })
      .then(function(response) {
        away = [502, 503, 504].indexOf(response.status) !== -1;    // a proxy says so for it
        if (!response.ok) throw new Error('history request failed (' + response.status + ')');
        return response.json().catch(function(error) {
          if (error.name !== 'SyntaxError') away = true;      // it went away half way
          throw new Error('Could not load history');
        });
      })
      .then(function(data) {
        if (!Array.isArray(data)) throw new Error('history response was not a list');
        _recentHistory.rows = data.map(_mapRecentRow).filter(function(row) { return row !== null; });
        _recentHistory.loaded = true;
        var pending = _recentHistory.pendingRegistry;
        _recentHistory.pendingRegistry = [];
        pending.forEach(_applyRecentRegistry);
        var pendingEnded = _recentHistory.pendingEnded;
        _recentHistory.pendingEnded = [];
        pendingEnded.forEach(_applyRecentEnded);
        return _recentHistory.rows;
      })
      .catch(function(error) {
        if (away) return _recentHistory.rows;
        _recentHistory.error = error.message || 'Could not load history';
        console.warn('[sessionsPage] recent history fetch error', error);
        var pendingEnded = _recentHistory.pendingEnded;
        _recentHistory.pendingEnded = [];
        pendingEnded.forEach(_applyRecentEnded);
        return _recentHistory.rows;
      })
      .finally(function() {
        _recentHistory.loading = away;
        _recentHistory.promise = null;
        if (away) _loadRecentHistoryAgain();
        _emitRecentHistoryChanged();
      });
    return _recentHistory.promise;
  }

  window.addEventListener('sessions:registry-changed', function(event) {
    _applyOrBufferRecentRegistry(event && event.detail);
  });
  if (typeof window.registerHandler === 'function') {
    window.registerHandler('session:ended', _applyOrBufferRecentEnded);
  }

  // Derive canonical session_type from store sessionType
  function _deriveSessionType(s) {
    var t = s.sessionType || 'terminal';
    if (t === 'host') return 'host';
    if (t === 'chatwith') return 'chatwith';
    if (t === 'container' && s.beadId) return 'dispatch';
    if (t === 'terminal') return 'interactive';
    return 'interactive';
  }

  // --- Zoom level persistence ---
  var _savedZoom = localStorage.getItem('sessionZoom') || 'normal';
  function _applyZoom(level) {
    document.body.classList.remove('zoom-compact', 'zoom-normal', 'zoom-expanded');
    document.body.classList.add('zoom-' + level);
  }
  _applyZoom(_savedZoom);

  // Expose setZoom globally so template buttons can call it
  window.setZoom = function(level) {
    localStorage.setItem('sessionZoom', level);
    _applyZoom(level);
    Alpine.store('sessionZoom', level);
  };

  // A host's capacity check, in words (the Firecracker card's no-room text).
  var FC_CHECK = {memory: 'memory', cpu: 'CPU load', disk: 'disk space'};

  document.addEventListener('alpine:init', () => {
    Alpine.store('sessionZoom', _savedZoom);

    Alpine.data('sessionsPage', () => ({
      interactive: [],
      // Fleet machines this dashboard can launch on, with each one's live
      // sessions, free RAM/disk and load (auto-mje3g, design f984e30b).
      // Fetched when + opens so the chooser is ready when a workspace is
      // picked; empty or local-only means no chooser at all.
      launchTargets: [],
      //: 'idle' | 'loading' | 'ready' | 'failed' -- the machine list's state
      launchTargetsState: 'idle',
      launchTargetsError: '',
      // The organization the targets were read for: a workspace's picker
      // lists only its own organization's hosts (auto-q8gyj); '' is the
      // fleet machines alone.
      launchTargetsOrg: '',
      launchPanel: 'workspaces',
      launchWorkspace: null,
      // The account step (auto-k784w, design eb841687): each harness's
      // accounts as GET /api/harness/accounts lists them, fetched when +
      // opens; the machine the workspace is launching on (null = here); and
      // the clock the reset countdowns read.
      launchAccounts: {},
      launchAccountsState: {},
      launchTarget: null,
      // The Firecracker card (auto-ih76z, design bbf22200): the machine type
      // picked inside it, whether it is open, and the refusals of a launch
      // no host had room for, shown when the menu reopens on it.
      launchSize: null,
      fcOpen: false,
      bounce: null,
      launchNow: Date.now() / 1000,
      launchAccountsTimeoutMs: 10000,
      recent: [],
      recentLoading: true,
      recentError: '',
      loading: true,
      _creating: false,
      zoom: localStorage.getItem('sessionZoom') || 'normal',

      // Workspace-changes state per tmux name. Populated by
      // _fetchWorkspaceStatus and consumed by ``wsStatus(s)`` /
      // ``hasWorkspaceChanges(s)`` so the session-card partial can
      // surface the same ⌥ indicator the page-mode header shows.
      _workspaceStatusByTmux: {},

      hasWorkspaceChanges(s) {
        var key = (s && (s.tmux_session || s.id)) || '';
        var ws = this._workspaceStatusByTmux[key];
        return !!(ws && ws.hasChanges);
      },
      workspaceStatusTooltip(s) {
        var key = (s && (s.tmux_session || s.id)) || '';
        var ws = this._workspaceStatusByTmux[key];
        if (!ws || !ws.hasChanges) return '';
        var bits = [];
        if (ws.commitsAhead > 0) {
          bits.push(ws.commitsAhead + ' commit' + (ws.commitsAhead === 1 ? '' : 's') + ' to review');
        }
        if (ws.dirtyCount > 0) {
          bits.push(ws.dirtyCount + ' dirty file' + (ws.dirtyCount === 1 ? '' : 's'));
        }
        return 'Workspace: ' + bits.join(', ') + ' — open Worktrees review';
      },
      workspaceStatusHref(s) {
        var key = (s && (s.tmux_session || s.id)) || '';
        return '/worktrees?session=' + encodeURIComponent(key);
      },

      // --- Per-session resource metrics (design d2250266 meta2 row) ---
      // Pushed over the shared SSE bus: the collector broadcasts its
      // latest samples on the 'resources' topic after each ~6s tick
      // (dedup'd server-side, last-value replayed on registration — same
      // contract as the 'worktrees' topic). Keyed by tmux name. The
      // sparkline ring buffer lives HERE, client-side: one
      // /api/resources?history=1 hydrate on init backfills it, then each
      // pushed sample is appended. Ended cards read the final persisted
      // footprint off the row itself (disk_bytes / disk_detail, written
      // by the collector's death-path measure).
      resources: {},
      _resourceTipOpen: null,   // tmux name whose disk tooltip is tapped open
      _diskRefreshing: {},      // tmux name → true while force-refresh runs
      _SPARK_SAMPLES: 100,      // client ring buffer cap (matches collector)

      // *machine*: whose map *rows* is -- '' this machine, else a machine
      // key (rows named name@machine). A map replaces that machine's
      // entries only, so this machine's pushes and another's never erase
      // each other.
      _applyResourceRows(rows, machine) {
        var next = window.resourcesOutside ? window.resourcesOutside(this.resources, machine) : {};
        for (var key in rows) {
          var r = rows[key];
          var prev = this.resources[key];
          var hist;
          if (r.history && r.history.length) {
            // REST hydrate: the server ring buffer is the base. It must WIN
            // over any prev entry — the SSE handler's cached replay fires
            // synchronously on registration, so by the time this fetch
            // returns, prev already exists with 1-2 points; preferring prev
            // here silently discarded the full history on every page load
            // (sparklines looked "reset" on fresh desktop loads while
            // long-open mobile pages kept their own buffer). Points that
            // arrived over SSE during the fetch are grafted on the end.
            hist = r.history.slice();
            if (prev && prev.history && prev.history.length) {
              var baseTs = hist[hist.length - 1][0];
              for (var i = 0; i < prev.history.length; i++) {
                if (prev.history[i][0] > baseTs) hist.push(prev.history[i]);
              }
            }
          } else {
            // SSE push: append the latest sample to the client-side ring.
            hist = (prev && prev.history) || [];
            if (r.sampled_at && r.cpu_pct != null) {
              var lastTs = hist.length ? hist[hist.length - 1][0] : 0;
              if (r.sampled_at > lastTs) {
                hist = hist.concat([[r.sampled_at, r.cpu_pct, r.mem_bytes]]);
              }
            }
          }
          if (hist.length > this._SPARK_SAMPLES) {
            hist = hist.slice(hist.length - this._SPARK_SAMPLES);
          }
          next[key] = Object.assign({}, r, { history: hist });
        }
        this.resources = next;
      },
      async _hydrateResources() {
        try {
          var res = await fetch('/api/resources?history=1');
          if (res.ok) {
            this._applyResourceRows((await res.json()).sessions || {});
          }
        } catch (e) { /* SSE pushes will populate from here */ }
        // Sessions elsewhere: each machine's history, from that machine.
        var self = this;
        (window.remoteResourceRows ? await window.remoteResourceRows() : []).forEach(function (m) {
          self._applyResourceRows(m.rows, m.machine);
        });
      },

      resourceFor(s) {
        var key = (s && (s.tmux_session || s.tmux_name || s.id)) || '';
        return this.resources[key] || null;
      },
      fmtBytes(n) {
        if (n == null || isNaN(n)) return '';
        if (n >= 1e9) return (n / 1e9).toFixed(n >= 1e10 ? 0 : 1) + 'GB';
        if (n >= 1e6) return (n / 1e6).toFixed(0) + 'MB';
        if (n >= 1e3) return (n / 1e3).toFixed(0) + 'KB';
        return n + 'B';
      },
      // The listed sessions together: how many, and what they use now. A
      // computer that reports nothing adds nothing; with no report at all, a dash.
      // The page shows shownTotals, so that a tap adds everything up once.
      shownTotals: {sessions: {}, cpu: {}, ram: {}, disk: {}},
      get totals() {
        var self = this, cpu = null, ram = null, disk = null, listed = this.activeInteractive;
        listed.forEach(function(s) {
          var r = self.resourceFor(s);
          if (!r) return;
          if (r.cpu_pct != null) cpu += r.cpu_pct / 100;
          if (r.mem_bytes != null) ram += r.mem_bytes;
          if (r.disk && r.disk.total != null) disk += r.disk.total;
        });
        function of(n, unit) { return {n: n, unit: unit, text: n + (unit ? ' ' + unit : '')}; }
        function short(n) { return n < 9.95 ? n.toFixed(1) : String(Math.round(n)); }
        function bytes(n) { return n == null ? of('\u2014', '') : n >= 999.5e9 ? of(short(n / 1e12), 'TB') : of(short(n / 1e9), 'GB'); }
        return {sessions: of(String(listed.length), ''), cpu: cpu == null ? of('\u2014', '') : of(short(cpu), 'cores'), ram: bytes(ram), disk: bytes(disk)};
      },
      cpuStr(s) {
        var r = this.resourceFor(s);
        return (r && r.cpu_pct != null) ? r.cpu_pct.toFixed(r.cpu_pct >= 10 ? 0 : 1) + '%' : '—';
      },
      ramStr(s) {
        var r = this.resourceFor(s);
        return window.sessionRamText(r, this.fmtBytes);
      },
      diskStr(s) {
        if (s.is_live) {
          var r = this.resourceFor(s);
          return (r && r.disk && r.disk.total != null) ? this.fmtBytes(r.disk.total) : '—';
        }
        return s.disk_bytes != null ? this.fmtBytes(s.disk_bytes) : '';
      },
      // Breakdown rows for the disk tooltip: [['Run dir','2.4MB'], ...].
      // Live cards read the collector's latest merged detail; ended cards
      // parse the persisted JSON. Component keys → operator labels.
      diskDetail(s) {
        var detail = null;
        if (s.is_live) {
          var r = this.resourceFor(s);
          detail = r && r.disk;
        } else if (s.disk_detail) {
          try { detail = JSON.parse(s.disk_detail); } catch (e) { detail = null; }
        }
        if (!detail || !detail.components) return [];
        // Design d2250266 order + vocabulary: Image / Worktree / Output.
        // (Image = the container's writable layer; Nested Docker = a
        // privileged session's inner /var/lib/docker; Output = the run dir
        // under agent-runs; Transcript = host-session JSONL.)
        var order = [['container_fs', 'Image'], ['nested_docker', 'Nested Docker'],
                     ['worktrees', 'Worktree'],
                     ['run_dir', 'Output'], ['jsonl', 'Transcript']];
        var rows = [];
        for (var i = 0; i < order.length; i++) {
          var k = order[i][0];
          if (detail.components[k] != null) {
            rows.push([order[i][1], this.fmtBytes(detail.components[k])]);
          }
        }
        rows.push(['Total', this.fmtBytes(detail.total)]);
        return rows;
      },
      resourceTipKey(s) {
        return (s && (s.tmux_session || s.tmux_name || s.id)) || '';
      },
      // "started → ended · duration" line for ended cards (design
      // d2250266) — replaces the ENDED footer column. Accepts epoch
      // seconds (session store rows) or ISO strings (recent DAO rows).
      _whenEpoch(v) {
        if (v == null || v === '') return 0;
        if (typeof v === 'number') return v > 1e12 ? v / 1000 : v;
        var t = Date.parse(v);
        return isNaN(t) ? 0 : t / 1000;
      },
      _whenFmt(epoch) {
        if (!epoch) return '';
        var d = new Date(epoch * 1000);
        function p(n) { return (n < 10 ? '0' : '') + n; }
        return d.getFullYear() + '-' + p(d.getMonth() + 1) + '-' + p(d.getDate())
          + ' ' + p(d.getHours()) + ':' + p(d.getMinutes());
      },
      _whenDur(secs) {
        if (secs < 90) return Math.round(secs) + 's';
        if (secs < 5400) return Math.round(secs / 60) + 'm';
        if (secs < 129600) return (secs / 3600).toFixed(1).replace(/\.0$/, '') + 'h';
        return (secs / 86400).toFixed(1).replace(/\.0$/, '') + 'd';
      },
      whenLine(s) {
        if (s.is_live) return '';
        var t0 = this._whenEpoch(s.created_at);
        var t1 = this._whenEpoch(s.ended_at || s.last_activity_at || s.last_activity);
        if (!t0 && !t1) return '';
        var out = (this._whenFmt(t0) || '—') + ' → ' + (this._whenFmt(t1) || '—');
        if (t0 && t1 && t1 > t0) out += ' · ' + this._whenDur(t1 - t0);
        return out;
      },
      toggleResourceTip(s) {
        var key = this.resourceTipKey(s);
        this._resourceTipOpen = this._resourceTipOpen === key ? null : key;
      },
      async refreshDisk(s) {
        var key = this.resourceTipKey(s);
        if (!key || this._diskRefreshing[key]) return;
        this._diskRefreshing[key] = true;
        try {
          var res = await fetch('/api/resources/' + encodeURIComponent(key) + '/refresh',
                                { method: 'POST' });
          if (res.ok) {
            var body = await res.json();
            if (this.resources[key]) {
              this.resources[key] = Object.assign({}, this.resources[key], { disk: body.disk });
            } else {
              this.resources[key] = { disk: body.disk };
            }
          }
        } catch (e) { /* transient — next poll repaints */ }
        this._diskRefreshing[key] = false;
      },
      // Dual CPU/RAM sparkline over the collector's history ring buffer.
      // Ported from design d2250266 v58 (Catmull-Rom smoothing, pulsing
      // endpoint), with scaling rules from operator review:
      // - y-range is floored (CPU 100 percentage points, RAM 500MB) so
      //   idle noise doesn't auto-scale into fake spikes;
      // - RAM is centered in its floored span so the (usually near-flat)
      //   blue line rides mid-height instead of hiding under the CPU line
      //   at the baseline;
      // - CPU samples under 1% are not drawn at all: an idle session shows
      //   no amber trace rather than a flat line along the bottom. The
      //   line breaks into segments around the gaps; isolated single
      //   active samples render as dots.
      sparkSvg(s) {
        var r = this.resourceFor(s);
        var hist = (r && r.history) || [];
        if (hist.length < 2) return '';
        var W = 180, H = 42, pad = 6;
        function scaled(data, minSpan, center) {
          data = data.filter(function (n) { return !isNaN(n); });
          if (data.length < 2) return null;
          var mn = Math.min.apply(null, data), mx = Math.max.apply(null, data);
          var sp = Math.max(mx - mn, minSpan || 1);
          var base = center ? mn - (sp - (mx - mn)) / 2 : mn;
          var n = data.length;
          return data.map(function (v, i) {
            return [pad + (i / (n - 1)) * (W - pad * 2),
                    H - pad - ((v - base) / sp) * (H - pad * 2), v];
          });
        }
        function path(points) {
          var d = 'M' + points[0][0].toFixed(1) + ' ' + points[0][1].toFixed(1);
          for (var i = 0; i < points.length - 1; i++) {
            var p0 = points[i - 1] || points[i], p1 = points[i],
                p2 = points[i + 1], p3 = points[i + 2] || p2;
            d += ' C' + (p1[0] + (p2[0] - p0[0]) / 6).toFixed(1) + ' ' + (p1[1] + (p2[1] - p0[1]) / 6).toFixed(1) +
                 ' ' + (p2[0] - (p3[0] - p1[0]) / 6).toFixed(1) + ' ' + (p2[1] - (p3[1] - p1[1]) / 6).toFixed(1) +
                 ' ' + p2[0].toFixed(1) + ' ' + p2[1].toFixed(1);
          }
          return d;
        }
        function stroke(points, color) {
          return '<path d="' + path(points) + '" fill="none" stroke="' + color + '" stroke-width="1.6" ' +
                 'stroke-linecap="round" stroke-linejoin="round" vector-effect="non-scaling-stroke"/>';
        }
        function pulse(pt, color) {
          return '<circle cx="' + pt[0].toFixed(1) + '" cy="' + pt[1].toFixed(1) + '" r="2.2" fill="' + color + '" vector-effect="non-scaling-stroke">' +
                 '<animate attributeName="opacity" values="1;0.5;1" dur="2.4s" repeatCount="indefinite"/></circle>';
        }
        // history rows are [ts, cpu_pct, mem_bytes]
        var out = '';
        var ram = scaled(hist.map(function (h) { return Number(h[2]); }), 500e6, true);
        if (ram) out += stroke(ram, '#60a5fa') + pulse(ram[ram.length - 1], '#60a5fa');
        var cpu = scaled(hist.map(function (h) { return Number(h[1]); }), 100, false);
        if (cpu) {
          var seg = [];
          for (var i = 0; i <= cpu.length; i++) {
            if (i < cpu.length && cpu[i][2] >= 1) { seg.push(cpu[i]); continue; }
            if (seg.length >= 2) out += stroke(seg, '#fbbf24');
            else if (seg.length === 1) out += '<circle cx="' + seg[0][0].toFixed(1) + '" cy="' + seg[0][1].toFixed(1) + '" r="1.6" fill="#fbbf24"/>';
            seg = [];
          }
          if (cpu[cpu.length - 1][2] >= 1) out += pulse(cpu[cpu.length - 1], '#fbbf24');
        }
        if (!out) return '';
        return '<svg class="sc-spark-svg" viewBox="0 0 ' + W + ' ' + H + '" preserveAspectRatio="none" aria-hidden="true">' + out + '</svg>';
      },
      // --- Workspace dropdown state (fetched from /api/projects) ---
      // orgGroups[i].org is a resolved identity object
      // {slug,name,color,favicon,initial,resolved} — the header renders a
      // glyph + name and inline-colors the text from org.color. The launch
      // menu consumes visibleOrgGroups so it follows the page-level org
      // filter without discarding the full fetched registry.
      projects: [],
      orgGroups: [],
      // 'loading' before the first answer, 'ready', 'away' (no answer: the
      // dashboard starts anew, or the network is gone), 'failed' (its own error).
      projectsState: 'loading',
      projectsError: '',

      get visibleOrgGroups() {
        var selectedOrg = this.selectedOrg || (this.launchOrgStrip ? this.effectiveLaunchOrg : '');
        if (!selectedOrg) return this.orgGroups;
        return this.orgGroups.filter(function(group) {
          return !!(group.org && group.org.slug === selectedOrg);
        });
      },

      // --- Launch menu org strip (design ae94e7fd rev 3) ---
      // Under All Orgs the menu lists one organization's workspaces at a
      // time: a strip of org glyphs (the chosen one expanded to its name)
      // replaces the per-group headers, so the menu no longer grows with
      // every org's catalog. A page-level org choice keeps today's single
      // group. The strip opens on the org of the most recently active
      // session, derived from live state rather than stored.
      launchOrg: '',
      launchStripAtEnd: true,

      get launchOrgStrip() {
        return !this.selectedOrg && this.orgGroups.length > 1;
      },

      get effectiveLaunchOrg() {
        var groups = this.orgGroups;
        var has = function(slug) { return groups.some(function(g) { return g.org && g.org.slug === slug; }); };
        if (this.launchOrg && has(this.launchOrg)) return this.launchOrg;
        var recent = this.interactive.slice().sort(function(a, b) {
          return (b.last_activity || 0) - (a.last_activity || 0);
        }).find(function(s) { return s.org && has(s.org.slug); });
        if (recent) return recent.org.slug;
        return groups.length ? groups[0].org.slug : '';
      },

      pickLaunchOrg(slug, focus) {
        this.launchOrg = slug;
        if (!focus) return;
        var self = this;
        this.$nextTick(function() {
          var tab = self.$root.querySelector('[data-testid="launch-org-tab-' + slug + '"]');
          if (tab) { tab.focus({preventScroll: true}); self._revealLaunchOrg(); }
        });
      },

      launchOrgKey(event) {
        var key = event.key;
        if (['ArrowLeft', 'ArrowRight', 'Home', 'End'].indexOf(key) === -1) return;
        event.preventDefault();
        var slugs = this.orgGroups.map(function(g) { return g.org.slug; });
        var i = slugs.indexOf(this.effectiveLaunchOrg);
        if (key === 'Home') i = 0;
        else if (key === 'End') i = slugs.length - 1;
        else i = (i + (key === 'ArrowRight' ? 1 : -1) + slugs.length) % slugs.length;
        this.pickLaunchOrg(slugs[i], true);
      },

      // Keep the chosen tab in view and the overflow fade honest.
      _revealLaunchOrg() {
        var strip = this.$root.querySelector('[data-testid="launch-org-strip-scroll"]');
        if (!strip) return;
        var tab = strip.querySelector('[aria-selected="true"]');
        if (tab && (tab.offsetLeft < strip.scrollLeft || tab.offsetLeft + tab.offsetWidth > strip.scrollLeft + strip.clientWidth)) {
          strip.scrollLeft = Math.max(0, tab.offsetLeft - (strip.clientWidth - tab.offsetWidth) / 2);
        }
        this._launchStripEdge(strip);
      },

      _launchStripEdge(strip) {
        this.launchStripAtEnd = strip.scrollLeft + strip.clientWidth >= strip.scrollWidth - 2;
      },

      // --- On-screen search (header search box, bound while on /sessions) ---
      // Typing narrows Launching + Active + Recent to cards whose visible
      // metadata contains every query token. Enter upgrades the same query
      // to a transcript search: /api/search restricted to the graph source
      // ids of the cards on screen (``source_ids=``), and a card then also
      // matches when its transcript hit. Cards render unchanged — this is
      // a filter, not a results view; the /search page shows the excerpts.
      searchQuery: '',
      searchFts: { query: '', ids: {}, pending: false, error: '', count: 0 },

      _searchTokens() {
        return this.searchQuery.toLowerCase().split(/\s+/).filter(Boolean);
      },

      _searchHaystack(s) {
        var org = s.org && typeof s.org === 'object'
          ? [s.org.slug, s.org.name]
          : [s.org];
        var parts = [
          s.label, s.tmux_session, s.session_id, s.project, s.role, s.latest,
          s.bead_id, s.harness, s.model, s.session_type,
        ].concat(Array.isArray(s.topics) ? s.topics : [], org);
        return parts.filter(function(v) { return v != null && v !== ''; })
          .join('\n').toLowerCase();
      },

      _matchesSearch(s) {
        var tokens = this._searchTokens();
        if (tokens.length === 0) return true;
        var fts = this.searchFts;
        if (fts.query === this.searchQuery) {
          var sid = s.graph_source_id || s.id;
          if (sid && fts.ids[sid]) return true;
        }
        var hay = this._searchHaystack(s);
        for (var i = 0; i < tokens.length; i++) {
          if (hay.indexOf(tokens[i]) === -1) return false;
        }
        return true;
      },

      get searchActive() {
        return this._searchTokens().length > 0;
      },

      // Cards eligible for the transcript search: everything the org /
      // type / since filters leave on screen, BEFORE the search narrows it.
      _searchableSourceIds() {
        var self = this;
        var ids = [];
        var seen = {};
        function add(id) {
          if (id && !seen[id]) { seen[id] = true; ids.push(id); }
        }
        this.interactive.forEach(function(s) {
          if (self._matchesOrg(s) && self._matchesMachine(s)) add(s.graph_source_id);
        });
        this._recentBase().forEach(function(s) { add(s.id); });
        return ids;
      },

      setSearchQuery(value) {
        var next = String(value || '').trim();
        if (next === this.searchQuery) return;
        this.searchQuery = next;
        // Transcript hits belong to the query that produced them; a new
        // query (or none) starts from a clean, non-pending state.
        this.searchFts = { query: '', ids: {}, pending: false, error: '', count: 0 };
      },

      clearSearch() {
        var gs = document.getElementById('global-search');
        if (gs) gs.value = '';
        this.setSearchQuery('');
      },

      async runTranscriptSearch() {
        var q = this.searchQuery;
        if (!q) return;
        var ids = this._searchableSourceIds();
        if (ids.length === 0) {
          this.searchFts = { query: q, ids: {}, pending: false, error: '', count: 0 };
          return;
        }
        this.searchFts = { query: q, ids: {}, pending: true, error: '', count: 0 };
        var url = '/api/search?q=' + encodeURIComponent(q)
          + '&group=1&limit=' + ids.length
          + '&source_ids=' + encodeURIComponent(ids.join(','));
        try {
          var res = await fetch(url);
          if (!res.ok) throw new Error('search failed (' + res.status + ')');
          var rows = await res.json();
          if (this.searchQuery !== q) return;  // superseded while in flight
          var hits = {};
          var count = 0;
          (Array.isArray(rows) ? rows : []).forEach(function(r) {
            var sid = r && (r.source_id || r.id);
            if (sid && !hits[sid]) { hits[sid] = true; count += 1; }
          });
          this.searchFts = { query: q, ids: hits, pending: false, error: '', count: count };
        } catch (err) {
          if (this.searchQuery !== q) return;
          this.searchFts = {
            query: q, ids: {}, pending: false,
            error: (err && err.message) || 'search failed', count: 0,
          };
        }
      },

      get searchSummary() {
        var visible = this.launching.length + this.activeInteractive.length + this.filtered.length;
        var fts = this.searchFts;
        var text = visible + (visible === 1 ? ' session' : ' sessions');
        if (fts.query !== this.searchQuery) return text + ' · Enter searches transcripts';
        if (fts.pending) return text + ' · searching transcripts…';
        if (fts.error) return text + ' · transcript search failed';
        return text + ' · ' + fts.count + (fts.count === 1 ? ' transcript hit' : ' transcript hits');
      },

      // --- Org filter (toolbar dropdown, between zoom + launch button) ---
      // '' means "All orgs" (default). Filters both the Active and Recent
      // sections by comparing against the resolved s.org.slug already
      // present on every session row (see _updateFromStore / history snapshot).
      selectedOrg: localStorage.getItem('sessionsOrgFilter') || '',
      orgFilterList: [],
      orgFilterOpen: false,
      // The person's own organization has a second step: its host terminals alone.
      orgHosts: localStorage.getItem('sessionsOrgHosts') === '1',

      async _fetchOrgFilterList() {
        try {
          const data = await fetch('/api/orgs').then(r => r.ok ? r.json() : { orgs: [] });
          this.orgFilterList = (data.orgs || []).map(function(e) {
            var org = (e && e.org) || {};
            var ident = (e && e.identity_resolved) || {};
            var slug = org.slug || ident.slug || '';
            return {
              slug: slug,
              name: ident.name || slug,
              color: ident.color || '#4b5563',
              favicon: ident.favicon || null,
              initial: ident.initial || (slug ? slug[0].toUpperCase() : '?'),
              personal: org.type === 'personal',
            };
          }).filter(function(o) { return o.slug; })
            .sort(function(a, b) { return b.personal - a.personal; });      // one's own first, the others as they came
        } catch (e) {
          console.warn('[sessionsPage] orgs fetch error', e);
          this.orgFilterList = [];
        }
      },

      get orgFilterPicked() {
        var self = this;
        if (!this.selectedOrg) return null;
        return (this.orgFilterList || []).find(function(o) { return o.slug === self.selectedOrg; }) || null;
      },

      pickOrgFilter(slug) {
        this.orgFilterOpen = false;
        slug = slug || '';
        this._showHosts(false);
        if (slug === this.selectedOrg) return;
        this.selectedOrg = slug;
        localStorage.setItem('sessionsOrgFilter', slug);
      },
      _showHosts(on) {
        if (on === this.orgHosts) return;
        this.orgHosts = on;
        localStorage.setItem('sessionsOrgHosts', on ? '1' : '');
      },
      // A tap on a letter: its sessions, and all again. One's own has the host terminals between.
      tapOrg(o) {
        if (o.slug !== this.selectedOrg) this.pickOrgFilter(o.slug);
        else if (o.personal && !this.orgHosts) this._showHosts(true);
        else this.pickOrgFilter('');
      },

      _matchesOrg(s) {
        if (!this.selectedOrg) return true;
        return !!(s.org && s.org.slug === this.selectedOrg) && (!this.orgHosts || _isHostTerminal(s));
      },

      // --- Machine filter (toolbar dropdown, between org + launch) ---
      // '' means "All Machines". The options are exactly the machines with
      // a live session right now (a session on this machine has no
      // s.machine; a fleet peer's carries its label). A choice whose
      // machine has gone quiet falls back to All rather than showing an
      // empty list. Not persisted: it is a view of what is running now.
      selectedMachine: '',

      get machineFilterList() {
        var counts = {}, keys = [];
        this.interactive.forEach(function(s) {
          if (!s.is_live) return;
          var key = s.machine || LOCAL_MACHINE_KEY;
          if (!counts[key]) { counts[key] = 0; keys.push(key); }
          counts[key]++;
        });
        var here = this._localMachineLabel() || 'This machine';
        keys.sort(function(a, b) {
          if (a === LOCAL_MACHINE_KEY) return -1;
          if (b === LOCAL_MACHINE_KEY) return 1;
          return a.localeCompare(b);
        });
        return keys.map(function(key) {
          var name = key === LOCAL_MACHINE_KEY ? here : key;
          var live = counts[key] + (counts[key] === 1 ? ' live session' : ' live sessions');
          return {
            slug: key, name: name, initial: name,
            color: typeof window.machineColor === 'function' ? window.machineColor(name) : '#64748b',
            detail: key === LOCAL_MACHINE_KEY ? 'This machine \u00b7 ' + live : live,
          };
        });
      },

      get effectiveMachine() {
        var m = this.selectedMachine;
        if (!m) return '';
        return this.machineFilterList.some(function(o) { return o.slug === m; }) ? m : '';
      },

      pickMachineFilter(key) {
        this.selectedMachine = key || '';
      },

      // Launching tiles and failed launches always show: a ghost or failed
      // launch on a machine with nothing live has no option to reveal it
      // under, and those are exactly the rows the operator must see
      // (auto-vd18w).
      _machineFilterExempt(s) {
        if (this._isLaunching(s)) return true;
        var L = window.Autonomy && window.Autonomy.lifecycle;
        return !!(L && L.lifecycleState(s) === 'setup_failed');
      },

      _matchesMachine(s) {
        var m = this.effectiveMachine;
        if (!m || this._machineFilterExempt(s)) return true;
        return m === LOCAL_MACHINE_KEY ? !s.machine : s.machine === m;
      },

      // --- Other members' sessions (GET /api/sessions/members) ---
      // Listed below one's own and never opened. They stay out of the
      // sessions store: counts, the board and the menus are about the
      // operator's own.
      memberSessions: [],
      memberSessionTapped: '',

      loadMemberSessions() {
        var self = this;
        return fetch('/api/sessions/members', { credentials: 'same-origin' })
          .then(function(r) { if (!r.ok) throw new Error(r.status); return r.json(); })
          .then(function(b) { self.memberSessions = b.sessions || []; })
          .catch(function() {});   // the last list stays
      },

      // The page's filters: an organization, and the search. A machine
      // choice names one of the operator's own, so none of these run there.
      get shownMemberSessions() {
        var self = this, tokens = this._searchTokens();
        if (this.effectiveMachine) return [];
        return this.memberSessions.filter(function(m) {
          if (self.selectedOrg && m.org !== self.selectedOrg) return false;
          var hay = [m.label, self.memberName(m), m.harness, m.org].join('\n').toLowerCase();
          return tokens.every(function(t) { return hay.indexOf(t) !== -1; });
        });
      },

      memberName(m) { return m.member || 'another member'; },

      memberTitle(m) {
        if (m.label) return m.label;
        if (!m.started_at) return 'A session without a title';
        // The day as the front page says it: none for today, yesterday, 1 January.
        var at = new Date(m.started_at * 1000), before = new Date();
        before.setDate(before.getDate() - 1);
        var day = at.toDateString() === new Date().toDateString() ? ''
          : at.toDateString() === before.toDateString() ? 'yesterday, '
          : at.toLocaleDateString('en-GB', { day: 'numeric', month: 'long' }) + ', ';
        return 'A session from ' + day + at.toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' });
      },

      memberLine(m) {
        var name = this.memberName(m), orgs = {};
        this.memberSessions.forEach(function(o) { orgs[o.org] = true; });
        var org = (this.orgFilterList || []).find(function(o) { return o.slug === m.org; });
        return [
          name.charAt(0).toUpperCase() + name.slice(1),
          Object.keys(orgs).length > 1 ? (org && org.name) || m.org : '',
          { claude: 'Claude', codex: 'Codex', grok: 'Grok' }[m.harness] || '',
          !m.reachable ? (m.member ? m.member + "'s" : 'Their') + " computer can't be reached"
            : { LAUNCHING: 'starting', STOPPING: 'stopping' }[m.state] || 'running',
        ].filter(Boolean).join(' \u00b7 ');
      },

      memberSentence(m) {
        return 'This is ' + this.memberName(m) + "'s session. You see its title and whether it's running, nothing more.";
      },

      // --- Card helper methods (referenced by session-card.html partial) ---
      borderCls: _borderCls,
      typeBadge: _typeBadge,
      typeCls: _typeCls,
      turnsStr: _turnsStr,
      ctxStr: _ctxStr,
      idleStr: _idleStr,
      ctxWarn: _ctxWarn,
      recencyColor: _recencyColor,
      endedOrIdleLabel: _endedOrIdleLabel,
      endedOrIdleValue: _endedOrIdleValue,
      showTmuxColumn: _showTmuxColumn,

      // --- Active Sessions: client-side sort mode ---
      // Options match the dropdown-toggle partial contract: [{k, l}, ...]
      activeSortOptions: [
        {k: 'lastActivity', l: 'Recent Activity'},
        {k: 'recentInput',  l: 'Recent Input'},
        {k: 'idle',         l: 'Longest Idle'},
        {k: 'turns',        l: 'Most Turns'},
        {k: 'ctx',          l: 'Most Context'},
      ],
      activeSort: (function() {
        var saved = localStorage.getItem('sessionsActiveSort');
        var allowed = ['lastActivity', 'recentInput', 'idle', 'turns', 'ctx'];
        return allowed.indexOf(saved) !== -1 ? saved : 'lastActivity';
      })(),
      activeSortDirection: localStorage.getItem('sessionsActiveSortDirection') === 'asc' ? 'asc' : 'desc',
      // The kinds the button beside the sort can list alone. Active: its model works
      // now, as the pulsing dot of its card says. Working: also what was active in the
      // last 15 minutes. Idle: every other one.
      // Closing: marked to be closed (close_after, set by the review of sessions,
      // graph://5456cc84-58d). The choice is there only while a session is marked.
      get kindOptions() {
        var self = this;
        return [
          {k: 'all',     l: 'All'},
          {k: 'active',  l: 'Active'},
          {k: 'working', l: 'Working'},
          {k: 'idle',    l: 'Idle'},
          {k: 'closing', l: 'Closing'},
        ].filter(function(o) {
          return o.k !== 'closing' || self.kind === 'closing' || self.interactive.some(function(s) { return self._isOfKind(s, 'closing'); });
        });
      },
      // How many a choice would list, with the other filters as they are.
      kindCount(kind) {
        var self = this;
        return this.interactive.filter(function(s) { return self._isListed(s) && self._isOfKind(s, kind); }).length;
      },
      // The sheet behind the word Sessions.
      viewOpen: false,
      // Organizations that lie outside the row, to the left and to the right.
      orgsMore: {left: false, right: false},
      orgsEdges() {
        var row = this.$refs.orgs;
        if (!row) return;
        // When not all fit, they stand as far apart as makes the last one show by half.
        var room = row.clientWidth / 44, whole = Math.max(1, Math.floor(room - 0.5));
        row.style.setProperty('--org-step', (this.orgFilterList.length > room ? row.clientWidth / (whole + 0.5) : 44) + 'px');
        var left = row.scrollLeft > 2, right = row.scrollLeft + row.clientWidth < row.scrollWidth - 2;
        if (left !== this.orgsMore.left || right !== this.orgsMore.right) this.orgsMore = {left: left, right: right};
      },
      // A remembered organization that is not in the row any more would filter unseen.
      get lostOrg() {
        return this.selectedOrg && !this.loading && !this.orgFilterPicked ? this.selectedOrg : '';
      },
      get machineName() {
        var m = this.effectiveMachine;
        return m ? this.machineFilterList.find(function(o) { return o.slug === m; }).name : '';
      },
      kind: _shownKind,
      kindNow: Date.now() / 1000,
      get kindLabel() {
        var kind = this.kind;
        return this.kindOptions.find(function(o) { return o.k === kind; }).l;
      },
      showKind(kind) {
        this.kind = _shownKind = kind;
        this.kindNow = Date.now() / 1000;
      },
      _isOfKind(s, kind) {
        if (kind === 'all') return true;
        var active = !!s.is_live && (s.attention || s.activity_state || 'idle') !== 'idle';
        if (kind === 'active') return active;
        if (kind === 'closing') return !!s.close_after && !active;
        var working = active || this.kindNow - (s.last_activity || 0) <= WORKING_SECONDS;
        return kind === 'working' ? working : !working;
      },
      // By every filter but the kind.
      _isListed(s) {
        return !this._isLaunching(s) && this._matchesOrg(s) && this._matchesMachine(s) && this._matchesSearch(s);
      },
      _activeOrder: [],
      _activeOrderReady: false,
      _activeOrderNeedsInitialData: true,
      // Snapshot of the cards currently rendered in Launching. It lets the
      // frozen Active order distinguish a launch completion (insert at the
      // top) from an unrelated membership arrival (append without disturbing
      // the cards the operator is already scanning).
      _launchingSessionIds: {},

      // Booting sessions: optimistic pending tiles + any live session the
      // lifecycle derivation still marks as starting up (startupVisible).
      // Rendered in a dedicated "Launching" section pinned to the top of
      // the list, newest-first, so a booting session is always reachable
      // regardless of the Active sort (turns/idle/ctx).
      _isLaunching(s) {
        if (s._launching) return true;
        var L = window.Autonomy && window.Autonomy.lifecycle;
        if (!L) return false;
        // Closing is not launching: a STOPPING session (stopping/cleaning
        // chip) must stay in the Active grid on its way down, not jump into
        // the Launching section (startupVisible is the card-strip gate and
        // is true for any non-ready/non-dead state, including teardown).
        var key = L.lifecycleState(s);
        if (key === 'stopping' || key === 'cleaning') return false;
        return !!L.startupVisible(s);
      },
      get launching() {
        var self = this;
        var arr = this.interactive.filter(function(s) {
          return self._isLaunching(s) && self._matchesOrg(s) && self._matchesMachine(s) && self._matchesSearch(s);
        });
        arr.sort(function(a, b) { return (b.created_at || 0) - (a.created_at || 0); });
        return arr;
      },
      isShown(s) {
        return this._isListed(s) && this._isOfKind(s, this.kind);
      },
      get activeInteractive() {
        var self = this;
        return this.interactive.filter(function(s) { return self.isShown(s); });
      },

      _currentLaunchingSessionIds() {
        var self = this;
        var ids = {};
        for (var i = 0; i < this.interactive.length; i++) {
          var session = this.interactive[i];
          if (self._isLaunching(session)) ids[session.session_id] = true;
        }
        return ids;
      },

      get sortedInteractive() {
        return this._inOrder(this.activeInteractive.slice());
      },
      // The cards on the page. A filter hides cards and never takes them away:
      // to build a hundred of them again takes half a second (.is-away).
      get cards() {
        var self = this;
        return this._inOrder(this.interactive.filter(function(s) { return !self._isLaunching(s); }));
      },
      _inOrder(arr) {
        if (!this._activeOrderReady) return arr;
        var positions = {};
        for (var i = 0; i < this._activeOrder.length; i++) {
          positions[this._activeOrder[i]] = i;
        }
        arr.sort(function(a, b) {
          var ai = positions[a.session_id];
          var bi = positions[b.session_id];
          if (ai === undefined) ai = Number.MAX_SAFE_INTEGER;
          if (bi === undefined) bi = Number.MAX_SAFE_INTEGER;
          return ai - bi;
        });
        return arr;
      },

      _activeSortMetric(s) {
        switch (this.activeSort) {
          case 'recentInput':
            // Never-contacted sessions are oldest: first in ascending order,
            // last in descending order.
            return s.last_input_at || -Infinity;
          case 'idle':
            // Negating activity makes an older timestamp the larger metric,
            // so the default descending direction still means Longest Idle.
            return -(s.last_activity || s.created_at || 0);
          case 'turns':
            return s.entry_count || 0;
          case 'ctx':
            return s.context_tokens || 0;
          case 'lastActivity':
          default:
            return s.last_activity || -Infinity;
        }
      },

      _orderNow() {
        var self = this;
        var arr = this.interactive.filter(function(s) { return !self._isLaunching(s); });
        var prior = {};
        for (var i = 0; i < this._activeOrder.length; i++) prior[this._activeOrder[i]] = i;
        var direction = this.activeSortDirection === 'asc' ? 1 : -1;
        arr.sort(function(a, b) {
          var av = self._activeSortMetric(a);
          var bv = self._activeSortMetric(b);
          if (av < bv) return -1 * direction;
          if (av > bv) return 1 * direction;
          var ai = prior[a.session_id];
          var bi = prior[b.session_id];
          if (ai !== undefined || bi !== undefined) {
            if (ai === undefined) ai = Number.MAX_SAFE_INTEGER;
            if (bi === undefined) bi = Number.MAX_SAFE_INTEGER;
            return ai - bi;
          }
          return (b.created_at || 0) - (a.created_at || 0);
        });
        return arr.map(function(s) { return s.session_id; });
      },

      refreshActiveOrder() {
        this._activeOrder = this._orderNow();
        this._launchingSessionIds = this._currentLaunchingSessionIds();
        this._activeOrderReady = true;
        if (this._activeOrder.length > 0) this._activeOrderNeedsInitialData = false;
      },

      // The list never moves by itself. This says that it would.
      get orderStale() {
        if (!this._activeOrderReady) return false;
        var now = this._orderNow(), shown = this._activeOrder;
        return now.some(function(id, i) { return id !== shown[i]; });
      },
      sortAnew() {
        this._updateFromStore();
        this.refreshActiveOrder();
      },
      // The chosen sort again turns it around; another one begins at its top.
      pickActiveSort(key) {
        if (key === this.activeSort) { this.toggleActiveSortDirection(); return; }
        this.activeSortDirection = 'desc';
        localStorage.setItem('sessionsActiveSortDirection', 'desc');
        this.activeSort = key;
      },

      _reconcileActiveOrder() {
        if (!this._activeOrderReady) return;
        var self = this;
        var active = this.interactive.filter(function(s) { return !self._isLaunching(s); });
        var current = {};
        for (var i = 0; i < active.length; i++) current[active[i].session_id] = true;
        var next = this._activeOrder.filter(function(id) { return !!current[id]; });
        var seen = {};
        for (var j = 0; j < next.length; j++) seen[next[j]] = true;
        var promoted = [];
        var appended = [];
        // Membership changes are allowed to appear immediately, but never
        // disturb the relative positions of cards the operator is watching.
        // A card the operator just watched finish Launching is the one
        // intentional exception: carry it across the section boundary at the
        // top, where it was already visually anchored.
        for (var k = 0; k < active.length; k++) {
          var id = active[k].session_id;
          if (!seen[id]) {
            if (this._launchingSessionIds[id]) promoted.push(id);
            else appended.push(id);
          }
        }
        next = promoted.concat(next, appended);
        this._launchingSessionIds = this._currentLaunchingSessionIds();
        var changed = next.length !== this._activeOrder.length;
        for (var n = 0; !changed && n < next.length; n++) {
          if (next[n] !== this._activeOrder[n]) changed = true;
        }
        if (changed) this._activeOrder = next;
      },

      toggleActiveSortDirection() {
        this.activeSortDirection = this.activeSortDirection === 'desc' ? 'asc' : 'desc';
        localStorage.setItem('sessionsActiveSortDirection', this.activeSortDirection);
        this._updateFromStore();
        this.refreshActiveOrder();
      },

      activeSortDirectionTitle() {
        return this.activeSortDirection === 'desc'
          ? 'Descending order. Tap for ascending.'
          : 'Ascending order. Tap for descending.';
      },

      // --- Recent Sessions: filter + resume state ---
      recentFilter: localStorage.getItem('recentSessionFilter') || 'all',
      filterOptions: [
        {key: 'all', label: 'All'},
        {key: 'interactive', label: 'Interactive'},
        {key: 'dispatch', label: 'Dispatch'},
        {key: 'librarian', label: 'Librarian'},
      ],
      // --- Recent Sessions: sort + since (per design acb2829b-4fc0 rev b39626f2) ---
      recentSortOptions: [
        {k: 'lastActivity', l: 'End time'},
        {k: 'created',      l: 'Start time'},
        {k: 'turns',        l: 'Most Turns'},
        {k: 'ctx',          l: 'Most Context'},
        {k: 'duration',     l: 'Duration'},
      ],
      recentSinceOptions: [
        {k: '6h',  l: '6 hours'},
        {k: '1d',  l: '1 day'},
        {k: '1w',  l: '1 week'},
        {k: 'all', l: 'All time'},
      ],
      recentSort: (function() {
        var saved = localStorage.getItem('recentSort');
        var allowed = ['lastActivity', 'created', 'turns', 'ctx', 'duration'];
        return allowed.indexOf(saved) !== -1 ? saved : 'lastActivity';
      })(),
      recentSince: (function() {
        var saved = localStorage.getItem('recentSince');
        var allowed = ['6h', '1d', '1w', 'all'];
        return allowed.indexOf(saved) !== -1 ? saved : '1d';
      })(),
      resuming: {},
      resumeError: {},
      resumed: {},

      setRecentFilter(f) {
        if (this.recentFilter === f) return;
        this.recentFilter = f;
        localStorage.setItem('recentSessionFilter', f);
      },

      // Recent rows after the type chip + org filter, before the search and
      // the Since window. Shared by ``filtered`` and the transcript search.
      _recentBase() {
        var self = this;
        var base = this.recentFilter === 'all'
          ? this.recent
          : this.recent.filter(function(s) { return self._matchesFilter(s, self.recentFilter); });
        return base.filter(function(s) { return self._matchesOrg(s) && self._matchesMachine(s); });
      },

      get filtered() {
        var self = this;
        var base = this._recentBase().filter(function(s) { return self._matchesSearch(s); });
        var windowed = base.filter(function(s) { return self._matchesRecentSince(s); });
        // A selected organization is guaranteed its 10 most-recent sessions
        // regardless of the Since window. The server ships an age-independent
        // ten-row floor per org for exactly this (dao/sessions.py
        // include_org_floor); letting the Since projection hide those rows is
        // how a quiet org rendered an empty Recent list (2026-08-30).
        if (this.selectedOrg && windowed.length < RECENT_ORG_FLOOR && base.length > windowed.length) {
          var haveIds = {};
          windowed.forEach(function(s) { haveIds[s.id] = true; });
          var backfill = base
            .filter(function(s) { return !haveIds[s.id]; })
            .sort(function(a, b) {
              // Most-recent first, mirroring the server floor's contract —
              // the floor is "the org's newest N", not "top N by view sort".
              return self._recentEpoch(b.last_activity_at || b.created_at || b.last_activity)
                - self._recentEpoch(a.last_activity_at || a.created_at || a.last_activity);
            })
            .slice(0, RECENT_ORG_FLOOR - windowed.length);
          windowed = windowed.concat(backfill);
        }
        return this._capAndSortRecent(windowed);
      },

      // The ended sessions follow a moment later, so that a tap is answered first.
      recentCards: [],
      _recentCardsTimer: null,
      showRecentCards(rows) {
        var self = this;
        clearTimeout(this._recentCardsTimer);
        this._recentCardsTimer = setTimeout(function() { self.recentCards = rows; }, 50);
      },

      _recentEpoch(value) {
        if (value == null || value === '') return 0;
        if (typeof value === 'number') return value > 1e12 ? value / 1000 : value;
        var parsed = Date.parse(value);
        return isNaN(parsed) ? 0 : parsed / 1000;
      },
      _matchesRecentSince(s) {
        if (this.recentSince === 'all') return true;
        var seconds = { '6h': 6 * 3600, '1d': 24 * 3600, '1w': 7 * 24 * 3600 }[this.recentSince] || 0;
        return this._recentEpoch(s.last_activity_at || s.created_at || s.last_activity) >= (Date.now() / 1000) - seconds;
      },
      _recentSortValue(s) {
        if (this.recentSort === 'created') return this._recentEpoch(s.created_at);
        if (this.recentSort === 'turns') return Number(s.entry_count) || 0;
        if (this.recentSort === 'ctx') return Number(s.context_tokens) || 0;
        if (this.recentSort === 'duration') {
          return this._recentEpoch(s.ended_at || s.last_activity_at || s.last_activity) - this._recentEpoch(s.created_at);
        }
        return this._recentEpoch(s.last_activity_at || s.last_activity || s.created_at);
      },
      _capAndSortRecent(rows) {
        var self = this;
        var sorted = rows.slice().sort(function(a, b) { return self._recentSortValue(b) - self._recentSortValue(a); });
        if (this.recentFilter !== 'all') return sorted.slice(0, 50);
        var quotas = { interactive: 20, dispatch: 10, librarian: 10 };
        var counts = { interactive: 0, dispatch: 0, librarian: 0 };
        return sorted.filter(function(row) {
          var group = _rowGroup(row);
          if (counts[group] >= quotas[group]) return false;
          counts[group] += 1;
          return true;
        });
      },

      _matchesFilter(s, f) {
        if (f === 'dispatch' || f === 'librarian') return _rowGroup(s) === f;
        return _rowGroup(s) === 'interactive';
      },

      // Empty-state sentence naming the filters that actually hid the rows.
      // Never interpolate the raw chip key: recentFilter === 'all' rendered
      // the literal text "No all sessions" (2026-08-30).
      recentEmptyMessage() {
        var chip = this.recentFilter !== 'all' ? this.recentFilter + ' ' : '';
        var org = '';
        if (this.selectedOrg) {
          var picked = this.orgFilterPicked;
          org = ' for ' + ((picked && picked.name) || this.selectedOrg);
        }
        var since = {
          '6h': ' in the last 6 hours',
          '1d': ' in the last day',
          '1w': ' in the last week',
        }[this.recentSince] || '';
        var query = this.searchActive ? ' matching \u201c' + this.searchQuery + '\u201d' : '';
        return 'No ' + chip + (this.orgHosts ? 'host terminals' : 'sessions') + query + org + since;
      },

      activeEmptyMessage() {
        var what = this.orgHosts ? ' host terminals' : ' sessions';
        var none = 'No ' + (this.kind === 'all' ? 'active' : this.kindLabel.toLowerCase()) + what;
        if (!this.searchActive) return none;
        return none + ' matching \u201c' + this.searchQuery + '\u201d';
      },

      async resumeSession(s, $event) {
        $event.preventDefault();
        $event.stopPropagation();
        if (this.resuming[s.id]) return;
        this.resuming[s.id] = true;
        this.resumeError[s.id] = '';

        // ── Optimistic UI: move card from Recent → Active ──
        var recentIdx = _removeRecentHistoryRow(s);

        // Placeholder key — will be replaced by real tmux_name from API
        var placeholderKey = 'resume-' + s.id.slice(0, 8);
        var store = window.getSessionStore(placeholderKey);
        store.isLive = false;    // gray dot until monitor picks it up
        store._resuming = true;  // bypass isLive filter in _updateFromStore
        store.label = s.label || '';
        // Map DAO session_type → store sessionType that appears in active grid
        var typeMap = {dispatch: 'container', librarian: 'container', interactive: 'host'};
        store.sessionType = typeMap[s.session_type] || 'container';
        store.project = (s.project || '').replace(/^\[|\]$/g, '');
        store.entries = [];
        store.entryCount = 0;
        store.contextTokens = 0;
        store.startedAt = Date.now() / 1000;

        try {
          var res = await fetch('/api/session/resume', {
            method: 'POST',
            headers: {'Content-Type': 'application/json'},
            body: JSON.stringify({source_id: s.id}),
          });
          if (!res.ok) {
            var err = await res.json().catch(function() { return {}; });
            throw new Error(err.error || 'Resume failed');
          }
          var data = await res.json();
          this.resuming[s.id] = false;
          this.resumed[s.id] = true;

          // API returns real tmux_name — migrate store if different from placeholder
          var realKey = data.tmux_name || placeholderKey;
          if (realKey !== placeholderKey) {
            var realStore = window.getSessionStore(realKey);
            realStore.isLive = false;
            realStore._resuming = true;
            realStore.label = data.label || s.label || '';
            realStore.sessionType = store.sessionType;
            realStore.project = store.project;
            realStore.startedAt = store.startedAt;
            // Remove placeholder
            delete Alpine.store('sessions')[placeholderKey];
          }
        } catch (e) {
          this.resuming[s.id] = false;
          this.resumeError[s.id] = e.message || 'Failed';

          // ── Rollback: remove from store, re-insert into recent ──
          delete Alpine.store('sessions')[placeholderKey];
          _restoreRecentHistoryRow(s, recentIdx);

          var self = this;
          setTimeout(function() { self.resumeError[s.id] = ''; }, 3000);
        }
      },

      setZoom(level) {
        this.zoom = level;
        localStorage.setItem('sessionZoom', level);
        document.body.classList.remove('zoom-compact', 'zoom-normal', 'zoom-expanded');
        document.body.classList.add('zoom-' + level);
      },
      _scheduleStoreSync() {
        if (this._storeSyncQueued) return;
        this._storeSyncQueued = true;
        var self = this;
        var raf = window.requestAnimationFrame || function(cb) { return setTimeout(cb, 0); };
        raf(function() {
          self._storeSyncQueued = false;
          self._updateFromStore();
        });
      },
      init() {
        this.$watch('activeSort', (v) => {
          localStorage.setItem('sessionsActiveSort', v);
          this._updateFromStore();
          this.refreshActiveOrder();
        });
        this.$watch('recentSort', (v) => {
          localStorage.setItem('recentSort', v);
        });
        this.$watch('recentSince', (v) => {
          localStorage.setItem('recentSince', v);
        });

        // Ensure global SSE handlers are registered
        window.ensureSessionMessages();

        // Build session list from the shared session store.
        this._updateFromStore();
        this.refreshActiveOrder();
        var self = this;

        // Bind the shell's header search box (same pattern as the beads
        // page): input narrows the lists, Enter (relayed by app.js as
        // ``global-search:enter``) runs the transcript search.
        var gs = document.getElementById('global-search');
        this.setSearchQuery(gs ? gs.value : '');
        this._onSearchInput = function() {
          clearTimeout(self._searchTimer);
          self._searchTimer = setTimeout(function() {
            var el = document.getElementById('global-search');
            self.setSearchQuery(el ? el.value : '');
          }, 200);
        };
        if (gs) gs.addEventListener('input', this._onSearchInput);
        this._onSearchEnter = function(e) {
          clearTimeout(self._searchTimer);
          var value = e && e.detail && e.detail.value != null ? e.detail.value : (gs ? gs.value : '');
          self.setSearchQuery(value);
          self.runTranscriptSearch();
        };
        window.addEventListener('global-search:enter', this._onSearchEnter);
        this._onStoreChanged = function() { self._scheduleStoreSync(); };
        window.addEventListener('sessions:store-changed', this._onStoreChanged);

        // Desktop remounts this component when Sessions is entered; mobile
        // preserves it behind the session-view overlay. Refresh at the shared
        // foreground signal so both navigation models produce a fresh order
        // before the operator starts scanning the list.
        this._onSessionsNavigated = function(e) {
          if (e && e.detail && e.detail.path === '/sessions') {
            self._updateFromStore();
            self.refreshActiveOrder();
          }
        };
        window.addEventListener('app:navigated', this._onSessionsNavigated);
        this._onSessionsVisible = function() {
          if (document.visibilityState === 'visible' && window.location.pathname === '/sessions') {
            self._updateFromStore();
            self.refreshActiveOrder();
            self.loadMemberSessions();
          }
        };
        document.addEventListener('visibilitychange', this._onSessionsVisible);

        // Read again when a member's list changes, and once a minute: a
        // computer that goes out of reach changes no row.
        this.loadMemberSessions();
        this._memberClock = setInterval(function() {
          if (document.visibilityState !== 'hidden') self.loadMemberSessions();
          self.kindNow = Date.now() / 1000;      // who stops working by the clock alone
        }, 60000);
        if (window.dashboardEvents && window.dashboardEvents.onSettingChanged) {
          this._offMemberList = window.dashboardEvents.onSettingChanged(
            'autonomy.org.session-presence', function() { self.loadMemberSessions(); });
        }

        // Active has already painted above. Adopt the persistent Recent
        // projection and start its one background snapshot only afterwards.
        // The module-level registry listener buffers SSE deltas during this
        // handoff and keeps the projection current even across SPA remounts.
        this._onRecentHistoryChanged = function(e) {
          var detail = (e && e.detail) || {};
          self.recent = detail.rows || [];
          self.recentLoading = !!detail.loading;
          self.recentError = detail.error || '';
          if (self.recent.length && window.Autonomy && window.Autonomy.sessionContributions) {
            window.Autonomy.sessionContributions.load(
              self.recent.map(function(s) { return s.session_id; })
            );
          }
        };
        window.addEventListener('recent-sessions:changed', this._onRecentHistoryChanged);
        this._onRecentHistoryChanged({ detail: _recentHistory });
        // Active is the primary above-the-fold surface. Wait for its initial
        // roster request to settle, then yield a frame for that list to paint
        // before beginning the independent history bootstrap. This is a
        // sequencing boundary, not polling or an arbitrary timer.
        Promise.resolve(window.sessionStoreReady).finally(function() {
          var nextPaint = window.requestAnimationFrame || function(callback) { setTimeout(callback, 0); };
          nextPaint(function() { _loadRecentHistory(); });
        });

        // Launching-tile sweep. _updateFromStore holds the placeholder
        // reconcile + TTL expiry, but it only runs on registry/store events —
        // and after a reconnect those can go quiet, leaving a placeholder
        // stuck as a "starting up" card. Re-run it on a timer ONLY while a
        // pending tile exists, so every placeholder eventually retires (by its
        // bound real session or the TTL) without needing a fresh event.
        this._launchSweep = setInterval(function() {
          var store = Alpine.store('sessions');
          for (var k in store) {
            if (k.indexOf('pending-') === 0) { self._updateFromStore(); break; }
          }
        }, 10000);

        // The launch menu's account countdowns are computed from this clock
        // and each window's reset timestamp, so it ticks for as long as the
        // page is open, not only while one panel is showing.
        this._launchClock = setInterval(function() { self.launchNow = Date.now() / 1000; }, 1000);

        // Workspace-changes status per session (drives the ⌥ indicator
        // on each session card). Pushed live via the ``worktrees`` SSE
        // topic — the bus replays cached state on registerHandler so
        // the cards paint immediately on mount, and updates flow
        // through the same path within ~5s of the backend monitor
        // detecting a change.
        this._workspaceHandler = function (rows) { self._applyWorkspaceRows(rows); };
        // Another machine's rows, named name@machine_pub, per machine.
        this._remoteWorkspaceHandler = function (data) { self._applyRemoteWorktrees(data); };
        if (typeof window.registerHandler === 'function') {
          window.registerHandler('worktrees', this._workspaceHandler);
          window.registerHandler('session:remote-worktrees', this._remoteWorkspaceHandler);
        }

        // Per-session CPU/RAM/disk pushed by the resource collector after
        // each ~6s tick. One REST hydrate backfills sparkline history;
        // every subsequent point arrives on the 'resources' topic and is
        // appended to the client-side ring buffer.
        this._resourceHandler = function (rows) { self._applyResourceRows(rows); };
        // Another machine's samples, republished here named name@machine.
        this._remoteResourceHandler = function (data) {
          if (data && data.machine_pub) self._applyResourceRows(data.sessions || {}, data.machine_pub);
        };
        if (typeof window.registerHandler === 'function') {
          window.registerHandler('resources', this._resourceHandler);
          window.registerHandler('session:remote-resources', this._remoteResourceHandler);
        }
        this._hydrateResources();
        // One-shot fallback for the cold-start window before the
        // backend has emitted its first 'worktrees' broadcast.
        if (!Object.keys(this._workspaceStatusByTmux).length) {
          this._fetchWorkspaceStatus();
        }

        // Fetch workspace registry for the launch dropdown
        this._fetchProjects();
        // Fetch org list for the toolbar filter dropdown
        this._fetchOrgFilterList();
        this._onOrgsChanged = function () { self._fetchOrgFilterList(); };
        window.addEventListener('orgs:changed', this._onOrgsChanged);
        // Fleet machines: the machine filter names this machine from them
        this._fetchLaunchTargets();

        // Handle new terminal creation from the + button dropdown.
        // Session creation goes through POST /api/session/create, which is the
        // sole creation path. After the session exists, ws_terminal is used
        // only for PTY bridging (attach).
        //   detail.project   → workspace container
        //   detail.type='host' → host session
        //   (empty)          → default autonomy container
        this._onCreateTerminal = (e) => this.createSession(e.detail || {});
        window.addEventListener('create-terminal', this._onCreateTerminal);
      },

      // A launch from the + menu (the create-terminal event): an optimistic
      // tile at once, then POST /api/session/create.
      async createSession(detail) {
          this._creating = true;
          // ── Optimistic launching tile (auto-yfcoc PART 2) ──
          // Render a tile the instant the workspace is picked — before the
          // POST returns — so the operator gets immediate feedback and the
          // session appears in the Launching section at the top of the list.
          // Reconciled away in _updateFromStore when the real
          // session:registry row for this workspace arrives, or expired
          // after the TTL if creation failed.
          var isHost = detail.type === 'host' && !detail.project;
          var pendingId = 'pending-' + (
            (window.crypto && crypto.randomUUID)
              ? crypto.randomUUID()
              : String(Date.now()) + '-' + Math.floor(Math.random() * 1e9)
          );
          try {
            var org = null;
            if (detail.project) {
              for (var pi = 0; pi < (this.projects || []).length; pi++) {
                if (this.projects[pi].graph_project === detail.project) {
                  org = this.projects[pi].org || null; break;
                }
              }
            }
            var pstore = window.getSessionStore(pendingId);
            pstore.isLive = true;
            pstore.project = detail.project || '';
            pstore.label = detail.label || (isHost ? 'New host session' : (detail.project || 'New session'));
            pstore.sessionType = isHost ? 'host' : 'container';
            pstore.startedAt = Date.now() / 1000;
            pstore.setupPhase = 'pending';
            pstore.harnessPhase = 'pending';
            pstore.activityState = 'thinking';
            pstore.org = org;
            pstore._launching = true;
            // [lc] Optimistic insert. Emit BEFORE _updateFromStore so the
            // timeline shows the synchronous handler boundary regardless
            // of how fast the rebuild + Alpine reactivity downstream is.
            var L = window.Autonomy && window.Autonomy.lifecycle;
            if (L && L.emit) {
              L.emit({
                sid: pendingId, surface: 'list-card', event: 'optimistic-insert',
                from: null, to: 'pending',
                project: pstore.project, sessionType: pstore.sessionType,
                reason: 'create-terminal handler synchronous insert',
              });
            }
            this._updateFromStore();
          } catch (_) { /* optimistic tile is best-effort */ }
          try {
            var body = {};
            if (detail.project) body.project = detail.project;
            else if (detail.type === 'host') body.type = 'host';
            // Launch on another fleet machine (auto-mje3g): the dashboard
            // sends it there over session-control.
            if (detail.machine) body.machine = detail.machine;
            // A host chosen in the picker: a microVM launch pinned to it (auto-1sbir).
            // The Firecracker card's machine type: the server places it (auto-ih76z).
            if (detail.backend === 'microvm') {
              body.backend = 'microvm'; body.size = detail.size;
            }
            // The account picked in the chooser: strict on the server, never
            // substituted (auto-k784w). Absent, the launcher picks one.
            if (detail.account) body.account = detail.account;
            if (detail.accountOrg) body.account_org = detail.accountOrg;
            var res = await fetch('/api/session/create', {
              method: 'POST',
              headers: {'Content-Type': 'application/json'},
              body: JSON.stringify(body),
            });
            if (!res.ok && res.status !== 202) {
              var err = await res.json().catch(function () { return {}; });
              if (detail.backend === 'microvm' && Array.isArray(err.refusals) && err.refusals.length) {
                // No host took it: the menu reopens on Firecracker, its types
                // refreshed from the refusals (design bbf22200).
                delete Alpine.store('sessions')[pendingId];
                this._updateFromStore();
                this._bounce(detail, err);
                return;
              }
              throw new Error(this._createErrorText(err, detail));
            }
            var created = await res.json();
            // Bind the optimistic placeholder to the REAL session id the
            // create returned. The reconcile then retires the tile by exact
            // tmux_name (live OR dead) instead of the fuzzy live-only
            // project|type match — which orphaned the tile as a stuck
            // "starting up" card once that session died (the registry never
            // re-fired _updateFromStore to expire it).
            if (created && created.tmux_name) {
              var ph = Alpine.store('sessions')[pendingId];
              // A remote launch's real row is keyed <name>@<machine_pub>; the
              // machine's display name is never part of a key.
              if (ph) ph._realSession = detail.machine
                ? created.tmux_name + '@' + detail.machine : created.tmux_name;
            }
          } catch (err) {
            // Create failed — drop the optimistic tile immediately so it
            // doesn't linger as a ghost in the Launching section.
            try {
              delete Alpine.store('sessions')[pendingId];
              this._updateFromStore();
            } catch (_) {}
            console.warn('[sessionsPage] create-terminal failed', err);
            if (typeof window.showToast === 'function') {
              window.showToast(String((err && err.message) || err), 'error');
            }
          } finally {
            this._creating = false;
          }
      },

      get remoteLaunchTargets() {
        return this.launchTargets.filter(function(t) { return !t.local; });
      },

      async _fetchLaunchTargets(org, again) {
        // The machine step must know whether other machines exist BEFORE a
        // workspace is picked; while this is loading or has failed, picking
        // a workspace opens the chooser in that state instead of launching
        // here unasked. With *org*, the targets are that organization's: its
        // serving hosts, by their invitation labels, and no other's
        // (auto-q8gyj). The page's All-Orgs filter does not widen it.
        org = org || '';
        this.launchTargetsOrg = org;
        if (!again) this.launchTargetsState = 'loading';
        this.launchTargetsError = '';
        var said = await this._askForMenu('/api/fleet/launch-targets' + (org ? '?org=' + encodeURIComponent(org) : ''));
        if (this.launchTargetsOrg !== org) return;     // a later pick asked for another
        this.launchTargets = said.data && Array.isArray(said.data.targets) ? said.data.targets : [];
        this.launchTargetsState = said.away ? 'away' : said.error ? 'failed' : 'ready';
        this.launchTargetsError = said.error || '';
        if (said.away) this._askAgainSoon();
      },

      // {data}, {error}: the server's own words, or {away: true}: nobody
      // answered, or only what stands in front of the dashboard did. A small or
      // busy computer can take many seconds, and is not away.
      async _askForMenu(url) {
        var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
        var timer = ctrl ? setTimeout(function() { ctrl.abort(); }, 20000) : null;
        try {
          var res = await fetch(url, ctrl ? {signal: ctrl.signal} : undefined);
          var data = await res.json().catch(function() { return null; });
          if (!data && [502, 503, 504].indexOf(res.status) !== -1) return {away: true};
          if (!res.ok) return {error: (data && data.error) || ('HTTP ' + res.status), data: data};
          return {data: data || {}};
        } catch (e) {
          return {away: true};
        } finally {
          clearTimeout(timer);
        }
      },

      _launchMenuIsOpen() {
        var menu = this.$root && this.$root.querySelector('.sessions-launch-menu');
        return !!(menu && menu.offsetHeight);
      },

      // While the menu stands open, what got no answer is asked again.
      _askAgainSoon() {
        clearTimeout(this._awayTimer);
        this._awayTimer = setTimeout(async () => {
          if (!this._launchMenuIsOpen()) return;
          var waited = this.projectsState === 'away';
          var asks = [];
          if (waited) asks.push(this._fetchProjects());
          if (this.launchTargetsState === 'away') asks.push(this._fetchLaunchTargets(this.launchTargetsOrg, true));
          await Promise.all(asks);
          if (waited && this.projectsState === 'ready') {
            this.$nextTick(() => this._revealLaunchOrg());
            this._fetchLaunchAccounts();
          }
        }, 2000);
      },

      _workspaceOrg(w) {
        return (w && (w.graph_project || (w.org && w.org.slug))) || '';
      },

      // Launch the chosen workspace on this machine, from the chooser.
      launchHere() {
        if (!this.launchWorkspace) return false;
        return this._chooseAccount(null);
      },

      // ── The account step ──────────────────────────────────────────
      // After the workspace (and machine), the account it runs under, shown
      // only when that harness has more than one account to choose from.
      // The picker's own preference comes first, lightly marked; picking
      // nothing is never needed, the default is simply the top tile.

      // + opened: the workspaces, the machines and every listed harness's
      // accounts load together, so each step renders without waiting.
      async openLaunchMenu() {
        this.launchPanel = 'workspaces';
        this.launchTarget = null; this.launchSize = null;
        this.fcOpen = false; this.bounce = null;
        this._fetchLaunchTargets();
        await this._fetchProjects();
        this.$nextTick(() => this._revealLaunchOrg());
        this._fetchLaunchAccounts();
      },

      _fetchLaunchAccounts() {
        var self = this;
        var harnesses = {};
        (this.projects || []).forEach(function(p) { harnesses[p.harness || 'claude'] = true; });
        Object.keys(harnesses).forEach(function(h) { self._fetchAccountsFor(h); });
      },

      async _fetchAccountsFor(harness) {
        if (this.launchAccountsState[harness] === 'loading') return;
        this.launchAccountsState = Object.assign({}, this.launchAccountsState, {[harness]: 'loading'});
        // A hung request ends as 'failed' (the launcher picks) instead of
        // holding the step on "Checking accounts" (review of 4a950ce42).
        var ctrl = typeof AbortController === 'function' ? new AbortController() : null;
        var timer = ctrl ? setTimeout(function() { ctrl.abort(); }, this.launchAccountsTimeoutMs) : null;
        try {
          var res = await fetch('/api/harness/accounts?harness=' + encodeURIComponent(harness),
                                ctrl ? {signal: ctrl.signal} : undefined);
          var data = await res.json().catch(function() { return {}; });
          if (!res.ok) throw new Error(data.error || ('HTTP ' + res.status));
          this.launchAccounts = Object.assign({}, this.launchAccounts,
            {[harness]: Array.isArray(data.accounts) ? data.accounts : []});
          this.launchAccountsState = Object.assign({}, this.launchAccountsState, {[harness]: 'ready'});
        } catch (e) {
          this.launchAccountsState = Object.assign({}, this.launchAccountsState, {[harness]: 'failed'});
        } finally {
          if (timer) clearTimeout(timer);
        }
        this._settleAccountStep(harness);
      },

      // The account step opened before its list arrived: with nothing to
      // choose (one account, none, or the list unreadable) launch with the
      // launcher's own pick, as if the step had been skipped.
      _settleAccountStep(harness) {
        var w = this.launchWorkspace;
        if (this.launchPanel !== 'accounts' || !w || (w.harness || 'claude') !== harness) return;
        var st = this.launchAccountsState[harness];
        if (st === 'failed' || (st === 'ready' && this.launchAccountChoices().length <= 1)) {
          if (this.launchWithAccount(null)) window.dispatchEvent(new CustomEvent('launch-menu-close'));
        }
      },

      // The accounts the chosen workspace can launch under: its harness's
      // launchable accounts, personal or shared by the workspace's own
      // organization. Recommended first, used-up last, as the server sorts.
      launchAccountChoices() {
        var w = this.launchWorkspace;
        if (!w) return [];
        var org = w.graph_project || (w.org && w.org.slug) || '';
        var harness = w.harness || 'claude';
        var rows = this.launchAccounts[harness] || [];
        return rows.filter(function(a) {
          return a.launchable && (a.harness || harness) === harness
            && (a.source === 'personal' || a.source === org);
        });
      },

      launchAccountsLoading() {
        var w = this.launchWorkspace;
        var st = w && this.launchAccountsState[w.harness || 'claude'];
        return !st || st === 'loading';
      },

      launchTargetLabel() {
        if (this.launchTarget && this.launchTarget.firecracker) return 'Firecracker ' + this.typeLabel(this.launchSize);
        if (this.launchTarget) return this.launchTarget.label;
        var here = this._localMachineLabel();
        return here || 'this machine';
      },

      // Returns true when the launch went out (the menu closes); false when
      // the account step is showing.
      _chooseAccount(target) {
        this.launchTarget = target && !target.local ? target : null;
        if (!this.launchTarget || !this.launchTarget.firecracker) this.launchSize = null;
        var w = this.launchWorkspace;
        var st = this.launchAccountsState[(w && w.harness) || 'claude'];
        // Never asked for (the list is requested when + opens), unreadable,
        // or nothing to choose between: the launcher picks, no step.
        if (!st || st === 'failed' || (st === 'ready' && this.launchAccountChoices().length <= 1)) {
          return this.launchWithAccount(null);
        }
        this.launchNow = Date.now() / 1000;
        this.launchPanel = 'accounts';
        return false;
      },

      accountBack() {
        this.launchPanel = this.remoteLaunchTargets.length ? 'machines' : 'workspaces';
      },

      launchWithAccount(a) {
        if (!this.launchWorkspace) return false;
        if (a && (a.exhausted || !a.launchable)) return false;
        var detail = {project: this.launchWorkspace.id};
        var t = this.launchTarget;
        if (t && t.firecracker) {
          // The Firecracker card (auto-ih76z): a microVM at the machine type
          // picked in it, placed by the server on a host with room
          // (microvm_placement.place), never a host the member chose. The
          // workspace rides along so a launch no host took reopens on it.
          detail.backend = 'microvm'; detail.size = this.launchSize;
          detail.machineLabel = 'Firecracker'; detail.workspace = this.launchWorkspace;
        } else if (t) { detail.machine = t.machine_pub; detail.machineLabel = t.label; }
        if (a) {
          detail.account = a.account_id;
          if (a.source && a.source !== 'personal') detail.accountOrg = a.source;
        }
        window.dispatchEvent(new CustomEvent('create-terminal', {detail: detail}));
        this.launchPanel = 'workspaces';
        this.launchWorkspace = null;
        this.launchTarget = null;
        this.launchSize = null;
        this.fcOpen = false;
        return true;
      },

      accountWindows(a) {
        var u = (a && a.usage) || {};
        var out = [];
        if (u.short) out.push({key: 'short', label: '5-hour', used: Math.round(u.short.used_percent), resets_at: u.short.resets_at});
        if (u.long) out.push({key: 'long', label: (a.harness === 'codex' ? 'Weekly' : '7-day'), used: Math.round(u.long.used_percent), resets_at: u.long.resets_at});
        return out;
      },

      accountMeterTone(pct) {
        return pct >= 90 ? 'danger' : (pct >= 70 ? 'warning' : 'accent');
      },

      accountWindowText(w) {
        var text = w.used + '% used';
        if (w.resets_at) text += ' \u00b7 resets in ' + this.accountCountdown(w.resets_at);
        return text;
      },

      accountCountdown(at) {
        var s = Math.max(0, Math.round(at - this.launchNow));
        var d = Math.floor(s / 86400), h = Math.floor(s % 86400 / 3600), m = Math.floor(s % 3600 / 60);
        if (d) return d + 'd ' + h + 'h';
        if (h) return h + 'h ' + m + 'm';
        return m + 'm ' + (s % 60) + 's';
      },

      _accountReadAt(a) {
        var at = a && a.usage && a.usage.as_of;
        var t = at ? Date.parse(at) : NaN;
        return isNaN(t) ? null : t / 1000;
      },

      accountReadingStale(a) {
        var at = this._accountReadAt(a);
        return at != null && (this.launchNow - at) > 15 * 60;
      },

      accountReadingAge(a) {
        var at = this._accountReadAt(a);
        if (at == null) return '';
        var s = Math.max(0, Math.round(this.launchNow - at));
        var ago = s < 60 ? s + 's' : (s < 3600 ? Math.floor(s / 60) + ' min'
          : Math.floor(s / 3600) + 'h ' + Math.floor(s % 3600 / 60) + 'm');
        return (this.accountReadingStale(a) ? 'Stale \u00b7 read ' : 'Read ') + ago + ' ago';
      },

      accountExhaustedText(a) {
        var full = this.accountWindows(a).filter(function(w) { return w.used >= 100 && w.resets_at; });
        if (!full.length) return 'Used up';
        var at = Math.max.apply(null, full.map(function(w) { return w.resets_at; }));
        return 'Used up \u00b7 resets in ' + this.accountCountdown(at);
      },

      accountSourceLabel(a) {
        if (a.source === 'personal') return 'Personal';
        var org = (this.orgFilterList || []).find(function(o) { return o && o.slug === a.source; });
        return (org && org.name) || a.source;
      },

      // What a refused create says: the refusal code in words, which machine
      // decided it, and the server's detail. Never swallowed to the console.
      _createErrorText(err, detail) {
        err = err || {};
        var there = (detail && detail.machineLabel) || '';
        var text = err.refusal && typeof window.describeRefusal === 'function'
          ? window.describeRefusal({reason: err.refusal, at: err.at},
                                   {here: this._localMachineLabel(), there: there})
          : (err.error || 'Session create failed');
        if (err.refusal && err.error && err.error !== err.refusal) text += ' \u2014 ' + err.error;
        return (there ? 'Could not launch on ' + there + ': ' : 'Could not launch: ') + text;
      },

      // A refusal names its check and where it was decided (``at``); the
      // shared describer (refusal-text.js) turns that into a sentence about
      // the right machine, and keeps the code visible.
      _localMachineLabel() {
        var here = (this.launchTargets || []).find(function(t) { return t.local; });
        return here ? here.label : '';
      },

      _refusalText(reason, at, there) {
        var ref = {reason: reason, at: at};
        var names = {here: this._localMachineLabel(), there: there};
        return typeof window.describeRefusal === 'function'
          ? window.describeRefusal(ref, names) : String(reason || 'remote sessions refused');
      },

      launchTargetStats(t) {
        if (t.state === 'not_enabled') return this._refusalText(t.reason, t.at, t.label);
        if (!t.reachable) {
          return t.unreachable_since
            ? 'unreachable since ' + new Date(t.unreachable_since * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit'})
            : 'unreachable';
        }
        if (t.live_sessions == null) return 'checking\u2026';
        var load = t.cpus ? (t.load_1m / t.cpus).toFixed(2) : String(t.load_1m);
        return t.live_sessions + ' live \u00b7 ' + (t.ram_free_gb != null ? t.ram_free_gb : '?') +
          ' GB RAM free \u00b7 ' + Math.round(t.disk_free_gb || 0) + ' GB disk free \u00b7 load ' + load;
      },

      _gbText(gb) {
        return window.MachineMeter.gbText(gb);
      },

      // One tile meter: the used fraction drives the fill and its severity
      // (accent under 70%, warning to 90%, danger above); the text carries
      // the exact figure so the state never rests on color alone.
      machineMeter(t, kind) {
        var used = 0, text = '';
        if (kind === 'cpu') {
          var f = t.cpus ? t.load_1m / t.cpus : 0;
          used = f;
          text = Math.round(f * 100) + '% busy \u00b7 load ' + (t.load_1m != null ? t.load_1m.toFixed(1) : '?');
        } else if (kind === 'ram') {
          used = t.ram_total_gb ? 1 - (t.ram_free_gb / t.ram_total_gb) : 0;
          text = this._gbText(t.ram_free_gb) + ' free';
        } else {
          used = t.disk_total_gb ? 1 - (t.disk_free_gb / t.disk_total_gb) : 0;
          text = this._gbText(t.disk_free_gb) + ' free';
        }
        var f = window.MachineMeter.fill(used);
        return { pct: f.pct, tone: f.tone, text: text };
      },

      machineCapacity(t) {
        var parts = [];
        if (t.cpus) parts.push(t.cpus + ' cores');
        if (t.ram_total_gb) parts.push(this._gbText(t.ram_total_gb) + ' RAM');
        if (t.disk_total_gb) parts.push(this._gbText(t.disk_total_gb) + ' disk');
        return parts.join(' \u00b7 ');
      },

      // Picking a workspace launches here directly when there is nowhere
      // else to launch; otherwise it opens the machine chooser. Returns true
      // when the menu should close.
      pickWorkspace(p) {
        var org = this._workspaceOrg(p);
        this.fcOpen = false; this.bounce = null;
        if (this.launchTargetsState === 'idle' || this.launchTargetsOrg !== org) this._fetchLaunchTargets(org);
        if (this.launchTargetsState !== 'ready') {
          this.launchWorkspace = p;
          this.launchPanel = 'machines';
          return false;
        }
        this.launchWorkspace = p;
        if (!this.remoteLaunchTargets.length) return this._chooseAccount(null);
        this.launchPanel = 'machines';
        return false;
      },

      launchTargetDisabled(t) {
        return !t.reachable || t.state === 'not_enabled';
      },

      launchOn(t) {
        if (!t.reachable || t.state === 'not_enabled' || !this.launchWorkspace) return false;
        this.fcOpen = false; this.bounce = null;
        return this._chooseAccount(t);
      },

      // ── The Firecracker card (auto-ih76z, design bbf22200) ─────────────
      // The machines (this one and the fleet) render as tiles; the
      // organization's Firecracker hosts are one pooled card that opens in
      // place to their machine types, each with room or none. The member
      // picks a type, never a host.
      machineTargets() {
        return this.launchTargets.filter(function(t) { return !t.host; });
      },
      fcHosts() {
        return this.launchTargets.filter(function(t) { return t.host && t.firecracker; });
      },
      fcTypes() {
        var seen = {}, out = [], self = this;
        this.fcHosts().forEach(function(h) {
          (h.firecracker.machine_types || []).forEach(function(mt) {
            var k = self.typeKey(mt);
            if (!seen[k]) { seen[k] = true; out.push({vcpu: mt.vcpu, mem_mib: mt.mem_mib}); }
          });
        });
        return out;
      },
      fcVms() {
        return this.fcHosts().reduce(function(n, h) { return n + ((h.firecracker.usage && h.firecracker.usage.vms) || 0); }, 0);
      },
      typeKey(mt) { return mt.vcpu + '-' + mt.mem_mib; },
      typeLabel(mt) { return mt.vcpu + ' vCPU \u00b7 ' + Math.round(mt.mem_mib / 1024) + ' GB'; },
      _admit(h, mt) {
        return (h.firecracker.admits || []).find(function(a) { return a && a.vcpu === mt.vcpu && a.mem_mib === mt.mem_mib; });
      },
      admitting(mt) {
        var self = this;
        return this.fcHosts().filter(function(h) { var a = self._admit(h, mt); return h.reachable && a && a.ok; });
      },
      roomFor(mt) { return this.admitting(mt).length > 0; },
      typeNote(mt) {
        var n = this.admitting(mt).length;
        return n ? 'Room on ' + n + (n === 1 ? ' host' : ' hosts') + ' now' : 'Every host is full for this type';
      },
      noRoomText(mt) {
        var self = this, checks = [];
        this.fcHosts().forEach(function(h) {
          var a = self._admit(h, mt);
          if (a && !a.ok && FC_CHECK[a.check] && checks.indexOf(FC_CHECK[a.check]) < 0) checks.push(FC_CHECK[a.check]);
        });
        return checks.length ? 'Short of ' + checks.join(' and ') : 'No host can take it now';
      },
      _measuredText(check, m) {
        if (!m) return '';
        if (check === 'memory' && m.mem_available_min_15m_mib != null)
          return (m.mem_available_min_15m_mib / 1024).toFixed(1) + ' GB available, needs ' +
            Math.round((m.expected_mib + (m.reserve_mib || 0)) / 1024) + ' GB';
        if (check === 'cpu' && m.load_15m != null) return 'load ' + m.load_15m + ' of ' + m.threads + ' threads';
        if (check === 'disk' && m.pool_free_pct != null) return m.pool_free_pct + '% of the pool free';
        return '';
      },
      refusalText(r, i) {
        var m = this._measuredText(r.check, r.measured);
        return 'Host ' + (i + 1) + ': short of ' + (FC_CHECK[r.check] || r.refusal) + (m ? ' (' + m + ')' : '');
      },
      toggleFc() {
        this.fcOpen = !this.fcOpen;
        if (!this.fcOpen) this.bounce = null;
      },
      pickType(mt) {
        if (!this.launchWorkspace || !this.roomFor(mt)) return;
        this.bounce = null;
        this.launchSize = {vcpu: mt.vcpu, mem_mib: mt.mem_mib};
        if (this._chooseAccount({firecracker: true, label: 'Firecracker'})) {
          window.dispatchEvent(new CustomEvent('launch-menu-close'));
        }
      },
      // A launch no host took (POST /api/session/create's 409 with one
      // refusal per host): each refusing host's type no longer admits, and
      // the menu reopens on the open Firecracker card with the refusals.
      _bounce(detail, err) {
        var size = err.size;
        var self = this;
        err.refusals.forEach(function(r) {
          var h = self.launchTargets.find(function(t) { return t.machine_pub === r.machine_pub && t.firecracker; });
          h.firecracker.admits = h.firecracker.admits.map(function(x) {
            return x.vcpu === size.vcpu && x.mem_mib === size.mem_mib
              ? Object.assign({}, x, {ok: false, check: r.check}) : x;
          });
        });
        this.launchTargets = this.launchTargets.slice();
        this.launchWorkspace = detail.workspace;
        this.launchPanel = 'machines';
        this.fcOpen = true;
        this.bounce = {size: size, refusals: err.refusals};
        window.dispatchEvent(new CustomEvent('launch-menu-open'));
      },

      machineTitle(s) {
        if (!s || !s.machine) return '';
        if (s.machine_state === 'not_enabled') {
          return this._refusalText(s.machine_not_enabled_reason, s.machine_refusal_at, s.machine)
            + (s.machine_refusal_detail ? ' \u2014 ' + s.machine_refusal_detail : '');
        }
        if (s.machine_reachable === false) {
          return window.Autonomy.lifecycle.unreachableText(s.machine, s.machine_unreachable_since);
        }
        return 'Runs on ' + s.machine;
      },

      async _fetchProjects() {
        const said = await this._askForMenu('/api/projects');
        this.projectsState = said.away ? 'away' : said.error ? 'failed' : 'ready';
        this.projectsError = said.error || '';
        if (said.away) return this._askAgainSoon();   // the list stays as it was, unseen
        try {
          const data = said.data || {};
          const projects = Array.isArray(data.projects) ? data.projects : [];
          this.projects = projects;
          // Group by graph_project, preserving first-seen order. Each
          // group's `org` is the resolved identity object returned by
          // /api/projects, ready for the picker header to render.
          const order = [];
          const byOrg = {};
          const orgObjs = {};
          for (const p of projects) {
            const slug = (p.org && p.org.slug) || p.graph_project || 'other';
            if (!byOrg[slug]) {
              byOrg[slug] = [];
              order.push(slug);
              orgObjs[slug] = p.org || {slug, name: slug, color: '#4b5563', favicon: null, initial: '?', resolved: false};
            }
            byOrg[slug].push(p);
          }
          const arriving = Array.isArray(data.incomplete) ? data.incomplete : [];
          this.orgGroups = order.map(slug => ({org: orgObjs[slug], projects: byOrg[slug], incomplete: arriving.some(o => o.slug === slug)}))
            .concat(arriving.filter(o => !byOrg[o.slug]).map(o => ({org: o, projects: [], incomplete: true})));
          // It gives way by itself: asked again while one of them is still incomplete.
          clearTimeout(this._incompleteTimer);
          if (this.orgGroups.some(g => g.incomplete)) this._incompleteTimer = setTimeout(() => { if (this.$root && this.$root.isConnected) this._fetchProjects(); }, 20000);
        } catch (e) {
          console.warn('[sessionsPage] projects fetch error', e);
          this.projects = [];
          this.orgGroups = [];
        }
      },

      _updateFromStore() {
        var allSessions = Alpine.store('sessions');
        // ── Reconcile / expire optimistic launching tiles (auto-yfcoc) ──
        // Drop a pending tile once a real (non-pending) live session for the
        // same workspace has arrived via registry, or after _LAUNCH_TTL_S
        // if creation never produced one (failed POST, lost broadcast).
        var _LAUNCH_TTL_S = 120;
        var nowS = Date.now() / 1000;
        var realByKey = {};
        for (var rid in allSessions) {
          if (rid.indexOf('pending-') === 0) continue;
          var rs = allSessions[rid];
          if (rs && rs.isLive) {
            var rk = (rs.project || '') + '|' + (rs.sessionType || '');
            var rst = rs.startedAt || 0;
            if (realByKey[rk] === undefined || rst > realByKey[rk]) realByKey[rk] = rst;
          }
        }
        var _lcLib = window.Autonomy && window.Autonomy.lifecycle;
        for (var pid in allSessions) {
          if (pid.indexOf('pending-') !== 0) continue;
          var p = allSessions[pid];
          var pk = (p.project || '') + '|' + (p.sessionType || '');
          // Deterministic retire: the create POST bound this tile to its real
          // session id, so retire as soon as that row exists in the store —
          // LIVE OR DEAD. This is the stuck-tile fix: the fuzzy match below
          // only sees LIVE reals, so a session that died left the tile
          // orphaned as a "starting up" card until a manual refresh.
          var bound = !!(p._realSession && allSessions[p._realSession]);
          // A real session created at/after this tile (5s skew tolerance)
          // means the launch resolved — retire the placeholder.
          var matched = bound || (realByKey[pk] !== undefined && realByKey[pk] >= (p.startedAt || 0) - 5);
          var expired = (nowS - (p.startedAt || 0)) > _LAUNCH_TTL_S;
          if (matched || expired) {
            if (_lcLib && _lcLib.emit) {
              _lcLib.emit({
                sid: pid, surface: 'list-card', event: 'reconcile',
                from: 'pending', to: null,
                reason: bound ? ('bound real session ' + p._realSession + ' present')
                  : (matched ? 'real session arrived for ' + pk : 'TTL expired (' + _LAUNCH_TTL_S + 's)'),
                matched: matched, expired: expired,
                pending_started_at: p.startedAt || 0,
              });
            }
            delete allSessions[pid];
          }
        }
        var all = [];
        for (var id in allSessions) {
          var s = allSessions[id];
          if (!s.isLive && !s._resuming) continue;
          // Newest DISPLAYABLE entry, not merely the newest. Trailing
          // internal markers (codex_task_complete) and tool_use/tool_result
          // rows carry no operator-visible text; taking them verbatim blanked
          // the preview the moment a turn completed, and because lastEntry was
          // truthy the `|| s.lastMessage` fallback below never fired.
          var lastEntry = null;
          for (var _i = s.entries.length - 1; _i >= 0; _i--) {
            var _e = s.entries[_i];
            if (!_e || _e.internal) continue;
            if (!(_e.content || '').trim()) continue;
            lastEntry = _e; break;
          }
          var sizeVal = s.sizeMB ? parseFloat(s.sizeMB) : 0;
          var hasData = s.entries.length > 0 || (s.sizeMB && sizeVal > 0) || s.entryCount > 0 || s.lastActivity > 0;
          var role = _deriveRole(s);
          all.push({
            id: id,
            session_id: id,
            project: s.project || '',
            label: s.label || '',
            role: role,
            is_live: s.isLive,
            created_at: s.startedAt || 0,
            last_activity: s.lastActivity || 0,
            last_input_at: s.lastInputAt || 0,
            latest: lastEntry ? (lastEntry.content || '').slice(0, 150) : (s.lastMessage || ''),
            type: s.sessionType || 'terminal',
            session_type: _deriveSessionType(s),
            tmux_session: id,
            // Graph source id (when the JSONL has been ingested at least
            // once). The on-screen transcript search restricts /api/search
            // to exactly these ids.
            graph_source_id: s.graphSourceId || '',
            bead_id: s.beadId || '',
            entry_count: s.entryCount || s.entries.length,
            context_tokens: s.contextTokens || 0,
            topics: s.topics || [],
            nag_enabled: s.nagEnabled || false,
            nag_interval: s.nagInterval || 15,
            nag_message: s.nagMessage || '',
            dispatch_nag_enabled: s.dispatchNagEnabled || false,
            activity_state: s.activityState || 'idle',
            close_after: s.closeAfter || null,
            org: s.org || null,
            // Live sessions are not "resumable" in the same sense as
            // dead-and-ingested sessions; they are already alive. The
            // store row carries no JSONL-path concept for the resumable
            // check. Dead recent sessions get their resumable flag from
            // the server-side DAO (dao_sessions.get_recent_sessions
            // computes it from file_path existence).
            resumable: s.resumable === true,
            // auto-ngis4: harness + model from session store
            // (graph://553c7437-036 icon-rail).
            harness: s.harness || null,
            model: s.model || null,
            // auto-yfcoc: startup-phase fields. The store carries
            // camelCase; the partial expects snake_case so we map
            // here. Defaults match the store-creation defaults so
            // missing fields don't break the lifecycle derivation.
            // ``resolved`` (carried as-is from the registry payload)
            // is the migration-artifact guard for pre-existing
            // sessions whose setup_phase + harness_phase columns
            // defaulted to 'pending' from the schema migration —
            // see lifecycle.js for the bypass.
            // Unified startup FSM. NULL = not in launching.
            startup_state: s.startupState || null,
            state: s.state || null,
            attention: s.attention || null,
            harness_state: s.harnessState || {},
            resolved: s.resolved === true,
            // auto-ja51w: transient sub-phase progress from
            // SessionMonitor.update_phase(progress=...). Drives the
            // "Preparing workspace N/M" chip label in phaseChip().
            // Omitted when no progress is active.
            phase_progress: s.phaseProgress || null,
            // auto-yfcoc PART 2: optimistic launching-tile marker. Drives
            // placement into the Launching section (and the chip suppresses
            // navigation until the real session reconciles in).
            _launching: s._launching === true,
            _hasData: !!hasData,
            // A session on another fleet machine: presence + its forwarded events.
            machine: s.machine || undefined,
            machine_pub: s.machinePub || undefined,
            machine_reachable: (s.machine || s.backend === 'microvm')
              ? s.machineReachable !== false : undefined,
            machine_state: s.machine ? (s.machineReachable === false ? 'unreachable' : 'reachable') : undefined,
            // A microvm session's host and VM condition (auto-2uxol.7).
            backend: s.backend || undefined,
            host: s.host || undefined,
            host_label: s.hostLabel || undefined,
            vm_unresponsive_since: s.vmUnresponsiveSince || undefined,
            machine_unreachable_since: s.machineUnreachableSince || undefined,
          });
        }
        if (all.length > 0 || !this.loading) {
          // Sort by creation time descending — stable across navigations
          all.sort(function(a, b) { return (b.created_at || 0) - (a.created_at || 0); });
          var interactiveTypes = ['terminal', 'chatwith', 'host', 'container'];
          this.interactive = all.filter(s =>
            s.session_id && interactiveTypes.indexOf(s.type) !== -1
          );
          if (window.Autonomy && window.Autonomy.sessionContributions) {
            window.Autonomy.sessionContributions.load(
              this.interactive.map(function(s) { return s.session_id; })
            );
          }
          if (this._activeOrderNeedsInitialData) this.refreshActiveOrder();
          else this._reconcileActiveOrder();
          this.loading = false;

          // [lc] phase-change + launching-membership transitions. We diff
          // the lifecycle summary AND the _isLaunching verdict per
          // session-id against the previous _updateFromStore pass so the
          // capture timeline shows EXACTLY when the card moved phases or
          // crossed the Launching/Active boundary. Memo is forgotten when
          // a session leaves `interactive` (so re-entry logs a fresh
          // baseline).
          if (_lcLib && _lcLib.emit && _lcLib.summarize) {
            if (!this._lcMemo) this._lcMemo = {};
            var seen = {};
            for (var ii = 0; ii < this.interactive.length; ii++) {
              var ss = this.interactive[ii];
              var sid = ss.session_id;
              seen[sid] = true;
              var cur = _lcLib.summarize(ss);
              var launchingNow = !!ss._launching || cur.visible;
              var prev = this._lcMemo[sid];
              if (!prev) {
                _lcLib.emit({
                  sid: sid, surface: 'list-card', event: 'registry-update',
                  from: null, to: cur.state,
                  setup_phase: cur.setup_phase, harness_phase: cur.harness_phase,
                  resolved: cur.resolved, chip_label: cur.chip, chip_tone: cur.tone,
                  _launching: launchingNow,
                  reason: 'first seen this session in interactive list',
                });
              } else {
                if (prev.state !== cur.state) {
                  _lcLib.emit({
                    sid: sid, surface: 'list-card', event: 'phase-change',
                    from: prev.state, to: cur.state,
                    setup_phase: cur.setup_phase, harness_phase: cur.harness_phase,
                    resolved: cur.resolved, chip_label: cur.chip, chip_tone: cur.tone,
                  });
                }
                if (prev.chip !== cur.chip || prev.tone !== cur.tone) {
                  _lcLib.emit({
                    sid: sid, surface: 'list-card', event: 'chip-render',
                    from: prev.chip || null, to: cur.chip || null,
                    chip_tone: cur.tone,
                  });
                }
                if (prev.launching !== launchingNow) {
                  _lcLib.emit({
                    sid: sid, surface: 'list-card', event: 'launching-membership',
                    from: prev.launching ? 'launching' : 'active',
                    to: launchingNow ? 'launching' : 'active',
                    visible: cur.visible, _launching: !!ss._launching,
                  });
                }
              }
              cur.launching = launchingNow;
              this._lcMemo[sid] = cur;
            }
            for (var msid in this._lcMemo) {
              if (!seen[msid]) {
                _lcLib.emit({
                  sid: msid, surface: 'list-card', event: 'reconcile',
                  from: this._lcMemo[msid].state, to: null,
                  reason: 'left interactive list',
                });
                delete this._lcMemo[msid];
              }
            }
          }
        }
      },

      // Update _workspaceStatusByTmux from a worktree-rows payload.
      // Aggregate per tmux_name — a session can own multiple repo
      // worktrees (autonomy + widgets_ng), and the indicator
      // should reflect the union of dirty + commits-ahead.
      _applyWorkspaceRows(rows) {
        if (!Array.isArray(rows)) return;
        this._localWorktreeRows = rows;
        // This machine's rows (pushed or fetched) plus the last rows of
        // sessions elsewhere, from their own machines.
        rows = rows.concat(this._remoteWorktreeRows || []);
        var by = {};
        for (var i = 0; i < rows.length; i++) {
          var r = rows[i];
          var key = r.session_name;
          if (!key) continue;
          if (!by[key]) by[key] = { dirtyCount: 0, commitsAhead: 0 };
          if (r.is_dirty) by[key].dirtyCount += (typeof r.dirty_count === 'number')
            ? r.dirty_count
            : (r.dirty_files || []).length;
          by[key].commitsAhead += r.commits_ahead || 0;
          if (r.unread) by[key].unread = true;
        }
        for (var k in by) {
          // One that couldn't be read is worth a look; it is never "nothing".
          by[k].hasChanges = (by[k].dirtyCount + by[k].commitsAhead) > 0 || !!by[k].unread;
        }
        this._workspaceStatusByTmux = by;
      },
      // ``session:remote-worktrees`` {machines: {machine_pub: rows}}: each
      // listed machine's rows replace what the cards held for it.
      _applyRemoteWorktrees(data) {
        var machines = data && data.machines;
        if (!machines) return;
        this._remoteWorktreeRows = (this._remoteWorktreeRows || []).filter(function (r) {
          var name = String(r.session_name || '');
          var at = name.lastIndexOf('@');
          return !(at > 0 && Object.prototype.hasOwnProperty.call(machines, name.slice(at + 1)));
        });
        for (var pub in machines) {
          if (Array.isArray(machines[pub])) {
            this._remoteWorktreeRows = this._remoteWorktreeRows.concat(machines[pub]);
          }
        }
        this._applyWorkspaceRows(this._localWorktreeRows || []);
      },
      async _fetchWorkspaceStatus() {
        try {
          var rows = await fetch('/api/worktrees').then(function (r) {
            // Still reading since a restart: the 'worktrees' topic brings them.
            if (r.ok && r.headers && r.headers.get('X-Worktrees') === 'reading') return null;
            return r.ok ? r.json() : [];
          });
          if (rows === null) return;
          var store = (window.Alpine && Alpine.store('sessions')) || {};
          var remote = Object.keys(store).filter(function (k) { return k.lastIndexOf('@') > 0; });
          this._remoteWorktreeRows = remote.length && window.sessionWorktreeRows
            ? await window.sessionWorktreeRows(remote) : [];
          this._applyWorkspaceRows(rows);
        } catch (_) {
          // Best-effort; sessions list shouldn't crash on a worktree fetch hiccup.
        }
      },

      navigate(s) {
        if (window.actionSheet.isOpen()) return;
        // Recent cards carry project wrapped in brackets for legacy display
        // (dao/sessions.py:get_recent_sessions). Strip them before routing.
        var proj = (s.project || '').replace(/^\[|\]$/g, '') || 'session';
        var path = '/session/' + encodeURIComponent(proj) + '/' + s.session_id
          + '?tmux=' + encodeURIComponent(s.session_id);
        navigateTo(path, { sessionKnown: true });
      },

      showSessionActions(s) {
        var label = s.label || s.session_id.slice(0, 12);
        var tmux = s.session_id;
        var actions = [];
        var self = this;

        if (s.machine && !s.is_live) {
          // An ended session on another machine: resume and its worktree
          // are not reachable from here yet (punch-list 6).
          actions.push({ label: 'Open', handler: function() { self.navigate(s); } });
        } else if (s.is_live) {
          // Live, here or on another machine: nag, restart and close are
          // @remote routes, so name@machine runs them where the session is.
          // ── Live session: nag toggle, nag presets, destructive close ──
          var nagLabel = s.nag_enabled ? 'Disable Nag' : 'Enable Nag (15m)';
          actions.push({
            label: nagLabel,
            handler: function() {
              fetch('/api/session/' + encodeURIComponent(tmux) + '/nag', {
                method: s.nag_enabled ? 'DELETE' : 'PUT',
                headers: {'Content-Type': 'application/json'},
                body: s.nag_enabled ? undefined : JSON.stringify({enabled: true, interval: 15}),
              });
            },
          });

          if (s.nag_enabled) {
            [5, 15, 30, 60].forEach(function(mins) {
              if (mins !== s.nag_interval) {
                actions.push({
                  label: 'Nag every ' + mins + 'm',
                  handler: function() { _setNag(tmux, mins, s.nag_message); },
                });
              }
            });
          }

          actions.push({
            label: 'Memory limit…',
            // The sheet closes for 300 ms after a tap before it can show again.
            handler: function() {
              window.sessionMemoryMenu(tmux, function(menu) {
                setTimeout(function() { window.actionSheet.show(menu); }, 300);
              });
            },
          });

          actions.push({
            label: 'Restart Session',
            handler: async function() {
              if (!tmux) return;
              var res = await fetch(
                '/api/session/' + encodeURIComponent(tmux) + '/restart',
                { method: 'POST' }
              );
              if (!res.ok) {
                var err = await res.json().catch(function() { return {}; });
                console.warn('[sessionsPage] restart failed', err.error || res.statusText);
              }
            },
          });

          actions.push({
            label: 'Close Session',
            style: 'destructive',
            handler: async function() {
              if (tmux) {
                await fetch('/api/terminal/' + encodeURIComponent(tmux) + '/kill', { method: 'POST' });
              }
            },
          });
        } else {
          // ── Dead (recent) session: Open + optional Resume ──
          actions.push({
            label: 'Open',
            handler: function() { self.navigate(s); },
          });
          if (s.resumable) {
            actions.push({
              label: 'Resume',
              handler: function() {
                // resumeSession expects an $event object; synthesize one.
                var fake = {preventDefault: function(){}, stopPropagation: function(){}};
                self.resumeSession(s, fake);
              },
            });
          }
        }

        window.actionSheet.show({title: label, actions: actions});
      },

      destroy() {
        clearTimeout(this._awayTimer);
        if (this._launchSweep) { clearInterval(this._launchSweep); this._launchSweep = null; }
        if (this._launchClock) { clearInterval(this._launchClock); this._launchClock = null; }
        if (this._memberClock) { clearInterval(this._memberClock); this._memberClock = null; }
        if (this._offMemberList) { this._offMemberList(); this._offMemberList = null; }
        if (this._onStoreChanged) window.removeEventListener('sessions:store-changed', this._onStoreChanged);
        if (this._onRecentHistoryChanged) window.removeEventListener('recent-sessions:changed', this._onRecentHistoryChanged);
        if (this._onSessionsNavigated) window.removeEventListener('app:navigated', this._onSessionsNavigated);
        if (this._onSessionsVisible) document.removeEventListener('visibilitychange', this._onSessionsVisible);
        if (this._workspaceHandler && typeof window.unregisterHandler === 'function') {
          window.unregisterHandler('worktrees', this._workspaceHandler);
          this._workspaceHandler = null;
        }
        if (this._remoteWorkspaceHandler && typeof window.unregisterHandler === 'function') {
          window.unregisterHandler('session:remote-worktrees', this._remoteWorkspaceHandler);
          this._remoteWorkspaceHandler = null;
        }
        if (this._resourceHandler && typeof window.unregisterHandler === 'function') {
          window.unregisterHandler('resources', this._resourceHandler);
          window.unregisterHandler('session:remote-resources', this._remoteResourceHandler);
          this._resourceHandler = null;
        }
        if (this._onCreateTerminal) window.removeEventListener('create-terminal', this._onCreateTerminal);
        if (this._onOrgsChanged) window.removeEventListener('orgs:changed', this._onOrgsChanged);
        clearTimeout(this._searchTimer);
        if (this._onSearchInput) {
          var gs = document.getElementById('global-search');
          if (gs) gs.removeEventListener('input', this._onSearchInput);
          this._onSearchInput = null;
        }
        if (this._onSearchEnter) {
          window.removeEventListener('global-search:enter', this._onSearchEnter);
          this._onSearchEnter = null;
        }
      },
    }));
  });
})();
