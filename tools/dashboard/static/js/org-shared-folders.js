// Organization settings → Shared mounts: every shared folder of the
// organization, its size, last change and lease, and this machine's copy.
// Approved Design Studio design a2357a71 (revision d9a0d998), integrated
// verbatim; only its simulated inputs were replaced. Reads
// GET /api/orgs/{slug}/shared-folders ({service_running, folders: [{id, name,
// description?, workspaces, head: {generation, committed_at, delta_bytes,
// folder_bytes}, lease: null | {session, persona_name}, local}]}). Live: the
// folder service's `shared-folder.changed` {org, folder: {id, local}}, and
// `setting.changed` for the folder, head and lease sets (read again).
// Resume: POST /api/orgs/{slug}/shared-folders/{folder_id}/resume.
// This machine's switch: PUT /api/orgs/{slug}/shared-folders/{folder_id}/enabled
// {enabled}; disabling warns when local.synced_elsewhere is false
// (the route and the field are the folder service's).
(function () {
  'use strict';
  var api = window.AutonomyOrgSettings;
  if (!api) return;
  var TOPIC = 'shared-folder.changed';
  var SETS = ['autonomy.org.shared-folder', 'autonomy.org.shared-folder-head', 'autonomy.org.shared-folder-lease'];

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function request(url, options) {
    options = Object.assign({ headers: { Accept: 'application/json' }, credentials: 'same-origin' }, options || {});
    return fetch(url, options).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        if (!res.ok) throw new Error(body.error || ('HTTP ' + res.status));
        return body;
      });
    });
  }
  function bytes(n) {
    if (n == null) return '—';
    var units = ['B', 'KB', 'MB', 'GB', 'TB'], i = 0;
    while (n >= 1000 && i < units.length - 1) { n /= 1000; i++; }
    return (i === 0 ? String(n) : (n >= 100 ? n.toFixed(0) : n.toFixed(1))) + ' ' + units[i];
  }
  function ago(unixSeconds) {
    var s = Date.now() / 1000 - unixSeconds;
    if (!(s >= 0)) return '';
    if (s < 60) return 'just now';
    if (s < 3600) return Math.floor(s / 60) + ' min ago';
    if (s < 86400) return Math.floor(s / 3600) + ' hr ago';
    var d = Math.floor(s / 86400);
    return d === 1 ? 'yesterday' : d + ' days ago';
  }
  // "N minutes|hours|days" since *unixSeconds*; under a minute is 1 minute.
  function age(unixSeconds) {
    var s = Math.max(0, Date.now() / 1000 - unixSeconds);
    var n = s < 3600 ? Math.max(1, Math.floor(s / 60)) : s < 86400 ? Math.floor(s / 3600) : Math.floor(s / 86400);
    var unit = s < 3600 ? 'minute' : s < 86400 ? 'hour' : 'day';
    return n + ' ' + unit + (n === 1 ? '' : 's');
  }
  function left(seconds) {
    if (seconds == null) return null;
    if (seconds < 60) return Math.max(1, Math.round(seconds)) + ' s left';
    if (seconds < 3600) return Math.round(seconds / 60) + ' min left';
    return Math.round(seconds / 3600) + ' hr left';
  }
  var REASONS = {
    no_holders: 'No peers', holder_refused: 'Refused', transfer_failed: 'Transfer failed',
    transfer_unavailable: 'No transfer', verify_failed: 'Check failed', disk_full: 'Disk full',
    snapshot_tool_failed: 'Tool failed', head_unreadable: 'Bad head', head_conflict: 'Conflict',
  };
  var RESUME_ERRORS = {
    invalid_folder_id: 'Unknown folder', wrong_org: 'Not allowed', service_not_running: 'Not running',
  };
  var LOCK = '<svg viewBox="0 0 16 16" aria-hidden="true"><rect x="3" y="7" width="10" height="7" rx="1.5"/><path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2"/></svg>';

  function Controller(slug, root, view) {
    this.slug = slug;
    this.root = root;
    this.running = view.service_running !== false;
    this.folders = view.folders || [];
    this.resuming = {};
    this.switching = {};
    this.confirming = null;
    this.errors = {};
  }

  Controller.prototype.folder = function (id) {
    return this.folders.filter(function (f) { return f.id === id; })[0];
  };

  // This machine's status: {tone, text, sub}.
  Controller.prototype.status = function (f) {
    if (!this.running) return { tone: 'muted', text: 'Not running' };
    var local = f.local || {};
    switch (local.state) {
      case 'current': return { tone: 'good', text: 'Up to date' };
      case 'behind': return { tone: 'warn', text: 'Behind' };
      case 'syncing': return { tone: 'busy', text: 'Syncing' };
      case 'failed': return { tone: 'bad', text: 'Failed', sub: REASONS[local.reason] || local.reason };
      case 'suspended': return { tone: 'bad', text: 'Suspended', sub: REASONS[local.reason] || local.reason, resume: true };
      case 'disabled': return { tone: 'muted', text: 'Disabled' };
      default: return { tone: 'muted', text: '—' };
    }
  };

  Controller.prototype.transferHtml = function (t) {
    var pct = t.total_bytes ? Math.min(100, 100 * t.received_bytes / t.total_bytes) : 0;
    var peers = (t.sources || []).length;
    var parts = [bytes(t.received_bytes) + ' of ' + bytes(t.total_bytes)];
    if (t.rate_bytes_per_s) parts.push(bytes(t.rate_bytes_per_s) + '/s');
    if (peers) parts.push(peers + (peers === 1 ? ' peer' : ' peers'));
    if (left(t.seconds_left)) parts.push(left(t.seconds_left));
    return '<div class="sf-span sf-transfer">'
      + '<div class="sf-bar" role="progressbar" aria-label="Received" aria-valuemin="0" aria-valuemax="100" aria-valuenow="' + Math.floor(pct) + '"><i style="width:' + pct.toFixed(1) + '%"></i></div>'
      + '<p class="sf-numbers">' + esc(parts.join(' · ')) + '</p></div>';
  };

  Controller.prototype.rowHtml = function (f) {
    var st = this.status(f);
    var head = f.head;
    var local = f.local || {};
    var lease = f.lease
      ? '<span class="sf-lease">' + LOCK + '<span>' + esc(f.lease.persona_name || 'Unknown member') + '</span></span>'
        + '<em class="sf-session" title="' + esc(f.lease.session) + '">' + esc(f.lease.session) + '</em>'
      : '<span class="sf-free">Free</span>';
    var ws = (f.workspaces || []).map(function (w) { return '<span>' + esc(w) + '</span>'; }).join('');
    return '<div class="mem-trow sf-grid" data-folder-row="' + esc(f.id) + '">'
      + '<div class="mem-main"><div class="mem-line1"><strong>' + esc(f.name) + '</strong></div>'
      + (f.description ? '<div class="mem-line2">' + esc(f.description) + '</div>' : '') + '</div>'
      + '<div class="sf-vals">'
      + '<span class="sf-c sf-num"><small>Size</small>' + esc(head ? bytes(head.folder_bytes) : '—') + '</span>'
      + '<span class="sf-c sf-num"><small>Last change</small>' + (head
        ? esc(ago(head.committed_at)) + '<em>' + esc(bytes(head.delta_bytes)) + '</em>'
        : '—') + '</span>'
      + '<span class="sf-c"><small>Lease</small>' + lease + '</span>'
      + '<span class="sf-c sf-status ' + st.tone + '" data-testid="sf-status-' + esc(f.id) + '"><small>This machine</small>'
      + '<span class="sf-state">' + esc(st.text) + this.switchHtml(f) + '</span>'
      + (st.sub ? '<em>' + esc(st.sub) + '</em>' : '')
      + (st.resume ? '<button type="button" class="mem-secondary sf-resume" data-resume="' + esc(f.id) + '"'
        + (this.resuming[f.id] ? ' disabled>Resuming' : '>Resume') + '</button>' : '')
      + (this.errors[f.id] ? '<em class="sf-error">' + esc(this.errors[f.id]) + '</em>' : '') + '</span>'
      + '</div>'
      + (ws ? '<div class="sf-span sf-ws" aria-label="Workspaces">' + ws + '</div>' : '')
      + (this.running && local.state === 'syncing' && local.transfer ? this.transferHtml(local.transfer) : '')
      + (this.confirming === f.id ? this.confirmHtml(f) : '')
      + '</div>';
  };

  // This machine's per-folder switch: on unless the folder is disabled here.
  Controller.prototype.switchHtml = function (f) {
    if (!this.running) return '';
    var on = (f.local || {}).state !== 'disabled';
    return '<button type="button" role="switch" class="asset-publication-switch' + (on ? ' is-on' : '') + '"'
      + ' aria-checked="' + on + '" aria-label="' + esc((on ? 'Disable ' : 'Enable ') + f.name + ' on this machine') + '"'
      + ' data-switch="' + esc(f.id) + '"' + (this.switching[f.id] || this.confirming === f.id ? ' disabled' : '')
      + '><span></span></button>';
  };

  Controller.prototype.confirmHtml = function (f) {
    var size = f.head ? bytes(f.head.folder_bytes) : null;
    var local = f.local || {};
    var only = local.state === 'current' && local.synced_elsewhere === false
      && f.head && local.generation === f.head.generation;
    return '<div class="sf-span sf-confirm" role="alertdialog" aria-label="Disable on this machine">'
      + '<span>Disable on this machine' + (size ? ' · deletes ' + esc(size) + ' here' : '')
      + (only ? '<strong class="sf-only">⚠️ Your latest changes committed ' + esc(age(f.head.committed_at))
        + ' ago have not finished synchronizing. Disabling the mount now could lose your changes!</strong>' : '')
      + '</span>'
      + '<span class="sf-confirm-actions"><button type="button" class="mem-secondary" data-confirm-cancel>Cancel</button>'
      + '<button type="button" class="mem-danger-sm" data-confirm-disable="' + esc(f.id) + '">Disable</button></span></div>';
  };

  Controller.prototype.setEnabled = function (id, enabled) {
    var self = this;
    this.confirming = null;
    this.switching[id] = true;
    delete this.errors[id];
    this.render();
    request('/api/orgs/' + encodeURIComponent(this.slug) + '/shared-folders/' + encodeURIComponent(id) + '/enabled', {
      method: 'PUT',
      headers: { Accept: 'application/json', 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: enabled }),
    }).then(function (result) {
      delete self.switching[id];
      if (result.local) self.applyLocal(id, result.local); else self.render();
    }).catch(function (err) {
      delete self.switching[id];
      self.errors[id] = (err && err.message) || String(err);
      self.render();
    });
  };

  Controller.prototype.render = function () {
    var self = this;
    var head = '<div class="sf-grid sf-head" aria-hidden="true"><span>Folder</span><span class="sf-vals">'
      + '<span class="sf-num">Size</span><span class="sf-num">Last change</span>'
      + '<span>Lease</span><span>This machine</span></span></div>';
    var rows = this.folders.map(function (f) { return '<div>' + self.rowHtml(f) + '</div>'; }).join('');
    this.root.innerHTML = '<div class="mem-section"><div class="mem-table" data-testid="shared-folders">'
      + (rows ? head + rows : '<div class="mem-empty" style="border:0">No shared folders.</div>')
      + '</div></div>';
    this.root.querySelectorAll('[data-switch]').forEach(function (button) {
      button.addEventListener('click', function () {
        var id = button.getAttribute('data-switch');
        if (button.getAttribute('aria-checked') === 'true') { self.confirming = id; self.render(); }
        else self.setEnabled(id, true);
      });
    });
    var cancel = this.root.querySelector('[data-confirm-cancel]');
    if (cancel) cancel.addEventListener('click', function () { self.confirming = null; self.render(); });
    var disable = this.root.querySelector('[data-confirm-disable]');
    if (disable) disable.addEventListener('click', function () { self.setEnabled(disable.getAttribute('data-confirm-disable'), false); });
    this.root.querySelectorAll('[data-resume]').forEach(function (button) {
      button.addEventListener('click', function () {
        self.resume(button.getAttribute('data-resume'));
      });
    });
  };

  // Resume a suspended folder on this machine; the service answers with
  // the folder's new local status.
  Controller.prototype.resume = function (id) {
    var self = this;
    if (this.resuming[id]) return;
    this.resuming[id] = true;
    delete this.errors[id];
    this.render();
    request('/api/orgs/' + encodeURIComponent(this.slug) + '/shared-folders/' + encodeURIComponent(id) + '/resume',
            { method: 'POST' }).then(function (result) {
      delete self.resuming[id];
      if (result.local) self.applyLocal(id, result.local); else self.render();
    }).catch(function (err) {
      delete self.resuming[id];
      var code = (err && err.message) || String(err);
      self.errors[id] = RESUME_ERRORS[code] || code;
      self.render();
    });
  };

  // This machine's status for one folder changed. Received bytes never go
  // backwards on screen within one transfer.
  Controller.prototype.applyLocal = function (id, local) {
    var f = this.folder(id);
    if (!f) return;
    var before = f.local && f.local.transfer;
    var after = local && local.transfer;
    if (before && after && before.to_generation === after.to_generation
        && after.received_bytes < before.received_bytes) {
      after.received_bytes = before.received_bytes;
    }
    f.local = local;
    this.render();
  };

  Controller.prototype.reload = function () {
    var self = this;
    request('/api/orgs/' + encodeURIComponent(this.slug) + '/shared-folders').then(function (view) {
      self.running = view.service_running !== false;
      self.folders = view.folders || [];
      self.render();
    }).catch(function () {});
  };

  api.register({
    id: 'shared-folders',
    label: 'Shared mounts',
    windowTitle: 'Shared mounts',
    order: 14,
    render: function (slug) {
      var root = document.createElement('section');
      root.className = 'org-shared-folders';
      root.innerHTML = '<div class="orgset-loading">Loading…</div>';
      return request('/api/orgs/' + encodeURIComponent(slug) + '/shared-folders').then(function (view) {
        var controller = new Controller(slug, root, view);
        controller.render();
        var shown = false;
        function gone() {
          if (root.isConnected) { shown = true; return false; }
          return shown;
        }
        function onLocal(data) {
          if (gone()) { window.unregisterHandler(TOPIC, onLocal); return; }
          if (data && data.org === slug && data.folder) controller.applyLocal(data.folder.id, data.folder.local);
        }
        function onSetting(data) {
          if (gone()) { window.unregisterHandler('setting.changed', onSetting); return; }
          // A row applied by sync names no organization: read again anyway.
          if (data && (!data.org || data.org === slug) && SETS.indexOf(data.set_id) !== -1) controller.reload();
        }
        if (window.registerHandler) {
          window.registerHandler(TOPIC, onLocal);
          window.registerHandler('setting.changed', onSetting);
        }
        return root;
      });
    },
  });
})();
