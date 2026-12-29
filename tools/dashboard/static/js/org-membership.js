// Approved Design Studio revision 8c40dd8d-346b-4da7-ae54-8d0c71e1ba64
// (design 0e0af1a3, "Organization Membership — Settings Screen").
// The DOM below is the approved artifact materialized as a production screen;
// only the simulated inputs were replaced: the projection comes from
// GET /api/orgs/{slug}/membership, and the ceremonies run the real
// openRoot + ledger-event + invitation modules. Epic auto-6v1l3;
// decision note graph://9282a825-4ce.
(function () {
  'use strict';
  var api = window.AutonomyOrgSettings;
  if (!api) return;
  var lastPending = 0;

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  var ICONS = {
    share: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3v12M8 6.5 12 3l4 3.5M5 13v7h14v-7"/></svg>',
    copy: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="8" y="8" width="12" height="12" rx="2"/><path d="M16 8V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v8a2 2 0 0 0 2 2h2"/></svg>',
    x: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 6l12 12M18 6 6 18"/></svg>',
  };
  function request(url, options) {
    options = options || {};
    options.headers = Object.assign({ Accept: 'application/json' }, options.headers || {});
    options.credentials = 'same-origin';
    return fetch(url, options).then(function (res) {
      return res.json().catch(function () { return {}; }).then(function (body) {
        if (!res.ok) {
          var error = new Error(body.error || ('HTTP ' + res.status));
          error.status = res.status;
          throw error;
        }
        return body;
      });
    });
  }
  function timeLabel(value, fallback) {
    if (!value) return fallback;
    var ms = Number(value);
    var delta = Date.now() - ms;
    if (delta >= 0 && delta < 60000) return Math.max(1, Math.floor(delta / 1000)) + ' sec ago';
    if (delta >= 0 && delta < 3600000) return Math.floor(delta / 60000) + ' min ago';
    if (delta >= 0 && delta < 86400000) return Math.floor(delta / 3600000) + ' hr ago';
    return new Date(ms).toLocaleString([], { month: 'short', day: 'numeric' });
  }
  function remainingLabel(value) {
    var remaining = Number(value) - Date.now();
    if (remaining <= 0) return 'Expired';
    var days = Math.ceil(remaining / 86400000);
    if (days >= 2) return 'Expires in ' + days + ' days';
    var hours = Math.ceil(remaining / 3600000);
    return 'Expires in ' + hours + (hours === 1 ? ' hour' : ' hours');
  }
  function initial(name) { return (name || '?').trim().charAt(0).toUpperCase(); }
  // The organization whose directory is on screen: member photos are
  // attachments in ITS store (replicated to every member by org sync), so
  // the URL names that store explicitly rather than relying on request scope.
  var currentSlug = '';
  function avatarUrl(avatar) {
    if (!avatar) return '';
    if (/^https?:/.test(avatar) || /^data:image\//.test(avatar)) return avatar;
    return '/api/attachment/' + encodeURIComponent(avatar)
      + (currentSlug ? '?org=' + encodeURIComponent(currentSlug) : '');
  }
  //: Display overrides for role names whose ledger form is not simply the
  //: capitalized word. A role NAME is a lowercase ledger fact
  //: (^[a-z0-9._-]{1,64}$, signed into role.define); only its rendering is
  //: capitalized here. Roles the operator defines later — member, admin, or
  //: anything custom — therefore read as words rather than identifiers
  //: without needing an entry each.
  var ROLE_WORDS = {};
  var SCOPE_WORDS = { '*': 'Full authority' };
  function roleWord(roles) {
    return (roles || []).map(function (role) {
      if (ROLE_WORDS[role]) return ROLE_WORDS[role];
      var name = String(role || '');
      return name ? name.charAt(0).toUpperCase() + name.slice(1) : name;
    }).join(' · ');
  }
  // The scope catalog (static/js/scope-catalog.js) names every enforced
  // scope in plain words; a scope it does not know renders raw, never hidden.
  function catalog() { return window.AutonomyScopeCatalog || null; }
  function describeScope(scope) {
    if (SCOPE_WORDS[scope]) return { scope: scope, label: SCOPE_WORDS[scope], unknown: false };
    var cat = catalog();
    return cat ? cat.describeScope(scope) : { scope: scope, label: scope, unknown: true };
  }
  function scopeLabel(scope) { var d = describeScope(scope); return d.unknown ? scope : d.label; }
  // A scope the role ceremony adds to every role that grants organization
  // content (org-role.js withMemberBaseline): shown, never a checkbox, and
  // never counted as removed by a new version.
  function isBaseline(scope) { return describeScope(scope).baseline === true; }
  function chosenScopes(scopes) { return (scopes || []).filter(function (s) { return !isBaseline(s); }); }
  // jsdom seam: tests replace the ceremonies (which need a real root and
  // real modules) without touching the rendering they assert on.
  function hooks() { return window.AutonomyMembershipTestHooks || {}; }
  // Coverage order of the scope lattice (scopes.py pattern_covers), so the
  // editor can say what a narrower version takes away from holders.
  function covers(parent, child) {
    if (parent === '*') return true;
    if (parent.slice(-2) === ':*') return child.indexOf(parent.slice(0, -1)) === 0 || child === parent;
    return child === parent;
  }
  function lostScopes(oldSet, newSet) {
    return (oldSet || []).filter(function (scope) {
      return !(newSet || []).some(function (p) { return covers(p, scope); });
    });
  }

  // Said wherever somebody is let in, beside the request and in the dialog.
  var WHAT_THEY_GET = 'They get a copy of this organization\u2019s notes with their files, its documents, workspaces and settings. What\u2019s said in a session stays with the person who started it.';

  // At an invitation, where this person trusts the organization fully.
  var WHAT_THEY_CAN_CHANGE = 'Members can change this organization\u2019s workspaces, and those workspaces run on this computer with full access.';

  function Controller(slug, root, view) {
    if (root) currentSlug = slug;
    this.slug = slug;
    this.root = root;
    this.view = view;
    this.tab = (view.pending_claims || []).length ? 'invites' : 'members';
    this.memberSearch = '';
    this.roleFilter = null;
    this.expandedMember = null;
    this.expandedRole = null;
    this.confirmDeactivate = null;
    this.mintStep = null;
    this.trustsFully = false;
    this.mintLabel = '';
    this.mintExpiryDays = '7';
    this.mintMaxUses = '1';
    this.mintResult = null;
    this.busy = null;
    this.error = '';
    this.readyClaims = {};
    // A request stays on the computer that answered the newcomer: the
    // person's other computers are asked too, and named when they are silent.
    this.elsewhere = [];       // [{machine_pub, label, reachable, requests}]
    this.approvedElsewhere = {};
    this.tabChosen = false;
    this.roleStep = null;      // null | 'define' | 'version'
    this.roleDraft = null;     // {name, scopes, requires, threshold, baseVersion, baseScopes}
    this.mintRole = null;      // the picker's current choice
    this.removing = null;      // the member the remove view is open for
    this.removeView = null;    // that member's removal view, once loaded
    this.removeOrg = null;     // {name, image} of this organization
    this.removeReason = '';
    this.removeNote = '';
    this.removed = null;       // {name, org}: the show-once removal panel
  }

  // The one shared serializer builds the complete #k=..&t=.. viewer URL from
  // the canonical URL, the per-link channel public key, and the bearer
  // (graph://4f9e881c-a9 §3). Returns null when the result is incomplete —
  // never a bearer-only or key-only URL — so a caller can only ever hand out a
  // complete invitation.
  function buildInviteUrl(canonicalUrl, channelPub, bearer) {
    var util = window.AutonomyInvitationUrl;
    if (!util) return null;
    var built = util.build(canonicalUrl, channelPub, bearer);
    return built.complete ? built.url : null;
  }

  Controller.prototype.inviteLink = function (invite) {
    // The redeemable link is the canonical URL plus BOTH fragment values (the
    // channel key and the retained bearer); the fragment never reaches a
    // server. Null when either value is absent — an invitation minted before
    // the bearer was retained, or a legacy keyless link.
    if (!invite || !invite.join_url) return null;
    return buildInviteUrl(invite.join_url, invite.channel_pub, invite.bearer);
  };
  Controller.prototype.liveInvites = function () {
    return (this.view.invites || []).filter(function (invite) { return invite.status === 'live'; });
  };
  Controller.prototype.pendingClaims = function () {
    var self = this;
    var rows = (this.view.pending_claims || []).slice();
    var seen = {};
    rows.forEach(function (claim) { seen[claim.claim_key] = true; });
    var add = function (claim) {
      if (seen[claim.claim_key]) return;
      if (self.members().some(function (m) { return m.persona === claim.persona_pub; })) return;
      seen[claim.claim_key] = true;
      rows.push(claim);
    };
    this.elsewhere.forEach(function (machine) {
      (machine.requests || []).forEach(function (claim) {
        add(Object.assign({}, claim, { machine: { pub: machine.machine_pub, label: machine.label } }));
      });
    });
    // Approved there, not heard of here yet.
    Object.keys(this.approvedElsewhere).forEach(function (key) { add(self.approvedElsewhere[key]); });
    return rows;
  };
  Controller.prototype.silentMachines = function () {
    return this.elsewhere.filter(function (machine) { return !machine.reachable; });
  };
  // A computer without a name has the start of its key as its label
  // (fleet_machines._label): that is never shown, and several are one line.
  Controller.prototype.silentLines = function () {
    return this.silentMachines().map(function (machine) {
      var named = machine.label && machine.label !== String(machine.machine_pub).slice(0, 12);
      return (named ? machine.label : 'Another of your computers')
        + ' isn\u2019t connected. A request may be waiting there. Turn it on and sign in to Autonomy.';
    }).filter(function (line, i, all) { return all.indexOf(line) === i; });
  };
  Controller.prototype.occupied = function () {
    return !!(this.busy || this.mintStep || this.roleStep || this.removing);
  };
  Controller.prototype.refreshElsewhere = function () {
    var self = this;
    if (!this.view.founded || this.askingElsewhere) return Promise.resolve();
    this.askingElsewhere = true;
    return request('/api/orgs/' + encodeURIComponent(this.slug) + '/join-requests/elsewhere').then(function (reply) {
      self.elsewhere = (reply.machines || []).map(function (machine) {
        // The same name can be another organization on another computer.
        var same = !machine.genesis_id || machine.genesis_id === self.view.genesis_id;
        return Object.assign({}, machine, { requests: same ? machine.requests : [] });
      });
      if (!self.tabChosen && !self.occupied() && self.pendingClaims().length) self.tab = 'invites';
      if (!self.occupied()) self.render();
    }).catch(function () { /* quiet; the next round asks again */ }).then(function () {
      self.askingElsewhere = false;
    });
  };
  Controller.prototype.members = function () { return this.view.members || []; };
  Controller.prototype.filteredMembers = function () {
    var query = this.memberSearch.trim().toLowerCase();
    var filter = this.roleFilter;
    return this.members().filter(function (member) {
      if (filter && !(member.roles || []).includes(filter)) return false;
      if (!query) return true;
      return memberName(member).toLowerCase().includes(query);
    });
  };
  function memberName(member) { return member.display_name || 'Unnamed member'; }
  function claimantName(claim) {
    return (claim.introduction && claim.introduction.display_name) || 'Unnamed requester';
  }
  Controller.prototype.claimProvenance = function (claim) {
    if (claim.invite_binding === 'key') return 'Invitation issued directly to this identity';
    if (claim.invite_label) return 'Via ' + claim.invite_label;
    return 'Via a shareable invitation link';
  };
  Controller.prototype.claimLine = function (claim) {
    var parts = [this.claimProvenance(claim)];
    parts.push('Asked to join ' + timeLabel(claim.submitted_at, ''));
    if (this.approvedElsewhere[claim.claim_key]) return parts.concat('Approved').join(' · ');
    if (claim.need > 1) parts.push(claim.have + ' of ' + claim.need + ' approvals');
    if (this.readyClaims[claim.claim_key]) {
      parts.push("Waiting for their machine to finish joining");
    } else if (claim.ready) {
      parts.push('Approved, but not let in yet');
    }
    return parts.join(' · ');
  };
  Controller.prototype.inviteTitle = function (invite) {
    return invite.label || roleWord([invite.granted_role]) + ' invitation';
  };
  Controller.prototype.inviteLine = function (invite) {
    var parts = [roleWord([invite.granted_role]), remainingLabel(invite.expiry)];
    var uses = invite.uses;
    if (uses && uses.max_uses > 1) parts.push(uses.used + ' of ' + uses.max_uses + ' used');
    if (!invite.join_url) {
      // The bearer existed only in the minting browser; without a published
      // link this invitation can never be redeemed.
      parts.push('No link was published — unusable, deactivate it');
    } else if (!invite.bearer) {
      // Minted before bearers were retained (graph://e75ebdde-6df): the
      // secret never reached the org, so this link cannot be re-rendered.
      // Say so, rather than offering a control that would hand out the URL
      // without it.
      parts.push('Link shown once when created — to send it again, deactivate and invite anew');
    } else if (!invite.channel_pub) {
      // Keyless legacy link: the bearer is retained but no per-link channel
      // key was minted, so a complete secure invitation cannot be built
      // (graph://4f9e881c-a9 §3). A bearer-only URL is never offered.
      parts.push('Link predates secure invitations — deactivate and invite anew to send a new one');
    }
    return parts.filter(Boolean).join(' · ');
  };
  Controller.prototype.roleMemberCount = function (name) {
    return this.members().filter(function (member) {
      return (member.roles || []).includes(name);
    }).length;
  };
  // One entry per distinct label, what every member can do first: the two
  // storage scopes read as one ability, "Write organization data".
  function listedScopes(scopes) {
    var seen = {};
    return (scopes || []).slice().sort(function (a, b) {
      return (isBaseline(b) ? 1 : 0) - (isBaseline(a) ? 1 : 0);
    }).filter(function (scope) {
      var label = scopeLabel(scope);
      if (seen[label]) return false;
      seen[label] = true;
      return true;
    });
  }
  function scopeSummary(role) {
    if (!(role.scope_set || []).length) return 'No organization authority';
    return listedScopes(role.scope_set).map(scopeLabel).join(', ');
  }
  function scopeChipsHtml(scopes) {
    if (!(scopes || []).length) return '<span class="mem-cap mem-cap-none">No organization authority</span>';
    return listedScopes(scopes).map(function (scope) {
      var d = describeScope(scope);
      return d.unknown
        ? '<span class="mem-cap mono" title="Not in the catalog">' + esc(scope) + '</span>'
        : '<span class="mem-cap" title="' + esc(scope) + '">' + esc(d.label) + '</span>';
    }).join('');
  }
  function joinSentence(role) {
    if (role.claim_requires === 'self') return 'Joins immediately on a direct invitation.';
    if (role.claim_requires === 'sponsor') return 'Joins once the inviter approves.';
    var n = role.approver_threshold || 1;
    return 'Joins after ' + n + (n === 1 ? ' approval.' : ' approvals.');
  }
  function joinPolicyLine(role) {
    if (role.claim_requires === 'self') return 'A direct invitation admits immediately';
    if (role.claim_requires === 'sponsor') return 'The inviter approves each request';
    return role.approver_threshold
      + (role.approver_threshold === 1 ? ' approval' : ' approvals') + ' to join';
  }

  // A member's photo that hasn't come to this computer yet: the letter, as
  // for a member without one.
  document.addEventListener('error', function (event) {
    var box = event.target && event.target.parentNode;
    if (!box || event.target.tagName !== 'IMG' || !box.matches || !box.matches('.mem-avatar[data-initial]')) return;
    if (box.dataset.color) box.style.background = box.dataset.color;
    box.textContent = box.dataset.initial;
  }, true);

  function avatarHtml(entity, name, online) {
    var classes = 'mem-avatar' + (online ? ' online' : '');
    var style = entity.color && !entity.avatar ? ' style="background:' + esc(entity.color) + '"' : '';
    if (entity.avatar) {
      return '<span class="' + classes + '" data-initial="' + esc(initial(name)) + '" data-color="' + esc(entity.color || '')
        + '"><img src="' + esc(avatarUrl(entity.avatar)) + '" alt=""></span>';
    }
    return '<span class="' + classes + '"' + style + '>' + esc(initial(name)) + '</span>';
  }

  Controller.prototype.render = function () {
    var self = this;
    lastPending = this.pendingClaims().length;
    var view = this.view;
    if (!view.founded) {
      this.root.innerHTML = '<div class="mem-empty">This organization has no membership ledger yet. Founding it happens when the organization signs on to auto.network for the first time.</div>';
      return;
    }
    if (this.removing) {
      this.root.innerHTML = this.removeHtml();
      this.bindRemove();
      return;
    }
    var html = '';
    if (this.error) html += '<p class="mem-error">' + esc(this.error) + '</p>';
    html += '<nav class="mem-tabs" role="tablist">'
      + '<button type="button" role="tab" data-tab="members" class="' + (this.tab === 'members' ? 'on' : '') + '">Members<sup>' + this.members().length + '</sup></button>'
      + '<button type="button" role="tab" data-tab="invites" class="' + (this.tab === 'invites' ? 'on' : '') + '">Invitations<sup class="' + (lastPending ? 'warn' : '') + '">' + (this.liveInvites().length + lastPending) + '</sup></button>'
      + '<button type="button" role="tab" data-tab="roles" class="' + (this.tab === 'roles' ? 'on' : '') + '">Roles<sup>' + (view.role_defs || []).length + '</sup></button>'
      + '</nav>';
    if (this.tab === 'members') html += this.membersHtml();
    if (this.tab === 'invites') html += this.invitesHtml();
    if (this.tab === 'roles') html += this.rolesHtml();
    this.root.innerHTML = html;
    this.bind();
  };

  Controller.prototype.membersHtml = function () {
    var self = this;
    var html = '';
    if (this.removed) {
      html += '<div class="mem-section"><div class="mem-panel" data-testid="member-removed">'
        + '<p style="margin:0;color:#e5e7eb">' + esc(this.removed.name + ' was removed from ' + this.removed.org + '.') + '</p>'
        + '<div class="mem-panel-actions" style="margin-top:.6rem"><button type="button" class="mem-primary" data-action="removed-done">Done</button></div>'
        + '</div></div>';
    }
    html += '<div class="mem-section">'
      + '<input type="search" class="mem-search" placeholder="Search members" aria-label="Search members" value="' + esc(this.memberSearch) + '">';
    var roles = this.view.role_defs || [];
    if (roles.length > 1) {
      html += '<div class="mem-filters">';
      roles.forEach(function (role) {
        html += '<button type="button" data-role-filter="' + esc(role.name) + '" class="' + (self.roleFilter === role.name ? 'on' : '') + '">' + esc(roleWord([role.name])) + '</button>';
      });
      html += '</div>';
    }
    html += '<div class="mem-table" data-testid="membership-members">' + this.memberRowsHtml() + '</div>'
      + '<p class="mem-count-note" data-count-note' + (this.memberSearch || this.roleFilter ? '' : ' hidden') + '></p></div>';
    return html;
  };
  Controller.prototype.memberRowsHtml = function () {
    var self = this;
    var rows = this.filteredMembers().map(function (member) {
      var name = memberName(member);
      var presence = member.online ? 'Online' : timeLabel(member.last_seen_at, '');
      var expanded = self.expandedMember === member.persona;
      var detail = '';
      if (expanded) {
        var sponsor = self.members().find(function (row) { return row.persona === member.sponsor; });
        var sponsorName = sponsor && sponsor.display_name ? sponsor.display_name : '';
        detail = '<div class="mem-detail"><dl>'
          + '<div><dt>Role</dt><dd>' + esc(roleWord(member.roles)) + '</dd></div>'
          + (member.joined_at ? '<div><dt>Joined</dt><dd>' + esc(timeLabel(member.joined_at, '')) + '</dd></div>' : '')
          + (sponsorName ? '<div><dt>Invited by</dt><dd>' + esc(sponsorName) + '</dd></div>' : '')
          + (member.byline ? '<div><dt>About</dt><dd>' + esc(member.byline) + '</dd></div>' : '')
          + '</dl><div class="mem-detail-actions">'
          + '<button type="button" class="mem-secondary" data-action="message">Message</button>'
          + '<button type="button" class="mem-secondary" data-action="profile">View profile</button>'
          + '</div>' + self.roleActionsHtml(member)
          + (self.view.viewer_may_remove && member.removable_by_viewer && member.persona !== self.view.viewer_persona
            ? '<div class="mem-detail-actions" style="margin-top:.45rem">'
              + '<button type="button" class="mem-secondary danger" data-action="open-remove" data-persona="' + esc(member.persona) + '">Remove from organization</button></div>'
            : '')
          + '</div>';
      }
      return '<div><div class="mem-trow" role="button" tabindex="0" data-member="' + esc(member.persona) + '">'
        + avatarHtml(member, name, member.online)
        + '<div class="mem-tname"><strong>' + esc(name) + '</strong>'
        + (member.persona === self.view.viewer_persona ? '<span class="mem-chip">You</span>' : '')
        + '</div>'
        + '<span class="mem-when' + (member.online ? ' on' : '') + '">' + esc(presence) + '</span>'
        + '</div>' + detail + '</div>';
    }).join('');
    if (!rows) rows = '<div class="mem-empty" style="border:0">No members match.</div>';
    return rows;
  };

  Controller.prototype.invitesHtml = function () {
    var self = this;
    var html = '';
    var pending = this.pendingClaims();
    if (pending.length) {
      html += '<div class="mem-section"><div class="mem-heading"><h2>Join requests</h2></div><p class="mem-gets" data-what-they-get>' + esc(WHAT_THEY_GET) + '</p><div class="mem-list">';
      pending.forEach(function (claim) {
        // Enough approvals but still here: letting them in didn't finish, and
        // approving again finishes it.
        var ready = self.readyClaims[claim.claim_key];
        html += '<article class="mem-row warn" data-claim="' + esc(claim.claim_key) + '">'
          + avatarHtml(claim.introduction || {}, claimantName(claim), false)
          + '<div class="mem-main"><div class="mem-line1"><strong>' + esc(claimantName(claim)) + '</strong></div>'
          + '<div class="mem-line2">' + esc(self.claimLine(claim)) + '</div></div>'
          + (ready
            ? '<span class="mem-word good">Approved</span>'
            : '<button type="button" class="mem-primary" data-action="approve"'
              + (self.busy === 'approve:' + claim.claim_key ? ' disabled' : '') + '>'
              + (self.busy === 'approve:' + claim.claim_key ? 'Approving' : 'Approve') + '</button>')
          + '</article>';
      });
      html += '</div><p class="mem-note">To turn somebody down, deactivate the invitation they came with.</p></div>';
    }
    this.silentLines().forEach(function (line) {
      html += '<p class="mem-line2" style="white-space:normal" data-silent-machine>' + esc(line) + '</p>';
    });
    if (this.mintStep === 'form') html += this.mintFormHtml();
    if (this.mintStep === 'show-once') html += this.showOnceHtml();
    html += '<div class="mem-section"><div class="mem-heading"><h2>Invitations</h2>'
      + (this.mintStep === null ? '<button type="button" class="mem-secondary" data-action="open-mint">Invite</button>' : '')
      + '</div><div class="mem-list">';
    var live = this.liveInvites();
    live.forEach(function (invite) {
      var confirming = self.confirmDeactivate === invite.invite_id;
      html += '<article class="mem-row" data-invite="' + esc(invite.invite_id) + '">'
        + '<div class="mem-main"><div class="mem-line1"><strong>' + esc(self.inviteTitle(invite)) + '</strong></div>'
        + '<div class="mem-line2">' + esc(self.inviteLine(invite)) + '</div></div>';
      if (!confirming) {
        // Share and copy hand out the FULL link — the stored URL plus the
        // retained bearer (graph://e75ebdde-6df). An invitation minted
        // before bearers were retained has none, and offers neither
        // control rather than a link that cannot be redeemed.
        var full = self.inviteLink(invite);
        html += '<span class="mem-actions-row">'
          + (full
            ? '<button type="button" class="mem-icon-btn" data-action="share" aria-label="Share ' + esc(self.inviteTitle(invite)) + '">' + ICONS.share + '</button>'
              + '<button type="button" class="mem-icon-btn" data-action="copy" aria-label="Copy link for ' + esc(self.inviteTitle(invite)) + '">' + ICONS.copy + '</button>'
            : '')
          + '<button type="button" class="mem-icon-btn danger" data-action="deactivate" aria-label="Deactivate ' + esc(self.inviteTitle(invite)) + '">' + ICONS.x + '</button>'
          + '</span>';
      } else {
        html += '<span class="mem-actions-row" style="gap:.4rem">'
          + '<button type="button" class="mem-secondary" data-action="keep">Keep</button>'
          + '<button type="button" class="mem-danger-sm" data-action="confirm-deactivate"'
          + (self.busy === 'deactivate:' + invite.invite_id ? ' disabled' : '') + '>'
          + (self.busy === 'deactivate:' + invite.invite_id ? 'Deactivating' : 'Deactivate') + '</button>'
          + '</span>';
      }
      html += '</article>';
    });
    if (!live.length) {
      html += '<div class="mem-empty">No active invitations. Create and share invitation links for new members to join the organization.</div>';
    }
    html += '</div></div>';
    return html;
  };

  Controller.prototype.inviteableRoles = function () {
    return (this.view.role_defs || []).filter(function (role) {
      return role.minter_may_invite !== false;
    });
  };
  Controller.prototype.defaultMintRole = function () {
    var roles = this.inviteableRoles();
    if (!roles.length) return null;
    return roles.slice().sort(function (a, b) {
      var sa = (a.scope_set || []).length, sb = (b.scope_set || []).length;
      // "*" outranks any list; then fewer capabilities first; then name.
      var wa = (a.scope_set || []).indexOf('*') !== -1 ? 1e6 : sa;
      var wb = (b.scope_set || []).indexOf('*') !== -1 ? 1e6 : sb;
      return wa - wb || a.name.localeCompare(b.name);
    })[0].name;
  };
  function authoritySentence(role, soleRole) {
    var name = roleWord([role.name]);
    var caps = role.scope_set || [];
    // Every role that grants organization content can write organization
    // data (the role ceremony adds it); said once, then what was chosen.
    var can = (role.content_granting === false ? [] : ['write organization data'])
      .concat(chosenScopes(caps).map(function (scope) { return scopeLabel(scope).toLowerCase(); }));
    var what = caps.indexOf('*') !== -1
      ? name + ': full authority' + (soleRole ? ' — the only role this organization defines today' : '')
        + '. They can do everything you can, also remove you.'
      : can.length
        ? name + ': ' + can.join(', ') + '.'
        : name + ': no organization authority.';
    return 'This invitation grants ' + what + ' ' + joinSentence(role);
  }
  // Shows the sentence in the open form without drawing it again: somebody may
  // be typing in it. Trust that can't be read shows nothing.
  Controller.prototype.readTrust = function () {
    var self = this;
    return request('/api/orgs/' + encodeURIComponent(this.slug) + '/trust').then(function (now) {
      return now.full === true;
    }, function () { return false; }).then(function (full) {
      self.trustsFully = full;
      var line = self.root.querySelector('[data-members-can-change]');
      if (line) line.hidden = !full;
    });
  };

  Controller.prototype.mintFormHtml = function () {
    var roles = this.inviteableRoles();
    var only = roles.length === 1 ? roles[0] : null;
    if (!this.mintRole || !roles.some(function (r) { return r.name === this.mintRole; }, this)) {
      this.mintRole = this.defaultMintRole();
    }
    var chosen = roles.find(function (r) { return r.name === this.mintRole; }, this) || only;
    var authority = chosen
      ? authoritySentence(chosen, (this.view.role_defs || []).length === 1)
      : 'You hold no authority to invite for any role this organization defines.';
    var html = '<div class="mem-section"><div class="mem-panel">'
      + '<h3>Invite someone to this organization</h3>'
      + '<p>' + esc(authority) + ' Whoever opens the link can ask to join; you approve each request before they become a member.</p>'
      + '<p data-members-can-change' + (this.trustsFully ? '' : ' hidden') + '>' + WHAT_THEY_CAN_CHANGE + '</p>'
      + '<div class="mem-form" style="margin-bottom:.6rem">'
      + '<label for="mem-label" style="margin-top:0">Name this invitation</label>'
      + '<input id="mem-label" type="text" maxlength="80" data-mint-label value="' + esc(this.mintLabel) + '" placeholder="Rowan\'s invite">'
      + '</div>';
    if (roles.length > 1) {
      var current = this.mintRole;
      html += '<label for="mem-role">Role</label><select id="mem-role" data-mint-role>';
      roles.forEach(function (role) {
        html += '<option value="' + esc(role.name) + '"' + (role.name === current ? ' selected' : '') + '>'
          + esc(roleWord([role.name])) + '</option>';
      });
      html += '</select>';
    }
    html += '<label for="mem-expiry">Invitation expires</label>'
      + '<select id="mem-expiry" data-mint-expiry>'
      + [['7', 'In 7 days'], ['30', 'In 30 days'], ['90', 'In 90 days']].map(function (pair) {
        return '<option value="' + pair[0] + '"' + (this.mintExpiryDays === pair[0] ? ' selected' : '') + '>' + pair[1] + '</option>';
      }, this).join('')
      + '</select>'
      + '<label for="mem-uses">How many people can use this link</label>'
      + '<select id="mem-uses" data-mint-uses>'
      + [['1', 'One person'], ['5', 'Up to 5 people'], ['25', 'Up to 25 people']].map(function (pair) {
        return '<option value="' + pair[0] + '"' + (this.mintMaxUses === pair[0] ? ' selected' : '') + '>' + pair[1] + '</option>';
      }, this).join('')
      + '</select>'
      + (this.error ? '<p class="mem-once" style="color:#fca5a5">' + esc(this.error) + '</p>' : '')
      + '<div class="mem-panel-actions">'
      + '<button type="button" class="mem-secondary" data-action="cancel-mint">Cancel</button>'
      + '<button type="button" class="mem-primary" data-action="mint"' + (this.busy === 'mint' ? ' disabled' : '') + '>'
      + (this.busy === 'mint' ? 'Opening' : 'Review and publish…') + '</button>'
      + '</div></div></div>';
    return html;
  };

  Controller.prototype.showOnceHtml = function () {
    var full = this.mintResult
      ? buildInviteUrl(this.mintResult.url, this.mintResult.channel_pub, this.mintResult.bearer)
      : null;
    if (!full) {
      // Publication returned no channel key, so no complete secure link can be
      // built (graph://4f9e881c-a9 §3). Never fall back to a bearer-only URL.
      return '<div class="mem-section"><div class="mem-panel">'
        + '<h3>Invitation created</h3>'
        + '<p class="mem-once">The invitation was signed and published, but a secure link could not be assembled for it. Deactivate it and invite anew to get a shareable link.</p>'
        + '<div class="mem-panel-actions">'
        + '<button type="button" class="mem-primary" data-action="finish-mint">Done</button>'
        + '</div></div></div>';
    }
    return '<div class="mem-section"><div class="mem-panel">'
      + '<h3>Invitation ready</h3>'
      + '<p>Send this link to the person you are inviting. It contains their secret entry code.</p>'
      + '<button type="button" class="mem-link-code" data-action="copy-once">' + esc(full) + '</button>'
      + '<p class="mem-once">You can copy it again from Invitations until it expires or you deactivate it.</p>'
      + '<div class="mem-panel-actions">'
      + '<button type="button" class="mem-secondary" data-action="copy-once" data-once-copy>Copy link</button>'
      + '<button type="button" class="mem-primary" data-action="finish-mint">Done</button>'
      + '</div></div></div>';
  };

  Controller.prototype.roleActionsHtml = function (member) {
    var self = this;
    var grantable = (this.view.role_defs || []).filter(function (role) { return role.viewer_may_grant; });
    if (!grantable.length) return '';
    var held = member.roles || [];
    var html = '<div class="mem-detail-actions" style="margin-top:.45rem;flex-wrap:wrap">';
    grantable.forEach(function (role) {
      var has = held.indexOf(role.name) !== -1;
      var key = (has ? 'revoke:' : 'grant:') + member.persona + ':' + role.name;
      html += '<button type="button" class="mem-secondary" data-action="' + (has ? 'revoke-role' : 'grant-role') + '"'
        + ' data-role-name="' + esc(role.name) + '" data-persona="' + esc(member.persona) + '"'
        + (self.busy === key ? ' disabled' : '') + '>'
        + (self.busy === key ? (has ? 'Revoking ' : 'Granting ') : (has ? 'Revoke ' : 'Grant ')) + esc(roleWord([role.name]))
        + '</button>';
    });
    return html + '</div>';
  };

  Controller.prototype.knownRoleNames = function () {
    var names = (this.view.role_defs || []).map(function (r) { return r.name; });
    if (this.roleDraft && this.roleDraft.name && names.indexOf(this.roleDraft.name) === -1) names.push(this.roleDraft.name);
    return names;
  };
  // Every capability the editor can offer: the catalog's exact entries, and
  // its templated families expanded once per known role.
  Controller.prototype.capabilityChoices = function () {
    var cat = catalog();
    var names = this.knownRoleNames();
    var groups = [];
    if (!cat) return groups;
    cat.families().forEach(function (fam) {
      var entries = [];
      fam.entries.forEach(function (entry) {
        if (entry.pattern.indexOf('{role}') === -1) {
          entries.push({ scope: entry.pattern, label: entry.label, sentence: entry.sentence });
        } else {
          names.forEach(function (name) {
            var scope = entry.pattern.replace('{role}', name);
            entries.push({ scope: scope, label: entry.label.replace('{role}', name), sentence: entry.sentence.replace('{role}', name) });
          });
        }
      });
      groups.push({ family: fam.family, entries: entries });
    });
    return groups;
  };

  Controller.prototype.roleFormHtml = function () {
    var d = this.roleDraft;
    var isVersion = this.roleStep === 'version';
    var preview = {
      name: d.name || 'New role', scope_set: d.scopes, claim_requires: d.requires,
      approver_threshold: Number(d.threshold) || 1,
    };
    var lost = isVersion ? lostScopes(chosenScopes(d.baseScopes), chosenScopes(d.scopes)) : [];
    var html = '<div class="mem-section"><div class="mem-panel mem-form" data-testid="role-editor">'
      + '<h3>' + (isVersion ? 'New version of ' + esc(roleWord([d.name])) : 'Define a role') + '</h3>'
      + '<p>' + (isVersion
        ? 'Version ' + (d.baseVersion + 1) + ' replaces version ' + d.baseVersion + ' for everyone who holds it, on the next fold.'
        : 'A role is a named set of capabilities, defined once and granted by name. Defining it signs a ledger event with the organization root.')
      + '</p>'
      + '<label for="mem-role-name" style="margin-top:0">Name</label>'
      + '<input id="mem-role-name" type="text" maxlength="64" data-role-name-input value="' + esc(d.name) + '"'
      + (isVersion ? ' readonly' : ' placeholder="reviewer"') + '>'
      + '<p class="mem-hint">Letters, digits, dots, dashes and underscores.</p>';
    html += '<label>Capabilities</label>';
    var groups = this.capabilityChoices();
    if (!groups.length) html += '<p class="mem-hint">The capability catalog is not loaded; raw scopes cannot be edited here.</p>';
    groups.forEach(function (group) {
      html += '<div class="mem-cap-group"><div class="mem-cap-family">' + esc(group.family) + '</div>';
      group.entries.forEach(function (entry) {
        var on = d.scopes.indexOf(entry.scope) !== -1;
        html += '<label class="mem-cap-choice"><input type="checkbox" data-role-scope="' + esc(entry.scope) + '"' + (on ? ' checked' : '') + '> '
          + '<span>' + esc(entry.label) + '</span><small>' + esc(entry.sentence) + '</small></label>';
      });
      html += '</div>';
    });
    html += '<label for="mem-role-requires">Joining</label>'
      + '<select id="mem-role-requires" data-role-requires>'
      + [['admin-ack', 'After approval'], ['sponsor', 'When the inviter approves'], ['self', 'Immediately, on a direct invitation']].map(function (pair) {
        return '<option value="' + pair[0] + '"' + (d.requires === pair[0] ? ' selected' : '') + '>' + pair[1] + '</option>';
      }).join('')
      + '</select>';
    if (d.requires === 'admin-ack') {
      html += '<label for="mem-role-threshold">Approvals needed</label>'
        + '<input id="mem-role-threshold" type="number" min="1" max="16" data-role-threshold value="' + esc(d.threshold) + '">';
    }
    html += '<p class="mem-hint" data-testid="role-preview">' + esc(authoritySentence(preview, false).replace('This invitation grants ', '')) + '</p>';
    if (lost.length) {
      html += '<p class="mem-hint mem-loss" data-testid="role-loss">Removing ' + esc(lost.map(scopeLabel).join(', ').toLowerCase())
        + ' from everyone who holds ' + esc(roleWord([d.name])) + '. Storage records this as a contraction.</p>';
    }
    html += '<div class="mem-panel-actions">'
      + '<button type="button" class="mem-secondary" data-action="role-cancel">Cancel</button>'
      + '<button type="button" class="mem-primary" data-action="role-submit"' + (this.busy === 'role' || !d.name ? ' disabled' : '') + '>'
      + (this.busy === 'role' ? 'Signing' : (isVersion ? 'Sign version ' + (d.baseVersion + 1) : 'Define role')) + '</button>'
      + '</div></div></div>';
    return html;
  };

  Controller.prototype.rolesHtml = function () {
    var self = this;
    var defs = this.view.role_defs || [];
    var html = '';
    if (this.roleStep) html += this.roleFormHtml();
    html += '<div class="mem-section"><div class="mem-heading"><h2>Roles</h2><span class="mem-actions-row">'
      + (!this.roleStep ? '<button type="button" class="mem-secondary" data-action="open-define">Define role</button>' : '')
      + '</span></div>';
    html += '<div class="mem-table" data-testid="membership-roles">';
    defs.forEach(function (role) {
      var count = self.roleMemberCount(role.name);
      var expanded = self.expandedRole === role.name;
      var warning = role.threshold_warning;
      html += '<div><div class="mem-trow" role="button" tabindex="0" data-role="' + esc(role.name) + '">'
        + '<div class="mem-tname"><strong>' + esc(roleWord([role.name])) + '</strong>'
        + (role.version ? '<small class="mem-version">v' + esc(role.version) + '</small>' : '')
        + (warning ? '<span class="mem-chip mem-chip-warn" title="Needs ' + esc(warning.approver_threshold) + ' approvers; fewer can approve today">Approvers short</span>' : '')
        + '</div>'
        + '<button type="button" class="mem-count-btn" data-action="filter-role" aria-label="Show members with the ' + esc(roleWord([role.name])) + ' role">'
        + count + (count === 1 ? ' member' : ' members') + '</button>'
        + '</div>'
        + (expanded
          ? '<div class="mem-detail" style="padding-left:.65rem"><dl>'
            + '<div><dt>Can</dt><dd>' + esc(scopeSummary(role)) + '</dd></div>'
            + '<div><dt>Joining</dt><dd>' + esc(joinPolicyLine(role)) + '</dd></div>'
            + '</dl><div class="mem-caps" data-testid="role-caps">' + scopeChipsHtml(role.scope_set) + '</div>'
            + (warning ? '<p class="mem-hint mem-loss">Needs ' + esc(warning.approver_threshold) + ' approvers, and only '
              + esc((warning.admission_authority_holders || []).length) + ' could approve today. Admission waits until enough exist.</p>' : '')
            + (!self.roleStep ? '<div class="mem-detail-actions"><button type="button" class="mem-secondary" data-action="open-version" data-role-name="' + esc(role.name) + '">New version</button></div>' : '')
            + '</div>'
          : '')
        + '</div>';
    });
    if (!defs.length) html += '<div class="mem-empty" style="border:0">This organization defines no roles.</div>';
    html += '</div></div>';
    return html;
  };

  Controller.prototype.bind = function () {
    var self = this;
    this.root.querySelectorAll('[data-tab]').forEach(function (button) {
      button.onclick = function () { self.tabChosen = true; self.tab = button.dataset.tab; self.render(); };
    });
    var search = this.root.querySelector('.mem-search');
    if (search) {
      search.oninput = function () {
        self.memberSearch = search.value;
        var table = self.root.querySelector('[data-testid="membership-members"]');
        if (table) table.innerHTML = self.memberRowsHtml();
        self.bindMemberRows();
        var note = self.root.querySelector('[data-count-note]');
        if (note) {
          var active = self.memberSearch || self.roleFilter;
          note.hidden = !active;
          note.textContent = self.filteredMembers().length + ' of ' + self.members().length + ' members';
        }
      };
    }
    this.root.querySelectorAll('[data-role-filter]').forEach(function (button) {
      button.onclick = function () {
        self.roleFilter = self.roleFilter === button.dataset.roleFilter ? null : button.dataset.roleFilter;
        self.render();
      };
    });
    this.bindMemberRows();
    this.root.querySelectorAll('[data-claim]').forEach(function (card) {
      var claim = self.pendingClaims().find(function (row) { return row.claim_key === card.dataset.claim; });
      card.onclick = function (event) {
        var action = event.target.closest('[data-action]');
        if (action && action.dataset.action === 'approve') self.approve(claim);
      };
    });
    this.root.querySelectorAll('[data-invite]').forEach(function (card) {
      var invite = self.liveInvites().find(function (row) { return row.invite_id === card.dataset.invite; });
      card.onclick = function (event) {
        var action = event.target.closest('[data-action]');
        if (!action) return;
        self.inviteAction(action.dataset.action, invite, action);
      };
    });
    this.root.querySelectorAll('[data-action="open-mint"]').forEach(function (button) {
      button.onclick = function () { self.mintStep = 'form'; self.render(); self.readTrust(); };
    });
    this.root.querySelectorAll('[data-action="cancel-mint"]').forEach(function (button) {
      button.onclick = function () { self.mintStep = null; self.render(); };
    });
    this.root.querySelectorAll('[data-action="mint"]').forEach(function (button) {
      button.onclick = function () { self.mint(); };
    });
    this.root.querySelectorAll('[data-action="copy-once"]').forEach(function (button) {
      button.onclick = function () {
        if (!self.mintResult || !navigator.clipboard) return;
        var full = buildInviteUrl(
          self.mintResult.url, self.mintResult.channel_pub, self.mintResult.bearer);
        if (!full) return;
        navigator.clipboard.writeText(full);
        var label = self.root.querySelector('[data-once-copy]');
        if (label) label.textContent = 'Link copied';
      };
    });
    this.root.querySelectorAll('[data-action="finish-mint"]').forEach(function (button) {
      button.onclick = function () {
        self.mintStep = null;
        self.mintResult = null;
        self.mintLabel = '';
        self.render();
      };
    });
    var mintLabel = this.root.querySelector('[data-mint-label]');
    if (mintLabel) mintLabel.oninput = function () { self.mintLabel = mintLabel.value; };
    var mintRole = this.root.querySelector('[data-mint-role]');
    if (mintRole) mintRole.onchange = function () { self.mintRole = mintRole.value; self.render(); };
    // ── the roles editor ──
    this.root.querySelectorAll('[data-action="open-define"]').forEach(function (button) {
      button.onclick = function () {
        self.roleStep = 'define';
        self.roleDraft = { name: '', scopes: [], requires: 'admin-ack', threshold: '1', baseVersion: 0, baseScopes: [] };
        self.render();
      };
    });
    this.root.querySelectorAll('[data-action="open-version"]').forEach(function (button) {
      button.onclick = function () {
        var role = (self.view.role_defs || []).find(function (r) { return r.name === button.dataset.roleName; });
        if (!role) return;
        self.roleStep = 'version';
        self.roleDraft = {
          name: role.name, scopes: (role.scope_set || []).slice(), requires: role.claim_requires,
          threshold: String(role.approver_threshold || 1), baseVersion: role.version || 1,
          baseScopes: (role.scope_set || []).slice(),
        };
        self.render();
      };
    });
    this.root.querySelectorAll('[data-action="role-cancel"]').forEach(function (button) {
      button.onclick = function () { self.roleStep = null; self.roleDraft = null; self.render(); };
    });
    this.root.querySelectorAll('[data-action="role-submit"]').forEach(function (button) {
      button.onclick = function () { self.submitRole(); };
    });
    var nameInput = this.root.querySelector('[data-role-name-input]');
    if (nameInput) nameInput.oninput = function () {
      self.roleDraft.name = nameInput.value.trim();
      var submit = self.root.querySelector('[data-action="role-submit"]');
      if (submit) submit.disabled = !self.roleDraft.name || self.busy === 'role';
    };
    this.root.querySelectorAll('[data-role-scope]').forEach(function (box) {
      box.onchange = function () {
        var scope = box.dataset.roleScope;
        var idx = self.roleDraft.scopes.indexOf(scope);
        if (box.checked && idx === -1) self.roleDraft.scopes.push(scope);
        if (!box.checked && idx !== -1) self.roleDraft.scopes.splice(idx, 1);
        self.roleDraft.scopes.sort();
        self.render();
      };
    });
    var requires = this.root.querySelector('[data-role-requires]');
    if (requires) requires.onchange = function () { self.roleDraft.requires = requires.value; self.render(); };
    var threshold = this.root.querySelector('[data-role-threshold]');
    if (threshold) threshold.oninput = function () { self.roleDraft.threshold = threshold.value; };
    this.root.querySelectorAll('[data-action="open-remove"]').forEach(function (button) {
      button.onclick = function (event) {
        event.stopPropagation();
        var member = self.members().find(function (m) { return m.persona === button.dataset.persona; });
        if (member) self.openRemove(member);
      };
    });
    this.root.querySelectorAll('[data-action="removed-done"]').forEach(function (button) {
      button.onclick = function () { self.removed = null; self.render(); };
    });
    this.root.querySelectorAll('[data-action="grant-role"],[data-action="revoke-role"]').forEach(function (button) {
      button.onclick = function (event) {
        event.stopPropagation();
        self.changeRole(button.dataset.action === 'grant-role' ? 'grant' : 'revoke',
          button.dataset.persona, button.dataset.roleName);
      };
    });
    var mintExpiry = this.root.querySelector('[data-mint-expiry]');
    if (mintExpiry) mintExpiry.onchange = function () { self.mintExpiryDays = mintExpiry.value; };
    var mintUses = this.root.querySelector('[data-mint-uses]');
    if (mintUses) mintUses.onchange = function () { self.mintMaxUses = mintUses.value; };
    this.root.querySelectorAll('[data-role]').forEach(function (row) {
      row.onclick = function (event) {
        var action = event.target.closest('[data-action]');
        if (action && action.dataset.action === 'filter-role') {
          self.tab = 'members';
          self.roleFilter = row.dataset.role;
          self.render();
          return;
        }
        self.expandedRole = self.expandedRole === row.dataset.role ? null : row.dataset.role;
        self.render();
      };
    });
  };
  Controller.prototype.bindMemberRows = function () {
    var self = this;
    this.root.querySelectorAll('[data-member]').forEach(function (row) {
      row.onclick = function (event) {
        if (event.target.closest('[data-action]')) return;
        self.expandedMember = self.expandedMember === row.dataset.member ? null : row.dataset.member;
        self.render();
      };
    });
  };

  Controller.prototype.inviteAction = function (action, invite, button) {
    var self = this;
    var link = this.inviteLink(invite);
    if (action === 'copy') {
      if (!link || !navigator.clipboard) return;
      navigator.clipboard.writeText(link);
      button.classList.add('copied');
      setTimeout(function () { button.classList.remove('copied'); }, 1600);
      return;
    }
    if (action === 'share') {
      if (!link) return;
      var title = this.inviteTitle(invite);
      if (navigator.share) {
        navigator.share({ title: title, url: link }).catch(function (error) {
          if (!error || error.name !== 'AbortError') { self.error = error.message; self.render(); }
        });
      } else if (navigator.clipboard) {
        navigator.clipboard.writeText(link);
      }
      return;
    }
    if (action === 'deactivate') { this.confirmDeactivate = invite.invite_id; return this.render(); }
    if (action === 'keep') { this.confirmDeactivate = null; return this.render(); }
    if (action === 'confirm-deactivate') return this.deactivate(invite);
  };

  Controller.prototype.refresh = function () {
    var self = this;
    return request('/api/orgs/' + encodeURIComponent(this.slug) + '/membership').then(function (view) {
      self.view = view;
      self.render();
    }).catch(function () { /* quiet poll; the next tick retries */ });
  };

  // ── ceremonies ──────────────────────────────────────────────────────

  Controller.prototype.openRoot = function (title, detail) {
    return openRoot(title, detail);
  };
  // The personal root, opened by the operator for one signature (Membership
  // and the Hosts screen's Remove, auto-vqd76).
  function openRoot(title, detail) {
    if (hooks().openRoot) return Promise.resolve(hooks().openRoot({ title: title, detail: detail }));
    return import('/static/js/ceremony/open-root.js').then(function (module) {
      return module.openRoot({ title: title, detail: detail });
    });
  }
  function zero(opened) {
    if (opened && opened.seed && opened.seed.fill) { opened.seed.fill(0); opened.seed = null; }
  }

  Controller.prototype.loadApprovalDialog = function () {
    if (hooks().approvalDialog) return Promise.resolve(hooks().approvalDialog);
    return import('/static/js/components/approval-dialog.js');
  };
  Controller.prototype.loadInviteLink = function () {
    if (hooks().inviteLink) return Promise.resolve(hooks().inviteLink);
    return import('/static/js/ceremony/org-invite-link.js');
  };
  Controller.prototype.loadInviteCeremony = function () {
    if (hooks().inviteCeremony) return Promise.resolve(hooks().inviteCeremony);
    return import('/static/js/ceremony/org-invite.js');
  };
  Controller.prototype.loadClaim = function () {
    if (hooks().claim) return Promise.resolve(hooks().claim);
    return import('/static/js/ceremony/claim.js');
  };
  Controller.prototype.loadSecuredLayer = function () {
    if (hooks().securedLayer) return Promise.resolve(hooks().securedLayer);
    return import('/static/js/ceremony/secured-layer.js');
  };
  Controller.prototype.loadLinkSigning = function () {
    if (hooks().linkSigning) return Promise.resolve(hooks().linkSigning);
    return import('/static/js/components/link-signing.js');
  };
  // The unlock renders inside the approval dialog (its signal and view).
  Controller.prototype.openRootIn = function (title, detail, options) {
    if (hooks().openRoot) return Promise.resolve(hooks().openRoot({ title: title, detail: detail }));
    return import('/static/js/ceremony/open-root.js').then(function (module) {
      return module.openRoot({ title: title, detail: detail, signal: options.signal, view: options.view });
    });
  };
  Controller.prototype.orgIdentity = function () {
    var slug = this.slug;
    return request('/api/orgs').then(function (body) {
      var row = (body.orgs || []).find(function (o) { return o.org && o.org.slug === slug; });
      var payload = (row && row.identity && row.identity.payload) || {};
      return { name: payload.name || slug, image: payload.favicon || '' };
    }).catch(function () { return { name: slug, image: '' }; });
  };
  // Inviting is one approval (auto-xvqxz): the dialog explains both halves,
  // and its single unlock signs the invitation (persona) and then signs on
  // and publishes its join link (organization session) in the same window.
  // Nothing is signed until Approve. The shared approval control is used as
  // is: its result reads "Invitation published", and Done lands on the
  // show-once panel with Copy link.
  Controller.prototype.mint = function () {
    var self = this;
    if (this.busy) return;
    var roles = this.view.role_defs || [];
    var roleSelect = this.root.querySelector('[data-mint-role]');
    var role = roleSelect ? roleSelect.value : (roles[0] && roles[0].name);
    if (!role) { this.error = 'This organization defines no roles to grant.'; return this.render(); }
    var label = this.mintLabel.trim();
    var title = label || (roleWord([role]) + ' invitation');
    var days = Number(this.mintExpiryDays);
    var maxUses = Number(this.mintMaxUses);
    this.busy = 'mint';
    this.error = '';
    this.render();

    var opened = null;
    var minted = null;
    var unpublished = 'The invitation link was not published. The signed invitation stays active '
      + 'without a link; deactivate it if that was unintended.';

    var prepared = null;
    var authorize = function (org, options) {
      return self.openRootIn('Invite someone to ' + org.name,
        'Unlock your personal identity to sign the invitation and publish its link.', options || {}).then(function (root) {
        opened = root;
        if (!opened) throw new Error('Approval cancelled.');
        if (options && options.onAuthenticated) options.onAuthenticated();
        return Promise.all([self.loadInviteCeremony(), self.loadLinkSigning(), self.loadInviteLink()]);
      }).then(function (loaded) {
        // The shared invite (ceremony/org-invite-link.js): mint, then sign
        // its join link's publish with the same opened root.
        return loaded[2].prepareInviteLink({
          fetchImpl: window.fetch.bind(window),
          mintOrgInvite: loaded[0].mintOrgInvite,
          linkSigning: loaded[1],
          opened: opened,
          org: self.slug,
          orgUuid: self.view.org_uuid,
          genesisId: self.view.genesis_id,
          role: role,
          expiry: Date.now() + days * 86400000,
          maxUses: maxUses,
          label: label,
        }).then(function (result) {
          prepared = result;
          minted = result.minted;
          return result.signed;
        });
      }).catch(function (error) {
        var message = (error && error.message) || String(error);
        throw new Error(error && error.minted ? message + ' ' + unpublished : message);
      }).finally(function () { zero(opened); });
    };

    var execute = function () {
      return self.loadInviteLink().then(function (inviteLink) {
        return inviteLink.publishInviteLink({ fetchImpl: window.fetch.bind(window), prepared: prepared });
      }).catch(function (error) {
        // The executor's own refusal says the link was not published; a
        // transport failure passes through as it is.
        if (!(error && error.minted)) throw error;
        throw new Error(error.message + ' ' + unpublished);
      }).then(function (execution) {
        // The executor returns the canonical url and the channel public key
        // separately; the complete link is built with the locally minted
        // bearer by the shared serializer (graph://4f9e881c-a9 §3).
        self.mintResult = { url: execution.url, channel_pub: execution.channel_pub, bearer: minted.bearer };
        // Retain the bearer on the link's grant row so Invitations can hand
        // the link out again (graph://e75ebdde-6df).
        return request('/api/network/ledger/invite/bearer', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ org: self.slug, invite_ref: minted.inviteId, token: minted.bearer }),
        }).catch(function () { /* the link shown next still works */ })
          .then(function () { return { approved: true, execution: execution }; });
      });
    };

    // The join link is at auto.network: ask before anything is signed, so Not
    // now leaves no invitation without a link (auto-ylxdb).
    window.AutonomyRegistry.ensureOrganization({ org: this.slug, reason: 'invite' }).then(function (registered) {
      return registered ? Promise.all([self.loadApprovalDialog(), self.orgIdentity()]) : null;
    }).then(function (loaded) {
      self.busy = null;
      self.render();
      if (!loaded) return;
      var org = loaded[1];
      loaded[0].openApprovalDialog({
        review: {
          kind: 'invite',
          title: 'Invite someone to ' + org.name,
          intro: 'Approving does both halves in one step: it signs the invitation with your membership key, '
            + 'and publishes the link people open to ask to join. Nothing is signed or published until you approve.',
          organization: org,
          target: {
            type: 'Invitation', name: title,
            byline: 'Whoever opens the link can ask to join. You approve each request before they become a member.',
          },
          facts: [['Joins as', roleWord([role])], ['Link expires', 'In ' + days + ' days'],
            ['Can be used by', maxUses === 1 ? 'One person' : 'Up to ' + maxUses + ' people'],
            ['Join link', 'Published on auto.network']],
          requester: { kind: 'Requested from', name: 'Membership · Invitations', byline: 'This screen, by you' },
          consequence: 'After approving, Done opens the link on this screen to copy. It stays in Invitations, '
            + 'where you can copy it again or deactivate it.',
        },
        authorize: function (options) { return authorize(org, options); },
        execute: execute,
        result: {
          working: 'Publishing the invitation', success: 'Invitation published',
          copy: title + ' is signed and its join link is live.',
          fact: { name: title, byline: '' },
        },
        onClose: function () {
          zero(opened);
          if (self.mintResult) self.mintStep = 'show-once';
          self.render();
          self.refresh();
        },
      });
    }).catch(function (error) {
      self.busy = null;
      self.error = (error && error.message) || String(error);
      self.render();
    });
  };

  Controller.prototype.loadRoleCeremony = function () {
    if (hooks().roleCeremony) return Promise.resolve(hooks().roleCeremony);
    return import('/static/js/ceremony/org-role.js');
  };

  Controller.prototype.submitRole = function () {
    var self = this;
    var d = this.roleDraft;
    if (this.busy || !d || !d.name) return;
    var isVersion = this.roleStep === 'version';
    this.busy = 'role';
    this.error = '';
    this.render();
    var opened = null;
    Promise.all([
      this.openRoot(isVersion ? 'Sign version ' + (d.baseVersion + 1) + ' of ' + roleWord([d.name]) : 'Define the ' + roleWord([d.name]) + ' role',
        'Unlock your personal root to open the organization root and sign the definition.'),
      this.loadRoleCeremony(),
    ]).then(function (loaded) {
      opened = loaded[0];
      if (!opened) return null;
      return loaded[1].defineRole({
        fetchImpl: window.fetch.bind(window),
        org: self.slug,
        personalRootSeed: opened.seed,
        name: d.name,
        scopeSet: d.scopes.slice(),
        claimRequires: d.requires,
        version: isVersion ? d.baseVersion + 1 : null,
        approverThreshold: d.requires === 'admin-ack' ? (Number(d.threshold) || 1) : null,
      });
    }).then(function (result) {
      self.busy = null;
      if (!result) return self.render();
      self.roleStep = null;
      self.roleDraft = null;
      self.expandedRole = d.name;
      return self.refresh();
    }).catch(function (error) {
      self.busy = null;
      self.error = (error && error.reason)
        ? 'The organization refused this definition: ' + error.reason + '.'
        : ((error && error.message) || String(error));
      self.render();
    }).finally(function () { zero(opened); });
  };

  Controller.prototype.changeRole = function (action, persona, role) {
    var self = this;
    if (this.busy || !persona || !role) return;
    var member = this.members().find(function (m) { return m.persona === persona; });
    var who = member ? memberName(member) : 'this member';
    this.busy = action + ':' + persona + ':' + role;
    this.error = '';
    this.render();
    var opened = null;
    Promise.all([
      this.openRoot((action === 'grant' ? 'Grant ' : 'Revoke ') + roleWord([role]) + (action === 'grant' ? ' to ' : ' from ') + who,
        'Unlock your personal root to sign the change.'),
      this.loadRoleCeremony(),
    ]).then(function (loaded) {
      opened = loaded[0];
      if (!opened) return null;
      var run = action === 'grant' ? loaded[1].grantRole : loaded[1].revokeRole;
      return run({
        fetchImpl: window.fetch.bind(window), org: self.slug, genesisId: self.view.genesis_id,
        personalRootSeed: opened.seed, persona: persona, role: role,
      });
    }).then(function (result) {
      self.busy = null;
      if (!result) return self.render();
      return self.refresh();
    }).catch(function (error) {
      self.busy = null;
      self.error = (error && error.reason)
        ? 'The organization refused this change: ' + error.reason + '.'
        : ((error && error.message) || String(error));
      self.render();
    }).finally(function () { zero(opened); });
  };

  Controller.prototype.approve = function (claim) {
    var self = this;
    var opened = null;
    if (this.busy || !claim) return;
    // The computer that holds the request takes the approval and lets them in.
    var there = claim.machine ? { 'X-Autonomy-Machine': claim.machine.pub } : {};
    var transport = { fetch: function (url, options) {
      options = options || {};
      return window.fetch(url, Object.assign({}, options, {
        headers: Object.assign({}, options.headers || {}, there),
      }));
    } };
    // Something can be written on that computer between its answer and the
    // admission signed over it: ask again in the same unlock. The same
    // approval counts once.
    var letIn = function (entry, attempt) {
      return request('/api/network/ledger/claim/' + encodeURIComponent(claim.claim_key) + '/approval', {
        method: 'POST',
        headers: Object.assign({ 'Content-Type': 'application/json' }, there),
        body: JSON.stringify({
          org: self.slug,
          invite_ref: claim.invite_ref,
          persona_pub: claim.persona_pub,
          approval: entry,
        }),
      }).then(function (result) {
        // This approval completed the threshold: the same open persona admits
        // the member now, with an admission event carrying the invitee's
        // signed claim unchanged (no second ceremony on either side).
        if (!(result && result.status === 'ready' && result.admission && opened)) return result;
        return self.loadClaim().then(function (claimModule) {
          var context = {
            transport: transport,
            orgSlug: self.slug,
            genesisId: self.view.genesis_id,
            heads: result.admission.parents,
            maxHlc: [Date.now(), 0],
          };
          return claimModule.signAdmission({
            context: context, personalRootSeed: opened.seed, admission: result.admission,
          }).then(function (signed) {
            return claimModule.submitAdmission({ context: context, wire: signed.wire });
          }).then(function (admitted) {
            // No checkpoint-scoped delegate on this node: publish the
            // checkpoint that includes the member with the persona that is
            // open right now (P2 in the approver's window).
            if (!(admitted && admitted.checkpoint_work && admitted.checkpoint_work.record)) return admitted;
            return claimModule.signCheckpointRecord({
              context: context, personalRootSeed: opened.seed, record: admitted.checkpoint_work.record,
            }).then(function (record) {
              return claimModule.submitCheckpoint({ context: context, record: record });
            }).then(function (published) {
              admitted.checkpoint = { action: 'published', sign_with: 'persona', seq: published && published.seq };
              return admitted;
            }).catch(function (error) {
              admitted.checkpoint = { action: 'refused', reason: (error && error.message) || String(error) };
              return admitted;
            });
          }).then(function (admitted) {
            // In this same unlock, wrap the newcomer into the secured layer of
            // every audience I belong to (auto-189ri, §7.2 flow 5). If it does
            // not complete, a member's next unlock does it (§5.5).
            return self.loadSecuredLayer().then(function (layer) {
              return layer.reconcileAudiences({ seed: opened.seed, org: self.slug });
            }).then(function () { return admitted; }, function () { return admitted; });
          });
        });
      }).catch(function (error) {
        if (!(error && error.body && error.body.reason === 'stale-heads')) throw error;
        if (attempt < 3) return letIn(entry, attempt + 1);
        throw new Error('Something else changed there just now. Approve again.');
      });
    };
    this.busy = 'approve:' + claim.claim_key;
    this.error = '';
    this.render();
    Promise.all([
      this.openRoot('Approve ' + claimantName(claim) + ' joining this organization',
        WHAT_THEY_GET),
      this.loadClaim(),
    ]).then(function (loaded) {
      opened = loaded[0];
      if (!opened) return null;
      var claimModule = loaded[1];
      return claimModule.signClaimApproval({
        context: {
          transport: transport,
          orgSlug: self.slug,
          genesisId: self.view.genesis_id,
          heads: self.view.heads,
          maxHlc: [Date.now(), 0],
        },
        personalRootSeed: opened.seed,
        inviteRef: claim.invite_ref,
        personaPub: claim.persona_pub,
      });
    }).then(function (entry) {
      return entry ? letIn(entry, 1) : null;
    }).then(function (result) {
      self.busy = null;
      if (result && (result.status === 'ready' || result.status === 'admitted')) {
        self.readyClaims[claim.claim_key] = true;
        if (claim.machine && result.status === 'admitted') self.approvedElsewhere[claim.claim_key] = claim;
      }
      return self.refresh().then(function () {
        if (claim.machine) self.refreshElsewhere();
      });
    }).catch(function (error) {
      self.busy = null;
      self.error = (error && error.message) || String(error);
      self.render();
    }).finally(function () { zero(opened); });
  };

  Controller.prototype.deactivate = function (invite) {
    var self = this;
    if (this.busy || !invite) return;
    this.busy = 'deactivate:' + invite.invite_id;
    this.error = '';
    this.render();
    var opened = null;
    this.openRoot('Deactivate ' + this.inviteTitle(invite),
      'Unlock your personal root to sign the revocation.').then(function (root) {
      opened = root;
      if (!opened) return null;
      return self.signAndPostRevoke(opened, { type: 'revoke', target_event: invite.invite_id });
    }).then(function (posted) {
      self.busy = null;
      self.confirmDeactivate = null;
      if (!posted) return self.render();
      return self.refresh();
    }).catch(function (error) {
      self.busy = null;
      self.error = (error && error.message) || String(error);
      self.render();
    }).finally(function () { zero(opened); });
  };

  // One persona-signed revoke at the current heads, re-signed through 409
  // races; the route trial-folds it and refuses what the fold refuses.
  Controller.prototype.signAndPostRevoke = function (opened, payload) {
    return signAndPostRevoke(this.slug, this.view.genesis_id, opened, payload);
  };
  // One client-signed revoke on organization *slug*'s ledger: signed by the
  // opened root's persona there (*genesisId*), on the current heads, posted
  // to /api/network/ledger/revoke, again on a 409 (the heads moved), twice.
  // Membership's member removal and the Hosts screen's Remove (auto-vqd76).
  function signAndPostRevoke(slug, genesisId, opened, payload) {
    var modules = hooks().ledgerModules ? Promise.resolve(hooks().ledgerModules) : Promise.all([
      import('/static/js/ceremony/ledger-event.js'),
      import('/static/js/ceremony/primitives.js'),
    ]);
    return modules.then(function (loaded) {
      var ledger = loaded[0];
      var primitives = loaded[1];
      return ledger.derivePersona(new Uint8Array(opened.seed), genesisId).then(function (persona) {
        var attempt = function (remaining) {
          return request('/api/network/ledger/heads?org=' + encodeURIComponent(slug)).then(function (heads) {
            var event = ledger.buildEvent({
              authorKey: persona.publicHex,
              parents: heads.heads,
              hlc: [Date.now(), 0],
              payload: payload,
            });
            return ledger.signEvent(event, persona.signingKey).then(function (signed) {
              return request('/api/network/ledger/revoke', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ org: slug, event: primitives.canonicalJson(signed) }),
              });
            });
          }).catch(function (error) {
            if (error.status === 409 && remaining > 0) return attempt(remaining - 1);
            throw error;
          });
        };
        return attempt(2);
      });
    });
  }
  window.AutonomyOrgMembership = { signAndPostRevoke: signAndPostRevoke, openRoot: openRoot };

  // ── removing a member (auto-r2lpw.18; approved design 213d8a4c) ──────
  //
  // An owner-only action. The remove view takes the whole dialog body; its
  // "Review and remove" opens the shared approval, whose one root unlock signs
  // the ledger revoke of the member's claim and then cycles the secured layer.

  // The secured-layer cycle of every audience the remover belongs to that
  // included the removed member (graph://52d41773-fb9 §7.2 flow 6), run with
  // the same open root. auto-189ri supplies it; until then there is nothing
  // to cycle and this resolves at once.
  // The audiences this removal cycles (graph://52d41773-fb9 flow 6): those
  // the remover belongs to that included the removed member, read before the
  // revoke. An audience with no generation has no secured layer to cycle.
  Controller.prototype.affectedAudiences = function (member) {
    var viewer = this.view.viewer_persona;
    return request('/api/vault/secured-layer?org=' + encodeURIComponent(this.slug)).then(function (layer) {
      return layer.audiences.filter(function (audience) {
        var members = audience.members.map(function (m) { return m.persona; });
        return audience.generations.length
          && members.indexOf(viewer) !== -1 && members.indexOf(member.persona) !== -1;
      }).map(function (audience) { return audience.audience_id; });
    });
  };

  // One new generation per affected audience, wrapped to the survivors, in
  // the same unlock (auto-189ri cycleAudience). Every affected audience is
  // attempted: one that fails is cycled at a remaining member's next unlock
  // (§5.6), and does not stop the others.
  Controller.prototype.cycleSecuredLayers = function (seed, audienceIds) {
    var org = this.slug;
    return this.loadSecuredLayer().then(function (layer) {
      return audienceIds.reduce(function (done, audienceId) {
        return done.then(function () {
          return Promise.resolve()
            .then(function () { return layer.cycleAudience({ seed: seed, org: org, audienceId: audienceId }); })
            .catch(function () {});
        });
      }, Promise.resolve());
    });
  };

  Controller.prototype.removeHtml = function () {
    var member = this.removing;
    var name = memberName(member);
    var org = (this.removeOrg || { name: this.slug }).name;
    var opening = this.busy === 'remove';
    return '<section class="org-membership mem-subscreen mem-form" data-testid="remove-member">'
      + '<h3>' + esc('Remove ' + name + ' from ' + org) + '</h3>'
      + '<div class="mem-row">' + avatarHtml(member, name, member.online)
      + '<div class="mem-main"><div class="mem-line1"><strong>' + esc(name) + '</strong></div>'
      + '<div class="mem-line2">' + esc(memberByline(member)) + '</div></div></div>'
      + '<p>' + esc(name + ' will no longer be a member of ' + org + '. Nothing changes until you approve.') + '</p>'
      + (this.removeView && this.removeView.orphans_if_removed
        ? '<div class="mem-warning" role="alert" data-testid="remove-orphan-warning">'
          + esc('Some secrets can be opened only by ' + name + '. If you remove them first, no one else will be able to open those secrets. Ask ' + name + ' to give a colleague access before removing them.')
          + '</div>'
        : '')
      + '<label for="mem-remove-reason">Reason (optional)</label>'
      + '<textarea id="mem-remove-reason" rows="3" maxlength="500">' + esc(this.removeReason) + '</textarea>'
      + '<p class="mem-hint">Saved with the removal. Members of the organization can read it.</p>'
      + (this.removeNote ? '<p class="mem-once">' + esc(this.removeNote) + '</p>' : '')
      + '<div class="mem-panel-actions">'
      + '<button type="button" class="mem-secondary" data-action="cancel-remove">Cancel</button>'
      + '<button type="button" class="mem-danger-sm" data-action="review-remove"' + (opening || !this.removeView ? ' disabled' : '') + '>'
      + (opening ? 'Opening' : 'Review and remove') + '</button>'
      + '</div></section>';
  };
  function memberByline(member) {
    return roleWord(member.roles) + (member.joined_at ? ' · joined ' + timeLabel(member.joined_at, '') : '');
  }
  Controller.prototype.bindRemove = function () {
    var self = this;
    var reason = this.root.querySelector('#mem-remove-reason');
    if (reason) reason.oninput = function () { self.removeReason = reason.value; };
    var cancel = this.root.querySelector('[data-action="cancel-remove"]');
    if (cancel) cancel.onclick = function () { self.cancelRemove(); };
    var review = this.root.querySelector('[data-action="review-remove"]');
    if (review) review.onclick = function () { self.reviewRemove(); };
  };

  Controller.prototype.openRemove = function (member) {
    var self = this;
    this.removing = member;
    this.removeView = null;
    this.removeReason = '';
    this.removeNote = '';
    this.error = '';
    this.removed = null;
    window.AutonomyOrgSettings.subscreen({
      title: 'Remove member', backLabel: 'Back to members',
      onBack: function () { self.cancelRemove(); },
    });
    this.render();
    Promise.all([
      request('/api/orgs/' + encodeURIComponent(this.slug) + '/membership/members/'
        + encodeURIComponent(member.persona) + '/removal'),
      this.orgIdentity(),
    ]).then(function (loaded) {
      if (self.removing !== member) return;
      self.removeOrg = loaded[1];
      self.removeView = loaded[0].view;
      self.render();
    }).catch(function (error) {
      if (self.removing !== member) return;
      self.removeNote = (error && error.message) || String(error);
      self.render();
    });
  };
  Controller.prototype.cancelRemove = function () {
    if (this.busy) return;
    this.removing = null; this.removeView = null; this.removeReason = ''; this.removeNote = '';
    window.AutonomyOrgSettings.endSubscreen();
    this.render();
  };
  Controller.prototype.reviewRemove = function () {
    if (this.busy || !this.removing) return;
    var self = this;
    var member = this.removing;
    var name = memberName(member);
    var org = this.removeOrg || { name: this.slug, image: '' };
    var reason = this.removeReason.trim();
    var facts = [];
    if (reason) facts.push(['Reason', reason]);
    var outcome = null;
    var opened = null;
    this.busy = 'remove';
    this.removeNote = '';
    this.render();
    this.loadApprovalDialog().then(function (module) {
      self.busy = null;
      self.render();
      module.openApprovalDialog({
        review: {
          kind: 'operation',
          title: 'Remove ' + name + ' from ' + org.name,
          intro: 'Approving removes ' + name + ' from ' + org.name + '. Nothing changes until you approve.',
          organization: { name: org.name, image: org.image },
          target: { type: 'Member', name: name, byline: memberByline(member) },
          facts: facts,
          requester: { kind: 'Requested from', name: 'Membership · Members', byline: 'This screen, by you' },
        },
        authorize: function (options) {
          return self.openRootIn('Remove ' + name + ' from ' + org.name,
            'Unlock your personal root to sign the removal.', options || {}).then(function (root) {
            opened = root;
            if (!opened) throw new Error('Approval cancelled.');
            if (options && options.onAuthenticated) options.onAuthenticated();
            return opened;
          });
        },
        execute: function () {
          var payload = { type: 'revoke', target_event: member.claim_id };
          if (reason) payload.reason = reason;
          var affected = [];
          return self.affectedAudiences(member).then(function (ids) {
            affected = ids;
            return self.signAndPostRevoke(opened, payload);
          }).then(function () {
            // The revoke is on the ledger: the member is removed. An audience
            // left uncycled here is cycled at the next unlock of any of its
            // remaining members (graph://52d41773-fb9 §5.6).
            outcome = 'done';
            return self.cycleSecuredLayers(opened.seed, affected).catch(function () {});
          }, function (err) {
            outcome = (err && err.message) || String(err);
            throw err;
          }).then(function () {
            return { approved: true, execution: { ok: true } };
          }).finally(function () { zero(opened); });
        },
        result: {
          working: 'Removing ' + name, success: name + ' removed',
          copy: name + ' was removed from ' + org.name + '.',
          fact: { name: name, byline: 'Removed from ' + org.name },
        },
        onClose: function () {
          zero(opened);
          if (outcome === 'done') return self.applyRemoval(member);
          if (outcome) self.removeNote = name + ' was not removed: ' + outcome + '. Nothing changed.';
          else self.removeNote = 'Nothing changed. ' + name + ' is still a member.';
          self.render();
        },
      });
    }).catch(function (error) {
      self.busy = null;
      self.removeNote = (error && error.message) || String(error);
      self.render();
    });
  };
  // The refreshed view after the server accepts the removal.
  Controller.prototype.applyRemoval = function (member) {
    this.removed = { name: memberName(member), org: (this.removeOrg || { name: this.slug }).name };
    this.removing = null; this.removeView = null; this.expandedMember = null; this.removeReason = '';
    window.AutonomyOrgSettings.endSubscreen();
    this.render();
    return this.refresh();
  };

  api.register({
    id: 'membership',
    label: 'Membership',
    windowTitle: 'Membership',
    order: 30,
    render: function (slug) {
      var root = document.createElement('section');
      root.className = 'org-membership';
      root.innerHTML = '<div class="orgset-loading">Loading…</div>';
      return request('/api/orgs/' + encodeURIComponent(slug) + '/membership').then(function (view) {
        var controller = new Controller(slug, root, view);
        controller.render();
        controller.refreshElsewhere();
        var rounds = 0;
        var timer = setInterval(function () {
          if (!root.isConnected) { clearInterval(timer); return; }
          if (controller.occupied()) return;
          controller.refresh();
          rounds += 1;
          if (rounds % 4 === 0) controller.refreshElsewhere();
        }, 5000);
        return root;
      });
    },
    // Requests waiting on any of the person's computers, before the screen is
    // opened: this computer's at once, the others' when they have answered.
    loadCount: function (slug, say) {
      var path = '/api/orgs/' + encodeURIComponent(slug);
      request(path + '/membership').then(function (view) {
        if (!view.founded) return null;
        var controller = new Controller(slug, null, view);
        var tell = function () {
          var n = controller.pendingClaims().length;
          say(n ? { text: n, tone: 'blocking' } : null);
        };
        controller.render = tell;
        tell();
        return controller.refreshElsewhere();
      }).catch(function () { /* no number rather than a wrong one */ });
    },
    count: function () {
      return lastPending ? { text: lastPending, tone: 'blocking' } : null;
    },
  });
})();
