// Shared session entry renderer — 32 methods + constants extracted from
// session-viewer.js, chatwith-panel.js, and live-panel-viewer.js.
//
// Usage: spread into an Alpine data component:
//   Alpine.data('myComponent', () => ({ ...window.SessionRenderer, ... }))
//
// Required component state (must be defined by the consuming component):
//   entries, displayEntries, autoScroll,
//   _resultMap, _expanded, _expandView,
//   _groupExpanded, _groupExpandView, attachments
//
// Required $refs (must be defined in the consuming template):
//   entriesContainer — the scrollable entries div

(function () {

  // ── Tool color tables ────────────────────────────────────────
  const TOOL_CHIPS = {
    Bash:  'sc-chip-bash',
    exec_command: 'sc-chip-exec',
    Patch: 'sc-chip-edit',
    Read:  'sc-chip-read',
    Write: 'sc-chip-write',
    Edit:  'sc-chip-edit',
    Grep:  'sc-chip-grep',
    Glob:  'sc-chip-glob',
    Agent: 'sc-chip-agent',
  };
  const TOOL_BORDERS = {
    Bash:  'sc-border-bash',
    exec_command: 'sc-border-exec',
    Patch: 'sc-border-edit',
    Read:  'sc-border-read',
    Write: 'sc-border-write',
    Edit:  'sc-border-edit',
    Grep:  'sc-border-grep',
    Glob:  'sc-border-glob',
    Agent: 'sc-border-agent',
  };

  // Resolve the scrollable transcript element for a viewer component.
  // Alpine's $refs magic builds its proxy once per evaluation context and
  // caches it forever — a read that happens before any x-ref directive has
  // initialized (the ready-state subtree is conditionally rendered) caches
  // an EMPTY proxy, and every later $refs read through that context
  // silently returns undefined even though the ref is registered on the
  // root. So a $refs miss must not be treated as "no element": fall back
  // to querying this viewer's own root. Graph note efb90d5d-f5b.
  function entriesEl(ctx) {
    var el = ctx.$refs && ctx.$refs.entriesContainer;
    if (el) return el;
    var root = null;
    try { root = ctx.$root; } catch (e) { root = null; }
    return root && root.querySelector ? root.querySelector('.sv-entries') : null;
  }

  window.SessionRenderer = {

    // ── Render helpers ─────────────────────────────────────────

    formatTime(ts) {
      if (!ts) return '';
      try { return new Date(ts).toLocaleTimeString(); } catch (_) { return ''; }
    },

    fmtDuration(seconds) {
      if (seconds == null || seconds < 0) return '';
      if (seconds < 1) return Math.round(seconds * 1000) + 'ms';
      if (seconds < 60) return seconds.toFixed(1) + 's';
      return Math.floor(seconds / 60) + 'm ' + Math.round(seconds % 60) + 's';
    },

    durationText(seconds) {
      const text = this.fmtDuration(seconds);
      return text === '0ms' ? '' : text;
    },

    chipClass(toolName) {
      return TOOL_CHIPS[toolName] || 'sc-chip-default';
    },

    // Claude Code's own line that the sign-in was refused (refused_signin.py):
    // it stands as "Not answered" under the message, not as the assistant's words.
    isRefusedSignin(entry) {
      return !!entry && entry.type === 'assistant_text' && entry.api_error === 'authentication_failed';
    },

    borderClass(entry) {
      if (entry.type === 'tool_use' || entry.type === 'tool_group') return TOOL_BORDERS[entry.tool_name] || 'sc-border-default';
      if (entry.type === 'user') return 'sc-border-user';
      if (this.isRefusedSignin(entry)) return 'sc-border-user';
      if (entry.type === 'assistant_text') return 'sc-border-assistant';
      if (entry.type === 'thinking') return 'sc-border-thinking';
      if (entry.type === 'system') return 'sc-border-system';
      if (entry.type === 'compact_summary') return 'sc-border-compact-summary';
      if (entry.type === 'crosstalk') return 'sc-border-crosstalk';
      if (entry.type === 'semantic_bash') return 'sc-border-default';
      if (entry.type === 'viewer_attachment') return 'sc-border-default';
      return 'sc-border-default';
    },

    /** Build the dashboard URL that serves a viewer_attachment's underlying
     *  file. Falls back to '' when the entry is missing the bits we need so
     *  the template can hide the tile rather than render a broken image. */
    viewerAttachmentSrc(entry) {
      if (!entry || !entry.rel_path || !entry.session) return '';
      var parts = entry.rel_path.split('/').map(encodeURIComponent).join('/');
      return '/api/session/' + encodeURIComponent(entry.session) + '/output/' + parts;
    },

    viewerAttachmentIsImage(entry) {
      var m = (entry && entry.mime) || '';
      return typeof m === 'string' && m.indexOf('image/') === 0;
    },

    /** Inline data URI for a read_image entry (an image the assistant Read).
     *  The base64 rides in the entry itself, so no server round-trip — works
     *  for any path that was Read, even outside a session's served dir (#34).
     *  Returns '' when bits are missing so the template can hide the tile. */
    readImageSrc(entry) {
      if (!entry || !entry.data) return '';
      var mime = (entry.mime && entry.mime.indexOf('image/') === 0) ? entry.mime : 'image/png';
      return 'data:' + mime + ';base64,' + entry.data;
    },

    /** Friendly size label, e.g. 12 B, 4.2 KB, 1.7 MB. */
    fmtFileSize(bytes) {
      if (typeof bytes !== 'number' || !isFinite(bytes) || bytes < 0) return '';
      if (bytes < 1024) return bytes + ' B';
      if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(1) + ' KB';
      if (bytes < 1024 * 1024 * 1024) return (bytes / (1024 * 1024)).toFixed(1) + ' MB';
      return (bytes / (1024 * 1024 * 1024)).toFixed(2) + ' GB';
    },

    headline(entry) {
      if (entry.type !== 'tool_use') return '';
      const inp = entry.input || {};
      const name = entry.tool_name || '';
      switch (name) {
        case 'Bash':
          return inp.description || inp.command || '';
        case 'exec_command':
          return inp.description || inp.command || inp.cmd || '';
        case 'Read':
          return this._smartPath(inp.file_path || '');
        case 'Write':
          return this._smartPath(inp.file_path || '');
        case 'Edit':
          return this._smartPath(inp.file_path || '');
        case 'Grep':
          return (inp.pattern || '') + (inp.path ? ' in ' + this._smartPath(inp.path) : '');
        case 'Glob':
          return inp.pattern || '';
        case 'Skill':
          return inp.skill || '';
        case 'Agent':
          return inp.description || inp.prompt?.slice(0, 60) || '';
        case 'TaskCreate': {
          // Server-annotated subject resolves the rename history deterministically.
          const ann = entry.todo_annotation || {};
          return ann.subject || inp.subject || '';
        }
        case 'TaskUpdate': {
          const ann = entry.todo_annotation || {};
          // Fallback to taskId only when the server-side tracker couldn't resolve
          // the subject (e.g. partial-history HTTP poll for a stale client).
          return ann.subject || (inp.taskId ? 'Task #' + inp.taskId : '');
        }
        default:
          // Generic: show first string value from input
          for (const v of Object.values(inp)) {
            if (typeof v === 'string' && v.length > 0) return v.slice(0, 80);
          }
          return name;
      }
    },

    /** Task* tiles: status icon + class for the leading indicator. */
    todoStatusIcon(entry) {
      const status = (entry.todo_annotation && entry.todo_annotation.status) || '';
      if (status === 'completed') return '\u2713';
      if (status === 'in_progress') return '';  // spinner via CSS ::before
      return '';  // pending — hollow circle via CSS
    },

    todoStatusClass(entry) {
      const status = (entry.todo_annotation && entry.todo_annotation.status) || 'pending';
      return 'todo-status todo-status--' + status.replace(/[^a-z_]/g, '');
    },

    /** Flowing-body text shown when a Task* tile is expanded. */
    todoBodyText(entry) {
      const ann = entry.todo_annotation || {};
      return ann.description || ann.activeForm || ann.subject || '';
    },

    hasTodoAnnotation(entry) {
      return !!(entry && entry.todo_annotation);
    },

    /** Returns true only when the server marks this tool as currently pending. */
    isToolRunning(entry) {
      if (entry.type !== 'tool_use') return false;
      var result = this._resultMap[entry.tool_id];
      if (result && result.status && result.status !== 'running') return false;
      var store = Alpine.store('sessions')[this.sessionKey];
      if (store && store.activityState === 'tool_running') {
        return !!(store.pendingToolIds && store.pendingToolIds[entry.tool_id]);
      }
      return false;
    },

    /** Elapsed seconds since entry.timestamp (for running tools). */
    _elapsed(entry) {
      if (!entry.timestamp) return null;
      try {
        var diff = (Date.now() - new Date(entry.timestamp).getTime()) / 1000;
        return diff >= 0 ? diff : null;
      } catch (_) { return null; }
    },

    metaDisplay(entry) {
      if (entry.type !== 'tool_use') return [];
      const name = entry.tool_name || '';
      const result = this._resultMap[entry.tool_id];
      const badges = [];
      var store = Alpine.store('sessions')[this.sessionKey];

      // Dead session: incomplete tools should render as detached, not running.
      if (store && store.activityState === 'dead' && (!result || result.status === 'running')) {
        badges.push({ text: 'Detached', cls: 'sc-meta-gray' });
        if (result && result.content) {
          badges.push({ text: this._countLines(result.content) + ' lines', cls: 'sc-meta-gray' });
        }
        return badges;
      }

      // Running tool: show elapsed time + "Running" badge.
      // Touch _tick to force Alpine re-evaluation every second
      if (this.isToolRunning(entry)) {
        void this._tick;
        const elapsed = this._elapsed(entry);
        const elapsedText = this.durationText(elapsed);
        if (elapsedText) badges.push({ text: elapsedText, cls: 'sc-meta-running' });
        badges.push({ text: 'Running', cls: 'sc-meta-running' });
        if (result && result.content) {
          badges.push({ text: this._countLines(result.content) + ' lines', cls: 'sc-meta-gray' });
        }
        return badges;
      }

      switch (name) {
        case 'Bash': {
          const dur = this._duration(entry, result);
          const durText = this.durationText(dur);
          if (durText) badges.push({ text: durText, cls: 'sc-meta-gray' });
          if (result && result.is_error) badges.push({ text: '\u2717', cls: 'sc-meta-red' });
          else if (result && !result.is_error) badges.push({ text: '\u2713', cls: 'sc-meta-green' });
          break;
        }
        case 'exec_command': {
          const dur = (result && result.duration_seconds != null)
            ? result.duration_seconds
            : this._duration(entry, result);
          const durText = this.durationText(dur);
          if (durText) badges.push({ text: durText, cls: 'sc-meta-gray' });
          if (result && result.exit_code !== undefined && result.exit_code !== null) {
            badges.push({
              text: result.exit_code === 0 ? '\u2713' : '\u2717',
              cls: result.exit_code === 0 ? 'sc-meta-green' : 'sc-meta-red',
            });
          } else if (result && result.status) {
            badges.push({ text: result.status, cls: 'sc-meta-gray' });
          }
          if (result && result.content) {
            badges.push({ text: this._countLines(result.content) + ' lines', cls: 'sc-meta-gray' });
          }
          break;
        }
        case 'Read': {
          if (result) {
            const n = this._resultLineCount(result);
            if (n == null) break;
            badges.push({ text: '+' + n, cls: 'sc-meta-green' });
          }
          break;
        }
        case 'Write': {
          const inp = entry.input || {};
          if (inp.content) {
            const n = this._countLines(inp.content);
            badges.push({ text: '+' + n, cls: 'sc-meta-green' });
          }
          break;
        }
        case 'Edit': {
          const inp = entry.input || {};
          const delta = window.AutonomyDiffLines.lineDiffCounts(
            inp.old_string || '', inp.new_string || ''
          );
          if (delta.added > 0) {
            badges.push({ text: '+' + delta.added, cls: 'sc-meta-green' });
          }
          if (delta.removed > 0) {
            badges.push({ text: '\u2212' + delta.removed, cls: 'sc-meta-red' });
          }
          break;
        }
        case 'Agent': {
          const dur = this._duration(entry, result);
          if (dur != null) badges.push({ text: this.fmtDuration(dur), cls: 'sc-meta-gray' });
          if (result && result.tool_calls != null) {
            badges.push({ text: result.tool_calls + ' calls', cls: 'sc-meta-gray' });
          }
          break;
        }
        case 'Skill': {
          const approx = this.skillContext(entry) && this.fmtApproxTokens(result.estimated_tokens);
          if (approx) badges.push({ text: approx, cls: 'sc-meta-gray' });
          break;
        }
        case 'TaskCreate':
          // Leading chip is the tool label; a status badge is redundant at creation.
          break;
        case 'TaskUpdate': {
          // Leading chip is hidden by the template (see session-entries.html);
          // the status icon rendered by todoStatusIcon() serves as the indicator.
          const ann = entry.todo_annotation || entry.input || {};
          const status = ann.status || '';
          if (status && status !== 'pending') {
            badges.push({
              text: status.replace('_', ' '),
              cls: status === 'completed' ? 'sc-meta-green' : 'sc-meta-running',
            });
          }
          break;
        }
      }
      return badges;
    },

    hasOutput(entry) {
      if (!entry || entry.type !== 'tool_use') return false;
      const result = this._resultMap[entry.tool_id];
      return !!(result && result.content);
    },

    /** The injected skill body paired to this Skill tool_use, if any. */
    skillContext(entry) {
      if (!entry || entry.type !== 'tool_use') return null;
      const result = this._resultMap[entry.tool_id];
      return result && result.result_kind === 'skill_context' ? result : null;
    },

    /** Approximate token badge: ~N tokens, ~N.Nk tokens, ~N.Nm tokens. */
    fmtApproxTokens(n) {
      if (typeof n !== 'number' || !isFinite(n) || n < 0) return '';
      const one = (v) => v.toFixed(1).replace(/\.0$/, '');
      if (n < 1000) return '~' + Math.round(n) + ' tokens';
      if (n < 999950) return '~' + one(n / 1000) + 'k tokens';
      return '~' + one(n / 1000000) + 'm tokens';
    },

    expandViewMode(idx, entry) {
      // A loaded skill has one view: its content. Input is never addressable.
      if (this.skillContext(entry)) return 'output';
      const stored = this._expandView[idx];
      if (stored) return stored;
      return this.hasOutput(entry) ? 'output' : 'input';
    },

    toggleView(idx, entry) {
      if (!this.hasOutput(entry)) return; // no output → no toggle
      if (this.skillContext(entry)) return; // single Content view
      const current = this.expandViewMode(idx, entry);
      this._expandView[idx] = current === 'output' ? 'input' : 'output';
      this._expandView = { ...this._expandView };
    },

    expandContent(entry, idx) {
      if (entry.type === 'tool_use') {
        const result = this._resultMap[entry.tool_id];
        const mode = this.expandViewMode(idx, entry);
        if (mode === 'input') return this._inputSummary(entry);
        if (result && result.content) return result.content;
        return this._inputSummary(entry);
      }
      if (entry.type === 'thinking') return entry.content || '';
      if (entry.type === 'system') return entry.content || '';
      return '';
    },

    // Edit tool, Output tab: render a unified colorized diff of the
    // actual change instead of the post-edit confirmation snippet.
    _editEntryHasDiff(entry) {
      if (!entry || entry.type !== 'tool_use' || entry.tool_name !== 'Edit') return false;
      const inp = entry.input || {};
      return !!(inp.old_string || inp.new_string);
    },

    expandIsDiff(entry, idx) {
      if (!this._editEntryHasDiff(entry)) return false;
      return this.expandViewMode(idx, entry) === 'output';
    },

    expandDiffHTML(entry, idx) {
      if (!this._editEntryHasDiff(entry)) return '';
      const inp = entry.input || {};
      return window.SessionDiff.editDiffHTML(
        inp.old_string || '',
        inp.new_string || '',
        { file_path: inp.file_path || '' }
      );
    },

    groupItemExpandIsDiff(item, dIdx, subIdx) {
      if (!this._editEntryHasDiff(item)) return false;
      return this.groupItemViewMode(dIdx, subIdx, item) === 'output';
    },

    groupItemExpandDiffHTML(item) {
      if (!this._editEntryHasDiff(item)) return '';
      const inp = item.input || {};
      return window.SessionDiff.editDiffHTML(
        inp.old_string || '',
        inp.new_string || '',
        { file_path: inp.file_path || '' }
      );
    },

    _inputSummary(entry) {
      const inp = entry.input || {};
      const name = entry.tool_name || '';
      switch (name) {
        case 'Bash':
          return inp.command || '';
        case 'exec_command': {
          const cmd = inp.command || inp.cmd || '';
          const cwd = inp.cwd || inp.workdir || '';
          const parts = [];
          if (cwd) parts.push('cwd: ' + cwd);
          if (cmd) parts.push('$ ' + cmd);
          return parts.join('\n');
        }
        case 'Edit': {
          const parts = [];
          if (inp.old_string) parts.push('--- old\n' + inp.old_string);
          if (inp.new_string) parts.push('+++ new\n' + inp.new_string);
          return parts.join('\n\n') || inp.file_path || '';
        }
        case 'Read':
          return inp.file_path || '';
        case 'Write':
          return (inp.file_path || '') + (inp.content ? '\n' + inp.content : '');
        case 'Grep':
          return (inp.pattern || '') + (inp.path ? '\nin ' + inp.path : '');
        case 'Glob':
          return (inp.pattern || '') + (inp.path ? '\nin ' + inp.path : '');
        case 'Agent':
          return inp.prompt || '';
        case 'TaskCreate':
        case 'TaskUpdate': {
          const ann = entry.todo_annotation || {};
          return ann.description || ann.subject || inp.description || inp.subject || '';
        }
        default: {
          const parts = [];
          for (const [k, v] of Object.entries(inp)) {
            if (typeof v === 'string' && v.length > 0 && k !== 'description') {
              parts.push(v);
            }
          }
          return parts.join('\n') || name;
        }
      }
    },

    isExpanded(idx) {
      return !!this._expanded[idx];
    },

    toggleExpand(idx) {
      this._expanded[idx] = !this._expanded[idx];
      // Force Alpine reactivity
      this._expanded = { ...this._expanded };
    },

    /** Returns true if a role-transition gap should precede this entry. */
    hasGap(idx) {
      if (idx === 0) return false;
      const prevD = this.displayEntries[idx - 1];
      const currD = this.displayEntries[idx];
      if (!prevD || !currD) return false;
      // Resolve descriptors to get actual entry types
      const prev = this.resolveEntry(prevD);
      const curr = this.resolveEntry(currD);
      if (!prev || !curr) return false;
      const prevIsUser = prev.type === 'user';
      const currIsUser = curr.type === 'user';
      return prevIsUser !== currIsUser;
    },

    /** System entry: success or failure icon. */
    sysIcon(entry) {
      const c = (entry.content || '').toLowerCase();
      if (c.includes('fail') || c.includes('error') || c.includes('block')) return '\u2717';
      return '\u2713';
    },

    sysIconColor(entry) {
      const c = (entry.content || '').toLowerCase();
      if (c.includes('fail') || c.includes('error') || c.includes('block')) return 'color: #ef4444';
      return 'color: #22c55e';
    },

    // ── Group card helpers ──────────────────────────────────────

    /** Aggregate metadata badges for a tool group. */
    groupMeta(group) {
      const badges = [];
      switch (group.tool_name) {
        case 'Bash': {
          let total = 0, has = false;
          for (const item of group.items) {
            const dur = this._duration(item, this._resultMap[item.tool_id]);
            if (dur != null) { total += dur; has = true; }
          }
          const totalText = this.durationText(total);
          if (has && totalText) badges.push({ text: totalText, cls: 'sc-meta-gray' });
          break;
        }
        case 'exec_command': {
          let total = 0, has = false, failures = 0;
          for (const item of group.items) {
            const result = this._resultMap[item.tool_id];
            const dur = result && result.duration_seconds != null
              ? result.duration_seconds
              : this._duration(item, result);
            if (dur != null) { total += dur; has = true; }
            if (result && result.exit_code !== undefined && result.exit_code !== null && result.exit_code !== 0) failures++;
          }
          const totalText = this.durationText(total);
          if (has && totalText) badges.push({ text: totalText, cls: 'sc-meta-gray' });
          if (failures) badges.push({ text: failures + ' failed', cls: 'sc-meta-red' });
          break;
        }
        case 'Read': {
          let total = 0, has = false;
          for (const item of group.items) {
            const r = this._resultMap[item.tool_id];
            const n = this._resultLineCount(r);
            if (n != null) { total += n; has = true; }
          }
          if (has) badges.push({ text: '+' + total, cls: 'sc-meta-green' });
          break;
        }
        case 'Edit': {
          let added = 0, removed = 0;
          for (const item of group.items) {
            const inp = item.input || {};
            const delta = window.AutonomyDiffLines.lineDiffCounts(
              inp.old_string || '', inp.new_string || ''
            );
            added += delta.added;
            removed += delta.removed;
          }
          if (added) badges.push({ text: '+' + added, cls: 'sc-meta-green' });
          if (removed) badges.push({ text: '\u2212' + removed, cls: 'sc-meta-red' });
          break;
        }
        // Grep, Glob: no badge
      }
      return badges;
    },

    bashStatus(item) {
      const r = this._resultMap[item.tool_id];
      if (!r) return '';
      return r.is_error ? '\u2717' : '\u2713';
    },

    bashStatusColor(item) {
      const r = this._resultMap[item.tool_id];
      if (!r) return '';
      return r.is_error ? 'color: #ef4444' : 'color: #22c55e';
    },

    toggleGroupItem(dIdx, subIdx) {
      const cur = this._groupExpanded[dIdx];
      this._groupExpanded[dIdx] = (cur === subIdx) ? null : subIdx;
      this._groupExpanded = { ...this._groupExpanded };
    },

    isGroupItemExpanded(dIdx, subIdx) {
      return this._groupExpanded[dIdx] === subIdx;
    },

    groupItemViewMode(dIdx, subIdx, item) {
      const stored = this._groupExpandView[dIdx + '-' + subIdx];
      if (stored) return stored;
      return this.hasOutput(item) ? 'output' : 'input';
    },

    toggleGroupItemView(dIdx, subIdx, item) {
      if (!this.hasOutput(item)) return;
      const key = dIdx + '-' + subIdx;
      const current = this.groupItemViewMode(dIdx, subIdx, item);
      this._groupExpandView[key] = current === 'output' ? 'input' : 'output';
      this._groupExpandView = { ...this._groupExpandView };
    },

    groupItemExpandContent(item, dIdx, subIdx) {
      const mode = this.groupItemViewMode(dIdx, subIdx, item);
      if (mode === 'input') return this._inputSummary(item);
      const result = this._resultMap[item.tool_id];
      if (result && result.content) return result.content;
      return this._inputSummary(item);
    },

    // A CrossTalk sender's viewer address. A bare name in the envelope names
    // a session on the machine this transcript runs on, so a transcript
    // viewed from another machine (sessionKey name@machine) gives it that
    // @machine; an address that already names its machine is kept.
    //
    // The parser's own link (entry.href) is built on the machine that read
    // the transcript, with a bare local name; viewed from another machine a
    // /session/ link is therefore rebuilt here with the machine. An
    // envelope's deep link (a mission question) is kept as it is. A sender
    // the parser marked not linkable (a dashboard component, a co-member's
    // session) gets no link.
    crosstalkSenderHref(entry) {
      if (!entry || entry.sender_linkable === false) return null;
      const href = String(entry.href || '');
      const sender = String(entry.sender || '');
      const key = String(this.sessionKey || '');
      const at = key.lastIndexOf('@');
      if (href && !(sender && at > 0 && href.indexOf('/session/') === 0)) return href;
      if (!sender) return null;
      const address = (at > 0 && sender.indexOf('@') === -1) ? sender + key.slice(at) : sender;
      return '/session/' + encodeURIComponent(address);
    },

    // Whose session wrote, when it is another member's; '' for one's own. A
    // member whose name isn't known here comes as the start of their key,
    // which says nothing to a reader.
    crosstalkMember(entry) {
      const member = entry && entry.direction !== 'sent' ? String(entry.member || '') : '';
      return /^[0-9a-f]{12}$/.test(member) ? 'another member' : member;
    },

    // ── Internal helpers ───────────────────────────────────────

    resolveEntry(dEntry) {
      const sessions = Alpine.store('sessions');
      const store = sessions && this.sessionKey ? sessions[this.sessionKey] : null;
      return window.SessionDisplay.resolve(
        dEntry, this.entries,
        store ? store.localEntries : null,
        store ? store._byRef : null);
    },

    _rebuildDisplay() {
      const sessions = Alpine.store('sessions');
      const store = sessions && this.sessionKey ? sessions[this.sessionKey] : null;
      this.displayEntries = window.SessionDisplay.buildAll(
        this.entries, store ? store.localEntries : null);
      // Monotonic display-revision bookkeeping (auto-16g9t): record which
      // merge revision this rebuild covers — no clearable flag, so a
      // synchronous rebuild racing the entries watcher can only repeat
      // idempotent work, never leave a stale-index incremental append.
      this._displayedRev = store ? (store._mergeRev || 0) : 0;
      this._displayedLen = this.entries.length;
    },

    _smartPath(path) {
      if (!path || typeof path !== 'string') return '';
      // Strip common prefix
      let p = path.replace(/^\/workspace\/repo\//, '');
      // Collapse leading segments if too long
      if (p.length > 40) {
        const parts = p.split('/');
        if (parts.length > 2) {
          const file = parts[parts.length - 1];
          const dir = parts[parts.length - 2];
          p = '\u2026/' + dir + '/' + file;
        }
      }
      return p;
    },

    _duration(entry, result) {
      if (!result || !entry.timestamp || !result.timestamp) return null;
      try {
        const t0 = new Date(entry.timestamp).getTime();
        const t1 = new Date(result.timestamp).getTime();
        const diff = (t1 - t0) / 1000;
        return diff >= 0 ? diff : null;
      } catch (_) { return null; }
    },

    /** Returns true when the agent is generating a response (thinking/tool_running).
     *  Uses server-provided activityState when available. Falls back to local
     *  entries scan for history pages where server state is unavailable.
     */
    isAgentWorking() {
      if (!this.isLive) return false;
      // Server-provided activity state takes precedence
      var store = Alpine.store('sessions')[this.sessionKey];
      if (store && store.activityState) {
        var st = store.activityState;
        return st === 'thinking' || st === 'tool_running';
      }
      // Fallback to local entries scan
      var entries = this.entries;
      if (!entries || entries.length === 0) return false;
      var last = entries[entries.length - 1];
      if (last.type === 'user' || last.type === 'crosstalk') return true;
      if (last.type === 'tool_result') return true;
      if (last.type === 'tool_use' && !this._resultMap[last.tool_id]) return true;
      return false;
    },

    _countLines(str) {
      if (!str) return 0;
      // Count newlines + 1 (unless empty)
      let n = 1;
      for (let i = 0; i < str.length; i++) {
        if (str.charCodeAt(i) === 10) n++;
      }
      return n;
    },

    _resultLineCount(result) {
      if (!result) return null;
      if (typeof result.line_count === 'number') return result.line_count;
      if (result.content) return this._countLines(result.content);
      return null;
    },

    _entriesEl() {
      return entriesEl(this);
    },

    onScroll() {
      const el = entriesEl(this);
      if (!el) return;
      const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 50;
      // `autoScroll` is a user-intent latch, not a fresh distance reading.
      // Appending/layout of a new tile can increase scrollHeight and dispatch a
      // scroll event before the viewer's scheduled scroll-to-bottom runs. The
      // old distance-only assignment mistook that transient gap for a user
      // scroll and permanently unlatched. Keep the latch through content growth
      // and programmatic downward motion; only real upward movement disengages
      // it. Once the operator reaches the bottom again, latch back on.
      const priorTop = Number.isFinite(this._lastScrollTop)
        ? this._lastScrollTop
        : el.scrollTop;
      const movedUp = el.scrollTop < priorTop - 1;
      if (atBottom) this.autoScroll = true;
      else if (movedUp) this.autoScroll = false;
      this._lastScrollTop = el.scrollTop;
    },

    resumeScroll() {
      this.autoScroll = true;
      const el = entriesEl(this);
      if (el) {
        el.scrollTop = el.scrollHeight;
        this._lastScrollTop = el.scrollTop;
      }
    },

    removeAttachment(id) {
      this.attachments = this.attachments.filter(a => a.id !== id);
      // Removing the last pending upload releases Send.
      this.uploading = this.attachments.some(a => !a.path && !a.error);
    },

    clearAttachments() {
      this.attachments = [];
      this.uploading = false;
    },

    // ── Turn-correction overlay (auto-edec1.4, delivery auto-hmow2) ────
    //
    // Sparse: only user entries whose message_id matches a row in the
    // session store's single ``_turnCorrections`` map get overlaid.
    // Everything else flows through the unmodified raw rendering path.
    // Reading the store map here (not a viewer-local copy) is what keeps
    // one reactive correction map per browser session store — the SSE
    // handler replaces that map immutably and Alpine re-renders this join.

    _correctionsMap() {
      var store = (window.Alpine && Alpine.store('sessions'))
        ? Alpine.store('sessions')[this.sessionKey]
        : null;
      return (store && store._turnCorrections) || {};
    },

    _correctionFor(entry) {
      if (!entry || entry.type !== 'user') return null;
      var mid = entry.message_id;
      if (!mid) return null;
      return this._correctionsMap()[mid] || null;
    },

    correctionStateFor(entry) {
      var c = this._correctionFor(entry);
      return c ? c.status : '';
    },

    correctionEntryClasses(entry) {
      var state = this.correctionStateFor(entry);
      if (state === 'pending') return 'tc-entry-pending';
      if (state === 'accepted') return 'tc-entry-accepted';
      return '';
    },

    isShowingRawCorrection(entry) {
      if (!entry || !entry.message_id) return false;
      var modes = this._correctionDisplayMode || {};
      return modes[entry.message_id] === 'raw';
    },

    toggleAcceptedCorrectionPreview(entry) {
      if (!entry || !entry.message_id) return;
      var c = this._correctionFor(entry);
      if (!c || c.status !== 'accepted') return;
      var modes = Object.assign({}, this._correctionDisplayMode || {});
      if (modes[entry.message_id] === 'raw') {
        delete modes[entry.message_id];
      } else {
        modes[entry.message_id] = 'raw';
      }
      this._correctionDisplayMode = modes;
    },

    correctionDisplayText(entry) {
      var c = this._correctionFor(entry);
      if (c && c.status === 'accepted') {
        if (this.isShowingRawCorrection(entry)) return entry.content || '';
        return window.SessionDiff.normalizeCorrectionText(c.corrected_text || '');
      }
      return entry.content || '';
    },

    // Harness-emitted scaffolding that the operator never wants to see:
    // each multi-line user paste containing image markers gets split into
    // one tiny user-turn per marker line, e.g. "[Image #43]" and
    // "[Image: source: /tmp/foo.png]". The substrate-driven viewer_attachment
    // tile already shows the image; these turns are pure noise.
    isUserNoise(entry) {
      if (!entry || entry.type !== 'user') return false;
      var content = (entry.content || '').trim();
      if (!content) return false;
      var lines = content.split(/\n+/);
      for (var i = 0; i < lines.length; i++) {
        var line = lines[i].trim();
        if (!line) continue;
        if (!/^\[Image #\d+\]$/i.test(line)
            && !/^\[Image: source: .+\]$/i.test(line)) {
          return false;
        }
      }
      return true;
    },

    correctionFragmentsFor(entry) {
      var c = this._correctionFor(entry);
      if (!c) return [];
      return window.SessionDiff.fragments(
        entry.content || '', window.SessionDiff.normalizeCorrectionText(c.corrected_text || ''));
    },

  };
})();
