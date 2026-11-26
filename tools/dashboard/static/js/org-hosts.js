// Organization settings → Hosts (auto-vqd76): one card per host of the
// organization, with its label, one status word from one classifier (Ready /
// Full · check / Offline since / Not serving), CPU, memory and disk meters in
// the launch chooser's style, and its VM count; opening a card offers Remove
// from organization. Approved Design Studio design 3ccb4b19 (revision
// b46a76d0, operator 2026-11-25: "That's acceptable!"), integrated verbatim;
// only its simulated inputs were replaced. Reads GET /api/orgs/{slug}/hosts
// ({hosts: [{label, claim_id, state, since, check, reason, resources, vms}]},
// the classifier is fleet_machines.host_state). Remove revokes the host's own
// claim in the organization's ledger (graph://eb245082-b76 L4), signed by the
// operator's root as Membership signs a member's removal
// (AutonomyOrgMembership.signAndPostRevoke).
(function () {
  'use strict';
  var api = window.AutonomyOrgSettings;
  if (!api) return;

  function request(url) {
    return fetch(url, { headers: { Accept: 'application/json' }, credentials: 'same-origin' })
      .then(function (res) {
        return res.json().catch(function () { return {}; }).then(function (body) {
          if (!res.ok) throw new Error(body.error || ('HTTP ' + res.status));
          return body;
        });
      });
  }
  function el(tag, cls, text) {
    var node = document.createElement(tag);
    if (cls) node.className = cls;
    if (text != null) node.textContent = text;
    return node;
  }
  // Plain words for a refusal code the host's org connector reports.
  var REASONS = {
    'membership-proof-unavailable': "This host's membership could not be proved.",
  };
  var CHECKS = { memory: 'memory', cpu: 'CPU', disk: 'disk' };
  var ICON = '<svg class="lmt-icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2.5" y="2.5" width="11" height="4.5" rx="1.2"></rect><rect x="2.5" y="9" width="11" height="4.5" rx="1.2"></rect><path d="M5 4.75h.01M5 11.25h.01"></path></svg>';
  function gbText(gb) {
    if (gb == null) return '?';
    return gb >= 1000 ? (gb / 1024).toFixed(1) + ' TB' : (gb >= 100 ? Math.round(gb) : gb.toFixed(1)) + ' GB';
  }
  // *since*: epoch seconds (the host's event stream lost), as the API sends it.
  function clock(since) {
    var d = new Date(since * 1000);
    if (isNaN(d)) return '';
    var t = d.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
    var now = new Date();
    if (d.toDateString() === now.toDateString()) return t;
    return d.toLocaleDateString([], { month: 'short', day: 'numeric' }) + ' ' + t;
  }
  // The one classifier's state, as one word.
  function status(h) {
    switch (h.state) {
      case 'ready': return { tone: 'good', text: 'Ready' };
      case 'full': return { tone: 'warn', text: 'Full' + (h.check ? ' · ' + (CHECKS[h.check] || h.check) : '') };
      case 'offline': return { tone: 'bad', text: h.since ? 'Offline since ' + clock(h.since) : 'Offline' };
      case 'not_serving': return { tone: 'bad', text: 'Not serving', reason: REASONS[h.reason] || h.reason };
      default: return { tone: 'muted', text: '—' };
    }
  }
  // One meter, as the launch chooser draws it: used fraction drives fill
  // and severity (accent under 70%, warning to 90%, danger above).
  function meter(h, kind) {
    var r = h.resources;
    if (!r) return { pct: null, tone: 'none', text: '—' };
    var used = 0, text = '';
    if (kind === 'cpu') {
      used = r.cpus ? r.load_1m / r.cpus : 0;
      text = 'load ' + (r.load_1m != null ? r.load_1m.toFixed(1) : '?') + ' of ' + r.cpus + ' cores';
    } else if (kind === 'ram') {
      used = r.ram_total_gb ? 1 - (r.ram_free_gb / r.ram_total_gb) : 0;
      text = gbText(r.ram_free_gb) + ' free of ' + gbText(r.ram_total_gb);
    } else {
      used = r.disk_total_gb ? 1 - (r.disk_free_gb / r.disk_total_gb) : 0;
      text = gbText(r.disk_free_gb) + ' free of ' + gbText(r.disk_total_gb);
    }
    var pct = Math.max(0, Math.min(100, Math.round(used * 100)));
    var tone = used >= 0.9 ? 'danger' : (used >= 0.7 ? 'warning' : 'accent');
    return { pct: pct, tone: tone, text: text };
  }
  var METERS = [{ k: 'cpu', label: 'CPU' }, { k: 'ram', label: 'Memory' }, { k: 'disk', label: 'Disk' }];

  function Screen(slug) {
    this.slug = slug;
    this.hosts = [];
    this.orgName = slug;
    this.genesisId = null;
    this.opened = null;
    this.confirming = null;
    this.root = el('section', 'org-hosts');
  }
  Screen.prototype.load = function () {
    var self = this;
    var slug = encodeURIComponent(this.slug);
    return Promise.all([
      request('/api/orgs/' + slug + '/hosts'),
      request('/api/orgs/' + slug + '/membership'),
      request('/api/orgs').catch(function () { return {}; }),
    ]).then(function (loaded) {
      self.hosts = loaded[0].hosts;
      self.genesisId = loaded[1].genesis_id;
      var row = ((loaded[2] || {}).orgs || []).find(function (o) { return o.org && o.org.slug === self.slug; });
      var payload = (row && row.identity && row.identity.payload) || {};
      self.orgName = payload.name || self.slug;
      self.render();
      return self.root;
    });
  };
  Screen.prototype.toggle = function (h) {
    this.confirming = null;
    this.opened = this.opened === h.label ? null : h.label;
    this.render();
  };
  // Remove: the operator's root signs the revoke of the host's own claim.
  Screen.prototype.remove = function (h) {
    var self = this;
    var title = 'Remove ' + h.label + ' from ' + this.orgName;
    var opened = null;
    var detail = 'Unlock your personal root to sign the removal.';
    // Membership's ceremony seam (AutonomyMembershipTestHooks.openRoot), as
    // the shared revoke reads its ledger modules from it.
    var hooks = window.AutonomyMembershipTestHooks || {};
    var unlock = hooks.openRoot
      ? Promise.resolve(hooks.openRoot({ title: title, detail: detail }))
      : import('/static/js/ceremony/open-root.js').then(function (module) {
        return module.openRoot({ title: title, detail: detail });
      });
    return unlock.then(function (root) {
      opened = root;
      if (!opened) return null;
      return window.AutonomyOrgMembership.signAndPostRevoke(
        self.slug, self.genesisId, opened, { type: 'revoke', target_event: h.claim_id }
      ).then(function () {
        self.opened = null;
        self.confirming = null;
        return self.load();
      });
    }).catch(function (error) {
      if (typeof window.showToast === 'function') {
        window.showToast(h.label + ' was not removed: ' + ((error && error.message) || error), 'error');
      }
    }).finally(function () {
      if (opened && opened.seed && opened.seed.fill) opened.seed.fill(0);
    });
  };
  Screen.prototype.card = function (h) {
    var self = this;
    var st = status(h);
    var card = el('div', 'mem-table host-card');
    card.setAttribute('data-host', h.label);
    var open = el('button', 'host-open');
    open.type = 'button';
    open.setAttribute('aria-expanded', this.opened === h.label ? 'true' : 'false');
    open.addEventListener('click', function () { self.toggle(h); });
    var head = el('div', 'lmt-head');
    var name = el('span', 'lmt-name');
    name.style.setProperty('--machine', window.machineColor(h.label));
    name.innerHTML = ICON;
    name.appendChild(el('span', null, h.label));
    head.appendChild(name);
    var word = el('span', 'mem-word ' + st.tone, st.text);
    word.setAttribute('data-testid', 'host-status-' + h.label);
    head.appendChild(word);
    if (h.vms != null) head.appendChild(el('span', 'lmt-live', h.vms + (h.vms === 1 ? ' VM' : ' VMs')));
    var chev = el('span', 'orgset-thing-chev', '⌄');
    if (h.vms == null) chev.style.marginLeft = 'auto';
    head.appendChild(chev);
    open.appendChild(head);
    METERS.forEach(function (m) {
      var v = meter(h, m.k);
      var row = el('div', 'lmt-meter');
      row.title = v.pct == null ? m.label : m.label + ': ' + v.pct + '% used';
      var line = el('div', 'lmt-meter-row');
      line.appendChild(el('span', 'lmt-meter-label', m.label));
      line.appendChild(el('span', 'lmt-meter-value', v.text));
      row.appendChild(line);
      var track = el('div', 'lmt-track lmt-' + v.tone);
      if (v.pct != null) {
        var fill = el('div', 'lmt-fill');
        fill.style.width = v.pct + '%';
        track.appendChild(fill);
      }
      row.appendChild(track);
      open.appendChild(row);
    });
    card.appendChild(open);
    if (this.opened === h.label) {
      var detail = el('div', 'mem-detail');
      if (st.reason) detail.appendChild(el('p', 'host-reason', st.reason));
      if (this.confirming !== h.label) {
        var actions = el('div', 'mem-detail-actions');
        var remove = el('button', 'mem-secondary danger', 'Remove from organization');
        remove.type = 'button';
        remove.setAttribute('data-testid', 'host-remove-' + h.label);
        remove.addEventListener('click', function () { self.confirming = h.label; self.render(); });
        actions.appendChild(remove);
        detail.appendChild(actions);
      } else {
        var confirm = el('div', 'sf-confirm');
        confirm.setAttribute('role', 'alertdialog');
        confirm.setAttribute('aria-label', 'Remove from organization');
        confirm.appendChild(el('span', null, 'Remove ' + h.label + ' from ' + this.orgName));
        var buttons = el('span', 'sf-confirm-actions');
        var cancel = el('button', 'mem-secondary', 'Cancel');
        cancel.type = 'button';
        cancel.addEventListener('click', function () { self.confirming = null; self.render(); });
        var go = el('button', 'mem-danger-sm', 'Remove');
        go.type = 'button';
        go.setAttribute('data-testid', 'host-remove-confirm-' + h.label);
        go.addEventListener('click', function () { self.remove(h); });
        buttons.appendChild(cancel);
        buttons.appendChild(go);
        confirm.appendChild(buttons);
        detail.appendChild(confirm);
      }
      card.appendChild(detail);
    }
    return card;
  };
  Screen.prototype.render = function () {
    var section = el('div', 'mem-section');
    if (!this.hosts.length) {
      var empty = el('div', 'mem-empty', 'This organization has no hosts.');
      empty.setAttribute('data-testid', 'hosts-empty');
      section.appendChild(empty);
    } else {
      var list = el('div', 'host-list');
      list.setAttribute('data-testid', 'hosts');
      this.hosts.forEach(function (h) { list.appendChild(this.card(h)); }, this);
      section.appendChild(list);
    }
    this.root.replaceChildren(section);
  };

  api.register({
    id: 'hosts',
    label: 'Hosts',
    windowTitle: 'Hosts',
    order: 40,
    render: function (slug) { return new Screen(slug).load(); },
  });
})();
