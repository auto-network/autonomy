// Organization settings → Capabilities: choose a workspace, switch its
// capabilities on or off. Approved Design Studio design acebc86a
// ("Organization settings — Capabilities screen", v4), integrated verbatim;
// only the simulated inputs were replaced. Reads
// GET /api/orgs/{slug}/capabilities ({capabilities, workspaces: [{id, name,
// description?, capabilities}]}); a switch writes
// PUT /api/orgs/{slug}/workspaces/{workspace}/capabilities/{contract} {enabled}.
(function () {
  'use strict';
  var api = window.AutonomyOrgSettings;
  if (!api) return;

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function request(url, options) {
    options = options || {};
    options.headers = Object.assign({ Accept: 'application/json' }, options.headers || {});
    options.credentials = 'same-origin';
    return fetch(url, options).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        if (!res.ok) throw new Error(body.error || ('HTTP ' + res.status));
        return body;
      });
    });
  }

  function Controller(slug, root, view) {
    this.slug = slug;
    this.root = root;
    this.view = view;
    this.search = '';
    this.open = null;
    this.saving = {};
    this.error = null;
  }

  Controller.prototype.byContract = function () {
    var out = {};
    (this.view.capabilities || []).forEach(function (c) { out[c.contract] = c; });
    return out;
  };

  Controller.prototype.filtered = function () {
    var q = this.search.trim().toLowerCase();
    return (this.view.workspaces || []).filter(function (w) {
      return !q || w.name.toLowerCase().indexOf(q) !== -1
        || (w.description || '').toLowerCase().indexOf(q) !== -1;
    });
  };

  Controller.prototype.onCount = function (ws) {
    return ws.capabilities.filter(function (c) { return c.state === 'enabled'; }).length;
  };

  Controller.prototype.detailHtml = function (ws) {
    var self = this;
    var info = this.byContract();
    var items = ws.capabilities.map(function (cell) {
      var c = info[cell.contract] || { name: cell.contract, summary: '' };
      var key = ws.id + ':' + cell.contract;
      var on = cell.state !== 'off';
      return '<li class="cap-item" data-testid="cap-' + esc(key) + '">'
        + '<div class="cap-text"><div class="cap-name">' + esc(c.name) + '</div>'
        + (c.summary ? '<p class="cap-summary">' + esc(c.summary) + '</p>' : '')
        + (cell.state === 'broken' ? '<p class="cap-problem">' + esc(cell.reason || 'Turned on, but it can’t be used.') + '</p>' : '')
        + '</div>'
        + '<button type="button" role="switch" class="asset-publication-switch' + (on ? ' is-on' : '') + '"'
        + ' aria-checked="' + (on ? 'true' : 'false') + '"'
        + ' aria-label="' + esc((on ? 'Turn off ' : 'Turn on ') + c.name + ' for ' + ws.name) + '"'
        + ' data-workspace="' + esc(ws.id) + '" data-contract="' + esc(cell.contract) + '"'
        + (self.saving[key] ? ' disabled' : '') + '><span></span></button>'
        + '</li>';
    }).join('');
    return '<div class="mem-detail"><ul class="cap-list">' + items + '</ul>'
      + '<p class="mem-hint">New sessions in ' + esc(ws.name) + ' start with these. Running sessions keep what they started with.</p></div>';
  };

  Controller.prototype.render = function () {
    var self = this;
    var rows = this.filtered().map(function (ws) {
      var n = self.onCount(ws), total = ws.capabilities.length;
      var broken = ws.capabilities.some(function (c) { return c.state === 'broken'; });
      return '<div><div class="mem-trow" role="button" tabindex="0" aria-expanded="' + (self.open === ws.id) + '" data-workspace-row="' + esc(ws.id) + '">'
        + '<span class="mem-avatar">' + esc(ws.name.charAt(0).toUpperCase()) + '</span>'
        + '<div class="mem-main"><div class="mem-line1"><strong>' + esc(ws.name) + '</strong></div>'
        + (ws.description ? '<div class="mem-line2">' + esc(ws.description) + '</div>' : '') + '</div>'
        + (broken ? '<span class="mem-chip mem-chip-warn">Problem</span>' : '')
        + '<span class="mem-when' + (n ? ' on' : '') + '">' + n + ' of ' + total + '</span>'
        + '</div>' + (self.open === ws.id ? self.detailHtml(ws) : '') + '</div>';
    }).join('') || '<div class="mem-empty" style="border:0">No workspace matches.</div>';
    this.root.innerHTML = (this.error ? '<p class="mem-error">' + esc(this.error) + '</p>' : '')
      + '<div class="mem-section">'
      + '<input type="search" class="mem-search" placeholder="Search workspaces" aria-label="Search workspaces" value="' + esc(this.search) + '">'
      + '<div class="mem-table" data-testid="capabilities-workspaces">' + rows + '</div></div>';
    this.bind();
  };

  Controller.prototype.toggle = function (wsId, contract) {
    var self = this;
    var key = wsId + ':' + contract;
    if (this.saving[key]) return;
    var ws = this.view.workspaces.filter(function (w) { return w.id === wsId; })[0];
    var cell = ws.capabilities.filter(function (c) { return c.contract === contract; })[0];
    var enabled = cell.state === 'off';
    this.saving[key] = true;
    this.error = null;
    this.render();
    request('/api/orgs/' + encodeURIComponent(this.slug) + '/workspaces/' + encodeURIComponent(wsId)
            + '/capabilities/' + encodeURIComponent(contract), {
      method: 'PUT',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: enabled }),
    }).then(function (result) {
      cell.state = result.state;
      if (result.reason) cell.reason = result.reason; else delete cell.reason;
    }).catch(function (err) {
      self.error = (err && err.message) || String(err);
    }).finally(function () {
      delete self.saving[key];
      self.render();
    });
  };

  Controller.prototype.bind = function () {
    var self = this;
    var search = this.root.querySelector('.mem-search');
    search.addEventListener('input', function () {
      self.search = search.value;
      var at = search.selectionStart;
      self.render();
      var again = self.root.querySelector('.mem-search');
      again.focus();
      again.setSelectionRange(at, at);
    });
    this.root.querySelectorAll('[data-workspace-row]').forEach(function (row) {
      function flip() {
        var id = row.getAttribute('data-workspace-row');
        self.open = self.open === id ? null : id;
        self.render();
      }
      row.addEventListener('click', flip);
      row.addEventListener('keydown', function (e) {
        if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); flip(); }
      });
    });
    this.root.querySelectorAll('.asset-publication-switch').forEach(function (button) {
      button.addEventListener('click', function () {
        self.toggle(button.getAttribute('data-workspace'), button.getAttribute('data-contract'));
      });
    });
  };

  api.register({
    id: 'capabilities',
    label: 'Capabilities',
    windowTitle: 'Workspace capabilities',
    order: 12,
    render: function (slug) {
      var root = document.createElement('section');
      root.className = 'org-capabilities';
      root.innerHTML = '<div class="orgset-loading">Loading…</div>';
      return request('/api/orgs/' + encodeURIComponent(slug) + '/capabilities').then(function (view) {
        var controller = new Controller(slug, root, view);
        controller.render();
        return root;
      });
    },
  });
})();
